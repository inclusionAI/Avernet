"""Unit tests for the Poolab benchmark bridge script (baseline + after_only comparison)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

from avernet_evolution.core.evolution_verify.rsi_gate import (
    BaselineSummary,
    ComparisonReport,
    GateVerdict,
    evaluate_conservative_gate,
)

_BRIDGE_PATH = Path(__file__).resolve().parents[3] / "scripts/benchmark_bridge.py"
_SPEC = importlib.util.spec_from_file_location("benchmark_bridge", _BRIDGE_PATH)
assert _SPEC and _SPEC.loader
_BRIDGE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_BRIDGE)

_COND = "a" * 64


def test_build_baseline_and_comparison_match_rsi_gate_contracts() -> None:
    baseline_summary_raw = {
        "aggregate": {"scheduled": 3, "scored": 3, "resolved": 2, "unknown": 0, "policy_violations": 0},
        "skill_locks": {"cfuse": {"bundle_sha256": "b" * 64}},
        "results": [
            {"instance_id": "case-1", "score": 1, "status": "RESOLVED", "policy_status": "OK"},
            {"instance_id": "case-2", "score": 1, "status": "RESOLVED", "policy_status": "OK"},
            {"instance_id": "case-3", "score": 0, "status": "FAIL_TEST", "policy_status": "OK"},
        ],
    }
    baseline_dict, cases = _BRIDGE.build_baseline_payload(
        run_id="r_base",
        conditions_sha256=_COND,
        batch_summary=baseline_summary_raw,
    )
    baseline = BaselineSummary.model_validate(baseline_dict)
    assert baseline.status == "active"
    assert (baseline.scheduled, baseline.scored, baseline.resolved, baseline.unknown) == (3, 3, 2, 0)
    assert baseline.bundle_sha256 == "b" * 64

    # Candidate improves case-3 without regressions -> gate PASS.
    after_pass_raw = {
        "aggregate": {"scheduled": 3, "scored": 3, "resolved": 3, "unknown": 0, "policy_violations": 0},
        "results": [
            {"instance_id": "case-1", "score": 1, "status": "RESOLVED", "policy_status": "OK"},
            {"instance_id": "case-2", "score": 1, "status": "RESOLVED", "policy_status": "OK"},
            {"instance_id": "case-3", "score": 1, "status": "RESOLVED", "policy_status": "OK"},
        ],
    }
    cmp_pass = ComparisonReport.model_validate(
        _BRIDGE.build_comparison_payload(
            run_id="r_cand_pass",
            mode="after_only",
            conditions_sha256=_COND,
            baseline_id=baseline.baseline_id,
            scope_mode="full",
            batch_summary=after_pass_raw,
            baseline_cases=cases,
        )
    )
    assert cmp_pass.in_scope_regression_count == 0
    assert cmp_pass.in_scope_resolved_delta == 1
    assert evaluate_conservative_gate(cmp_pass).verdict is GateVerdict.PASS

    # Candidate regresses 1 case -> routed to NEEDS_PAIRED_CONFIRMATION.
    after_reg_raw = {
        "aggregate": {"scheduled": 3, "scored": 3, "resolved": 1, "unknown": 0, "policy_violations": 0},
        "results": [
            {"instance_id": "case-1", "score": 0, "status": "FAIL_TEST", "policy_status": "OK"},
            {"instance_id": "case-2", "score": 1, "status": "RESOLVED", "policy_status": "OK"},
            {"instance_id": "case-3", "score": 0, "status": "FAIL_TEST", "policy_status": "OK"},
        ],
    }
    cmp_reg = ComparisonReport.model_validate(
        _BRIDGE.build_comparison_payload(
            run_id="r_cand_reg",
            mode="after_only",
            conditions_sha256=_COND,
            baseline_id=baseline.baseline_id,
            scope_mode="full",
            batch_summary=after_reg_raw,
            baseline_cases=cases,
        )
    )
    assert cmp_reg.in_scope_regression_count == 1
    assert cmp_reg.needs_paired_confirmation_ids == ["case-1"]
    assert evaluate_conservative_gate(cmp_reg).verdict is GateVerdict.NEEDS_PAIRED_CONFIRMATION


def test_apply_candidate_patches_to_config_applies_diff_cleanly(tmp_path: Path) -> None:
    repo = tmp_path / "ocb"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "dev"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
    (repo / "docs").mkdir()
    (repo / "docs/guide.md").write_text("line1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    base_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    cfg_path = tmp_path / "exp.json"
    base_cfg = {"repo_paths": {"ocb": str(repo)}, "treatments": []}
    cfg_path.write_text(json.dumps(base_cfg), encoding="utf-8")

    diff = "--- a/docs/guide.md\n+++ b/docs/guide.md\n@@ -1 +1,2 @@\n line1\n+line2\n"
    out_cfg = _BRIDGE.apply_candidate_patches_to_config(
        base_config=base_cfg,
        base_config_path=cfg_path,
        repo_patches=[{"repo": "ocb", "base_sha": base_sha, "unified_diff": diff}],
        bench_root=tmp_path,
        bench_python="python3",
        work_dir=tmp_path / "work",
    )
    patched = json.loads(out_cfg.read_text(encoding="utf-8"))
    patched_repo = Path(patched["repo_paths"]["ocb"])
    assert (patched_repo / "docs/guide.md").read_text(encoding="utf-8") == "line1\nline2\n"

"""Unit and contract tests for three-mode Benchmark gate, L0/L1/L2 promotion, mount_llm, and evaluator."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from avernet_evolution.core.evolution_strategy.models import ExitStatus, RepoPatch
from avernet_evolution.core.evolution_verify.rsi_gate import (
    BaselineSummary,
    BenchmarkMode,
    ComparisonReport,
    GateVerdict,
    PairedConfirmation,
    PromotionAction,
    PromotionCeiling,
    decide_benchmark_mode,
    decide_promotion_action,
    evaluate_conservative_gate,
)
from avernet_evolution.evaluation_release import EvaluationImageManifest, descriptor
from avernet_evolution.plugins.mount_llm import AnthropicMountClient
from avernet_evolution.plugins.mount_step import execute_mounted

COND_A = "a" * 64
COND_B = "b" * 64
SHA_1 = "1" * 40
EVAL_DIR = Path(__file__).resolve().parents[3] / "examples/image-evaluators/aicoding-benchmark"


def _active_baseline(cond: str = COND_A, unknown: int = 0) -> BaselineSummary:
    return BaselineSummary(
        baseline_id="rsi-baseline-1",
        status="active",
        conditions_sha256=cond,
        scheduled=50,
        scored=50,
        resolved=42,
        unknown=unknown,
    )


def _doc_patch(repo: str = "ocb", path: str = "docs/matrix.md") -> RepoPatch:
    return RepoPatch(
        repo=repo,
        base_sha=SHA_1,
        unified_diff=f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+# Matrix\n",
        changed_paths=(path,),
        rationale="Add matrix",
        evidence=("task:a/w/1",),
    )


def test_decide_benchmark_mode_switches_on_missing_or_stale_baseline() -> None:
    assert (
        decide_benchmark_mode(BenchmarkMode.AFTER_ONLY, None, COND_A).mode is BenchmarkMode.BASELINE_BOOTSTRAP
    )
    assert (
        decide_benchmark_mode(BenchmarkMode.AFTER_ONLY, None, COND_A, auto_bootstrap=False).blocked_reason
        == "BLOCKED / NO_BASELINE"
    )
    assert (
        decide_benchmark_mode(BenchmarkMode.AFTER_ONLY, _active_baseline(COND_A), COND_B).mode
        is BenchmarkMode.BASELINE_BOOTSTRAP
    )
    assert (
        decide_benchmark_mode(
            BenchmarkMode.AFTER_ONLY, _active_baseline(COND_A), COND_B, auto_bootstrap=False
        ).blocked_reason
        == "BLOCKED / BASELINE_STALE"
    )
    assert (
        decide_benchmark_mode(BenchmarkMode.AFTER_ONLY, _active_baseline(COND_A), COND_A).mode
        is BenchmarkMode.AFTER_ONLY
    )


def test_conservative_gate_stage1_and_stage2_paired_confirmation() -> None:
    # Clean PASS
    clean = ComparisonReport(
        comparison_id="cmp-1",
        conditions_sha256=COND_A,
        baseline_id="rsi-baseline-1",
        comparable=True,
        scheduled=50,
        scored=50,
        in_scope_resolved_delta=3,
    )
    assert evaluate_conservative_gate(clean).verdict is GateVerdict.PASS

    # Causal asset_touched 1->0 -> immediate FAIL
    causal = clean.model_copy(update={"in_scope_regression_count": 1, "asset_touched_regressions": 1})
    assert evaluate_conservative_gate(causal).verdict is GateVerdict.FAIL

    # Policy violation -> immediate FAIL
    policy_bad = clean.model_copy(update={"policy_violations": 1})
    assert evaluate_conservative_gate(policy_bad).verdict is GateVerdict.FAIL

    # Unknown > 0 -> BLOCKED
    unknown = clean.model_copy(update={"unknown_count": 1})
    assert evaluate_conservative_gate(unknown).verdict is GateVerdict.BLOCKED

    # <=2 untouched 1->0 without paired confirmation -> NEEDS_PAIRED_CONFIRMATION
    stage2_pending = clean.model_copy(
        update={"in_scope_regression_count": 2, "needs_paired_confirmation_ids": ["t1", "t2"]}
    )
    dec_pending = evaluate_conservative_gate(stage2_pending)
    assert dec_pending.verdict is GateVerdict.NEEDS_PAIRED_CONFIRMATION
    assert dec_pending.paired_confirmation_ids == ("t1", "t2")

    # Stage 2 symmetric k=2 confirmation succeeds -> PASS with used_stage2=True
    stage2_ok = stage2_pending.model_copy(
        update={
            "paired_confirmation": PairedConfirmation(
                k=2,
                instance_ids=["t1", "t2"],
                before_passes={"t1": 1, "t2": 2},
                after_passes={"t1": 2, "t2": 2},
            )
        }
    )
    dec_ok = evaluate_conservative_gate(stage2_ok)
    assert dec_ok.verdict is GateVerdict.PASS and dec_ok.used_stage2 is True

    # Stage 2 fails on one task -> FAIL
    stage2_fail = stage2_pending.model_copy(
        update={
            "paired_confirmation": PairedConfirmation(
                k=2,
                instance_ids=["t1", "t2"],
                before_passes={"t1": 2, "t2": 2},
                after_passes={"t1": 1, "t2": 2},
            )
        }
    )
    assert evaluate_conservative_gate(stage2_fail).verdict is GateVerdict.FAIL


def test_promotion_ceiling_l0_l1_and_l2_downgrades() -> None:
    clean_pass = evaluate_conservative_gate(
        ComparisonReport(
            comparison_id="cmp-1",
            conditions_sha256=COND_A,
            baseline_id="rsi-baseline-1",
            comparable=True,
            scheduled=50,
            scored=50,
            in_scope_resolved_delta=2,
        )
    )
    doc_only = (_doc_patch("ocb", "docs/matrix.md"),)
    # L0 ceiling -> always manual
    assert (
        decide_promotion_action(PromotionCeiling.NONE, clean_pass, doc_only).action
        is PromotionAction.MANUAL_APPROVAL_REQUIRED
    )
    # L1 ceiling + low-risk doc + clean pass -> auto PR + merge
    l1_plan = decide_promotion_action(PromotionCeiling.LOW_RISK_AUTO_PR, clean_pass, doc_only)
    assert l1_plan.action is PromotionAction.AUTO_PR_AND_MERGE and l1_plan.auto_merge is True

    # Touching autocoding/skills downgrades L1 -> L2 manual
    skill_patch = (_doc_patch("ocb", "autocoding/skills/workflow/SKILL.md"),)
    assert (
        decide_promotion_action(PromotionCeiling.LOW_RISK_AUTO_PR, clean_pass, skill_patch).action
        is PromotionAction.MANUAL_APPROVAL_REQUIRED
    )

    # Cross-repo change downgrades L1 -> L2 manual
    cross_repo = (_doc_patch("ocb", "docs/a.md"), _doc_patch("avernet", "docs/b.md"))
    assert (
        decide_promotion_action(PromotionCeiling.LOW_RISK_AUTO_PR, clean_pass, cross_repo).action
        is PromotionAction.MANUAL_APPROVAL_REQUIRED
    )


def test_anthropic_mount_client_multiturn_tools_and_readonly_guard(tmp_path: Path) -> None:
    (tmp_path / "dima.json").write_text('{"id":"D1","feedback":"bad caller"}\n', encoding="utf-8")
    step = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["x-api-key"] == "${API-KEY}"
        body = json.loads(req.content)
        step["count"] += 1
        if step["count"] == 1:
            # Attempt read_file + illegal write_file in read_only mode
            return httpx.Response(
                200,
                json={
                    "model": "test-model",
                    "stop_reason": "tool_use",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_1",
                            "name": "read_file",
                            "input": {"path": "dima.json"},
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_2",
                            "name": "write_file",
                            "input": {"path": "hack.txt", "content": "nope"},
                        },
                    ],
                },
            )
        tool_results = body["messages"][-1]["content"]
        assert "bad caller" in tool_results[0]["content"]
        assert "forbidden in read_only" in tool_results[1]["content"]
        return httpx.Response(
            200,
            json={
                "model": "test-model",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Judge verified deviation."}],
            },
        )

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = AnthropicMountClient(
                endpoint="https://llm-gw.example/api/anthropic",
                model="test-model",
                api_key="${API-KEY}",
                client=http,
            )
            return await client.run(role="judge", prompt="Inspect D1", workdir=tmp_path, read_only=True)

    res = asyncio.run(_run())
    assert res.exit_status is ExitStatus.COMPLETED
    assert res.turns == 2
    assert "deviation" in res.text
    assert not (tmp_path / "hack.txt").exists()


def test_aicoding_benchmark_evaluator_manifest_and_mounted_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = EvaluationImageManifest.model_validate_json((EVAL_DIR / "evaluator.json").read_bytes())
    rel = descriptor(manifest, "registry.test/evaluators/aicoding@sha256:" + "d" * 64, "e" * 40)
    assert rel["registration"]["gene"] == "repo_assets"

    monkeypatch.syspath_prepend(str(EVAL_DIR))
    shared, run_in, work, out = tmp_path / "s", tmp_path / "ri", tmp_path / "w", tmp_path / "o"
    for d in (shared, run_in, work, out):
        d.mkdir()
    (run_in / "evaluation_override.json").write_text(
        json.dumps(
            {
                "baseline_id": "rsi-baseline-20261210",
                "status": "active",
                "conditions_sha256": COND_A,
                "scheduled": 50,
                "scored": 50,
                "resolved": 43,
                "unknown": 0,
            }
        ),
        encoding="utf-8",
    )
    receipt = asyncio.run(
        execute_mounted(
            {
                "io_mode": "mount_v1",
                "profile": "aicoding-rsi@1",
                "stage": "evaluate",
                "run_id": "run_eval_01",
                "attempt": 1,
                "ref": "examples/aicoding-benchmark@1.0.0",
                "paths": {
                    "shared_dir": str(shared),
                    "run_input_dir": str(run_in),
                    "work_dir": str(work),
                    "output_dir": str(out),
                },
                "params": {"benchmark_mode": "baseline_bootstrap"},
            },
            manifest_path=EVAL_DIR / "evaluator.json",
        )
    )
    assert receipt["status"] == "ok"
    res = json.loads((out / "result.json").read_text())
    assert res["evaluation_kind"] == "baseline"
    assert res["report_file"] == "evaluation/baseline.json"

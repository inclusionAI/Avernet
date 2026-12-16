#!/usr/bin/env python3
"""Bridge ``poolab_eval_worker.py`` requests to an external SWE-bench style evaluation harness.

Invoked as:
    benchmark_bridge.py --bench-root <dir> --bench-python <py> --config <cfg.json> \
        --env-file <.env> [--work-root <dir>] [--baseline-cases-dir <dir>] \
        <request.json> <eval_output_dir>

Reads ``request.json`` (``baseline_bootstrap`` or ``after_only`` / ``paired``), optionally applies
candidate ``repo_patches`` into isolated worktrees and re-freezes modified skill bundles via
``harness/freeze_skills.py``, runs ``evaluation_batch.py init`` + ``run_batch.py``, and translates
the resulting batch summary into validated ``BaselineSummary`` (``baseline.json``) or
``ComparisonReport`` (``comparison.json``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extract_case_outcomes(batch_summary: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract per-instance outcomes from a harness batch/run summary."""

    outcomes: dict[str, dict[str, Any]] = {}
    for row in batch_summary.get("results") or []:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("instance_id") or "").strip()
        if not iid:
            continue
        score = row.get("score")
        status = str(row.get("status") or row.get("code_status") or "UNKNOWN").upper()
        policy = str(row.get("policy_status") or "OK").upper()
        resolved = bool(score == 1 or score == 1.0 or status == "RESOLVED")
        unknown = score is None and status not in {"RESOLVED", "FAILED", "FAIL_TEST", "TIMEOUT"}
        outcomes[iid] = {
            "resolved": resolved,
            "scored": score is not None,
            "unknown": unknown,
            "policy_violation": policy in {"VIOLATION", "VIOLATED", "FAILED"},
            "status": status,
        }
    return outcomes


def build_baseline_payload(
    *,
    run_id: str,
    conditions_sha256: str,
    batch_summary: dict[str, Any],
    bundle_sha256: str | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Translate a harness batch summary into a validated ``BaselineSummary`` + per-case map."""

    agg = batch_summary.get("aggregate") or {}
    cases = _extract_case_outcomes(batch_summary)
    scheduled = int(agg.get("scheduled") or len(cases) or 1)
    scored = int(agg.get("scored") if "scored" in agg else sum(1 for c in cases.values() if c["scored"]))
    resolved = int(
        agg.get("resolved") if "resolved" in agg else sum(1 for c in cases.values() if c["resolved"])
    )
    unknown = int(agg.get("unknown") if "unknown" in agg else sum(1 for c in cases.values() if c["unknown"]))

    if bundle_sha256 is None:
        skill_locks = batch_summary.get("skill_locks") or {}
        for lock in skill_locks.values():
            if isinstance(lock, dict) and isinstance(lock.get("bundle_sha256"), str):
                bundle_sha256 = lock["bundle_sha256"]
                break

    status = "active" if (scored == scheduled and unknown == 0) else "provisional"
    return (
        {
            "baseline_id": f"rsi-baseline-{run_id}",
            "status": status,
            "conditions_sha256": conditions_sha256,
            "scheduled": scheduled,
            "scored": scored,
            "resolved": resolved,
            "unknown": unknown,
            "bundle_sha256": bundle_sha256,
            "knowledge_overlay_sha256": None,
        },
        cases,
    )


def build_comparison_payload(
    *,
    run_id: str,
    mode: str,
    conditions_sha256: str,
    baseline_id: str | None,
    scope_mode: str,
    batch_summary: dict[str, Any],
    baseline_cases: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Translate a candidate batch summary + optional baseline case map into ``ComparisonReport``."""

    agg = batch_summary.get("aggregate") or {}
    after_cases = _extract_case_outcomes(batch_summary)
    scheduled = int(agg.get("scheduled") or len(after_cases) or 1)
    scored = int(
        agg.get("scored") if "scored" in agg else sum(1 for c in after_cases.values() if c["scored"])
    )
    unknown_count = int(
        agg.get("unknown") if "unknown" in agg else sum(1 for c in after_cases.values() if c["unknown"])
    )
    policy_violations = int(
        agg.get("policy_violations")
        if "policy_violations" in agg
        else sum(1 for c in after_cases.values() if c["policy_violation"])
    )

    regressions: list[str] = []
    resolved_delta = 0
    if baseline_cases:
        for iid, after in sorted(after_cases.items()):
            before = baseline_cases.get(iid)
            if not before:
                continue
            b_res = bool(before.get("resolved"))
            a_res = bool(after.get("resolved"))
            if b_res and not a_res:
                regressions.append(iid)
                resolved_delta -= 1
            elif a_res and not b_res:
                resolved_delta += 1

    cmp_mode = "paired" if mode == "paired" else "after_only"
    norm_scope = "repo_scoped" if scope_mode == "repo_scoped" else "full"
    return {
        "schema_version": "teamclaw.rsi-comparison/v1",
        "comparison_mode": cmp_mode,
        "comparison_id": f"rsi-cmp-{run_id}",
        "conditions_sha256": conditions_sha256,
        "baseline_id": baseline_id,
        "comparable": bool(baseline_id) or cmp_mode == "paired",
        "scope_mode": norm_scope,
        "scheduled": scheduled,
        "scored": scored,
        "unknown_count": unknown_count,
        "policy_violations": policy_violations,
        "in_scope_regression_count": len(regressions),
        "in_scope_resolved_delta": resolved_delta,
        "asset_touched_regressions": 0,
        "control_domain_drop": 0,
        "control_domain_total": 0,
        "needs_paired_confirmation_ids": regressions if len(regressions) in (1, 2) else [],
        "paired_confirmation": None,
    }


def apply_candidate_patches_to_config(
    *,
    base_config: dict[str, Any],
    base_config_path: Path,
    repo_patches: list[dict[str, Any]],
    bench_root: Path,
    bench_python: str,
    work_dir: Path,
) -> Path:
    """Clone patched repos, apply unified diffs, re-freeze touched skill bundles, emit new config."""

    cfg = json.loads(json.dumps(base_config))
    base_dir = base_config_path.resolve().parent
    # Normalize relative dataset/output paths so the ephemeral config can live in work_dir.
    for key in ("dataset_root", "instance_file", "output_dir"):
        val = cfg.get(key)
        if isinstance(val, str) and val and not Path(val).is_absolute():
            cfg[key] = str((base_dir / val).resolve())

    repo_paths = dict(cfg.get("repo_paths") or {})
    patched_clones: dict[str, Path] = {}
    for patch in repo_patches:
        repo = str(patch["repo"])
        src_repo = repo_paths.get(repo)
        if not src_repo:
            raise ValueError(f"candidate patch targets repo {repo!r} missing from config repo_paths")
        clone_dir = work_dir / "patched_repos" / repo
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--quiet", str(src_repo), str(clone_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(clone_dir), "checkout", "--quiet", str(patch["base_sha"])],
            check=True,
            capture_output=True,
            text=True,
        )
        patch_file = work_dir / f"{repo}.patch"
        patch_file.write_text(str(patch["unified_diff"]), encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(clone_dir), "apply", "--check", str(patch_file)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(clone_dir), "apply", str(patch_file)],
            check=True,
            capture_output=True,
            text=True,
        )
        patched_clones[repo] = clone_dir
        repo_paths[repo] = str(clone_dir)

    cfg["repo_paths"] = repo_paths

    # Re-freeze any treatment skill bundle whose origin repo/subdir was touched.
    for treatment in cfg.get("treatments") or []:
        skill = treatment.get("skill")
        if not isinstance(skill, dict) or not skill.get("lock_file"):
            continue
        lock_path = Path(str(skill["lock_file"]))
        if not lock_path.is_file():
            continue
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
        origin = lock_data.get("origin") or {}
        subdir = str(origin.get("bundle_subdir") or "").strip("/")
        if not subdir:
            continue
        origin_repo = str(origin.get("repository") or "")
        matched_clone: Path | None = None
        for repo_name, clone_dir in patched_clones.items():
            if repo_name.lower() in origin_repo.lower() and (clone_dir / subdir).is_dir():
                matched_clone = clone_dir
                break
        if matched_clone is None:
            continue
        frozen_out = work_dir / "frozen_skills" / str(treatment.get("id") or "candidate")
        subprocess.run(
            [
                bench_python,
                str(bench_root / "harness/freeze_skills.py"),
                "--source",
                str(matched_clone / subdir),
                "--entry",
                str(skill["entry"]),
                "--output",
                str(frozen_out),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        new_lock_path = frozen_out / "skill-lock.json"
        new_lock = json.loads(new_lock_path.read_text(encoding="utf-8"))
        skill["bundle_path"] = str(frozen_out / "bundle")
        skill["lock_file"] = str(new_lock_path)
        skill["expected_bundle_sha256"] = str(new_lock["bundle_sha256"])

    out_cfg = work_dir / "candidate-experiment.json"
    _write_json(out_cfg, cfg)
    return out_cfg


def run_bridge(
    *,
    request_path: Path,
    eval_output_dir: Path,
    bench_root: Path,
    bench_python: str,
    config_path: Path,
    env_file: Path,
    work_root: Path,
    baseline_cases_dir: Path | None = None,
    max_workers: int = 1,
    max_attempts: int = 2,
    allow_dima_create: bool = False,
) -> dict[str, Any]:
    req = json.loads(request_path.read_text(encoding="utf-8"))
    run_id = str(req["run_id"])
    attempt = int(req.get("attempt", 1))
    mode = str(req.get("benchmark_mode") or "after_only")
    conditions_sha = str(req.get("conditions_sha256") or _sha256_text(config_path.read_text("utf-8")))
    repo_patches = list(req.get("repo_patches") or [])
    active_baseline = req.get("active_baseline") or {}
    baseline_id = active_baseline.get("baseline_id") if isinstance(active_baseline, dict) else None
    scope_mode = str(req.get("scope_mode") or "full")

    batch_id = f"rsi-{run_id}-a{attempt}"
    work_dir = work_root / batch_id
    batch_dir = work_dir / "batch"
    publish_dir = work_dir / "reports"
    work_dir.mkdir(parents=True, exist_ok=True)

    base_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    effective_cfg = (
        apply_candidate_patches_to_config(
            base_config=base_cfg,
            base_config_path=config_path,
            repo_patches=repo_patches,
            bench_root=bench_root,
            bench_python=bench_python,
            work_dir=work_dir,
        )
        if mode != "baseline_bootstrap" and repo_patches
        else config_path
    )

    subprocess.run(
        [
            bench_python,
            "harness/evaluation_batch.py",
            "init",
            "--config",
            str(effective_cfg),
            "--batch-id",
            batch_id,
            "--output",
            str(batch_dir),
            "--max-attempts",
            str(max_attempts),
        ],
        cwd=str(bench_root),
        check=True,
    )

    run_cmd = [
        bench_python,
        "harness/run_batch.py",
        "--batch",
        str(batch_dir),
        "--env-file",
        str(env_file),
        "--publish-dir",
        str(publish_dir),
        "--max-workers",
        str(max_workers),
    ]
    if allow_dima_create:
        run_cmd.append("--allow-dima-create")
    subprocess.run(run_cmd, cwd=str(bench_root), check=False)

    summary_path = batch_dir / "summary.json"
    if not summary_path.is_file():
        status_proc = subprocess.run(
            [bench_python, "harness/evaluation_batch.py", "status", "--batch", str(batch_dir)],
            cwd=str(bench_root),
            check=True,
            capture_output=True,
            text=True,
        )
        batch_summary = json.loads(status_proc.stdout)
    else:
        batch_summary = json.loads(summary_path.read_text(encoding="utf-8"))

    eval_output_dir.mkdir(parents=True, exist_ok=True)
    if mode == "baseline_bootstrap":
        baseline_payload, cases = build_baseline_payload(
            run_id=run_id,
            conditions_sha256=conditions_sha,
            batch_summary=batch_summary,
        )
        _write_json(eval_output_dir / "baseline.json", baseline_payload)
        _write_json(eval_output_dir / "baseline_cases.json", cases)
        if baseline_cases_dir is not None:
            _write_json(baseline_cases_dir / f"{baseline_payload['baseline_id']}.cases.json", cases)
        return baseline_payload

    baseline_cases: dict[str, dict[str, Any]] | None = None
    if baseline_cases_dir is not None and baseline_id:
        candidate_cases_file = baseline_cases_dir / f"{baseline_id}.cases.json"
        if candidate_cases_file.is_file():
            baseline_cases = json.loads(candidate_cases_file.read_text(encoding="utf-8"))
    cmp_payload = build_comparison_payload(
        run_id=run_id,
        mode=mode,
        conditions_sha256=conditions_sha,
        baseline_id=baseline_id,
        scope_mode=scope_mode,
        batch_summary=batch_summary,
        baseline_cases=baseline_cases,
    )
    _write_json(eval_output_dir / "comparison.json", cmp_payload)
    return cmp_payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bridge poolab_eval_worker to SWE-bench evaluation harness.")
    parser.add_argument("--bench-root", required=True, type=Path)
    parser.add_argument("--bench-python", required=True)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument(
        "--work-root",
        type=Path,
        default=Path(tempfile.gettempdir()) / "rsi-benchmark-batches",
    )
    parser.add_argument("--baseline-cases-dir", type=Path, default=None)
    parser.add_argument("--max-workers", type=int, default=1)
    parser.add_argument("--max-attempts", type=int, default=2)
    parser.add_argument("--allow-dima-create", action="store_true")
    parser.add_argument("request_json", type=Path)
    parser.add_argument("eval_output_dir", type=Path)
    args = parser.parse_args(argv)

    payload = run_bridge(
        request_path=args.request_json,
        eval_output_dir=args.eval_output_dir,
        bench_root=args.bench_root,
        bench_python=args.bench_python,
        config_path=args.config,
        env_file=args.env_file,
        work_root=args.work_root,
        baseline_cases_dir=args.baseline_cases_dir,
        max_workers=args.max_workers,
        max_attempts=args.max_attempts,
        allow_dima_create=args.allow_dima_create,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

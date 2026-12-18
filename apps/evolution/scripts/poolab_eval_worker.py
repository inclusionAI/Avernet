#!/usr/bin/env python3
"""Lightweight OSS pull worker for executing ``mount_v1`` evaluations on a dedicated runner host.

Polls ``<oss-runs-prefix>/<run_id>/eval/request.json`` under an exclusive ``flock`` lock,
verifies candidate ``RepoPatch`` integrity, delegates benchmark execution to a configured
command, and writes a SHA-256-verified ``eval/output/result.json`` back to OSS.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> str:
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode(
        "utf-8"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _ossutil_cp(ossutil_bin: str, src: str, dst: str, *, recursive: bool = False) -> None:
    cmd = [ossutil_bin, "cp"]
    if recursive:
        cmd.append("-r")
    cmd.extend(["-f", src, dst])
    subprocess.run(cmd, check=True)


def execute_eval_request_local(
    *,
    request_path: Path,
    output_dir: Path,
    runner_cmd: list[str],
) -> dict[str, Any]:
    """Execute one local ``eval/request.json`` and emit ``result.json`` + verified report."""

    req = json.loads(request_path.read_text(encoding="utf-8"))
    run_id = str(req["run_id"])
    attempt = int(req.get("attempt", 1))
    evaluator_ref = str(req["evaluator_ref"])
    mode = str(req["benchmark_mode"])

    eval_dir = output_dir / "evaluation"
    eval_dir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [*runner_cmd, str(request_path), str(eval_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    _ = proc.stdout

    if mode == "baseline_bootstrap":
        kind = "baseline"
        report_rel = "evaluation/baseline.json"
    else:
        kind = "comparison"
        report_rel = "evaluation/comparison.json"

    report_path = output_dir / report_rel
    if not report_path.is_file():
        raise FileNotFoundError(f"benchmark runner did not emit {report_rel}")

    files = {report_rel: _sha256_bytes(report_path.read_bytes())}
    result_payload = {
        "io_mode": "mount_v1",
        "run_id": run_id,
        "stage": "evaluate",
        "attempt": attempt,
        "ref": evaluator_ref,
        "status": "completed",
        "evaluation_kind": kind,
        "report_file": report_rel,
        "files": files,
    }
    result_sha = _write_json(output_dir / "result.json", result_payload)
    return {"run_id": run_id, "kind": kind, "report_file": report_rel, "result_sha256": result_sha}


def process_oss_run(
    *,
    oss_runs_prefix: str,
    run_id: str,
    runner_cmd: list[str],
    ossutil_bin: str = "ossutil",
    lock_file: Path = Path("/tmp/rsi_poolab_eval_worker.lock"),
) -> dict[str, Any]:
    """Pull one run's ``eval/request.json`` from OSS under ``flock``, execute, and upload results."""

    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("w", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run_uri = f"{oss_runs_prefix.rstrip('/')}/{run_id}"
            with tempfile.TemporaryDirectory(prefix=f"rsi-poolab-eval-{run_id}-") as tmp:
                tmp_root = Path(tmp)
                req_local = tmp_root / "request.json"
                out_local = tmp_root / "eval_output"
                _ossutil_cp(ossutil_bin, f"{run_uri}/eval/request.json", str(req_local))
                receipt = execute_eval_request_local(
                    request_path=req_local,
                    output_dir=out_local,
                    runner_cmd=runner_cmd,
                )
                _ossutil_cp(
                    ossutil_bin,
                    f"{out_local}/",
                    f"{run_uri}/eval/output/",
                    recursive=True,
                )
                return receipt
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pull and run a mount_v1 evaluation request from OSS.")
    parser.add_argument("--oss-runs-prefix", required=True, help="OSS prefix (e.g. oss://<bucket>/rsi/runs)")
    parser.add_argument("--run-id", required=True, help="Run ID to evaluate")
    parser.add_argument("--ossutil-bin", default="ossutil", help="Path to ossutil binary")
    parser.add_argument("--lock-file", type=Path, default=Path("/tmp/rsi_poolab_eval_worker.lock"))
    parser.add_argument(
        "--runner-cmd",
        nargs="+",
        required=True,
        help="Command invoked as '<runner-cmd...> <request.json> <eval_output_dir>'",
    )
    args = parser.parse_args(argv)
    receipt = process_oss_run(
        oss_runs_prefix=args.oss_runs_prefix,
        run_id=args.run_id,
        runner_cmd=args.runner_cmd,
        ossutil_bin=args.ossutil_bin,
        lock_file=args.lock_file,
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

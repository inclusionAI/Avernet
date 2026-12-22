"""Mounted evaluator plugin wrapping an external SWE-bench style benchmark harness.

Decouples the platform from whether individual benchmark tasks run via Poolab or
a local Coding Agent runtime: reads frozen candidate patches and mode from
``mount_v1`` inputs, invokes the configured benchmark runner (``evaluation_batch.py``
+ ``run_batch.py``), and returns a validated ``baseline`` or ``comparison``
(``teamclaw.rsi-comparison/v1``) payload.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from avernet_evolution.core.evolution_verify.rsi_gate import (
    BaselineSummary,
    ComparisonReport,
)


def _run_harness_sync(cmd: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), check=False, capture_output=True, text=True)


class Evaluator:
    """Mounted ``repo_assets`` evaluator consuming ``mount_v1`` candidate outputs."""

    async def run_mounted(self, job: dict[str, Any]) -> dict[str, Any]:
        params = job.get("params") or {}
        mode = str(params.get("benchmark_mode") or "after_only")
        output_dir = Path(job["output_dir"]).resolve()
        run_input_dir = Path(job["run_input_dir"]).resolve()
        work_dir = Path(job["work_dir"]).resolve()

        # Optional pre-produced report hook for offline verification / harness adapters.
        prebuilt = run_input_dir / "evaluation_override.json"
        if prebuilt.is_file():
            data = json.loads(prebuilt.read_text(encoding="utf-8"))
            return self._validate_payload(mode, data)

        bench_root = Path(os.environ.get("BENCHMARK_REPO_DIR", "")).resolve()
        bench_py = os.environ.get("BENCHMARK_PYTHON", "")
        bench_cfg = os.environ.get("BENCHMARK_CONFIG", "")
        env_file = os.environ.get("BENCHMARK_ENV_FILE", "")
        publish_dir = os.environ.get("BENCHMARK_PUBLISH_DIR", str(output_dir / "reports"))
        if not (bench_root.is_dir() and bench_py and bench_cfg and env_file):
            raise RuntimeError(
                "BENCHMARK_REPO_DIR, BENCHMARK_PYTHON, BENCHMARK_CONFIG and BENCHMARK_ENV_FILE are required"
            )

        batch_id = f"rsi-{job['run_id']}-{job['attempt']}"
        batch_dir = work_dir / "batches" / batch_id
        batch_dir.parent.mkdir(parents=True, exist_ok=True)
        max_workers = str(int(params.get("max_workers", 2)))
        max_attempts = str(int(params.get("max_attempts", 3)))

        init_cmd = [
            bench_py,
            "harness/evaluation_batch.py",
            "init",
            "--config",
            bench_cfg,
            "--batch-id",
            batch_id,
            "--output",
            str(batch_dir),
            "--max-attempts",
            max_attempts,
        ]
        init_res = await asyncio.to_thread(_run_harness_sync, init_cmd, cwd=bench_root)
        if init_res.returncode != 0:
            raise RuntimeError(f"evaluation_batch init failed: {init_res.stderr.strip()}")

        run_cmd = [
            bench_py,
            "harness/run_batch.py",
            "--batch",
            str(batch_dir),
            "--env-file",
            env_file,
            "--publish-dir",
            publish_dir,
            "--max-workers",
            max_workers,
        ]
        if params.get("allow_dima_create", True):
            run_cmd.append("--allow-dima-create")
        await asyncio.to_thread(_run_harness_sync, run_cmd, cwd=bench_root)

        expected_file = (
            batch_dir / "baseline.json" if mode == "baseline_bootstrap" else batch_dir / "comparison.json"
        )
        if not expected_file.is_file():
            raise RuntimeError(f"benchmark runner exited without producing {expected_file.name}")
        raw = json.loads(expected_file.read_text(encoding="utf-8"))
        return self._validate_payload(mode, raw)

    @staticmethod
    def _validate_payload(mode: str, raw: dict[str, Any]) -> dict[str, Any]:
        if mode == "baseline_bootstrap":
            validated = BaselineSummary.model_validate(raw)
            return {"kind": "baseline", "report": validated.model_dump(mode="json")}
        validated_cmp = ComparisonReport.model_validate(raw)
        return {"kind": "comparison", "report": validated_cmp.model_dump(mode="json")}

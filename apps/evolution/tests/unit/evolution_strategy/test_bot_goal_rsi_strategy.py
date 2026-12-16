"""End-to-end contract test for the generic ``examples/bot-goal-rsi@1.0.0`` strategy."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from avernet_evolution.core.evolution_strategy import Completion
from avernet_evolution.plugins.mount_step import execute_mounted
from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle

BOT_GOAL_DIR = Path(__file__).resolve().parents[3] / "examples/image-strategies/bot-goal-rsi"


def test_bot_goal_rsi_mounted_roundtrip_and_analysis_only(tmp_path: Path) -> None:
    staged = tmp_path / "plugin"
    manifest, plugin_sha, file_count = stage_plugin_bundle(BOT_GOAL_DIR, staged)
    assert manifest.ref == "examples/bot-goal-rsi@1.0.0"
    assert file_count == 2

    shared = tmp_path / "shared"
    (shared / "aicoding").mkdir(parents=True)
    run_in = tmp_path / "input"
    exp_dir = run_in / "experience"
    exp_dir.mkdir(parents=True)
    ts = (datetime.now(UTC) - timedelta(hours=6)).isoformat()
    (exp_dir / "sessions.jsonl").write_text(
        json.dumps({"trace_id": "tr-1", "timestamp": ts, "user_input": "太啰嗦了"}) + "\n",
        encoding="utf-8",
    )
    (exp_dir / "feedback.jsonl").write_text(
        json.dumps({"id": "fb-1", "feedback_type": "thumbs_down", "timestamp": ts, "comment": "希望更简洁"})
        + "\n",
        encoding="utf-8",
    )
    genome_files = run_in / "parent_genome/files/persona"
    genome_files.mkdir(parents=True)
    (run_in / "parent_genome/manifest.json").write_text(
        json.dumps({"id": "sha256:" + "a" * 64, "seq": "2", "spec": {}}),
        encoding="utf-8",
    )
    (genome_files / "soul").write_text("You are a helpful assistant.\n", encoding="utf-8")

    class _StubModel:
        async def complete(self, *, messages, model=None, max_tokens=4096) -> Completion:
            return Completion(
                text=json.dumps(
                    {
                        "should_change": True,
                        "rationale": "Users asked for shorter, bulleted replies.",
                        "evidence": ["trace:tr-1", "feedback:fb-1"],
                        "updated_content": "You are a helpful, concise assistant. Prefer bullet points.\n",
                        "findings": ["Replies were too verbose on tr-1"],
                    }
                ),
                model="stub",
                cost_usd=0.01,
            )

    out_dir = tmp_path / "out_full"
    job = {
        "io_mode": "mount_v1",
        "profile": "bot-goal-rsi@1",
        "stage": "strategy",
        "run_id": "run_bot_goal_01",
        "attempt": 1,
        "ref": "examples/bot-goal-rsi@1.0.0",
        "paths": {
            "shared_dir": str(shared),
            "run_input_dir": str(run_in),
            "work_dir": str(tmp_path / "work"),
            "output_dir": str(out_dir),
            "plugin_dir": str(staged),
        },
        "plugin_sha256": plugin_sha,
        "params": {"goal": "让回复更简洁，优先使用要点列表"},
    }
    receipt = asyncio.run(execute_mounted(job, models=_StubModel()))
    assert receipt["status"] == "ok"
    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert result["candidate"]["kind"] == "genome"
    assert "candidate/genome_patch.json" in result["files"]
    assert "artifacts/report.md" in result["files"]
    report = (out_dir / "artifacts/report.md").read_text(encoding="utf-8")
    assert "让回复更简洁" in report

    # analysis_only=True emits report.md with zero candidates.
    out_ao = tmp_path / "out_ao"
    job_ao = job | {
        "run_id": "run_bot_goal_02",
        "paths": job["paths"] | {"output_dir": str(out_ao)},
        "params": {"goal": "仅诊断不改", "analysis_only": True},
    }
    receipt_ao = asyncio.run(execute_mounted(job_ao, models=_StubModel()))
    assert receipt_ao["status"] == "ok"
    result_ao = json.loads((out_ao / "result.json").read_text(encoding="utf-8"))
    assert result_ao["candidate"] is None
    assert "artifacts/report.md" in result_ao["files"]

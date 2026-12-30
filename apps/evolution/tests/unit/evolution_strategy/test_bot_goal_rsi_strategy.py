"""End-to-end contract test for the generic ``examples/bot-goal-rsi@1.0.0`` strategy."""

from __future__ import annotations

import asyncio
import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from avernet_genome.text_edits import apply_unified_diff

from avernet_evolution.core.evolution_strategy import Completion
from avernet_evolution.plugins.mount_step import execute_mounted
from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle

BOT_GOAL_DIR = Path(__file__).resolve().parents[3] / "examples/image-strategies/bot-goal-rsi"


def test_bot_goal_rsi_mounted_roundtrip_and_analysis_only(tmp_path: Path) -> None:
    staged = tmp_path / "plugin"
    manifest, plugin_sha, file_count = stage_plugin_bundle(BOT_GOAL_DIR, staged)
    assert manifest.ref == "examples/bot-goal-rsi@1.0.0"
    assert file_count == 5
    assert (staged / "skills/goal-analysis/SKILL.md").is_file()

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

    # The host only evaluates the Skill. Genome materialization remains in the strategy.
    remote = tmp_path / "out_remote"
    remote_job = job | {
        "run_id": "remote_goal",
        "paths": job["paths"] | {"output_dir": str(remote), "work_dir": str(tmp_path / "remote-work")},
        "params": job["params"] | {"agent_backend": "host"},
    }

    history = {"candidate_id": "cand_prior", "round": 2, "passed": 4, "total": 5}
    (exp_dir / "candidates.jsonl").write_text(json.dumps(history) + "\n", encoding="utf-8")
    # A large session must not suppress feedback or overflow the host request.
    (exp_dir / "sessions.jsonl").write_text(
        json.dumps({"trace_id": "tr-1", "timestamp": ts, "user_input": "超长" * 100000}) + "\n"
    )

    async def host_roundtrip():
        async def reply():
            request = remote / "agent/0.request.json"
            while not request.exists():
                await asyncio.sleep(0.01)
            raw = request.read_bytes()
            call = json.loads(raw)
            assert call["role"] == "skill/goal-analysis"
            assert "goal-analysis" in call["skill"] and "不虚构历史" in call["skill"]
            assert len(raw) < 96000
            assert "超长" not in raw.decode()
            files = {
                item["file_name"]: (remote / f"agent/0.files/{i}").read_text()
                for i, item in enumerate(call["attachments"])
            }
            assert json.loads(files["sessions.jsonl"])["trace_id"] == "tr-1"
            assert json.loads(files["sessions.jsonl"])["user_input"] == "超长" * 100000
            assert json.loads(files["candidates.jsonl"]) == history
            assert json.loads(files["feedback.jsonl"])["id"] == "fb-1"
            assert files["current.txt"] == "You are a helpful assistant.\n"
            response = await _StubModel().complete(messages=[])
            request.with_name("0.response.json").write_text(
                json.dumps({"digest": hashlib.sha256(raw).hexdigest(), "content": response.text})
            )

        async with asyncio.timeout(6):
            receipt, _ = await asyncio.gather(execute_mounted(remote_job), reply())
        assert receipt["status"] == "ok"

    asyncio.run(host_roundtrip())
    assert (remote / "candidate/genome_patch.json").read_bytes() == (
        out_dir / "candidate/genome_patch.json"
    ).read_bytes()

    (genome_files / "soul").unlink()
    assets = {
        "persona/AGENTS.md": "identity",
        "skills/demo/SKILL.md": "skill",
        "resources/data/help.md": "resource",
    }
    for asset, value in assets.items():
        file = genome_files.parent / asset
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(value + "\n")
    multi = tmp_path / "multi"

    def freeze(value):
        raw = json.dumps(value).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (run_in / "evaluation" / (digest + ".json")).write_bytes(raw)
        return digest

    (run_in / "evaluation").mkdir()
    inherited = "sha256:" + "b" * 64
    current = 'identity\nPrior round: `{"answer": 42}`\n'
    feedback = {
        "schema_version": "evaluation.feedback/v1",
        "summary": {"candidate_revision": inherited},
        "root_causes": {"note": "Check the final format."},
    }
    multi_job = remote_job | {
        "run_id": "multi_goal",
        "frozen": {
            "feedback_sha256": freeze(feedback),
            "candidate_genome_sha256": freeze(
                {"base": "sha256:" + "a" * 64, "revision": inherited, "files": {"persona/AGENTS.md": current}}
            ),
        },
        "paths": job["paths"] | {"output_dir": str(multi), "work_dir": str(tmp_path / "multi-work")},
        "params": remote_job["params"] | {"allowed_genes": ["persona", "skills/demo", "resources"]},
    }

    async def roundtrip():
        async def reply(slot):
            request = multi / f"agent/{slot}.request.json"
            while not request.exists():
                await asyncio.sleep(0.01)
            raw = request.read_bytes()
            call = json.loads(raw)
            assert call["role"] == "agent" and not call["skill"]
            assert call["workspace_v1"][0]["name"] == "genome.zip"
            prompt = json.loads(call["input"])["prompt"]
            assert "OUTPUT_FORMAT.md" in prompt and "output.schema.json" in prompt
            assert "仅可编辑" in prompt and "本轮进化目标" in prompt and "上轮评测反馈" in prompt
            assert ("上次输出格式有误" in prompt) == bool(slot)
            with zipfile.ZipFile(multi / f"agent/{slot}.workspace/0/0") as archive:
                for name in ("OUTPUT_FORMAT.md", "output.schema.json"):
                    assert archive.read(name) == (staged / name).read_bytes()
                for asset, value in assets.items():
                    expected = current if asset == "persona/AGENTS.md" else value + "\n"
                    assert archive.read("genome/" + asset).decode() == expected
                assert json.loads(archive.read("evidence/root-causes.json")) == feedback["root_causes"]
                assert json.loads(archive.read("evidence/candidates.jsonl")) == history
                assert json.loads(archive.read("evidence/feedback.jsonl"))["id"] == "fb-1"
            decision = {
                "should_change": True,
                "rationale": "improve",
                "findings": [],
                "evidence": ["feedback:fb-1"],
                "changes": [
                    {"path": "persona/AGENTS.md", "operation": "append", "content": "Check format.\n"},
                    {
                        "path": "skills/demo/SKILL.md",
                        "operation": "replace",
                        "match": "skill",
                        "content": "improved skill",
                    },
                    {"path": "resources/data/help.md", "operation": "append", "content": "More help.\n"},
                ],
            }
            content = json.dumps(decision) if slot else '{"changes":[{"path":"incomplete...'
            request.with_name(f"{slot}.response.json").write_text(
                json.dumps({"digest": hashlib.sha256(raw).hexdigest(), "content": content})
            )

        async with asyncio.timeout(12):
            receipt, _, _ = await asyncio.gather(execute_mounted(multi_job), reply(0), reply(1))
            assert receipt["status"] == "ok", receipt

    asyncio.run(roundtrip())
    patch = json.loads((multi / "candidate/genome_patch.json").read_bytes())
    assert patch["base"] == "sha256:" + "a" * 64
    applied = {
        op["target"]: apply_unified_diff(assets[op["target"]] + "\n", op["edits"][0]["diff"])
        for op in patch["ops"]
    }
    assert applied == {
        "persona/AGENTS.md": current + "Check format.\n",
        "skills/demo/SKILL.md": "improved skill\n",
        "resources/data/help.md": "resource\nMore help.\n",
    }
    assert not (multi / "agent/2.request.json").exists()
    assert {op["target"] for op in patch["ops"] if op["op"] == "file.edit"} == set(assets)

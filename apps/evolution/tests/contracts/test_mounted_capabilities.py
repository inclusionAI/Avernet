"""Plugin-facing capability boundaries, including a plugin with no Python implementation."""

import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from avernet_evolution.core.evolution_strategy.storage import RunStorage
from avernet_evolution.plugins.mount_step import execute_mounted
from avernet_evolution.plugins.mount_subagents import MountedSubagents
from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle


def test_run_storage_is_scoped(tmp_path: Path) -> None:
    async def check():
        source = tmp_path / "input"
        source.mkdir()
        (source / "file").write_bytes(b"012345")
        output = tmp_path / "output"
        store = RunStorage(input_dir=source, output_dir=output)
        assert await store.read("input/file", offset=2, limit=3) == b"234"
        key = await store.write("output/dir/file", b"hello")
        assert await store.read(key) == b"hello"
        (output / "link").symlink_to(source)
        for key in (
            "input/file",
            "output/../file",
            "/output/key",
            "output/link/file",
            "output/./file",
            "output//file",
            "output/a\\b",
            "other/file",
        ):
            with pytest.raises(ValueError):
                await store.write(key, b"invalid")
        assert store.written == {"output/dir/file"}
        with pytest.raises(ValueError):
            await store.read("output/link/file")

    asyncio.run(check())


def test_agent_limits_before_publishing(tmp_path: Path) -> None:
    async def check():
        store = RunStorage()
        key = await store.write("output/big", b"a" * 96001)
        runner = MountedSubagents(
            None,
            output=tmp_path,
            plugin=tmp_path,
            storage=store,
            deadline=time.monotonic() + 20,
            max_calls=12,
        )
        with pytest.raises(ValueError, match="96 KB"):
            await runner.run(prompt="x" * 96001)
        with pytest.raises(ValueError, match="attachment name"):
            await runner.run(prompt="test", files={"../data": key})
        with pytest.raises(ValueError, match="duplicate"):
            await runner.run(prompt="test", inputs={"prompt": "fake"})
        with pytest.raises(ValueError, match="skill"):
            await runner.run(skill="../other")
        assert not (tmp_path / "agent").exists()
        runner.index = 12
        with pytest.raises(ValueError, match="budget"):
            await runner.run(prompt="test")

    asyncio.run(check())


def test_agent_refreshes_cached_missing_response(tmp_path: Path, monkeypatch) -> None:
    runner = MountedSubagents(None, output=tmp_path, plugin=tmp_path, deadline=time.monotonic() + 30)
    response = runner.directory / "0.response.json"
    read, listing = Path.read_bytes, Path.iterdir
    visible = False
    polls = 0

    def mounted_read(path):
        if path == response and not visible:
            raise FileNotFoundError(path)
        return read(path)

    def mounted_listing(path):
        nonlocal visible
        if path == runner.directory and response.exists():
            visible = True
        return listing(path)

    async def publish(_delay):
        nonlocal polls
        polls += 1
        assert polls <= 6
        if polls == 1:
            raw = (runner.directory / "0.request.json").read_bytes()
            response.write_text(json.dumps({"digest": hashlib.sha256(raw).hexdigest(), "content": "ok"}))

    monkeypatch.setattr(Path, "read_bytes", mounted_read)
    monkeypatch.setattr(Path, "iterdir", mounted_listing)
    monkeypatch.setattr(asyncio, "sleep", publish)
    assert asyncio.run(runner.run(prompt="test")).text == "ok"
    assert runner.index == 1


def test_skill_only_strategy(tmp_path: Path) -> None:
    source = tmp_path / "src"
    skill = source / "skills/main/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Summarize evidence.")
    (source / "strategy.json").write_text(
        json.dumps(
            {
                "sdk": 1,
                "id": "examples/summary",
                "version": "1.0.0",
                "entrypoint": "avernet_evolution.plugins.skill_strategy:Strategy",
                "needs": {"agents.isolated@1": {}, "storage@1": {}},
            }
        )
    )
    plugin = tmp_path / "plugin"
    manifest, digest, count = stage_plugin_bundle(source, plugin)
    assert count == 2
    evidence = tmp_path / "input/storage/log"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("sample")
    out = tmp_path / "output"
    job = {
        "io_mode": "mount_v1",
        "profile": "demo",
        "stage": "strategy",
        "run_id": "demo",
        "ref": manifest.ref,
        "plugin_sha256": digest,
        "params": {"agent_backend": "host", "files": {"log": "input/log"}},
        "paths": {
            "plugin_dir": str(plugin),
            "run_input_dir": str(tmp_path / "input"),
            "work_dir": str(tmp_path / "work"),
            "shared_dir": str(tmp_path),
            "output_dir": str(out),
        },
    }

    async def respond():
        request = out / "agent/0.request.json"
        while not request.exists():
            await asyncio.sleep(0.01)
        raw = request.read_bytes()
        data = json.loads(raw)
        assert data["skill"] == skill.read_text()
        assert json.loads(data["input"]) == {}
        assert b"sample" not in raw
        assert data["attachments"] == [
            {"file_name": "log", "size": 6, "sha256": hashlib.sha256(b"sample").hexdigest()}
        ]
        assert (out / "agent/0.files/0").read_bytes() == b"sample"
        request.with_name("0.response.json").write_text(
            json.dumps(
                {
                    "digest": hashlib.sha256(raw).hexdigest(),
                    "content": "Summary",
                }
            )
        )

    async def run():
        async with asyncio.timeout(6):
            await asyncio.gather(execute_mounted(job), respond())

    asyncio.run(run())
    assert (out / "artifacts/report.md").read_text() == "Summary"
    assert json.loads((out / "result.json").read_text())["candidate"] is None


def test_more_than_five_inputs_are_indexed_without_losing_content(monkeypatch):
    from avernet_evolution.plugins import mount_attachments as transport

    async def check():
        store = RunStorage()
        inputs = {f"{i}.txt": ("证据\n" * i + f"tail-{i}").encode() for i in range(1, 10)}
        files = {name: await store.write(f"output/{name}", data) for name, data in inputs.items()}
        assert len(await transport.prepare_files(store, dict(list(files.items())[:5]))) == 5
        staged = dict(await transport.prepare_files(store, files))
        assert len(staged) == 5
        bundle = staged.pop("evidence-index.txt")
        assert list(staged) == ["9.txt", "8.txt", "7.txt", "6.txt"]
        lines = bundle.split(b"\n")
        for line in lines[1:6]:
            start, size, name = line.decode().split("\t")
            staged[name] = b"\n".join(lines[int(start) - 1 :])[: int(size)]
        assert staged == inputs
        monkeypatch.setattr(transport, "MAX_BYTES", 10)
        with pytest.raises(ValueError, match="exceed"):
            await transport.prepare_files(store, files)

    asyncio.run(check())


def test_workspace_parts_are_binary_slot_local_and_bounded(tmp_path: Path) -> None:
    import hashlib
    import json
    import time

    from avernet_evolution.workspace import PART_BYTES, validate_workspace

    async def check():
        runner = MountedSubagents(
            None, output=tmp_path, plugin=tmp_path, storage=RunStorage(), deadline=time.monotonic() + 15
        )
        archive = tmp_path / "repo.zip"
        content = b"\xff" * (PART_BYTES + 1)
        archive.write_bytes(content)
        request = tmp_path / "agent/0.request.json"
        for name in ("../a.zip", "/repo.zip", "repo.sh", "a/b.zip"):
            with pytest.raises(ValueError):
                await runner.run(prompt="inspect", workspace={name: archive})
            assert not request.exists()
        task = asyncio.create_task(runner.run(prompt="inspect", workspace={"repo.zip": archive}))
        while not request.exists() and not task.done():
            await asyncio.sleep(0.01)
        if task.done():
            await task
        raw = request.read_bytes()
        data = json.loads(raw)
        assert "attachments" not in data and str(archive) not in raw.decode()
        plan = data["workspace_v1"]
        validate_workspace(plan)
        item = plan[0]
        assert len(item["parts"]) == 2 and item["sha256"] == hashlib.sha256(content).hexdigest()
        assert b"".join((tmp_path / f"agent/0.workspace/0/{i}").read_bytes() for i in (0, 1)) == content
        for invalid in (
            [],
            plan * 2,
            [item | {"url": "external"}],
            [item | {"size": True}],
            [item | {"parts": []}],
        ):
            with pytest.raises(ValueError):
                validate_workspace(invalid)
        request.with_name("0.response.json").write_text(
            json.dumps({"digest": hashlib.sha256(raw).hexdigest(), "content": "done"})
        )
        assert (await task).text == "done"

    asyncio.run(check())


def test_workspace_usage_rejects_whole_batch_before_writing(tmp_path: Path, monkeypatch):
    from avernet_evolution import workspace

    monkeypatch.setattr(workspace, "MAX_BYTES", 10)
    monkeypatch.setattr(workspace, "PART_BYTES", 4)
    first, second = tmp_path / "a", tmp_path / "b"
    first.write_bytes(b"12345")
    second.write_bytes(b"abcdef")
    sources = {"first.zip": first, "second.zip": second}
    target = tmp_path / "slot"
    assert workspace.workspace_usage(sources) == {
        "bytes": 11,
        "limit_bytes": 10,
        "parts": 4,
        "remaining_bytes": -1,
    }
    with pytest.raises(ValueError, match="exceeds budget"):
        workspace.stage_workspace(target, sources)
    with pytest.raises(ValueError, match="invalid workspace source"):
        workspace.stage_workspace(target, {"first.zip": first, "FIRST.zip": second})
    assert not target.exists()
    second.write_bytes(b"abcde")
    assert workspace.workspace_usage(sources)["remaining_bytes"] == 0
    assert [entry["size"] for entry in workspace.stage_workspace(target, sources)] == [5, 5]


@pytest.mark.parametrize("source", ["injected", "environment", "host-injected", "missing", "host-pin-only"])
@patch.dict("sys.modules")
def test_sdk1_model_binding_without_manifest_need(tmp_path: Path, monkeypatch, source: str) -> None:
    """An existing SDK 1 provider is usable. A pin alone cannot grant the new relay."""
    from avernet_evolution.core.evolution_strategy import CapabilityNotGranted, Completion

    monkeypatch.setattr(sys, "path", sys.path.copy())
    src = tmp_path / "src"
    src.mkdir()
    (src / "strategy.json").write_text(
        json.dumps(
            {
                "sdk": 1,
                "id": "examples/legacy",
                "version": "1.0.0",
                "entrypoint": "legacy_model_probe:Strategy",
                "needs": {"agents.isolated@1": {}},
            }
        )
    )
    (src / "legacy_model_probe.py").write_text(
        """from avernet_evolution.strategy_sdk import RunSummary
class Strategy:
    async def run(self, ctx):
        result = await ctx.models.complete(messages=[{"role": "user", "content": "hello"}])
        ctx.requires("models@1")
        assert ctx.models is ctx.model
        return RunSummary(summary=result.text)
"""
    )
    plugin = tmp_path / "plugin"
    manifest, digest, _ = stage_plugin_bundle(src, plugin)
    out = tmp_path / "out"
    host = source.startswith("host-")
    job = {
        "io_mode": "mount_v1",
        "profile": "test",
        "stage": "strategy",
        "run_id": "legacy",
        "ref": manifest.ref,
        "plugin_sha256": digest,
        "params": {"agent_backend": "host"} if host else {},
        "paths": {
            "shared_dir": str(tmp_path),
            "run_input_dir": str(tmp_path),
            "output_dir": str(out),
            "work_dir": str(tmp_path / "work"),
            "plugin_dir": str(plugin),
        },
    }
    provider = Mock()
    provider.complete = AsyncMock(return_value=Completion(text="ok", model="test", cost_usd=0.0))
    load = Mock(return_value=provider if source == "environment" or host else None)
    monkeypatch.setattr("avernet_evolution.plugins.mount_step.open_mount_llm_from_env", load)
    if host:
        (tmp_path / "strategy-model.json").write_text('{"model":"test"}')
    injected = provider if source in ("injected", "host-injected") else None
    if source in ("missing", "host-pin-only"):
        with pytest.raises(CapabilityNotGranted, match="models@1"):
            asyncio.run(execute_mounted(job))
        provider.complete.assert_not_awaited()
    else:
        assert asyncio.run(execute_mounted(job, models=injected))["status"] == "ok"
        assert json.loads((out / "summary.json").read_text())["summary"] == "ok"
        provider.complete.assert_awaited_once()
    if host:
        load.assert_not_called()
    assert not (out / "model").exists()

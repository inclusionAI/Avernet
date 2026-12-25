"""Host model admission, run isolation and delivery through a mounted strategy."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest
from avernet_evolution.core.evolution_strategy.errors import CapabilityNotGranted
from avernet_evolution.core.evolution_strategy.local import (
    StaticRevision,
    build_context,
)
from avernet_evolution.plugins.mount_step import execute_mounted
from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle

from agentclaw.community.core.agentswarm.domain.models import FinishReason, LlmCallKind
from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
from agentclaw.community.core.evolution_runs.control.model_provider import RsiModels
from agentclaw.community.core.evolution_runs.control.model_relay import ModelRelay
from agentclaw.community.core.evolution_runs.control.registry import MountedRegistry
from agentclaw.community.core.evolution_runs.control.releases import Release
from agentclaw.community.core.evolution_runs.mount_loop import _spec_from_payload

from .test_mounted_http import PROMPT, PUBLISH, RUN, Storage, api, archive  # noqa: F401


def models():
    client = NS(
        complete=AsyncMock(
            return_value=NS(
                text="success", model="test", finish_reason=FinishReason.STOP
            )
        )
    )
    return RsiModels(lambda: client, lambda: True, frozenset({"judge"}), "test")


@pytest.mark.asyncio
async def test_shared_provider_admission():
    binding = models()
    provider = binding.provider()
    messages = [{"role": "user", "content": "ask"}]
    with pytest.raises(PermissionError):
        await binding.judge("test", "grade", "question")
    with pytest.raises(PermissionError):
        await binding.complete(messages=messages, model="judge")
    with pytest.raises(PermissionError):
        await replace(binding, configured=lambda: False).complete(messages=messages)
    for limit in [True, 0, 8193]:
        with pytest.raises(ValueError):
            await binding.complete(messages=messages, max_tokens=limit)
    with pytest.raises(ValueError):
        await binding.complete(
            messages=messages + [{"role": "system", "content": "late"}]
        )
    ctx = build_context(
        parent=StaticRevision("rev", "1", {}), granted=[], models=binding
    )
    with pytest.raises(CapabilityNotGranted):
        await ctx.model.complete(messages=messages)
    provider.complete.assert_not_awaited()
    assert (await binding.complete(messages=messages)).text == "success"
    assert provider.complete.call_args.args[0].kind == LlmCallKind.SUBAGENT
    with pytest.raises(ValueError):
        await binding.judge("judge", "grade", "question")
    provider.complete.return_value.model = "judge"
    assert await binding.judge("judge", "grade", "question") == "success"
    assert provider.complete.call_args.args[0].kind == LlmCallKind.EVAL
    provider.complete.return_value.finish_reason = FinishReason.LENGTH
    with pytest.raises(ValueError):
        await binding.judge("judge", "grade", "question")


def test_manifest_controls_model_pin(api):  # noqa: F811
    api.service.cfg = replace(api.policy, strategy_model="test")
    item = api.request(
        "POST", "/inputs", 201, data={"name": "data"}, files={"file": archive(["a.md"])}
    )
    body = RUN | {"inputs": [{"alias": "experience", "input_id": item["input_id"]}]}
    release = api.request("POST", "/strategies", 201, json=PUBLISH)
    rid = api.request("POST", "/runs", 202, json=body)["run_id"]
    assert "strategy_model" not in api.journal[rid]["payload"]["spec"]["api"]
    key = (
        Release(RUN["strategy_ref"], PROMPT, release["digest"]).directory.strip("/")
        + "/strategy.json"
    )
    api.storage[key] = b'{"needs":{"models@1":{}}}'
    rid = api.request("POST", "/runs", 202, json=body)["run_id"]
    row = api.journal[rid]
    spec = row["payload"]["spec"]
    assert spec["api"]["strategy_model"] == "test"
    api.service.cfg = replace(api.policy, strategy_model="changed")
    row["state"] = "running"
    driver = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        sandbox=Mock(),
        store=NS(read_bytes=api.storage.get, write_bytes=api.storage.__setitem__),
    )
    with patch(
        "agentclaw.community.core.evolution_runs.mount_driver.MountRunDriver.start_strategy"
    ):
        driver.start_strategy(_spec_from_payload(rid, spec))
    assert json.loads(api.storage[f"rsi/runs/{rid}/input/strategy-model.json"]) == {
        "model": "test"
    }


def run_row():
    return {
        "state": "running",
        "id": "sample",
        "payload": {
            "spec": {
                "operator": "owner",
                "plugin_sha256": "sha256:" + "a" * 64,
                "params": {"agent_backend": "host"},
                "api": {"owner": "owner", "strategy_model": "test"},
            },
            "mount_state": {
                "phase": "strategy_running",
                "deadline_ts": time.time() + 180,
            },
        },
    }


@pytest.mark.asyncio
async def test_mounted_model_roundtrip_and_recovery(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "strategy.json").write_text(
        json.dumps(
            dict(
                sdk=1,
                id="demo/model",
                version="1.0.0",
                entrypoint="model_probe:Strategy",
                needs={"models@1": {}},
            )
        )
    )
    (
        source / "model_probe.py"
    ).write_text("""from avernet_evolution.strategy_sdk import RunSummary
class Strategy:
    async def run(self, ctx):
        assert ctx.model is ctx.models
        result = await ctx.model.complete(messages=[
            {"role":"system","content":"brief"},
            {"role":"user","content":"ask"},
            {"role":"assistant","content":"reply"},
            {"role":"user","content":"follow-up"}])
        return RunSummary(summary=result.text)
""")
    plugin = tmp_path / "plugin"
    manifest, pin, _ = stage_plugin_bundle(source, plugin)
    (tmp_path / "strategy-model.json").write_text('{"model":"test"}')
    out = tmp_path / "out"
    row = run_row()
    row["payload"]["spec"]["plugin_sha256"] = pin
    task = asyncio.create_task(
        execute_mounted(
            dict(
                io_mode="mount_v1",
                profile="test",
                stage="strategy",
                run_id=row["id"],
                ref=manifest.ref,
                plugin_sha256=pin,
                params={"agent_backend": "host"},
                paths=dict(
                    shared_dir=str(tmp_path),
                    run_input_dir=str(tmp_path),
                    output_dir=str(out),
                    work_dir=str(tmp_path / "work"),
                    plugin_dir=str(plugin),
                ),
            )
        )
    )
    await asyncio.sleep(0)
    if task.done():
        await task
    key = "rsi/runs/sample/output/model/0"
    storage = Storage()
    store = MountedRegistry(storage, "local", frozenset())
    binding = models()
    first, second = ModelRelay(store, binding), ModelRelay(store, binding)
    storage[key + ".request.json"] = (out / "model/0.request.json").read_bytes()
    await first.advance(row)
    await asyncio.gather(*first.tasks.values())
    await second.advance(row)
    (out / "model/0.response.json").write_bytes(storage[key + ".response.json"])
    assert (await asyncio.wait_for(task, 5))["status"] == "ok"
    assert json.loads((out / "summary.json").read_bytes())["summary"] == "success"
    storage.pop(store.root + "model-calls/sample/cursor")
    await first.advance(row)
    binding.provider().complete.assert_awaited_once()
    req = binding.provider().complete.call_args.args[0]
    assert req.history == (("user", "ask"), ("assistant", "reply"))
    assert req.system_prompt == "brief" and req.user_prompt == "follow-up"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [{"model": "other"}, {"max_tokens": -1}, {"url": "external"}, {}]
)
async def test_untrusted_mount_cannot_redirect_or_read_errors(change):
    storage = Storage()
    binding = models()
    binding.provider().complete.side_effect = RuntimeError("secret")
    relay = ModelRelay(MountedRegistry(storage, "local", frozenset()), binding)
    row = run_row()
    spec = row["payload"]["spec"]
    key = "rsi/runs/sample/output/model/0"
    request = dict(
        model="test", messages=[dict(role="user", content="q")], max_tokens=100
    )
    storage[key + ".request.json"] = json.dumps(request | change).encode()
    spec["api"].pop("strategy_model")
    await relay.advance(row)
    assert len(storage) == 1
    spec["api"]["strategy_model"] = "test"
    await relay.advance(row)
    await asyncio.gather(*relay.tasks.values())
    await relay.advance(row)
    response = storage[key + ".response.json"]
    assert json.loads(response)["error"] == "unavailable" and b"secret" not in response
    assert binding.provider().complete.await_count == (0 if change else 1)


@pytest.mark.asyncio
async def test_cancelled_call_cannot_be_reissued_after_restart():
    storage = Storage()
    binding = models()
    store = MountedRegistry(storage, "local", frozenset())
    relay = ModelRelay(store, binding)
    row = run_row()
    key = "rsi/runs/sample/output/model/0"
    request = dict(
        model="test", messages=[dict(role="user", content="q")], max_tokens=100
    )
    storage[key + ".request.json"] = json.dumps(request).encode()
    started = asyncio.Event()

    async def blocked(request):
        started.set()
        await asyncio.Event().wait()

    binding.provider().complete.side_effect = blocked
    await relay.advance(row)
    await asyncio.wait_for(started.wait(), 2)
    await relay.advance(row | {"state": "cancelled"})
    await relay.shutdown()
    restarted = ModelRelay(store, binding)
    await restarted.advance(row)
    assert key + ".response.json" not in storage
    with patch(
        "agentclaw.community.core.evolution_runs.control.model_relay.time"
    ) as clock:
        clock.time.return_value = time.time() + 130
        await restarted.advance(row)
    assert json.loads(storage[key + ".response.json"])["error"] == "unavailable"
    binding.provider().complete.assert_awaited_once()


@pytest.mark.asyncio
async def test_model_waits_for_every_request_prefix_before_claiming():
    storage = Storage()
    binding = models()
    store = MountedRegistry(storage, "local", frozenset())
    relay = ModelRelay(store, binding)
    row = run_row()
    key = "rsi/runs/sample/output/model/0"
    raw = json.dumps(
        dict(
            model="test",
            messages=[dict(role="user", content="read } 例")],
            max_tokens=100,
        ),
        ensure_ascii=False,
    ).encode()
    for end in range(len(raw)):
        storage[key + ".request.json"] = raw[:end]
        await relay.advance(row)
        assert set(storage) == {key + ".request.json"}
        assert not relay.tasks
    binding.provider().complete.assert_not_awaited()
    storage[key + ".request.json"] = raw
    await relay.advance(row)
    await asyncio.gather(*relay.tasks.values())
    await ModelRelay(store, binding).advance(row)
    assert json.loads(storage[key + ".response.json"])["text"] == "success"
    binding.provider().complete.assert_awaited_once()

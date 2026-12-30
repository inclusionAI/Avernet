"""Exercise mounted request fencing against both transports without a live Bot."""

import hashlib
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from agentclaw.community.core.evolution_runs.control.agent_relay import (
    MountedAgentRelay,
)
from agentclaw.community.core.evolution_runs.control.strategy_bots import (
    StrategyBotError,
)
from agentclaw.community.core.evolution_runs.control.strategy_runtime import (
    StrategyBotRuntime,
)
from agentclaw.community.plugin_api.object_storage import (
    ObjectCreateResult,
    ObjectReadResult,
    ObjectReadStatus,
)

ROOT = "rsi/runs/run"
BASE = ROOT + "/output/agent/0"
CURSOR = ROOT + "/bot-relay.json"
FILE = {"file_name": "facts.txt", "size": 14, "sha256": "a" * 64}
REQUEST = {
    "role": "agent",
    "skill": "",
    "input": json.dumps({"prompt": "review"}),
    "attachments": [FILE],
}
pytestmark = pytest.mark.asyncio


class Store(dict):
    read_bytes = dict.get
    write_bytes = dict.__setitem__

    def read_object(self, key):
        if key in self:
            return ObjectReadResult(ObjectReadStatus.FOUND, self[key])
        return ObjectReadResult(ObjectReadStatus.NOT_FOUND)

    def create_object_if_absent(self, key, content):
        if key in self:
            return ObjectCreateResult.ALREADY_EXISTS
        self[key] = content
        return ObjectCreateResult.CREATED


class Relay(MountedAgentRelay):
    prompt_protocol, prompt_ref, prompt_scope = "prompt", "review@1", "repo"
    bot_protocol, bot_ref, bot_scope = "goal", "goal@1", "bot"
    transient_errors, request_errors = (TimeoutError,), (PermissionError,)

    def _sign_files(self, base, message_id, files, ttl):
        assert base == BASE and 0 < ttl <= 900
        return [item["file_name"] for item in files]

    async def _send(self, message, attachments, message_id, timeout):
        return await self.bot.send(message, attachments, message_id, timeout)


@pytest.fixture
def run():
    store = Store({BASE + ".request.json": json.dumps(REQUEST).encode()})
    spec = {"params": {"agent_backend": "host"}, "strategy_ref": "goal@1"}
    mount = {"phase": "strategy_running", "deadline_ts": time.time() + 3600}
    row = {
        "id": "run",
        "scope": "bot",
        "state": "running",
        "fence": "one",
        "payload": {"spec": spec, "mount_state": mount},
    }
    bot = NS(
        send=AsyncMock(return_value=NS(run_id="job")),
        get_run=AsyncMock(),
        cancel_run=AsyncMock(),
    )
    return NS(
        store=store, bot=bot, row=row, spec=spec, relay=Relay(store, bot, "child")
    )


@pytest.mark.parametrize(
    "status,expected",
    [
        ("completed", {"content": "ok"}),
        ("time_out", {"error": "timeout"}),
        ("failed", {"error": "failed"}),
        ("unknown", {"error": "invalid_result"}),
    ],
)
async def test_poll_after_lost_ack_preserves_identity_and_host_receipt(
    run, status, expected
):
    run.bot.send.side_effect = [TimeoutError(), NS(run_id="job")]
    await run.relay.advance(run.row)
    assert CURSOR not in run.store
    await run.relay.advance(run.row)
    first, second = run.bot.send.await_args_list
    assert first.args[2] == second.args[2] and first.args[1] == ["facts.txt"]
    handle = {"message_id": "job", "bot_id": "child"}
    run.bot.get_run.side_effect = [
        TimeoutError(),
        handle | {"status": "pending"},
        handle | {"status": status, "result": {"content": "ok"}},
    ]
    for _ in range(2):
        await run.relay.advance(run.row)
        assert BASE + ".response.json" not in run.store
    await run.relay.advance(run.row)
    raw = run.store[BASE + ".response.json"]
    assert raw == run.store[ROOT + "/strategy-chat/0.result"]
    assert json.loads(raw) == expected | {
        "digest": hashlib.sha256(run.store[BASE + ".request.json"]).hexdigest()
    }
    assert json.loads(run.store[CURSOR]) == {
        "slot": 1,
        "done": status in ("failed", "unknown"),
    }


@pytest.mark.parametrize(
    "raw,code",
    [
        (b"x" * 96001, "input_too_large"),
        (b"malformed", "invalid_request"),
        (json.dumps(REQUEST | {"role": "admin"}).encode(), "invalid_request"),
        (json.dumps(REQUEST | {"workspace_v1": {}}).encode(), "invalid_workspace"),
        (
            json.dumps(REQUEST | {"attachments": [FILE, FILE]}).encode(),
            "invalid_request",
        ),
        (
            json.dumps(
                REQUEST | {"attachments": [FILE | {"file_name": "../secret"}]}
            ).encode(),
            "invalid_request",
        ),
        (json.dumps(REQUEST | {"input": "{}"}).encode(), "invalid_prompt"),
    ],
)
async def test_reject_invalid_envelope_before_transport(run, raw, code):
    run.spec["release_protocol"] = "prompt"
    run.store[BASE + ".request.json"] = raw
    await run.relay.advance(run.row)
    assert json.loads(run.store[BASE + ".response.json"])["error"] == code
    assert json.loads(run.store[CURSOR])["done"]
    run.bot.send.assert_not_awaited()


@pytest.mark.parametrize("fault", ["identity", "cancel", "denied", "expired", "sign"])
async def test_prompt_guards_and_cancellation(run, fault):
    run.spec["strategy_ref"] = "review@1"
    if fault == "expired":
        run.row["payload"]["mount_state"]["deadline_ts"] = time.time() + 60
    if fault == "sign":
        run.relay._sign_files = Mock(side_effect=OSError())
    await run.relay.advance(run.row)
    if fault in ("identity", "cancel", "denied"):
        assert run.bot.send.await_args.args[0] == "review"
        run.bot.get_run.return_value = {"message_id": "job", "bot_id": "other"}
        if fault == "cancel":
            run.row["state"] = "cancelled"
        if fault == "denied":
            run.bot.get_run.side_effect = PermissionError()
        await run.relay.advance(run.row)
    if fault == "cancel":
        run.bot.cancel_run.assert_awaited_once_with("job")
    else:
        errors = {
            "identity": "result_identity_mismatch",
            "denied": "PermissionError",
            "expired": "insufficient_strategy_time",
            "sign": "attachment_sign_failed",
        }
        assert json.loads(run.store[BASE + ".response.json"])["error"] == errors[fault]
    assert json.loads(run.store[CURSOR])["done"]


class Runtime(StrategyBotRuntime):
    def __init__(self, store):
        super().__init__(
            source="source",
            namespace="test",
            platform=Mock(),
            bots=Mock(),
            manifests=Mock(),
            storage=NS(get=lambda: store),
            spawn_identity=Mock(),
            repo_scope="repo",
            bot_scope="bot",
            instructions=Mock(),
        )
        self.child = {
            "bot_id": "child",
            "device_id": "device",
            "binding_id": "binding",
            "active_engine": "engine",
        }
        self.chat = AsyncMock(return_value="answer")

    def acquire(self, row):
        return self.child

    def _identity(self, row):
        return "owner", "source", "run", "child"

    def _child(self, *args):
        return self.child

    async def _prepare(
        self,
        bot,
        run_id,
        slot,
        request,
        storage,
        *,
        prompt_mode=False,
        check_active=None,
    ):
        await check_active()
        return "session", request["input"]

    async def _chat(self, row, journal, bot, session, prompt, timeout):
        return await self.chat(prompt)


async def test_restart_replays_only_an_exact_receipt(run):
    runtime = Runtime(run.store)
    journal = NS(get=lambda *_: run.row)
    relay = Relay(run.store, runtime, "child", journal=journal)
    await relay.advance(run.row)
    assert json.loads(run.store[BASE + ".response.json"])["content"] == "answer"
    assert json.loads(run.store[CURSOR]) == {"slot": 1}
    digest = hashlib.sha256(run.store[BASE + ".request.json"]).hexdigest()
    restarted = Runtime(run.store)
    assert await restarted.run_slot(run.row, journal, 0, digest, REQUEST) == "answer"
    with pytest.raises(StrategyBotError, match="receipt_mismatch"):
        await restarted.run_slot(run.row, journal, 0, "other", REQUEST)
    restarted.chat.assert_not_awaited()


@pytest.mark.parametrize(
    "fault",
    ["workspace", "transport", "binding", "fence", "started", "expired", "store"],
)
async def test_temporary_bot_never_replays_an_uncertain_send(run, fault):
    rt = Runtime(run.store)
    journal = NS(get=lambda *_: run.row)
    key = ROOT + "/strategy-chat/0"
    if fault in ("started", "expired"):
        until = time.time() + (300 if fault == "started" else -300)
        run.store[key + ".started"] = json.dumps(
            {"digest": "same", "until": until}
        ).encode()
    elif fault == "store":
        run.store.read_object = lambda key: ObjectReadResult(ObjectReadStatus.FAILED)
    elif fault == "binding":
        rt._child = lambda *_: rt.child | {"binding_id": "new"}
    elif fault == "fence":
        journal.get = lambda *_: run.row | {"fence": "new"}
    elif fault == "workspace":
        rt.chat.side_effect = StrategyBotError("strategy_workspace_transfer_failed")
    else:
        rt.chat.side_effect = RuntimeError("private detail")

    async def send():
        return await rt.run_slot(run.row, journal, 0, "same", REQUEST)

    if fault == "started":
        assert await send() is None
    else:
        with pytest.raises(RuntimeError if fault == "transport" else StrategyBotError):
            await send()
        with pytest.raises(StrategyBotError):
            await send()
    assert rt.chat.await_count == int(fault in ("workspace", "transport"))
    assert b"private detail" not in run.store.get(key + ".result", b"")
    rt.stop()
    with pytest.raises(StrategyBotError, match="cancelled"):
        await send()


@pytest.mark.parametrize("fault", ["stop", "fence", "result_read", "started_read"])
async def test_relay_leaves_interrupted_slot_for_next_worker(run, fault):
    current = run.row.copy()
    journal = NS(get=lambda *_: current)
    runtime = Runtime(run.store)
    relay = Relay(run.store, runtime, "child", journal=journal)
    if fault == "stop":
        runtime.stop()
    elif fault == "fence":
        current["fence"] = "two"
    else:
        read = run.store.read_object
        suffix = ".result" if fault == "result_read" else ".started"
        run.store.read_object = lambda key: (
            ObjectReadResult(ObjectReadStatus.FAILED)
            if key.endswith(suffix)
            else read(key)
        )
    before = dict(run.store)
    await relay.advance(run.row)
    assert dict(run.store) == before
    runtime.chat.assert_not_awaited()
    if fault.endswith("_read"):
        run.store.read_object = read
    next_runtime = Runtime(run.store)
    await Relay(run.store, next_runtime, "child", journal=journal).advance(current)
    assert json.loads(run.store[BASE + ".response.json"])["content"] == "answer"
    assert json.loads(run.store[CURSOR]) == {"slot": 1}
    next_runtime.chat.assert_awaited_once()


async def test_relay_still_rejects_a_mismatched_receipt(run):
    run.store[ROOT + "/strategy-chat/0.result"] = b'{"digest":"other","bot":"child"}'
    runtime = Runtime(run.store)
    journal = NS(get=lambda *_: run.row)
    await Relay(run.store, runtime, "child", journal=journal).advance(run.row)
    assert (
        json.loads(run.store[BASE + ".response.json"])["error"]
        == "strategy_receipt_mismatch"
    )
    assert json.loads(run.store[CURSOR])["done"]
    runtime.chat.assert_not_awaited()


async def test_open_request_is_polled_until_complete_without_consuming_the_slot(run):
    key = BASE + ".request.json"
    full = run.store[key]
    # Include prefixes ending inside the JSON-encoded input string or just
    # after a nested attachment's closing brace.
    for end in range(len(full)):
        run.store[key] = full[:end]
        await run.relay.advance(run.row)
        assert CURSOR not in run.store and BASE + ".response.json" not in run.store
        run.bot.send.assert_not_awaited()
    run.store[key] = full
    await run.relay.advance(run.row)
    run.bot.send.assert_awaited_once()
    assert json.loads(run.store[CURSOR])["digest"] == hashlib.sha256(full).hexdigest()


@pytest.mark.parametrize("after_send", [False, True])
async def test_transient_transport_preserves_slot_and_never_replays_chat(
    run, after_send
):
    runtime = Runtime(run.store)
    journal = NS(get=lambda *_: run.row)
    relay = Relay(run.store, runtime, "child", journal=journal)
    if after_send:
        runtime.chat.side_effect = TimeoutError("lost reply")
    else:
        runtime.acquire = Mock(
            side_effect=[TimeoutError("lease lookup"), runtime.child]
        )
    await relay.advance(run.row)
    assert CURSOR not in run.store
    assert BASE + ".response.json" not in run.store
    await relay.advance(run.row)
    result = json.loads(run.store[BASE + ".response.json"])
    if after_send:
        assert result["error"] == "strategy_delivery_uncertain"
    else:
        assert result["content"] == "answer"
    runtime.chat.assert_awaited_once()


@pytest.mark.parametrize(
    "mode", ["idle", "reconnect", "cancel", "legacy", "bot", "disabled"]
)
async def test_follow_up_belongs_to_the_original_slot(run, monkeypatch, mode):
    from contextlib import asynccontextmanager
    from agentclaw.community.core.evolution_runs.control import strategy_wakeup
    from agentclaw.community.core.evolution_runs.control.strategy_resume import (
        NoActiveStrategyRun,
    )

    runtime = Runtime(run.store)
    row = run.row
    if mode != "bot":
        row["scope"] = "repo"
    budget = (
        {}
        if mode == "legacy"
        else {"max_strategy_wakeups": 0 if mode == "disabled" else 1}
    )
    row["payload"]["spec"]["api"] = {"manifest": [], "request": {"budget": budget}}
    journal = NS(get=lambda *_: row)
    result = '{"status":"candidate"}'
    runtime.chat.side_effect = [
        NoActiveStrategyRun("offline") if mode == "reconnect" else "waiting",
        result,
    ]
    monkeypatch.setattr(strategy_wakeup, "IDLE_SECONDS", 0.01)

    @asynccontextmanager
    async def session_rpc(bot):
        assert bot is runtime.child
        if mode == "cancel":
            runtime.stop()
        yield AsyncMock()

    runtime._session_rpc = session_rpc
    monkeypatch.setattr(
        "agentclaw.community.core.evolution_runs.control.strategy_runtime.inspect_session",
        AsyncMock(return_value=(None, strategy_wakeup.SessionState.IDLE)),
    )
    args = row, journal, 0, "digest", REQUEST
    if mode == "cancel":
        with pytest.raises(StrategyBotError, match="strategy_cancelled"):
            await runtime.run_slot(*args)
        runtime.chat.assert_awaited_once()
        return
    enabled = mode in ("idle", "reconnect")
    for _ in range(2):
        assert await runtime.run_slot(*args) == (result if enabled else "waiting")
    assert [c.args[0] for c in runtime.chat.await_args_list] == [REQUEST["input"]] + (
        [strategy_wakeup.WAKE_MESSAGE] if enabled else []
    )


@pytest.mark.parametrize("mismatch", [False, True])
async def test_dispatcher_shutdown_reattaches_confirmed_slot(run, mismatch):
    import asyncio
    from uuid import uuid4

    run.row["deadline"] = time.time() + 3600

    def move(row, state, payload):
        assert run.row["fence"] == row["fence"]
        run.row = row | {"state": state, "payload": payload, "fence": uuid4().hex}
        return run.row

    journal = NS(get=lambda *_: run.row, move=move)
    started = asyncio.Event()

    async def block(prompt):
        started.set()
        await asyncio.Event().wait()

    first = Runtime(run.store)
    first.chat.side_effect = block
    first._resume_chat = AsyncMock()
    task = asyncio.create_task(first.run_slot(run.row, journal, 0, "pin", REQUEST))
    await asyncio.wait_for(started.wait(), 5)
    second = Runtime(run.store)
    second._resume_chat = AsyncMock(return_value="resumed")
    assert await second.run_slot(run.row, journal, 0, "pin", REQUEST) is None
    await first.shutdown()
    await asyncio.gather(task, return_exceptions=True)
    assert run.row["payload"]["execution_lease"]["until"] == 0
    if mismatch:
        second.child["device_id"] = "changed"
        with pytest.raises(StrategyBotError, match="binding_mismatch"):
            await second.run_slot(run.row, journal, 0, "pin", REQUEST)
        second._resume_chat.assert_not_awaited()
    else:
        for _ in range(2):
            assert (
                await second.run_slot(run.row, journal, 0, "pin", REQUEST) == "resumed"
            )
        second._resume_chat.assert_awaited_once()
        assert second._resume_chat.await_args.args[-1]["session"] == "session"
    first.chat.assert_awaited_once()
    second.chat.assert_not_awaited()


@pytest.mark.parametrize(
    "scope,seconds,limit", [("bot", 60, 50), ("bot", 3600, 600), ("repo", 200, 110)]
)
async def test_recovery_preserves_slot_budget(run, scope, seconds, limit, monkeypatch):
    import asyncio
    from uuid import uuid4
    from agentclaw.community.core.evolution_runs.control import strategy_runtime

    now = time.time()
    clock = NS(now=now)
    monkeypatch.setattr(strategy_runtime, "time", NS(time=lambda: clock.now))
    run.row.update(scope=scope, deadline=now + seconds)
    run.row["payload"]["mount_state"]["deadline_ts"] = now + seconds

    def move(row, state, payload):
        run.row = row | {"state": state, "payload": payload, "fence": uuid4().hex}
        return run.row

    journal = NS(get=lambda *_: run.row, move=move)
    runtime = Runtime(run.store)
    runtime._resume_chat = AsyncMock(return_value="resumed")
    runtime._exchange_prompt = AsyncMock(return_value="answer")
    assert await runtime.run_slot(run.row, journal, 0, "pin", REQUEST) == "answer"
    assert runtime._exchange_prompt.await_args.args[-1] == limit
    key = ROOT + "/strategy-chat/0"
    assert json.loads(run.store[key + ".started"])["until"] == now + limit
    del run.store[key + ".result"]
    clock.now += 20
    observed = []

    def timed(duration):
        observed.append(duration)
        return asyncio.timeout(duration)

    monkeypatch.setattr(
        strategy_runtime,
        "asyncio",
        NS(
            timeout=timed,
            create_task=asyncio.create_task,
            wait=asyncio.wait,
            to_thread=asyncio.to_thread,
        ),
    )
    assert await runtime.run_slot(run.row, journal, 0, "pin", REQUEST) == "resumed"
    assert observed == pytest.approx([limit - 20], abs=0.002)
    runtime._exchange_prompt.assert_awaited_once()
    runtime._resume_chat.assert_awaited_once()


@pytest.mark.parametrize("scope,seconds", [("bot", 10), ("repo", 90)])
async def test_expired_slot_does_not_claim_or_prepare(run, scope, seconds):
    run.row.update(scope=scope, deadline=time.time() + seconds)
    run.row["payload"]["mount_state"]["deadline_ts"] = run.row["deadline"]
    runtime = Runtime(run.store)
    runtime._resume_chat = AsyncMock()
    runtime._prepare = AsyncMock()
    with pytest.raises(StrategyBotError, match="strategy_deadline"):
        await runtime.run_slot(run.row, NS(get=lambda *_: run.row), 0, "pin", REQUEST)
    runtime._prepare.assert_not_awaited()
    assert ROOT + "/strategy-chat/0.started" not in run.store


async def test_poll_during_result_settlement_waits_for_lease_owner(run, monkeypatch):
    import asyncio
    from uuid import uuid4
    from agentclaw.community.core.evolution_runs.control import strategy_runtime

    now = time.time()
    clock = NS(now=now)
    monkeypatch.setattr(strategy_runtime, "time", NS(time=lambda: clock.now))
    run.row.update(deadline=now + 60)
    run.row["payload"]["mount_state"]["deadline_ts"] = now + 60

    def move(row, state, payload):
        run.row = row | {"state": state, "payload": payload, "fence": uuid4().hex}
        return run.row

    journal = NS(get=lambda *_: run.row, move=move)
    first = Runtime(run.store)
    second = Runtime(run.store)
    first._resume_chat = second._resume_chat = AsyncMock()
    settling, release = asyncio.Event(), asyncio.Event()
    validate = first._validate_binding

    async def pause(*args):
        if first.chat.await_count:
            settling.set()
            await release.wait()
        await validate(*args)

    first._validate_binding = pause
    task = asyncio.create_task(first.run_slot(run.row, journal, 0, "pin", REQUEST))
    await asyncio.wait_for(settling.wait(), 5)
    try:
        for elapsed in (50, 52, 56):
            clock.now = now + elapsed
            assert await second.run_slot(run.row, journal, 0, "pin", REQUEST) is None
    finally:
        release.set()
        await task
    assert await second.run_slot(run.row, journal, 0, "pin", REQUEST) == "answer"
    first.chat.assert_awaited_once()
    second.chat.assert_not_awaited()
    second._resume_chat.assert_not_awaited()


async def test_unleased_slot_settles_without_new_dispatch(run, monkeypatch):
    from agentclaw.community.core.evolution_runs.control import strategy_runtime

    now = time.time()
    clock = NS(now=now)
    monkeypatch.setattr(strategy_runtime, "time", NS(time=lambda: clock.now))
    key = ROOT + "/strategy-chat/0"
    run.store[key + ".started"] = json.dumps({"digest": "pin", "until": now}).encode()
    runtime = Runtime(run.store)
    args = run.row, NS(get=lambda *_: run.row), 0, "pin", REQUEST
    for elapsed in (0, 4.99):
        clock.now = now + elapsed
        assert await runtime.run_slot(*args) is None
    clock.now = now + 5
    with pytest.raises(StrategyBotError, match="strategy_delivery_uncertain"):
        await runtime.run_slot(*args)
    runtime.chat.assert_not_awaited()


async def test_bot_slot_persists_each_wake_and_stops_on_json(run, monkeypatch):
    from contextlib import asynccontextmanager
    from agentclaw.community.core.evolution_runs.control import strategy_wakeup

    runtime = Runtime(run.store)
    row = run.row
    row["payload"]["spec"]["api"] = {
        "manifest": [],
        "request": {"budget": {}},
        "bot_policy": {
            "budget": {"max_strategy_wakeups": 2, "strategy_idle_timeout_s": 0.01}
        },
    }
    journal = NS(get=lambda *_: row)
    result = 'RSI_FINAL_JSON={"should_change":false}'
    runtime.chat.side_effect = ["working", result]

    @asynccontextmanager
    async def rpc(bot):
        yield AsyncMock()

    runtime._session_rpc = rpc
    probe = AsyncMock(return_value=(None, strategy_wakeup.SessionState.IDLE))
    monkeypatch.setattr(
        "agentclaw.community.core.evolution_runs.control.strategy_runtime.inspect_session",
        probe,
    )
    for _ in range(2):
        assert await runtime.run_slot(row, journal, 0, "digest", REQUEST) == result
    assert runtime.chat.await_count == 2
    assert probe.await_args.kwargs == {"idle": 0.01, "bot": True}
    assert len([k for k in run.store if k.endswith(".wake-1")]) == 1

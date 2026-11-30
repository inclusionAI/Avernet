from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from engine.community.openclaw.client import chat_dispatch, chat_serialization, chat_stream
from engine.community.openclaw.client.merged_announce import MergedAnnounce
from engine.community.openclaw.client.tests.test_chat_completion import (
    Gateway, cleanup, collect, eventually,
)
from engine.community.openclaw.protocol import ResponseFrame

pytestmark = pytest.mark.usefixtures("cleanup")


@pytest.fixture(autouse=True)
def observer_tick(monkeypatch):
    monkeypatch.setattr(chat_stream, "_DISPATCH_OBSERVER_POLL_SECONDS", .005)


def slots():
    return chat_serialization._slots[asyncio.get_running_loop()]


async def expire_delivery(gateway, client, **kwargs):
    task = asyncio.create_task(collect(client, "old", timeout_ms=30, **kwargs))
    await eventually(lambda: gateway.sent == ["old"])
    error = (await task)[-1]
    assert error["errorCode"] == "DISPATCH_UNCONFIRMED"
    assert error["runId"] == "old" and error["sessionKey"] == "sk"
    slot = slots()[chat_serialization._session_key(client, "sk")]
    assert slot.observing_late and slot.lock.locked()
    assert not slot.blocked
    return slot


async def new_turn(gateway, run="new", **kwargs):
    task = asyncio.create_task(collect(gateway.client(), run, **kwargs))
    await eventually(lambda: run in gateway.sent)
    gateway.finish(run)
    result = await task
    assert [e["runId"] for e in result if e.get("state") == "final"] == [run]
    return result


def spawn(gateway, child="child"):
    session = f"agent:main:subagent:{child}"
    gateway.agent("old", "tool", name="sessions_spawn", phase="result", result={"details": {
        "status": "accepted", "childSessionKey": session, "runId": child,
    }})
    return session


def finish_child(gateway, child="child"):
    gateway.event("chat", {"runId": child, "sessionKey": f"agent:main:subagent:{child}", "state": "final"})


def announce(gateway, child="child", text="child answer"):
    gateway.event("chat", {"runId": f"announce:v1:agent:main:subagent:{child}:{child}",
                           "sessionKey": "sk", "state": "final", "text": text})


@pytest.mark.parametrize("status", ["ok", "error", "timeout"])
async def test_late_completion_retains_observer_then_releases_without_replay(status):
    gateway = Gateway()
    client = gateway.client()
    seen = []
    slot = await expire_delivery(gateway, client, seen=seen)
    assert any(client._event_listeners.values())
    delivered = list(seen)
    await asyncio.sleep(.09)
    gateway.finish("old", status=status)
    await eventually(lambda: not chat_serialization._workers)
    assert not slots() and not slot.blocked
    assert not any(client._event_listeners.values())
    assert seen == delivered
    gateway.complete.clear()
    chat_serialization._completed.clear()
    await new_turn(gateway, session="agent:main:sk")
    assert gateway.sent == ["old", "new"]


async def test_active_dispatch_rejects_new_sends_but_other_sessions_work():
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    for run in ("new1", "new2"):
        assert (await collect(client, run))[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    assert gateway.sent == ["old"]
    assert not gateway.polled
    await new_turn(gateway, session="other")
    gateway.finish("old")
    await eventually(lambda: not slots())


@pytest.mark.parametrize("spawn_after_deadline", [False, True])
async def test_late_children_and_announces_are_observed_before_unlock(spawn_after_deadline):
    gateway = Gateway()
    client = gateway.client()
    task = asyncio.create_task(collect(client, "old", timeout_ms=30))
    await eventually(lambda: gateway.sent)
    if not spawn_after_deadline:
        spawn(gateway)
    assert (await task)[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    if spawn_after_deadline:
        spawn(gateway)
    gateway.finish("old")
    await eventually(lambda: gateway.polled)
    await asyncio.sleep(.01)
    assert slots()
    assert (await collect(client, "next"))[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    finish_child(gateway)
    await asyncio.sleep(.01)
    assert slots(), "A finished child without a parent reply cannot unlock"
    announce(gateway)
    await eventually(lambda: not slots())
    await new_turn(gateway)
    assert gateway.sent == ["old", "new"]


async def test_individual_announces_still_wait_for_every_child_after_timeout():
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    spawn(gateway, "one")
    spawn(gateway, "two")
    gateway.finish("old")
    await eventually(lambda: gateway.polled)
    await asyncio.sleep(.01)
    finish_child(gateway, "one")
    announce(gateway, "one")
    await asyncio.sleep(.01)
    assert slots()
    finish_child(gateway, "two")
    announce(gateway, "two")
    await eventually(lambda: not slots())
    await new_turn(gateway)


async def test_verified_merged_announce_after_timeout_releases_the_whole_turn(monkeypatch):
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    spawn(gateway, "one")
    spawn(gateway, "two")
    gateway.finish("old")
    await eventually(lambda: gateway.polled)
    await asyncio.sleep(.01)
    finish_child(gateway, "one")
    finish_child(gateway, "two")
    verify = AsyncMock(return_value=True)
    monkeypatch.setattr(MergedAnnounce, "verify_persisted", verify)
    send = client.send_request
    async def describe(method, params, **kwargs):
        if method == "sessions.describe":
            return ResponseFrame.ok_response("lookup", {"session": {"key": "sk", "sessionId": "parent"}})
        return await send(method, params, **kwargs)
    client.send_request = describe
    gateway.event("chat", {"runId": "announce:v1:agent:main:subagent:one:one", "sessionKey": "sk",
                           "state": "final", "message": {"role": "assistant", "content": [
                               {"type": "text", "text": "merged answer"},
                           ]}})
    await eventually(lambda: not slots())
    verify.assert_awaited_once()
    await new_turn(gateway)


async def test_parent_continuation_after_timeout_still_settles_children():
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    spawn(gateway)
    gateway.finish("old")
    await eventually(lambda: gateway.polled)
    await asyncio.sleep(.01)
    finish_child(gateway)
    gateway.event("agent", {"runId": "resumed", "sessionKey": "sk", "stream": "assistant",
                            "data": {"text": "combined answer"}})
    gateway.event("chat", {"runId": "resumed", "sessionKey": "sk", "state": "final",
                           "text": "combined answer"})
    await eventually(lambda: not slots())
    await new_turn(gateway)


async def test_explicit_abort_after_timeout_does_not_resend_old_request():
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    gateway.event("chat", {"runId": "old", "sessionKey": "sk", "state": "aborted"})
    gateway.complete["old"] = "ok"
    await eventually(lambda: not slots())
    await new_turn(gateway)
    assert gateway.sent == ["old", "new"]


async def test_child_announce_before_root_probe_cannot_unlock_early():
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    spawn(gateway)
    finish_child(gateway)
    announce(gateway)
    await asyncio.sleep(.01)
    assert slots() and chat_serialization._workers
    gateway.finish("old")
    await eventually(lambda: not slots())


async def test_early_announce_preserves_answer_and_emits_one_final_after_root_proof():
    gateway = Gateway()
    client = gateway.client()
    seen = []
    task = asyncio.create_task(collect(client, "old", seen=seen))
    await eventually(lambda: gateway.sent)
    spawn(gateway)
    gateway.final("old", "working on children")
    await eventually(lambda: gateway.polled)
    finish_child(gateway)
    announce(gateway, text="actual child answer")
    await asyncio.sleep(.01)
    assert not any(event.get("state") == "final" for event in seen)
    gateway.complete["old"] = "ok"
    result = await task
    assert result[-1]["text"] == "actual child answer"
    assert sum(event.get("state") == "final" for event in result) == 1
    assert not slots()


async def test_root_failure_does_not_release_running_child():
    gateway = Gateway()
    client = gateway.client()
    first = asyncio.create_task(collect(client, "old", timeout_ms=100))
    await eventually(lambda: gateway.sent)
    spawn(gateway)
    gateway.finish("old", status="error")
    assert (await first)[-1]["errorCode"] == "AGENT_ERROR"
    assert slots() and chat_serialization._workers
    finish_child(gateway)
    announce(gateway)
    await eventually(lambda: not slots())
    await new_turn(gateway)


@pytest.mark.parametrize("payload", [
    {"runId": "other", "status": "ok", "endedAt": 42},
    {"runId": "old", "status": "started", "endedAt": 42},
    *({"runId": "old", "status": "ok", "endedAt": value}
      for value in (None, True, False, 0, -1, "42", float("nan"), float("inf"))),
])
async def test_invalid_or_unrelated_completion_never_releases_slot(payload):
    gateway = Gateway()
    client = gateway.client()
    slot = await expire_delivery(gateway, client)
    client.send_request = AsyncMock(return_value=ResponseFrame.ok_response("probe", payload))
    gateway.final("old")
    await eventually(lambda: not chat_serialization._workers)
    assert slot.blocked
    assert (await collect(client, "new"))[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    assert gateway.sent == ["old"]


@pytest.mark.parametrize("failure", [TimeoutError(), ConnectionError()])
async def test_transient_probe_failure_continues_on_same_connection(failure):
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    gateway.wait_failure = failure
    gateway.finish("old")
    await eventually(lambda: gateway.polled)
    assert slots()
    gateway.wait_failure = None
    await eventually(lambda: not slots())
    await new_turn(gateway)


async def test_query_has_a_deadline_even_if_client_ignores_rpc_timeout(monkeypatch):
    monkeypatch.setattr(chat_dispatch, "QUERY_TIMEOUT", .01)
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    send = client.send_request
    probing = asyncio.Event()
    async def stuck(*args, **kwargs):
        probing.set()
        await asyncio.Event().wait()
    client.send_request = stuck
    gateway.finish("old")
    await probing.wait()
    assert slots()
    client.send_request = send
    await eventually(lambda: not slots())


@pytest.mark.parametrize("after_root", [False, True])
async def test_connection_gap_keeps_unknown_children_blocked(after_root):
    gateway = Gateway()
    client = gateway.client()
    slot = await expire_delivery(gateway, client)
    if after_root:
        spawn(gateway)
        gateway.finish("old")
        await eventually(lambda: gateway.polled)
        await asyncio.sleep(.01)
    client._ws = object()
    gateway.finish("old")
    if after_root:
        finish_child(gateway)
        announce(gateway)
    await eventually(lambda: not chat_serialization._workers)
    assert slot.blocked and not any(client._event_listeners.values())
    assert (await collect(gateway.client(), "new"))[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    assert gateway.sent == ["old"]


async def test_disconnected_observer_retires_without_assuming_completion():
    gateway = Gateway()
    client = gateway.client()
    slot = await expire_delivery(gateway, client)
    client._connected = False
    await eventually(lambda: not chat_serialization._workers)
    assert slot.blocked


async def test_unobserved_execution_cannot_unlock_from_cached_ok():
    gateway = Gateway()
    gateway.started = False
    client = gateway.client()
    slot = await expire_delivery(gateway, client)
    gateway.complete["old"] = "ok"
    gateway.final("old")
    await eventually(lambda: not chat_serialization._workers)
    assert slot.blocked


async def test_execution_starting_after_delivery_timeout_is_still_observed():
    gateway = Gateway()
    gateway.started = False
    client = gateway.client()
    await expire_delivery(gateway, client)
    gateway.agent("old", "lifecycle", phase="start")
    gateway.finish("old")
    await eventually(lambda: not slots())
    await new_turn(gateway)
    assert gateway.sent == ["old", "new"]


async def test_non_generating_command_can_finish_late_with_observed_answer():
    gateway = Gateway()
    gateway.started = False
    client = gateway.client()
    await expire_delivery(gateway, client, message="/status")
    gateway.final("old", "status report")
    gateway.complete["old"] = "ok"
    await eventually(lambda: not slots())


async def test_queued_turns_stay_serialized_when_old_observer_finishes_late():
    gateway = Gateway()
    first = asyncio.create_task(collect(gateway.client(), "old", timeout_ms=30))
    await eventually(lambda: gateway.sent)
    a = asyncio.create_task(collect(gateway.client(), "a"))
    b = asyncio.create_task(collect(gateway.client(), "b"))
    assert (await first)[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    assert gateway.sent == ["old"]
    gateway.finish("old")
    await eventually(lambda: gateway.sent == ["old", "a"])
    gateway.finish("a")
    await a
    await eventually(lambda: gateway.sent == ["old", "a", "b"])
    gateway.finish("b")
    await b
    assert not slots()


async def test_queued_client_may_reconnect_before_actual_dispatch():
    gateway = Gateway()
    first = asyncio.create_task(collect(gateway.client(), "old"))
    await eventually(lambda: gateway.sent)
    queued_client = gateway.client()
    queued = asyncio.create_task(collect(queued_client, "new"))
    await eventually(lambda: len(chat_serialization._dispatches) == 2)
    queued_client._ws = object()
    gateway.finish("old")
    await first
    await eventually(lambda: gateway.sent == ["old", "new"])
    gateway.finish("new")
    assert (await queued)[-1]["state"] == "final"
    assert not slots()


async def test_token_retirement_waits_for_late_observer_and_cache_can_expire():
    gateway = Gateway()
    client = gateway.client()
    client.disconnect = AsyncMock()
    await expire_delivery(gateway, client)
    retirement = asyncio.create_task(chat_serialization.retire_client(client))
    await asyncio.sleep(.09)
    client.disconnect.assert_not_awaited()
    gateway.finish("old")
    await asyncio.wait_for(retirement, 1)
    client.disconnect.assert_awaited_once()
    assert not chat_serialization._workers and not slots()
    gateway.complete.clear()
    chat_serialization._completed.clear()
    await new_turn(gateway)


async def test_cached_replay_after_late_completion_uses_only_verified_cache():
    gateway = Gateway()
    client = gateway.client()
    await expire_delivery(gateway, client)
    gateway.finish("old")
    await eventually(lambda: not slots())
    client.send_request = AsyncMock(return_value=ResponseFrame.ok_response("ack", {
        "runId": "old", "status": "ok",
    }))
    ack = AsyncMock()
    assert await collect(client, "old", on_ack=ack) == []
    ack.assert_awaited_once()
    assert not slots() and gateway.sent == ["old"]

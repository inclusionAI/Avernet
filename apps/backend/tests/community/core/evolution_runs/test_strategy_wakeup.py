"""Session replay must not turn into an unbounded prompt retry."""

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.evolution_runs.control import strategy_wakeup as wake


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 1, 2, 3])
async def test_exact_wakeup_budget(monkeypatch, limit):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    send = AsyncMock(return_value="waiting")
    probe = AsyncMock(return_value=(None, wake.SessionState.IDLE))
    assert await wake.run_prompt(send, probe, "original", limit) == "waiting"
    assert [c.args for c in send.await_args_list] == [("original", 0)] + [
        ("继续完成上述任务", n) for n in range(1, limit + 1)
    ]
    assert probe.await_count == limit


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["candidate", "no_change", "blocked"])
async def test_terminal_result_not_resubmitted(status):
    result = json.dumps({"status": status})
    send, probe = AsyncMock(return_value=result), AsyncMock()
    assert await wake.run_prompt(send, probe, "original", 1) == result
    probe.assert_not_called()
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_stream_recovers_final_without_sending(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0.01)
    done = asyncio.Event()

    async def send(message, attempt):
        assert not attempt
        try:
            await asyncio.Future()
        finally:
            done.set()

    reply = '{"status":"candidate"}'
    probe = AsyncMock(return_value=(reply, wake.SessionState.UNKNOWN))
    assert await wake.run_prompt(send, probe, "original", 1) == reply
    assert done.is_set()


@pytest.mark.asyncio
async def test_uncertain_send_has_no_retry():
    send = AsyncMock(side_effect=ConnectionError)
    with pytest.raises(ConnectionError):
        await wake.run_prompt(send, AsyncMock(), "original", 1)
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "idle",
        "child",
        "active",
        "changed",
        "stale",
        "fresh",
        "unknown",
        "wrong",
        "yield",
        "final",
    ],
)
async def test_freshness_and_active_runs(case):
    now = int(time.time() * 1000)
    receipt = {"status": "accepted", "childSessionKey": "agent:main:subagent:child"}
    spawn = {
        "role": "toolResult",
        "toolName": "sessions_spawn",
        "content": [{"text": json.dumps(receipt)}],
    }
    reply = '{"status":"blocked"}'
    last = {
        "timestamp": now if case == "fresh" else now - 121000,
        "role": "assistant",
        "stopReason": "stop",
        "content": [{"type": "text", "text": reply if case == "final" else "waiting"}],
    }
    if case == "yield":
        last.update(role="toolResult", toolName="sessions_yield")

    async def rpc(method, sessionKey, limit=None):
        if method == "chat.resume":
            assert sessionKey == "main"
            return {
                "resumed": case == "active",
                "reason": "unknown" if case == "unknown" else "NO_ACTIVE_RUN",
            }
        if sessionKey == "agent:main:subagent:child":
            rows = [
                {
                    "role": "assistant",
                    "timestamp": now - 121000,
                    "stopReason": "toolUse" if case == "child" else "stop",
                }
            ]
        elif limit == 1:
            rows = [{} if case == "changed" else last]
        else:
            rows = [spawn, last]
        return {
            "sessionKey": "other" if case == "wrong" else sessionKey,
            "messages": rows,
        }

    result = await wake.inspect_session(
        rpc, "main", now if case == "stale" else now - 180000
    )
    expected = wake.SessionState.UNKNOWN
    if case in ("idle", "yield"):
        expected = wake.SessionState.IDLE
    elif case in ("child", "active"):
        expected = wake.SessionState.BUSY
    assert result == (reply if case == "final" else None, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        'Progress complete.\n{"status":"candidate","edits":[{"text":"x"}]}',
        'Progress\n```json\n{"status":"no_change"}\n```',
        '{"status":"候选"}',
    ],
)
async def test_preserve_complete_terminal_envelopes(monkeypatch, reply):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    send = AsyncMock(return_value=reply)
    probe = AsyncMock(return_value=(None, wake.SessionState.IDLE))
    assert await wake.run_prompt(send, probe, "original", 1) == reply
    send.assert_awaited_once()
    probe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["foreign", "tool_call", "child"])
async def test_untrusted_idle_evidence_never_wakes(bad):
    last = {
        "timestamp": 100,
        "role": "assistant",
        "stopReason": "stop",
        "content": [{"type": "text", "text": "waiting"}],
    }
    if bad == "foreign":
        last["sessionKey"] = "other"
    if bad == "tool_call":
        last["content"].append({"type": "tool_call"})
    spawn = {
        "role": "toolResult",
        "toolName": "sessions_spawn",
        "details": {"status": "accepted", "childSessionKey": "agent:main:subagent:a"},
    }

    async def rpc(method, sessionKey, limit=None):
        if method == "chat.resume":
            return {"resumed": False, "reason": "NO_ACTIVE_RUN"}
        if sessionKey != "main":
            rows = [{"role": "user", "stopReason": "stop"}]
        else:
            rows = [spawn, last] if bad == "child" and limit != 1 else [last]
        return {"sessionKey": sessionKey, "messages": rows}

    state = wake.SessionState.BUSY if bad == "child" else wake.SessionState.UNKNOWN
    assert await wake.inspect_session(rpc, "main", 1) == (None, state)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, OSError, ValueError])
async def test_inconclusive_probe_preserves_completed_text(monkeypatch, error):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0)
    send = AsyncMock(return_value="ordinary report")
    probe = AsyncMock(return_value=(None, wake.SessionState.UNKNOWN), side_effect=error)
    result = await asyncio.wait_for(wake.run_prompt(send, probe, "original", 1), 1)
    assert result == "ordinary report"
    assert 1 < probe.await_count <= 5
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["malformed", "stalled", "timeout"])
async def test_probe_cannot_interrupt_or_hide_a_decision(monkeypatch, case):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(wake, "PROBE_TIMEOUT_SECONDS", 0.02 if case == "timeout" else 5)
    release = asyncio.Event()
    closed = asyncio.Event()
    decision = '{"status":"candidate"}'

    async def send(message, attempt):
        assert (message, attempt) == ("original", 0)
        await release.wait()
        return decision

    async def probe(since_ms):
        try:
            if case == "malformed":
                asyncio.get_running_loop().call_soon(release.set)
                raise ValueError("invalid RPC payload")
            if case == "stalled":
                release.set()
            await asyncio.Future()
        finally:
            closed.set()
            if case == "timeout":
                release.set()

    result = await asyncio.wait_for(wake.run_prompt(send, probe, "original", 1), 1)
    assert result == decision
    assert closed.is_set()


@pytest.mark.asyncio
async def test_hard_probe_failure_cancels_pending_send(monkeypatch):
    from agentclaw.community.core.evolution_runs.control.strategy_bots import (
        StrategyBotError,
    )

    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    closed = asyncio.Event()

    async def send(message, attempt):
        try:
            await asyncio.Future()
        finally:
            closed.set()

    probe = AsyncMock(side_effect=StrategyBotError("strategy_binding_mismatch"))
    with pytest.raises(StrategyBotError, match="strategy_binding_mismatch"):
        await wake.run_prompt(send, probe, "original", 1)
    assert closed.is_set()


@pytest.mark.asyncio
async def test_no_active_run_is_not_a_completed_reply(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0)
    decision = '{"status":"no_change"}'
    send = AsyncMock(side_effect=["", decision])
    probe = AsyncMock(
        side_effect=[(None, wake.SessionState.UNKNOWN)] * 6
        + [(None, wake.SessionState.IDLE)]
    )
    assert await wake.run_prompt(send, probe, "original", 1) == decision
    assert send.await_count == 2


@pytest.mark.asyncio
async def test_short_deadline_preserves_completed_reply():
    send = AsyncMock(return_value="report")
    probe = AsyncMock()
    deadline = asyncio.get_running_loop().time() + 1
    result = await asyncio.wait_for(
        wake.run_prompt(send, probe, "original", 1, deadline=deadline), 1
    )
    assert result == "report"
    probe.assert_not_called()


@pytest.mark.asyncio
async def test_outer_cancellation_drains_send_and_probe(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    observing = asyncio.Event()
    closed = set()

    async def send(message, attempt):
        try:
            await asyncio.Future()
        finally:
            closed.add("send")

    async def probe(since_ms):
        try:
            observing.set()
            await asyncio.Future()
        finally:
            closed.add("probe")

    exchange = asyncio.create_task(wake.run_prompt(send, probe, "original", 1))
    await asyncio.wait_for(observing.wait(), 1)
    exchange.cancel()
    with pytest.raises(asyncio.CancelledError):
        await exchange
    assert closed == {"send", "probe"}


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["child", "parent", "child_tool_result"])
async def test_long_running_session_resets_inconclusive_count(monkeypatch, busy):
    # Compress the clock, preserving real inspection and send/observe sequencing.
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0)
    child = "agent:main:subagent:long"
    spawn = {
        "role": "toolResult",
        "toolName": "sessions_spawn",
        "details": {"status": "accepted", "childSessionKey": child},
    }
    decision = '{"status":"candidate"}'
    send = AsyncMock(return_value="waiting for research")
    polls = 0

    async def rpc(method, sessionKey, limit=None):
        if method == "chat.resume":
            assert busy == "parent"
            return {"resumed": True}
        assert method == "chat.history"
        if sessionKey == child:
            last = {"role": "assistant", "stopReason": "toolUse"}
            if busy == "child_tool_result":
                last = {"role": "toolResult", "toolName": "read"}
            return {"sessionKey": child, "messages": [last]}
        assert sessionKey == "main"
        if polls <= 4 or 12 < polls <= 16:
            return {}
        last = {
            "role": "assistant",
            "stopReason": "stop",
            "timestamp": int(time.time() * 1000),
            "content": decision if polls == 17 else "waiting for research",
        }
        rows = [last] if busy == "parent" else [spawn, last]
        return {"sessionKey": sessionKey, "messages": rows}

    async def probe(since_ms):
        nonlocal polls
        polls += 1
        return await wake.inspect_session(rpc, "main", since_ms)

    result = await asyncio.wait_for(wake.run_prompt(send, probe, "original", 1), 2)
    assert result == decision
    assert polls == 17
    send.assert_awaited_once_with("original", 0)


@pytest.mark.asyncio
async def test_yield_waits_for_last_of_three_children_before_one_wakeup(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0)
    children = {f"agent:main:subagent:{n}": n for n in (1, 3, 9)}
    spawns = [
        {
            "role": "toolResult",
            "toolName": "sessions_spawn",
            "details": {"status": "accepted", "childSessionKey": key},
        }
        for key in children
    ]
    last = {"role": "toolResult", "toolName": "sessions_yield"}
    polls = 0
    sends = []
    decision = '{"status":"candidate"}'

    async def rpc(method, sessionKey, limit=None):
        if method == "chat.resume":
            return {"resumed": False, "reason": "NO_ACTIVE_RUN"}
        if sessionKey in children:
            stop = "toolUse" if polls <= children[sessionKey] else "stop"
            rows = [{"role": "assistant", "stopReason": stop, "timestamp": 100}]
        else:
            rows = [last] if limit == 1 else [*spawns, last]
        return {"sessionKey": sessionKey, "messages": rows}

    async def probe(since_ms):
        nonlocal polls
        polls += 1
        last["timestamp"] = since_ms
        return await wake.inspect_session(rpc, "main", since_ms)

    async def send(message, attempt):
        sends.append((message, polls))
        return decision if attempt else "waiting for three children"

    result = await asyncio.wait_for(wake.run_prompt(send, probe, "original", 1), 2)
    assert result == decision
    assert sends == [("original", 0), (wake.WAKE_MESSAGE, 10)]


@pytest.mark.asyncio
async def test_stuck_child_preserves_reply_at_last_poll_window(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0)
    send = AsyncMock(return_value="saved report")
    polls = 0

    async def probe(since_ms):
        nonlocal polls
        polls += 1
        # Simulate a remaining budget smaller than one more probe.
        monkeypatch.setattr(wake, "PROBE_TIMEOUT_SECONDS", 90)
        return None, wake.SessionState.BUSY

    deadline = asyncio.get_running_loop().time() + 60
    result = await asyncio.wait_for(
        wake.run_prompt(send, probe, "original", 1, deadline=deadline), 0.5
    )
    assert result == "saved report"
    assert polls == 1
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("tail", ["full", "recent", "user", "toolResult"])
@pytest.mark.parametrize("active", ["parent", "child", "neither"])
async def test_ineligible_history_can_still_show_busy_work(tail, active):
    key = "agent:main:subagent:working"
    spawn = {
        "role": "toolResult",
        "toolName": "sessions_spawn",
        "details": {"status": "accepted", "childSessionKey": key},
    }
    last = {
        "role": "assistant" if tail in ("full", "recent") else tail,
        "timestamp": int(time.time() * 1000) if tail == "recent" else 100,
        "stopReason": "stop",
        "content": "waiting",
    }

    async def rpc(method, sessionKey, limit=None):
        if method == "chat.resume":
            return {"resumed": active == "parent", "reason": "NO_ACTIVE_RUN"}
        if sessionKey == key:
            stop = "toolUse" if active == "child" else "stop"
            rows = [{"role": "assistant", "stopReason": stop, "timestamp": 100}]
        else:
            rows = ([{}] * 248 if tail == "full" else []) + [spawn, last]
        return {"sessionKey": sessionKey, "messages": rows[-limit:]}

    expected = (
        wake.SessionState.UNKNOWN if active == "neither" else wake.SessionState.BUSY
    )
    assert await wake.inspect_session(rpc, "main", 1) == (None, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "",
        "   ",
        ConnectionError(),
        RuntimeError(),
        TimeoutError(),
        "stalled",
        "exhausted",
    ],
)
async def test_optional_followup_preserves_prior_reply(monkeypatch, failure):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0)
    monkeypatch.setattr(wake, "PROBE_TIMEOUT_SECONDS", 0.01)
    calls = []

    async def send(message, attempt):
        calls.append(attempt)
        if not attempt:
            return "prior answer"
        if isinstance(failure, Exception):
            raise failure
        if failure in ("stalled", "exhausted"):
            await asyncio.Future()
        return failure

    async def probe(since_ms):
        if failure == "stalled" and len(calls) > 1:
            return None, wake.SessionState.UNKNOWN
        return None, wake.SessionState.IDLE

    result = await asyncio.wait_for(
        wake.run_prompt(
            send, probe, "original", 1, deadline=asyncio.get_running_loop().time() + 0.2
        ),
        0.6,
    )
    assert result == "prior answer"
    assert calls == [0, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    ["strategy_binding_mismatch", "strategy_cancelled", "strategy_resume_denied"],
)
async def test_prior_reply_never_masks_hard_failure(monkeypatch, error):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    send = AsyncMock(side_effect=["prior", wake.StrategyBotError(error)])
    probe = AsyncMock(return_value=(None, wake.SessionState.IDLE))
    with pytest.raises(wake.StrategyBotError, match=error):
        await wake.run_prompt(send, probe, "original", 1)


@pytest.mark.asyncio
async def test_child_completion_starts_quiet_period(monkeypatch):
    from types import SimpleNamespace

    now = 500
    monkeypatch.setattr(wake, "time", SimpleNamespace(time=lambda: now))
    key = "agent:main:subagent:recent"
    spawn = {
        "role": "toolResult",
        "toolName": "sessions_spawn",
        "details": {"status": "accepted", "childSessionKey": key},
    }
    last = {"role": "toolResult", "toolName": "sessions_yield", "timestamp": 100000}

    async def rpc(method, sessionKey, limit=None):
        if method == "chat.resume":
            return {"resumed": False, "reason": "NO_ACTIVE_RUN"}
        rows = (
            [spawn, last]
            if sessionKey == "main"
            else [{"role": "assistant", "stopReason": "stop", "timestamp": 499000}]
        )
        return {"sessionKey": sessionKey, "messages": rows[-limit:]}

    assert await wake.inspect_session(rpc, "main", 1) == (None, wake.SessionState.BUSY)
    now = 619
    assert await wake.inspect_session(rpc, "main", 1) == (None, wake.SessionState.IDLE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "strategy_chat_terminated",
        "strategy_terminal_without_reply",
        "strategy_history_unavailable",
        "strategy_resume_unavailable",
        "strategy_resume_mismatch",
    ],
)
async def test_only_optional_resume_failure_can_preserve_verified_reply(
    monkeypatch, code
):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    failure = wake.StrategyBotError(code)
    probe = AsyncMock(return_value=(None, wake.SessionState.IDLE))
    send = AsyncMock(side_effect=["original report", failure])
    assert await wake.run_prompt(send, probe, "original", 1) == "original report"
    assert send.await_count == 2
    with pytest.raises(wake.StrategyBotError, match=code):
        await wake.run_prompt(AsyncMock(side_effect=failure), probe, "original", 1)


@pytest.mark.asyncio
async def test_recoverable_code_from_probe_cannot_mask_failure(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    send = AsyncMock(side_effect=["first", "second"])
    probe = AsyncMock(
        side_effect=[
            (None, wake.SessionState.IDLE),
            wake.StrategyBotError("strategy_chat_terminated"),
        ]
    )
    with pytest.raises(wake.StrategyBotError, match="strategy_chat_terminated"):
        await wake.run_prompt(send, probe, "original", 2)


@pytest.mark.asyncio
async def test_followup_leaves_room_for_slow_socket_cleanup(monkeypatch):
    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    monkeypatch.setattr(wake, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(wake, "PROBE_TIMEOUT_SECONDS", 1.8)
    closed = asyncio.Event()
    started = asyncio.Event()

    async def send(message, attempt):
        if not attempt:
            return "saved report"
        started.set()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(1.15)
            closed.set()

    async def probe(since_ms):
        if started.is_set():
            return None, wake.SessionState.UNKNOWN
        return None, wake.SessionState.IDLE

    deadline = asyncio.get_running_loop().time() + 2.3
    async with asyncio.timeout_at(deadline):
        result = await wake.run_prompt(send, probe, "original", 1, deadline=deadline)
        await asyncio.sleep(0.05)  # The caller must still verify the binding.
    assert result == "saved report"
    assert closed.is_set()


@pytest.mark.asyncio
async def test_bot_idle_wake_stops_at_format_boundary():
    probe = AsyncMock(return_value=(None, wake.SessionState.IDLE))
    send = AsyncMock(side_effect=["working", "RSI_FINAL_JSON={truncated"])
    assert (
        await wake.run_prompt(send, probe, "goal", 3, idle=0, bot=True)
        == "RSI_FINAL_JSON={truncated"
    )
    assert send.await_count == 2 and probe.await_count == 1

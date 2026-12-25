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
    probe = AsyncMock(return_value=(None, True))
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
    probe = AsyncMock(return_value=(reply, False))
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
    assert result == (reply if case == "final" else None, case in ("idle", "yield"))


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
    probe = AsyncMock(return_value=(None, True))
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

    assert await wake.inspect_session(rpc, "main", 1) == (None, False)

"""Single-flight recovery for an isolated mounted strategy session."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from agentclaw.community.core.evolution_runs.control.strategy_bots import (
    StrategyBotError,
)
from agentclaw.community.core.evolution_runs.control.strategy_resume import (
    resume_strategy_chat,
)


def ack(**overrides):
    return {
        "resumed": True,
        "runId": "real",
        "startedAt": 100_000,
        "state": "running",
        **overrides,
    }


def event(state="final", text="answer", **overrides):
    return {
        "type": "event",
        "event": "chat",
        "payload": {
            "runId": "real",
            "sessionKey": "isolated",
            "state": state,
            "message": {"content": [{"type": "text", "text": text}]},
            **overrides,
        },
    }


class Stream:
    def __init__(self, *attempts):
        self.attempts = iter(attempts)
        self.sent = []
        self.closed = 0

    @asynccontextmanager
    async def open(self):
        self.frames = iter(next(self.attempts))
        try:
            yield self
        finally:
            self.closed += 1

    async def send(self, frame):
        self.sent.append(json.loads(frame))

    async def recv(self):
        frame = next(self.frames, None)
        if frame is None:
            raise ConnectionError("dropped")
        if frame == "stall":
            await asyncio.sleep(60)
        if isinstance(frame, dict) and frame.get("type") == "res":
            frame = {"id": self.sent[-1]["id"], **frame}
        if isinstance(frame, dict) and "type" not in frame:
            frame = {
                "type": "res",
                "id": self.sent[-1]["id"],
                "ok": True,
                "payload": frame,
            }
        return json.dumps(frame)

    async def resume(self):
        return await resume_strategy_chat("isolated", 100_000, self.open)


@pytest.mark.asyncio
@pytest.mark.parametrize("early", [True, False])
async def test_replay_and_live(early):
    frames = [
        event(text="wrong", runId="other"),
        event(text="wrong", sessionKey="other"),
        event("delta"),
        event(),
    ]
    stream = Stream(frames + [ack(state="final")] if early else [ack()] + frames)
    assert await stream.resume() == "answer"
    assert stream.closed == len(stream.sent) == 1
    assert stream.sent[0]["method"] == "chat.resume"
    assert stream.sent[0]["params"] == {"sessionKey": "isolated"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        ack(startedAt=10),
        ack(startedAt=None),
        ack(runId=""),
        ack(state="aborted"),
        {"resumed": False, "reason": "NO_ACTIVE_RUN"},
        {"resumed": False, "reason": "CACHE_LIMIT"},
    ],
)
async def test_untrusted_or_unavailable_attachment(response):
    stream = Stream([event(), response])
    with pytest.raises(StrategyBotError):
        await stream.resume()
    assert stream.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["aborted", "error"])
async def test_terminal_failure(state):
    with pytest.raises(StrategyBotError):
        await Stream([ack(), event(state)]).resume()


@pytest.mark.asyncio
@pytest.mark.parametrize("same", [True, False])
async def test_disconnect_pins_first_run(monkeypatch, same):
    from agentclaw.community.core.evolution_runs.control import strategy_resume

    monkeypatch.setattr(strategy_resume, "_BACKOFF", 0.001)
    stream = Stream(
        [ack(), event("delta")], [ack(runId="real" if same else "foreign"), event()]
    )
    if same:
        assert await stream.resume() == "answer"
    else:
        with pytest.raises(StrategyBotError):
            await stream.resume()
    assert stream.closed == 2
    assert [r["method"] for r in stream.sent] == ["chat.resume", "chat.resume"]


@pytest.mark.asyncio
async def test_deadline_closes_stalled_stream():
    stream = Stream([ack(), "stall"])
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await stream.resume()
    assert stream.closed == 1


@pytest.mark.asyncio
async def test_resume_cannot_attach_to_a_later_turn(monkeypatch):
    from agentclaw.community.core.evolution_runs.control import strategy_resume

    monkeypatch.setattr(strategy_resume.time, "time", lambda: 120.0)
    with pytest.raises(StrategyBotError, match="mismatch"):
        await Stream([ack(startedAt=140_000), event()]).resume()


@pytest.mark.asyncio
async def test_unknown_refusal_is_sanitized(caplog):
    with pytest.raises(StrategyBotError, match="unavailable"):
        await Stream([{"resumed": False, "reason": "private text"}]).resume()
    assert "private text" not in caplog.text


@pytest.mark.asyncio
async def test_independent_clocks_and_reused_id(monkeypatch):
    from agentclaw.community.core.evolution_runs.control import strategy_resume

    monkeypatch.setattr(strategy_resume.time, "time", lambda: 120.0)
    monkeypatch.setattr(strategy_resume, "_BACKOFF", 0.001)
    assert await Stream([ack(startedAt=126_000), event()]).resume() == "answer"
    changed = Stream([ack(startedAt=126_000)], [ack(startedAt=126_001), event()])
    with pytest.raises(StrategyBotError, match="mismatch"):
        await changed.resume()


@pytest.mark.asyncio
async def test_replay_is_selected_by_confirmed_run():
    stream = Stream([event(), event(text="wrong", runId="other"), ack(state="final")])
    assert await stream.resume() == "answer"
    mixed = Stream([event(runId=str(i)) for i in range(5)])
    with pytest.raises(StrategyBotError, match="mismatch"):
        await mixed.resume()


def history(**fields):
    return {
        "messages": [
            dict(
                {
                    "role": "assistant",
                    "timestamp": 101_000,
                    "stopReason": "stop",
                    "content": [{"type": "text", "text": "reply"}],
                },
                **fields,
            )
        ]
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("early", [True, False])
async def test_empty_final_recovers_only_the_latest_completed_reply(early):
    end = event(message=None)
    frames = [end, ack(state="final")] if early else [ack(), end]
    stream = Stream(frames + [event(text="foreign", runId="other"), history()])
    assert await stream.resume() == "reply"
    assert [m["method"] for m in stream.sent] == ["chat.resume", "chat.history"]
    assert stream.sent[-1]["params"]["sessionKey"] == "isolated"


@pytest.mark.asyncio
async def test_history_cannot_reuse_an_earlier_draft(monkeypatch):
    from agentclaw.community.core.evolution_runs.control import strategy_resume

    monkeypatch.setattr(strategy_resume, "_SETTLE_INTERVAL", 0)
    pending = history()
    pending["messages"].append({"role": "toolResult", "content": "not a decision"})
    stream = Stream(
        [ack(state="final"), pending],
        [ack(), event(text="interim", completed=False), event(text="settled")],
    )
    assert await stream.resume() == "settled"
    assert stream.closed == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"role": "user"},
        {"runId": "wrong"},
        {"timestamp": 20},
        {"timestamp": None},
        {"stopReason": "toolUse"},
        {"stopReason": "error"},
        {"content": []},
        {"content": [{"type": "text", "text": "draft"}, {"type": "toolCall"}]},
    ],
)
async def test_incomplete_history_never_becomes_a_candidate(monkeypatch, fields):
    from agentclaw.community.core.evolution_runs.control import strategy_resume

    monkeypatch.setattr(strategy_resume, "_SETTLE_INTERVAL", 0)
    monkeypatch.setattr(strategy_resume, "_SETTLE_ATTEMPTS", 2)
    stream = Stream(*[[ack(state="final"), history(**fields)] for _ in range(2)])
    with pytest.raises(StrategyBotError, match="strategy_terminal_without_reply"):
        await stream.resume()
    assert stream.closed == 2


@pytest.mark.asyncio
async def test_late_live_reply_wins_while_waiting_for_history():
    stream = Stream([ack(state="final"), event(text="late")])
    assert await stream.resume() == "late"


@pytest.mark.asyncio
async def test_history_rejects_another_session():
    stream = Stream([ack(state="final"), dict(history(), sessionKey="foreign")])
    with pytest.raises(StrategyBotError, match="strategy_history_unavailable"):
        await stream.resume()


@pytest.mark.asyncio
async def test_single_message_history_with_plain_content():
    stream = Stream([ack(state="completed"), history(content="complete")])
    assert await stream.resume() == "complete"
    assert stream.sent[-1]["params"] == {"sessionKey": "isolated", "limit": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["aborted", "error", "cache", "wrong_session", "refused", "stale"]
)
async def test_optional_resume_respects_identity_and_access_checks(monkeypatch, case):
    from agentclaw.community.core.evolution_runs.control import strategy_wakeup as wake

    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    frames = {
        "aborted": [ack(), event("aborted")],
        "error": [ack(), event("error")],
        "cache": [{"resumed": False, "reason": "CACHE_LIMIT"}],
        "wrong_session": [ack(state="final"), dict(history(), sessionKey="foreign")],
        "refused": [{"resumed": False, "reason": "FORBIDDEN"}],
        "stale": [ack(startedAt=10)],
    }
    stream = Stream(frames[case])

    async def send(message, attempt):
        if not attempt:
            return "preserved report"
        return await stream.resume()

    async def probe(since_ms):
        return None, wake.SessionState.IDLE

    exchange = wake.run_prompt(send, probe, "original", 1)
    if case in ("wrong_session", "refused", "stale"):
        with pytest.raises(StrategyBotError):
            await exchange
    else:
        assert await exchange == "preserved report"
    assert stream.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["resume", "history"])
@pytest.mark.parametrize(
    "code",
    [
        "INTERNAL_ERROR",
        "UNAVAILABLE",
        "FORBIDDEN",
        "UNAUTHORIZED",
        "PERMISSION_DENIED",
        "CANCELLED",
    ],
)
async def test_optional_rpc_failure_never_reuses_rejected_data(
    monkeypatch, method, code
):
    from agentclaw.community.core.evolution_runs.control import strategy_wakeup as wake

    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    failure = {
        "type": "res",
        "ok": False,
        "error": {"code": code},
        "payload": {"reason": "UNAVAILABLE", "messages": [{"content": "ignore"}]},
    }
    stream = Stream([ack(state="final"), failure] if method == "history" else [failure])

    async def send(message, attempt):
        return await stream.resume() if attempt else "original report"

    async def probe(since_ms):
        return None, wake.SessionState.IDLE

    exchange = wake.run_prompt(send, probe, "original", 1)
    if code in ("INTERNAL_ERROR", "UNAVAILABLE"):
        assert await exchange == "original report"
    else:
        with pytest.raises(StrategyBotError):
            await exchange
    assert stream.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "UNAVAILABLE", "UNKNOWN_RESTART"])
async def test_missing_or_unknown_reason_cannot_supply_a_reply(monkeypatch, reason):
    from agentclaw.community.core.evolution_runs.control import strategy_wakeup as wake

    monkeypatch.setattr(wake, "IDLE_SECONDS", 0)
    payload = {"resumed": False}
    if reason is not None:
        payload["reason"] = reason

    async def send(message, attempt):
        return await Stream([payload]).resume() if attempt else "original report"

    async def probe(since_ms):
        return None, wake.SessionState.IDLE

    assert await wake.run_prompt(send, probe, "original", 1) == "original report"
    with pytest.raises(StrategyBotError):
        await Stream([payload]).resume()

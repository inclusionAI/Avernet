"""A disconnect after acceptance must never turn into a second chat.send."""

import asyncio
import json
import threading
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.exceptions import ConnectionClosedOK
from websockets.frames import Close

from agentclaw.community.plugins.community.agentswarm.chat import engine_ws
from agentclaw.community.plugins.community.agentswarm.chat.base import (
    ChatRefusedError,
    ChatTimeoutError,
    ChatUnavailableError,
    SessionMode,
)

SESSION = "session:one"
RUN = "server-assigned"
ACK = {"accepted": True, "runId": RUN, "resumeTicket": "dummy"}
RESUMED = {"resumed": True, "runId": RUN, "state": "running"}


def event(state="final", **extra):
    return {
        "type": "event",
        "event": "chat",
        "payload": {
            "runId": RUN,
            "sessionKey": SESSION,
            "state": state,
            "message": {"content": [{"type": "text", "text": "answer"}]},
            **extra,
        },
    }


class Socket:
    def __init__(self, *frames):
        self.frames = iter(frames)
        self.sent = []
        self.closed = False

    async def send(self, data):
        self.sent.append(json.loads(data))

    async def recv(self):
        frame = next(self.frames, None)
        if frame is None:
            raise ConnectionClosedOK(Close(1000, ""), Close(1000, ""), True)
        if frame == "stall":
            await asyncio.sleep(60)
        if isinstance(frame, dict) and frame.get("id") == "denied":
            frame["id"] = self.sent[-1]["id"]
        if isinstance(frame, dict) and "type" not in frame:
            frame = dict(type="res", ok=True, id=self.sent[-1]["id"], payload=frame)
        return json.dumps(frame)

    async def close(self):
        self.closed = True


def transport(first, *others):
    leg = engine_ws.ChatLegMixin()
    leg._engine_endpoint = Mock(return_value=("ws://dummy", "dummy"))
    leg._connect_engine = AsyncMock(return_value=first)
    leg._connect_engine_once = AsyncMock(side_effect=others)
    return leg


def run(leg, **kw):
    args = dict(
        session_key=SESSION, session_mode=SessionMode.CONTINUE, timeout_seconds=2
    )
    return leg.chat("bot", "objective", owner_id="owner", **(args | kw))


@pytest.mark.parametrize("early", [False, True])
def test_resume_running_or_replay_before_ack(early):
    first = Socket(ACK, event("delta"))
    frames = [
        event(runId="foreign"),
        event(sessionKey="other"),
        event("delta"),
        event(),
    ]
    second = (
        Socket(*frames, dict(RESUMED, state="final"))
        if early
        else Socket(RESUMED, *frames)
    )
    leg = transport(first, second)
    assert run(leg) == "answer"
    assert leg._engine_endpoint.call_count == 2
    assert [m["method"] for m in first.sent] == ["chat.send"]
    assert [m["method"] for m in second.sent] == ["chat.resume"]
    assert second.sent[0]["params"] == {"sessionKey": SESSION, "resumeTicket": "dummy"}
    assert first.closed and second.closed


@pytest.mark.parametrize("ack", [{}, {"runId": RUN}, {"resumeTicket": "dummy"}, None])
def test_no_recovery_without_confirmed_identity(ack):
    leg = transport(Socket(ack))
    with pytest.raises(ChatUnavailableError, match="ws closed"):
        run(leg)
    leg._connect_engine_once.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        {"resumed": False, "reason": "CACHE_LIMIT"},
        dict(RESUMED, runId="wrong"),
        {"type": "res", "ok": False, "id": "denied"},
    ],
)
def test_bad_resume_ack_never_accepts_buffered_final(bad):
    second = Socket(event(), bad)
    leg = transport(Socket(ACK), second)
    with pytest.raises(ChatUnavailableError) as err:
        run(leg)
    assert "dummy" not in str(err.value)
    assert second.closed


@pytest.mark.parametrize("state", ["error", "aborted"])
def test_resumed_terminal_errors_propagate(state):
    second = Socket(RESUMED, event(state))
    with pytest.raises(ChatRefusedError):
        run(transport(Socket(ACK), second))
    assert second.closed


def test_disconnect_again_does_not_resend(monkeypatch):
    monkeypatch.setattr(engine_ws, "_RESUME_BACKOFF_SECONDS", 0.001)
    first, lost, last = (
        Socket(ACK),
        Socket(RESUMED, event("delta")),
        Socket(RESUMED, event()),
    )
    leg = transport(first, ConnectionError("unavailable"), lost, last)
    assert run(leg) == "answer"
    assert [m["method"] for ws in (first, lost, last) for m in ws.sent] == [
        "chat.send",
        "chat.resume",
        "chat.resume",
    ]
    assert first.closed and lost.closed and last.closed


def test_reconnect_is_deadline_bounded():
    second = Socket("stall")
    with pytest.raises(ChatTimeoutError):
        run(transport(Socket(ACK), second), timeout_seconds=0.1)
    assert second.closed


def test_cancellation_interrupts_reconnect(monkeypatch):
    monkeypatch.setattr(engine_ws, "_RECV_SLICE_SECONDS", 0.01)
    cancel = threading.Event()
    leg = transport(Socket(ACK))

    async def dial(*args):
        cancel.set()
        await asyncio.sleep(60)

    leg._connect_engine_once.side_effect = dial
    assert run(leg, cancel_event=cancel) == ""
    leg._connect_engine_once.assert_awaited_once()


def test_named_continuation_only():
    leg = transport(Socket(ACK))
    with pytest.raises(ChatUnavailableError, match="ws closed"):
        run(leg, session_key=None)
    leg._connect_engine_once.assert_not_called()
    leg = transport(Socket(ACK))
    leg._reset_session = AsyncMock()
    with pytest.raises(ChatUnavailableError, match="ws closed"):
        run(leg, session_mode=SessionMode.FRESH)
    leg._connect_engine_once.assert_not_called()


def test_failed_ack_does_not_disclose_ticket():
    with pytest.raises(ChatRefusedError) as err:
        run(transport(Socket(dict(ACK, accepted=False))))
    assert "dummy" not in str(err.value)


def test_terminal_resume_ack_without_replay():
    with pytest.raises(ChatRefusedError, match="aborted"):
        run(transport(Socket(ACK), Socket(dict(RESUMED, state="aborted"))))


def test_transient_endpoint_lookup_can_recover(monkeypatch):
    monkeypatch.setattr(engine_ws, "_RESUME_BACKOFF_SECONDS", 0.001)
    leg = transport(Socket(ACK), Socket([], RESUMED, event()))
    unavailable = ChatUnavailableError("lookup failed")
    unavailable.__cause__ = ConnectionError()
    leg._engine_endpoint.side_effect = [
        ("ws://initial", "dummy"),
        unavailable,
        ("ws://fresh", "dummy"),
    ]
    assert run(leg) == "answer"
    leg._connect_engine_once.assert_awaited_once_with("ws://fresh", "dummy")


def test_cancel_before_reconnect():
    cancel = threading.Event()
    first = Socket(ACK)
    recv = first.recv

    async def cancelling_recv():
        try:
            return await recv()
        except ConnectionClosedOK:
            cancel.set()
            raise

    first.recv = cancelling_recv
    leg = transport(first)
    assert run(leg, cancel_event=cancel) == ""
    leg._connect_engine_once.assert_not_called()

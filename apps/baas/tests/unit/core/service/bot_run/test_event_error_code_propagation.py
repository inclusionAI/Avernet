"""Regression tests: terminal error codes land only through the ACK-provenance
chain, decided at a point where the decision can still change the outcome.

The chat/agent/error terminal error branches used to drop the engine
``errorCode`` entirely, so genuine engine failures could persist
``baas_bot_run.error_code`` as NULL. The restored chain is fail-closed and
matches the WS provenance contract pinned by the polling suite
(``tests/unit/adapters/web/open_api/test_message_ws_polling.py``):

- a frame whose ``event_matches_ack`` ownership proof already holds at
  delivery attaches its code immediately (owner route);
- a frame that arrives before its session's ACK settles is delivered with the
  code deferred, and ``resolve_terminal_failure`` attaches it once the ACK
  lands and proves ownership;
- a frame whose session's ACK has already settled without proving ownership
  (settled-unproven) gets its code withheld for good: re-running the same pure
  predicate at resolve time on identical inputs cannot change the outcome, and
  a pending frame would otherwise only match a *later* attempt's ACK;
- a frame ambiguously claimed by more than one session's ACK keeps the code
  off every claim, both at delivery and at resolve time.

The end-to-end cases below drive the real loopback WS transport (connect /
chat.send res / event ordering exercised through ``BotWebSocketClient``), so
the res-pop + ``ws_ack`` settlement and the ``awaiting_ack`` wrapping behave
exactly as in production. Production-NULL remediation for frames that engines
cannot prove (missing runId, unrecognized ACK contract, cross-connection
delivery) requires an engine-side contract fix; the withheld-code warning
logged by the routing layer is the diagnostic entry point.
"""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from websockets.asyncio.server import serve

from secbaas.community.bootstrap._chat_transport import build_chat_transport
from secbaas.community.core.service.bot_run._async_chat_client import AsyncChatClient
from secbaas.community.core.service.bot_run._async_chat_events import AsyncChatEvents
from secbaas.community.core.service.bot_run._chat_failure import ChatFailure
from secbaas.community.core.service.bot_run._run_outcome import (
    resolve_terminal_failure,
)
from secbaas.community.core.service.bot_run._session_state import SessionState
from secbaas.community.core.service.bot_run._ws_failure import WsFrame

_ENGINE_ERROR_CODE = "CHAT_EXECUTION_FAILED"
_ENGINE_ERROR_MESSAGE = "当前会话执行失败，请稍后重试。"


def _make_transport(port: int):
    return build_chat_transport(
        uri=f"ws://127.0.0.1:{port}",
        mode="off",
        headers=None,
        ignore_case=False,
        proxypass_token_minter=None,
    )


async def _echo_error_peer(ws, ordering: str, ack_kind: str, event_kind: str):
    """Engine peer: one chat.send round-trip, then a terminal error event.

    ``ordering`` picks the frame order actually producible on the wire:
    ``ack-first`` (ACK settles before the terminal event, the production
    order) or ``event-first`` (the terminal event races ahead of the ACK).
    """
    hello = json.loads(await ws.recv())
    assert hello["method"] == "connect"
    await ws.send(json.dumps({"type": "res", "id": hello["id"], "ok": True}))
    request = json.loads(await ws.recv())
    assert request["method"] == "chat.send"
    request_id = request["id"]
    session = request["params"]["sessionKey"]
    ack = {
        "type": "res",
        "id": request_id,
        "ok": True,
        "payload": (
            {"accepted": True}
            if ack_kind == "teclaw"
            else {"status": "started", "runId": "this-run"}
        ),
    }
    event_payload = {
        "sessionKey": session,
        "runId": "engine-run" if event_kind == "unproven-run" else "this-run",
        "state": "error",
        "errorCode": _ENGINE_ERROR_CODE,
        "errorMessage": _ENGINE_ERROR_MESSAGE,
    }
    if event_kind == "missing-code":
        del event_payload["errorCode"]
    event = {
        "type": "event",
        "event": "chat",
        "payload": event_payload,
    }
    if ordering == "event-first":
        await ws.send(json.dumps(event))
        await ws.send(json.dumps(ack))
    else:
        await ws.send(json.dumps(ack))
        await ws.send(json.dumps(event))
    await ws.wait_closed()


async def _collect_result(protocol: dict) -> "object":
    session_key = f"session-{uuid4().hex}"

    async def peer(ws):
        await _echo_error_peer(
            ws, protocol["ordering"], protocol["ack_kind"], protocol["event_kind"]
        )

    async with serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = AsyncChatClient(transport=_make_transport(port))
        await client.connect()
        try:
            return await client.send_message(
                "hello", session_key=session_key, timeout=5.0
            )
        finally:
            await client.close()


async def _collect_stream_chunks(protocol: dict) -> list:
    session_key = f"session-{uuid4().hex}"

    async def peer(ws):
        await _echo_error_peer(
            ws, protocol["ordering"], protocol["ack_kind"], protocol["event_kind"]
        )

    async with serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = AsyncChatClient(transport=_make_transport(port))
        await client.connect()
        try:
            return [
                chunk
                async for chunk in client.send_message_stream(
                    "hello", session_key=session_key, timeout=5.0
                )
            ]
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("protocol", "expected_code"),
    [
        # Settled ACK proves the frame: code attaches at delivery (owner route).
        (
            {"ordering": "ack-first", "ack_kind": "openclaw", "event_kind": "proven"},
            _ENGINE_ERROR_CODE,
        ),
        # Early frame, provable once the ACK settles: pending -> resolve.
        (
            {
                "ordering": "event-first",
                "ack_kind": "openclaw",
                "event_kind": "proven",
            },
            _ENGINE_ERROR_CODE,
        ),
        # TeClaw ACK contract (accepted, no runId coupling): proven at delivery.
        (
            {"ordering": "ack-first", "ack_kind": "teclaw", "event_kind": "proven"},
            _ENGINE_ERROR_CODE,
        ),
        (
            {
                "ordering": "event-first",
                "ack_kind": "teclaw",
                "event_kind": "proven",
            },
            _ENGINE_ERROR_CODE,
        ),
        # Settled-but-unproven frame (engine event runId does not match the
        # started ACK's runId): the code is decided withheld, never parked on
        # a pending frame that re-runs the identical predicate at resolve.
        (
            {
                "ordering": "ack-first",
                "ack_kind": "openclaw",
                "event_kind": "unproven-run",
            },
            None,
        ),
        # Proven frame but no code in the payload: nothing to attach.
        (
            {
                "ordering": "ack-first",
                "ack_kind": "openclaw",
                "event_kind": "missing-code",
            },
            None,
        ),
    ],
)
async def test_terminal_event_code_decision_over_real_transport(
    protocol, expected_code
):
    result = await _collect_result(protocol)
    assert result.failure is not None
    assert result.failure.category == "error"
    assert result.failure.error_code == expected_code
    # The engine message always classifies the failure textually, with or
    # without an attached code.
    assert _ENGINE_ERROR_MESSAGE in result.failure.message


@pytest.mark.asyncio
async def test_stream_path_attaches_resolved_code_for_early_frame():
    """Streaming: an early provable frame resolves with its code on the wire."""
    chunks = await _collect_stream_chunks(
        {"ordering": "event-first", "ack_kind": "openclaw", "event_kind": "proven"}
    )
    error_chunks = [c for c in chunks if c.type == "error"]
    assert error_chunks, "expected a terminal error chunk"
    assert error_chunks[-1].metadata.get("error_code") == _ENGINE_ERROR_CODE


@pytest.mark.asyncio
async def test_stream_path_withholds_code_for_settled_unproven_frame():
    """Streaming: a settled-but-unproven frame keeps its code off the wire."""
    chunks = await _collect_stream_chunks(
        {
            "ordering": "ack-first",
            "ack_kind": "openclaw",
            "event_kind": "unproven-run",
        }
    )
    error_chunks = [c for c in chunks if c.type == "error"]
    assert error_chunks, "expected a terminal error chunk"
    stream_metadata = error_chunks[-1].metadata or {}
    assert not stream_metadata.get("error_code")


# ---------------------------------------------------------------------------
# Routing / resolution internals, pinned directly (corner orderings that the
# single-session real-transport harness above cannot produce wire-side).
# ---------------------------------------------------------------------------


def _route_shim(sessions: dict):
    shim = SimpleNamespace(_sessions=sessions, _deliver_ws_error=None)
    shim._deliver_ws_error = AsyncChatEvents._deliver_ws_error.__get__(shim)
    return shim


def _ack(connection, *, run_id="this-run", canonical=None, accepted=False):
    payload = {"accepted": True} if accepted else {"status": "started", "runId": run_id}
    if canonical is not None:
        payload["sessionKey"] = canonical
    return WsFrame({"ok": True, "payload": payload}, connection)


def _error_frame(connection, session_key, *, run_id="engine-run", awaiting=()):
    return WsFrame(
        {
            "sessionKey": session_key,
            "runId": run_id,
            "state": "error",
            "errorCode": _ENGINE_ERROR_CODE,
            "errorMessage": _ENGINE_ERROR_MESSAGE,
        },
        connection,
        awaiting_ack=awaiting,
    )


def _route(sessions, frame, legacy):
    return AsyncChatEvents._route_ws_error(_route_shim(sessions), frame, "chat", legacy)


def test_route_withholds_code_when_settled_ack_unproven():
    connection = object()
    state = SessionState()
    state.ws_ack = _ack(connection, run_id="this-run")
    # Settled ACK (send no longer awaiting) whose runId does not match the
    # event frame: unproven on identical inputs at delivery and at resolve.
    frame = _error_frame(connection, "s1", run_id="engine-run", awaiting=())
    sessions = {"s1": state}

    assert _route(sessions, frame, ("s1", state)) is True
    assert state.terminal_failure is not None
    # Decided now: no pending frame, no re-verification against a later ACK.
    assert state.pending_failure_frame is None
    assert state.terminal_failure.error_code is None
    assert _ENGINE_ERROR_CODE in state.terminal_failure.message


def test_route_defers_code_for_frame_awaiting_its_ack():
    connection = object()
    state = SessionState()
    frame = _error_frame(connection, "s1", awaiting=("s1",))
    sessions = {"s1": state}

    assert _route(sessions, frame, ("s1", state)) is True
    assert state.terminal_failure is not None
    assert state.terminal_failure.error_code is None
    assert state.pending_failure_frame is frame


def test_route_attaches_code_when_ack_proves_frame():
    connection = object()
    state = SessionState()
    state.ws_ack = _ack(connection, run_id="engine-run")
    frame = _error_frame(connection, "s1", run_id="engine-run", awaiting=())
    sessions = {"s1": state}

    assert _route(sessions, frame, ("s1", state)) is True
    assert state.terminal_failure is not None
    assert state.terminal_failure.error_code == _ENGINE_ERROR_CODE
    assert state.pending_failure_frame is None


def test_route_withholds_code_for_ambiguous_dual_claim():
    connection = object()
    first, second = SessionState(), SessionState()
    first.ws_ack = _ack(connection, canonical="shared-event-key")
    second.ws_ack = _ack(connection, canonical="shared-event-key")
    frame = _error_frame(connection, "shared-event-key", awaiting=())
    sessions = {"first": first, "second": second}

    # The legacy/fuzzy route finds one state; two settled ACKs both claim the
    # frame, so the code must stay off even that single matched claim.
    assert _route(sessions, frame, ("first", first)) is True
    assert first.terminal_failure is not None
    assert first.terminal_failure.error_code is None
    assert first.pending_failure_frame is None
    assert second.terminal_failure is None


def test_resolve_withholds_pending_code_when_frame_is_contended():
    connection = object()
    state = SessionState()
    state.ws_ack = _ack(connection, run_id="engine-run")
    frame = _error_frame(connection, "s1", run_id="engine-run", awaiting=("s1",))
    state.terminal_failure = ChatFailure.from_error(
        _ENGINE_ERROR_MESSAGE, source="chat"
    )
    state.pending_failure_frame = frame

    resolved = resolve_terminal_failure(state, "s1", contending_claims=1)
    assert resolved is not None
    assert resolved.error_code is None

    # Without contention the same pending frame proves and attaches the code.
    other = SessionState()
    other.terminal_failure = ChatFailure.from_error(
        _ENGINE_ERROR_MESSAGE, source="chat"
    )
    other.pending_failure_frame = frame
    other.ws_ack = _ack(connection, run_id="engine-run")
    resolved = resolve_terminal_failure(other, "s1", contending_claims=0)
    assert resolved.error_code == _ENGINE_ERROR_CODE

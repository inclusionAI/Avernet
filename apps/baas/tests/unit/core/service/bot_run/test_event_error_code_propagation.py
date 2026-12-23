"""Regression tests: engine terminal error codes propagate only through the
ACK-validated pending-failure chain.

The chat/agent/error terminal error branches shared one helper that only
prefixed the message with the engine ``errorCode`` and dropped it as a
verified ``ChatFailure.error_code``, so genuine engine failures could persist
``baas_bot_run.error_code`` as NULL. The restored chain is fail-closed and
matches the WS provenance contract pinned by the polling suite
(``tests/unit/adapters/web/open_api/test_message_ws_polling.py``): a
delivered frame may attach its code only once ``event_matches_ack`` proves
ownership against this session's ACK, either at delivery (owner route) or at
``resolve_terminal_failure`` time. An unproven delivery keeps
``error_code`` NULL — its code stays a raw message prefix only.
"""

import pytest

from secbaas.community.core.service.bot_run._async_chat_events import AsyncChatEvents
from secbaas.community.core.service.bot_run._ws_failure import WsFrame
from tests.utils.chat_transport import make_chat_client

from ._async_chat_test_support import (
    mock_bot_ws as mock_bot_ws,
)
from ._async_chat_test_support import (
    mock_bot_ws_instance as mock_bot_ws_instance,
)

_ENGINE_ERROR_CODE = "CHAT_EXECUTION_FAILED"
_ENGINE_RUN_ID = "engine-run-1"


def _error_event_frame(session_key: str, *, run_id: str = _ENGINE_RUN_ID) -> WsFrame:
    """A terminal chat/agent/error frame carrying a classifiable engine code."""
    return WsFrame(
        {
            "sessionKey": session_key,
            "runId": run_id,
            "state": "error",
            "errorCode": _ENGINE_ERROR_CODE,
            "errorMessage": "current chat execution failed",
        },
        object(),  # a live connection epoch shared with the ACK below
    )


def _started_ack_frame(frame: WsFrame, *, run_id: str = _ENGINE_RUN_ID) -> WsFrame:
    """An OpenClaw-style ``chat.send`` ACK settled on the same connection."""
    return WsFrame(
        {
            "type": "res",
            "id": "req-1",
            "ok": True,
            "payload": {"status": "started", "runId": run_id},
        },
        frame.connection,
    )


class _FakeBotRunRepo:
    """Records update_* calls; only external I/O is faked here."""

    def __init__(self) -> None:
        self.error_calls: list[tuple[str, str, str | None]] = []
        self.rate_limit_calls: list[tuple[str, str, str | None]] = []
        self.aborted_calls: list[tuple[str, str]] = []

    def update_error(self, run_id, error, error_code=None):
        self.error_calls.append((run_id, error, error_code))

    def update_rate_limit(self, run_id, error, error_code=None):
        self.rate_limit_calls.append((run_id, error, error_code))

    def update_aborted(self, run_id, error):
        self.aborted_calls.append((run_id, error))

    def update_result(self, run_id, content_long, extra=None):
        raise AssertionError("unexpected successful update_result")


def _delivery_firer(client, handler_name, *, ack_before=False):
    """Fire a terminal WsFrame through the real dispatch during chat_send.

    ``ack_before`` settles a proven ACK first (delivery-time proof through the
    owner route). Otherwise the frame is delivered while no ACK is provable
    yet (an ``awaiting_ack``-missed fallthrough) and the ACK settles only
    after delivery, exercising the pending-failure resolution path.
    """

    async def _fire(*args, **kwargs):
        sk = kwargs.get("session_key")
        state = client._sessions.get(sk)
        if state is not None:
            frame = _error_event_frame(sk)
            if ack_before:
                client._on_ws_send_ack(sk, _started_ack_frame(frame))
            getattr(client, handler_name)(frame)
            if not ack_before:
                client._on_ws_send_ack(sk, _started_ack_frame(frame))
        return {"ok": True}

    return _fire


class TestEventErrorCodePropagation:
    """Engine error terminal events keep their code through the validated chain."""

    def _connected_client(self, mock_bot_ws_instance):
        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        return make_chat_client(uri="ws://host/ws")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("handler_name", "source"),
        [("_on_chat", "chat"), ("_on_agent", "agent"), ("_on_error", "error")],
    )
    async def test_proven_frame_carries_engine_error_code(
        self, mock_bot_ws, mock_bot_ws_instance, handler_name, source
    ):
        """A frame proven against the settled ACK propagates its code."""
        client = self._connected_client(mock_bot_ws_instance)
        # Bind to the production mixin handler under fix, not a test stub.
        assert getattr(type(client), handler_name) is getattr(
            AsyncChatEvents, handler_name
        )
        await client.connect()

        mock_bot_ws_instance.chat_send.side_effect = _delivery_firer(
            client, handler_name, ack_before=True
        )

        result = await client.send_message("Hi", session_key="sk-err")
        assert result.failure is not None
        assert result.failure.error_code == _ENGINE_ERROR_CODE
        # The message keeps its semantics: source="error" never gets a code prefix.
        if source == "error":
            assert not result.failure.message.startswith(_ENGINE_ERROR_CODE)
        else:
            assert result.failure.message.startswith(f"{_ENGINE_ERROR_CODE} - ")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("handler_name", "source"),
        [("_on_chat", "chat"), ("_on_agent", "agent"), ("_on_error", "error")],
    )
    async def test_frame_delivered_before_ack_recovers_code_at_resolve(
        self, mock_bot_ws, mock_bot_ws_instance, handler_name, source
    ):
        """An owning frame delivered before its ACK settles recovers the code.

        The engine may emit the terminal error while the request ACK is still
        in flight and the frame does not reach the owner route. Once the ACK
        settles and proves ownership, the pending failure frame resolves with
        the engine code instead of persisting NULL.
        """
        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()

        mock_bot_ws_instance.chat_send.side_effect = _delivery_firer(
            client, handler_name, ack_before=False
        )

        result = await client.send_message("Hi", session_key="sk-err")
        assert result.failure is not None
        assert result.failure.error_code == _ENGINE_ERROR_CODE

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("handler_name", "source"),
        [("_on_chat", "chat"), ("_on_agent", "agent"), ("_on_error", "error")],
    )
    async def test_unproven_frame_keeps_error_code_none(
        self, mock_bot_ws, mock_bot_ws_instance, handler_name, source
    ):
        """No proven ACK ever: the code must stay NULL (COSEC fail-closed)."""

        async def _fire(*args, **kwargs):
            sk = kwargs.get("session_key")
            state = client._sessions.get(sk)
            if state is not None:
                getattr(client, handler_name)(_error_event_frame(sk))
            return {"ok": True}

        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()
        mock_bot_ws_instance.chat_send.side_effect = _fire

        result = await client.send_message("Hi", session_key="sk-err")
        assert result.failure is not None
        assert result.failure.error_code is None
        if source == "error":
            assert result.failure.message == "current chat execution failed"
        else:
            assert result.failure.message.startswith(f"{_ENGINE_ERROR_CODE} - ")

    @pytest.mark.asyncio
    async def test_stale_run_frame_keeps_error_code_none(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """A session-matching frame from another run is never proof for the code.

        Mirrors the polling suite's late-old-run guard at the handler chain: the
        ACK proves this attempt's run, an older run's event does not attach.
        """
        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()

        async def _fire(*args, **kwargs):
            sk = kwargs.get("session_key")
            state = client._sessions.get(sk)
            if state is not None:
                frame = _error_event_frame(sk, run_id="previous-run")
                client._on_ws_send_ack(sk, _started_ack_frame(frame))
                client._on_chat(frame)
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = _fire
        result = await client.send_message("Hi", session_key="sk-err")
        assert result.failure is not None
        assert result.failure.error_code is None
        assert result.failure.message.startswith(f"{_ENGINE_ERROR_CODE} - ")

    @pytest.mark.asyncio
    async def test_chat_error_event_without_error_code_keeps_none(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """No errorCode on the event keeps the prior behavior: error_code=None."""

        async def _fire(*args, **kwargs):
            sk = kwargs.get("session_key")
            state = client._sessions.get(sk)
            if state is not None:
                client._on_chat(
                    {
                        "sessionKey": sk,
                        "state": "error",
                        "errorMessage": "boom without a code",
                    }
                )
            return {"ok": True}

        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()
        mock_bot_ws_instance.chat_send.side_effect = _fire

        result = await client.send_message("Hi", session_key="sk-err")
        assert result is not None
        assert result.failure is not None
        assert result.failure.error_code is None
        assert result.failure.message == "boom without a code"

    @pytest.mark.asyncio
    async def test_non_streaming_failure_persists_error_code(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """translate_chat_failure + record_run_failure persist the proven code."""
        from secbaas.community.core.service.bot_run._chat_errors import (
            translate_chat_failure,
        )
        from secbaas.community.core.service.bot_run._run_outcome import (
            record_run_failure,
        )

        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()
        mock_bot_ws_instance.chat_send.side_effect = _delivery_firer(
            client, "_on_chat", ack_before=False
        )

        result = await client.send_message("Hi", session_key="sk-err")
        assert result.failure is not None
        assert result.failure.error_code == _ENGINE_ERROR_CODE
        exc = translate_chat_failure(result.failure, session_id="sk-err")
        assert getattr(exc, "chat_error_code", None) == _ENGINE_ERROR_CODE

        repo = _FakeBotRunRepo()
        record_run_failure(repo, "run-1", exc)
        assert repo.error_calls == [("run-1", str(exc), _ENGINE_ERROR_CODE)]
        assert repo.rate_limit_calls == []
        assert repo.aborted_calls == []

    @pytest.mark.asyncio
    async def test_stream_error_chunk_metadata_carries_error_code(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """Streaming error chunks keep error_code metadata and persist it."""
        from secbaas.community.core.service.bot_run._run_outcome import (
            StreamRunOutcomeTracker,
        )

        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()
        mock_bot_ws_instance.chat_send.side_effect = _delivery_firer(
            client, "_on_chat", ack_before=False
        )

        chunks = []
        async for chunk in client.send_message_stream("Hi", session_key="sk-err"):
            chunks.append(chunk)

        error_chunk = next(c for c in chunks if c.type == "error")
        assert (error_chunk.metadata or {}).get("error_code") == _ENGINE_ERROR_CODE

        tracker = StreamRunOutcomeTracker()
        for chunk in chunks:
            tracker.observe(chunk)
        repo = _FakeBotRunRepo()
        tracker.finalize(repo, "run-1", extra=None)
        assert repo.error_calls
        assert repo.error_calls[0][2] == _ENGINE_ERROR_CODE

"""Regression tests: engine terminal error events must propagate their errorCode.

The chat/agent/error terminal error event branches shared one helper that only
prefixed the message with the engine ``errorCode`` and dropped it as a verified
``ChatFailure.error_code``. Failures then persisted ``baas_bot_run.error_code``
as NULL even though the engine reported a classifiable code (for example
``CHAT_EXECUTION_FAILED``), leaving online failures unclassifiable.
"""

import pytest

from secbaas.community.core.service.bot_run._async_chat_events import AsyncChatEvents
from tests.utils.chat_transport import make_chat_client

from ._async_chat_test_support import (
    mock_bot_ws as mock_bot_ws,
)
from ._async_chat_test_support import (
    mock_bot_ws_instance as mock_bot_ws_instance,
)

_ENGINE_ERROR_CODE = "CHAT_EXECUTION_FAILED"


def _engine_error_payload(session_key: str, source: str) -> dict:
    payload = {
        "sessionKey": session_key,
        "state": "error",
        "errorCode": _ENGINE_ERROR_CODE,
        "errorMessage": "current chat execution failed",
    }
    return payload


def _make_event_firer(client, handler_name: str, payload_factory):
    async def _fire(*args, **kwargs):
        sk = kwargs["session_key"]
        state = client._sessions.get(sk)
        if state:
            getattr(client, handler_name)(payload_factory(sk))
        return {"ok": True}

    return _fire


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


class TestEventErrorCodePropagation:
    """engine error terminal events keep their errorCode through ChatFailure."""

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
    async def test_error_event_failure_carries_engine_error_code(
        self, mock_bot_ws, mock_bot_ws_instance, handler_name, source
    ):
        """chat/agent/error error terminal events must set ChatFailure.error_code."""
        client = self._connected_client(mock_bot_ws_instance)
        # Bind to the production mixin handler under fix, not a test stub.
        assert getattr(type(client), handler_name) is getattr(
            AsyncChatEvents, handler_name
        )
        await client.connect()

        mock_bot_ws_instance.chat_send.side_effect = _make_event_firer(
            client, handler_name, lambda sk: _engine_error_payload(sk, source)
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
    async def test_chat_error_event_without_error_code_keeps_none(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """No errorCode on the event keeps the prior behavior: error_code=None."""

        async def _fire(*args, **kwargs):
            sk = kwargs["session_key"]
            state = client._sessions.get(sk)
            if state:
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
        assert result.failure is not None
        assert result.failure.error_code is None
        assert result.failure.message == "boom without a code"

    @pytest.mark.asyncio
    async def test_non_streaming_failure_persists_error_code(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """translate_chat_failure + record_run_failure persist the engine code."""
        from secbaas.community.core.service.bot_run._chat_errors import (
            translate_chat_failure,
        )
        from secbaas.community.core.service.bot_run._run_outcome import (
            record_run_failure,
        )

        client = self._connected_client(mock_bot_ws_instance)
        await client.connect()
        mock_bot_ws_instance.chat_send.side_effect = _make_event_firer(
            client, "_on_chat", lambda sk: _engine_error_payload(sk, "chat")
        )

        result = await client.send_message("Hi", session_key="sk-err")
        assert result.failure is not None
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
        mock_bot_ws_instance.chat_send.side_effect = _make_event_firer(
            client, "_on_chat", lambda sk: _engine_error_payload(sk, "chat")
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

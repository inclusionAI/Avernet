"""WS transport disconnect terminal-failure classification tests.

Transport-level disconnects (WS recv-loop close, a2a fallback leg loss) must
carry BOT_SESSION_CONNECTION_LOST through ChatFailure → BotChatExecutionError
→ baas_bot_run error_code so availability failures stay distinguishable from
engine business errors, while message text, HTTP contract, engine-error
semantics, rate-limit/aborted classification and the public SSE frame face
all stay unchanged.
"""

import asyncio

import pytest

from secbaas.community.api.bot_runtime import BotChatExecutionError
from secbaas.community.core.service.bot_run._chat_errors import (
    exception_ws_error_code,
    translate_chat_failure,
)
from secbaas.community.core.service.bot_run._chat_failure import (
    BOT_RUN_ABORTED_ERROR_CODE,
    BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
    ChatFailure,
)
from secbaas.community.core.service.bot_run._run_outcome import (
    StreamRunOutcomeTracker,
    failure_from_exception,
    record_run_failure,
)
from secbaas.community.core.service.sse._default_converter import (
    DefaultStreamConverter,
)
from tests.utils.chat_transport import make_chat_client

from ._async_chat_test_support import (
    _TEST_SESSION_KEY,
    _setup_session_state,
)
from ._async_chat_test_support import (
    mock_bot_ws as mock_bot_ws,
)


class _FakeRunRepo:
    def __init__(self):
        self.error_updates = []

    def update_error(self, run_id, error, error_code=None):
        self.error_updates.append((run_id, error, error_code))


class TestDisconnectClassification:
    def test_on_disconnect_failure_carries_connection_lost_code(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()

        detail = "ConnectionClosedError: received 1011 (internal error)"
        client._on_disconnect("disconnect", {"error": detail})

        failure = state.terminal_failure
        assert failure is not None
        assert failure.source == "disconnect"
        # Machine-readable code attributes the availability failure.
        assert failure.error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE
        # Message text (HTTP-facing, persisted msg) stays byte-identical.
        assert failure.message == f"connection lost ({detail})"
        chunk = state.stream_queue.get_nowait()
        assert chunk.type == "error"
        assert chunk.content == f"connection lost ({detail})"

    def test_on_disconnect_without_detail_keeps_plain_code(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_disconnect("disconnect", {"reason": "closed"})

        assert (
            state.terminal_failure.error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE
        )
        assert state.terminal_failure.message == "connection lost"

    def test_fallback_disconnect_sessions_failed_share_code(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_transport_sessions_failed(
            (_TEST_SESSION_KEY,),
            "fallback connection lost; run outcome unknown",
            "fallback_disconnect",
        )

        failure = state.terminal_failure
        assert failure is not None
        assert failure.source == "fallback_disconnect"
        assert failure.error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE
        assert failure.message == "fallback connection lost; run outcome unknown"


class TestFromErrorTransportDerivation:
    """``from_error`` derives ``error_code`` from the transport map unless given explicitly."""

    def test_omitted_code_derives_connection_lost_for_disconnect(self):
        failure = ChatFailure.from_error("connection lost", source="disconnect")
        assert failure.source == "disconnect"
        assert failure.error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE

    def test_omitted_code_derives_connection_lost_for_fallback_disconnect(self):
        failure = ChatFailure.from_error(
            "fallback connection lost", source="fallback_disconnect"
        )
        assert failure.error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE

    def test_omitted_code_stays_none_for_engine_sources(self):
        # Negative counterexample: engine sources are not in the transport
        # map, so omitted keeps the COSEC attribution-stripping semantics.
        for source in ("chat", "agent", "error"):
            failure = ChatFailure.from_error("engine failure", source=source)
            assert failure.error_code is None

    def test_explicit_none_withholds_code_even_for_transport_source(self):
        # Load-bearing negative: pending/withheld WS frames pass None
        # explicitly; it must never be revived by the transport map.
        failure = ChatFailure.from_error(
            "connection lost", source="disconnect", error_code=None
        )
        assert failure.error_code is None

    def test_explicit_code_wins_over_source_map(self):
        failure = ChatFailure.from_error(
            "connection lost", source="disconnect", error_code="OTHER"
        )
        assert failure.error_code == "OTHER"


class TestEngineErrorsStayUnattributed:
    @pytest.mark.asyncio
    async def test_engine_chat_error_code_never_in_failure_error_code(
        self, mock_bot_ws
    ):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "error",
                "errorMessage": "LLM is trying to invoke a non-exist tool",
                "errorCode": "X_CODE",
            }
        )
        await asyncio.sleep(0)

        failure = state.terminal_failure
        assert failure is not None
        # Negative counterexample: payload errorCode only prefixes the
        # message, never the persisted error_code field.
        assert failure.error_code is None
        assert failure.message.startswith("X_CODE - ")

    @pytest.mark.asyncio
    async def test_engine_chat_error_without_code_stays_none(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "error",
                "errorMessage": "LLM is trying to invoke a non-exist tool",
            }
        )
        await asyncio.sleep(0)

        failure = state.terminal_failure
        assert failure is not None
        assert failure.error_code is None

    @pytest.mark.asyncio
    async def test_engine_rate_limit_classification_unchanged(self, mock_bot_ws):
        from secbaas.community.core.service.bot_run._chat_failure import (
            LLM_RATE_LIMIT_ERROR_CODE,
        )

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "rate_limit",
                "errorMessage": "rate limited",
                "errorCode": LLM_RATE_LIMIT_ERROR_CODE,
            }
        )
        await asyncio.sleep(0)

        failure = state.terminal_failure
        assert failure is not None
        assert failure.is_rate_limit
        assert failure.error_code == LLM_RATE_LIMIT_ERROR_CODE

    def test_connection_lost_code_is_not_upgraded_to_rate_limit(self):
        failure = ChatFailure.from_error(
            "connection lost",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        )
        assert failure.category == "error"
        assert failure.is_rate_limit is False
        assert failure.is_aborted is False

    @pytest.mark.asyncio
    async def test_engine_agent_error_source_keeps_none(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_agent(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "stream": "event",
                "state": "error",
                "errorMessage": "engine tool failure",
                "errorCode": "AGENT_X",
            }
        )
        await asyncio.sleep(0)

        failure = state.terminal_failure
        assert failure is not None
        assert failure.source == "agent"
        assert failure.error_code is None
        assert failure.message.startswith("AGENT_X - ")

    @pytest.mark.asyncio
    async def test_engine_error_event_source_keeps_none(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_error(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "error",
                "errorMessage": "engine error event",
            }
        )
        await asyncio.sleep(0)

        failure = state.terminal_failure
        assert failure is not None
        assert failure.source == "error"
        assert failure.error_code is None


class TestServiceBoundaryChain:
    def test_translate_chat_failure_propagates_code_and_source(self):
        failure = ChatFailure.from_error(
            "connection lost (received 1011 (internal error))",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        )
        err = translate_chat_failure(failure, session_id="s1")
        assert isinstance(err, BotChatExecutionError)
        assert err.chat_error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE
        assert err.source == "disconnect"
        # Class-level HTTP contract untouched (BotServiceError default).
        assert err.error_code == "BOT_SERVICE_ERROR"

    def test_exception_ws_error_code_resolves_disconnect_exception(self):
        failure = ChatFailure.from_error(
            "connection lost",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        )
        err = translate_chat_failure(failure, session_id="s1")
        assert exception_ws_error_code(err) == BOT_SESSION_CONNECTION_LOST_ERROR_CODE

    def test_record_run_failure_persists_code(self):
        repo = _FakeRunRepo()
        failure = ChatFailure.from_error(
            "connection lost (received 1011 (internal error))",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        )
        err = translate_chat_failure(failure, session_id="s1")
        record_run_failure(repo, "run-1", err)
        assert repo.error_updates == [
            (
                "run-1",
                "Failed to send message: session ended with error state: session_key=s1, "
                "error=connection lost (received 1011 (internal error))",
                BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
            )
        ]

    def test_aborted_exception_still_resolves_aborted_code(self):
        failure = ChatFailure(
            category="aborted",
            message="aborted by caller",
            error_code=BOT_RUN_ABORTED_ERROR_CODE,
        )
        assert (
            exception_ws_error_code(translate_chat_failure(failure, session_id="s"))
            == BOT_RUN_ABORTED_ERROR_CODE
        )


class TestStreamingChain:
    def test_stream_tracker_restores_code_from_error_chunk(self):
        chunk = ChatFailure.from_error(
            "connection lost (received 1011 (internal error))",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        ).to_stream_chunk()

        tracker = StreamRunOutcomeTracker()
        tracker.observe(chunk)
        assert tracker.terminal is True
        assert (
            tracker.terminal_failure.error_code
            == BOT_SESSION_CONNECTION_LOST_ERROR_CODE
        )

        repo = _FakeRunRepo()
        tracker.finalize(repo, "run-2", extra=None)
        assert repo.error_updates[0][2] == BOT_SESSION_CONNECTION_LOST_ERROR_CODE

    def test_failure_from_exception_of_disconnect_error(self):
        failure = ChatFailure.from_error(
            "connection lost",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        )
        err = translate_chat_failure(failure, session_id="s1")
        resolved = failure_from_exception(err)
        assert resolved.error_code == BOT_SESSION_CONNECTION_LOST_ERROR_CODE
        assert resolved.category == "error"


class TestPublicSseFaceUnchanged:
    def test_error_code_not_leaked_to_public_sse_event(self):
        chunk = ChatFailure.from_error(
            "connection lost (received 1011 (internal error))",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        ).to_stream_chunk()

        event = DefaultStreamConverter().convert(chunk, run_id="run-3")
        assert event is not None
        assert BOT_SESSION_CONNECTION_LOST_ERROR_CODE not in event.data
        assert "error_code" not in event.data

    def test_public_sse_event_keeps_error_kind_semantics(self):
        chunk = ChatFailure.from_error(
            "connection lost",
            source="disconnect",
            error_code=BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
        ).to_stream_chunk()
        chunk.metadata["errorKind"] = "chat-error"

        event = DefaultStreamConverter().convert(chunk, run_id="run-3")
        assert event is not None
        assert "chat-error" in event.data

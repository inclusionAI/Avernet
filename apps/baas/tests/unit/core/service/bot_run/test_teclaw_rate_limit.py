"""Unit tests for TEClaw Active session & LLM call rate-limit integration in BaaS."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from fastapi import HTTPException
from multidict import CIMultiDict
from yarl import URL

from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotRateLimitError,
    BotResponse,
)
from secbaas.community.api.sse import StreamChunk
from secbaas.community.core.repository.bot_run import (
    TERMINAL_STATUSES,
    BotRunRecord,
    RunStatus,
)
from secbaas.community.core.service.bcn.uplink._bcn_uplink_callback import (
    BcnUplinkCallback,
    _build_chat_event,
)
from secbaas.community.core.service.bot_run._async_chat_client import AsyncChatClient
from secbaas.community.core.service.bot_run._async_session_client import (
    AsyncSessionClient,
    SessionClientHttpError,
)
from secbaas.community.core.service.bot_run._chat_errors import (
    ChatRequestError,
    RateLimitChatRequestError,
    build_chat_request_error,
    exception_ws_error_code,
    is_rate_limit_error,
)
from secbaas.community.core.service.bot_run._chat_failure import (
    ChatFailure,
    default_rate_limit_error_code,
)
from secbaas.community.core.service.bot_run._executor import BotRunRequestExecutor
from secbaas.community.core.service.bot_run._runner import BotRunner
from secbaas.community.core.service.bot_run._task_message_dispatcher import (
    TaskMessageDispatcher,
)
from secbaas.community.core.service.bot_run._ws_failure import WsFrame
from secbaas.community.core.service.sse._default_converter import (
    DefaultStreamConverter,
)
from secbaas.community.plugins.bot.engine_adapter.teclaw.real import TeClawAdapter


def _make_request_info(
    url: str = "http://teclaw.local/api/sessions",
) -> aiohttp.RequestInfo:
    return aiohttp.RequestInfo(
        url=URL(url),
        method="POST",
        headers=CIMultiDict(),
        real_url=URL(url),
    )


def _make_run_record(
    *,
    run_id: str = "run-rl-1",
    status: str = "RATE_LIMIT",
    error: str | None = "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
    error_code: str | None = "ACTIVE_SESSION_LIMIT_EXCEEDED",
    result_content_long: str | None = None,
) -> BotRunRecord:
    now = datetime.now()
    return BotRunRecord(
        id=1,
        gmt_create=now,
        gmt_modified=now,
        run_id=run_id,
        bot_id="bot-1",
        api_key_prefix="ak_test",
        message="hello",
        message_long="hello",
        metadata=None,
        status=status,
        result_content=result_content_long[:256] if result_content_long else None,
        result_content_long=result_content_long,
        result_extra=None,
        error=error,
        completed_at=now,
        error_code=error_code,
    )


class TestRunStatusRateLimit:
    def test_rate_limit_in_enum_and_terminal_statuses(self) -> None:
        assert RunStatus.RATE_LIMIT.value == "RATE_LIMIT"
        assert "RATE_LIMIT" in TERMINAL_STATUSES


class TestSessionClientAndTeClawAdapterHttpRateLimit:
    @pytest.mark.asyncio
    async def test_session_client_preserves_body_and_headers(self) -> None:
        client = AsyncSessionClient(base_url="http://teclaw.local")
        body = {
            "detail": "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
            "error": {
                "code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                "message": "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                "details": {"scope": "bot", "bot_active_sessions": 2},
                "retryable": True,
                "retryAfterMs": 1501,
            },
        }
        resp = MagicMock()
        resp.status = 429
        resp.request_info = _make_request_info()
        resp.history = ()
        resp.headers = CIMultiDict({"Retry-After": "2"})
        resp.json = AsyncMock(return_value=body)

        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=resp)
        cm.__aexit__ = AsyncMock(return_value=False)

        fake_session = MagicMock()
        fake_session.closed = False
        fake_session.request = MagicMock(return_value=cm)
        client._session = fake_session

        with pytest.raises(SessionClientHttpError) as exc_info:
            await client.create_session(title="t", user_id="u", agent_id="b")

        err = exc_info.value
        assert isinstance(err, aiohttp.ClientResponseError)
        assert err.status == 429
        assert err.response_body == body
        assert err.headers["Retry-After"] == "2"

    @pytest.mark.asyncio
    async def test_teclaw_adapter_translates_429_to_bot_rate_limit_error(self) -> None:
        adapter = TeClawAdapter()
        session_client = MagicMock()
        session_client.get_session = AsyncMock(side_effect=RuntimeError("not found"))
        session_client.create_session = AsyncMock(
            side_effect=SessionClientHttpError(
                request_info=_make_request_info(),
                history=(),
                status=429,
                message="当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                headers=CIMultiDict({"Retry-After": "2"}),
                response_body={
                    "detail": "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                    "error": {
                        "code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                        "message": "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                        "details": {"scope": "bot", "effective_bot_limit": 2},
                        "retryable": True,
                        "retryAfterMs": 1501,
                    },
                },
            )
        )

        with pytest.raises(BotRateLimitError) as exc_info:
            await adapter.create_adapter_session(
                session_client=session_client,
                planned_id="agent:main:default:r1:user:u1",
                user_id="u1",
                metadata={},
                bot_id="b1",
            )

        err = exc_info.value
        assert err.http_status == 429
        assert err.error_code == "ACTIVE_SESSION_LIMIT_EXCEEDED"
        assert err.message == "当前 Bot 的活跃会话数已达到上限，请稍后重试。"
        assert err.details == {"scope": "bot", "effective_bot_limit": 2}
        assert err.retryable is True
        assert err.retry_after_ms == 1501
        assert err.retry_after_seconds == 2
        assert err.upstream_status == 429

    @pytest.mark.asyncio
    async def test_teclaw_adapter_translates_503_fail_closed_to_bot_rate_limit_error(
        self,
    ) -> None:
        adapter = TeClawAdapter()
        session_client = MagicMock()
        session_client.get_session = AsyncMock(side_effect=RuntimeError("not found"))
        session_client.create_session = AsyncMock(
            side_effect=SessionClientHttpError(
                request_info=_make_request_info(),
                history=(),
                status=503,
                message="当前会话服务繁忙，请稍后重试。",
                headers=CIMultiDict({"Retry-After": "1"}),
                response_body={
                    "detail": "当前会话服务繁忙，请稍后重试。",
                    "error": {
                        "code": "ACTIVE_SESSION_RATE_LIMIT_UNAVAILABLE",
                        "message": "当前会话服务繁忙，请稍后重试。",
                        "details": {"reason": "rate_limit_unavailable"},
                        "retryable": True,
                        "retryAfterMs": 1000,
                    },
                },
            )
        )

        with pytest.raises(BotRateLimitError) as exc_info:
            await adapter.create_adapter_session(
                session_client=session_client,
                planned_id="agent:main:default:r1:user:u1",
                user_id="u1",
                metadata={},
                bot_id="b1",
            )

        err = exc_info.value
        assert err.http_status == 429
        assert err.error_code == "ACTIVE_SESSION_RATE_LIMIT_UNAVAILABLE"
        assert err.retry_after_seconds == 1
        assert err.upstream_status == 503

    @pytest.mark.asyncio
    async def test_teclaw_adapter_does_not_translate_generic_503(self) -> None:
        adapter = TeClawAdapter()
        session_client = MagicMock()
        session_client.get_session = AsyncMock(side_effect=RuntimeError("not found"))
        session_client.create_session = AsyncMock(
            side_effect=SessionClientHttpError(
                request_info=_make_request_info(),
                history=(),
                status=503,
                message="Service Unavailable",
                response_body={"detail": "Service Unavailable"},
            )
        )

        with pytest.raises(SessionClientHttpError):
            await adapter.create_adapter_session(
                session_client=session_client,
                planned_id="agent:main:default:r1:user:u1",
                user_id="u1",
                metadata={},
                bot_id="b1",
            )


class TestWsRateLimitHandling:
    @pytest.mark.asyncio
    async def test_ws_active_session_rejection_stream_emits_rate_limit_chunk(
        self,
    ) -> None:
        transport = MagicMock()
        transport.is_connected = True

        client = AsyncChatClient(transport=transport)

        async def _fake_send(**kwargs: Any) -> dict[str, Any]:
            client._on_chat(
                {
                    "runId": "uuid-independent",
                    "sessionKey": kwargs["session_key"],
                    "seq": 2,
                    "state": "rate_limit",
                    "errorMessage": "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                    "stopReason": "rate_limit",
                }
            )
            return WsFrame(
                {
                    "type": "res",
                    "id": "req-1",
                    "ok": False,
                    "error": {
                        "code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                        "message": "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                        "details": {"scope": "bot"},
                        "retryable": True,
                        "retryAfterMs": 55073,
                    },
                },
                connection=object(),
            )

        transport.send = AsyncMock(side_effect=_fake_send)

        chunks: list[StreamChunk] = []
        async for chunk in client.send_message_stream("hi", session_key="sess-1"):
            chunks.append(chunk)

        assert len(chunks) == 1
        assert chunks[0].type == "rate_limit"
        assert chunks[0].content == "当前 Bot 的活跃会话数已达到上限，请稍后重试。"
        assert chunks[0].metadata == {
            "stopReason": "rate_limit",
            "error_code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
        }

    @pytest.mark.asyncio
    async def test_ws_llm_rate_limit_non_stream_stops_on_first_rate_limit_frame(
        self,
    ) -> None:
        transport = MagicMock()
        transport.is_connected = True
        client = AsyncChatClient(transport=transport)

        async def _fake_send(**kwargs: Any) -> dict[str, Any]:
            session_key = kwargs["session_key"]

            async def _emit() -> None:
                await asyncio.sleep(0)
                client._on_chat(
                    {
                        "runId": "run-llm-1",
                        "sessionKey": session_key,
                        "seq": 4,
                        "state": "rate_limit",
                        "errorMessage": "本次模型调用失败，请更换模型或稍后重试。",
                        "stopReason": "rate_limit",
                    }
                )

            asyncio.create_task(_emit())
            return {"ok": True, "payload": {"runId": "run-llm-1", "status": "started"}}

        transport.send = AsyncMock(side_effect=_fake_send)

        result = await client.send_message("hi", session_key="sess-llm", timeout=5.0)
        assert result.failure is not None
        assert result.failure.category == "rate_limit"
        assert result.failure.message == "本次模型调用失败，请更换模型或稍后重试。"
        assert result.failure.error_code is None
        assert (
            default_rate_limit_error_code(result.failure.error_code)
            == "LLM_CALL_RATE_LIMIT_EXCEEDED"
        )

    @pytest.mark.asyncio
    async def test_ws_llm_rate_limit_stream_terminates_on_rate_limit_frame(
        self,
    ) -> None:
        transport = MagicMock()
        transport.is_connected = True
        client = AsyncChatClient(transport=transport)

        async def _fake_send(**kwargs: Any) -> dict[str, Any]:
            session_key = kwargs["session_key"]
            client._on_chat(
                {
                    "runId": "run-llm-2",
                    "sessionKey": session_key,
                    "seq": 4,
                    "state": "rate_limit",
                    "errorMessage": "本次模型调用失败，请更换模型或稍后重试。",
                    "stopReason": "rate_limit",
                }
            )
            client._on_chat(
                {
                    "runId": "run-llm-2",
                    "sessionKey": session_key,
                    "seq": 5,
                    "state": "final",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "限流正文"}],
                    },
                    "completed": True,
                }
            )
            return {"ok": True, "payload": {"runId": "run-llm-2", "status": "started"}}

        transport.send = AsyncMock(side_effect=_fake_send)

        chunks: list[StreamChunk] = []
        async for chunk in client.send_message_stream("hi", session_key="sess-llm-2"):
            chunks.append(chunk)

        assert [c.type for c in chunks] == ["rate_limit"]
        assert chunks[0].content == "本次模型调用失败，请更换模型或稍后重试。"


class TestBotRunStatusPersistenceOnRateLimit:
    def test_runner_mark_run_failed_writes_rate_limit_status(self) -> None:
        repo = MagicMock()
        runner = object.__new__(BotRunner)
        runner._run_repository = repo

        err = BotRateLimitError(
            "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
            error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
        )
        runner._mark_run_failed("run-1", err)

        repo.update_rate_limit.assert_called_once_with(
            run_id="run-1",
            error="当前 Bot 的活跃会话数已达到上限，请稍后重试。",
            error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
        )
        repo.update_error.assert_not_called()

    @pytest.mark.asyncio
    async def test_task_dispatcher_stream_llm_rate_limit_marks_rate_limit(self) -> None:
        repo = MagicMock()
        repo.get_by_run_id.return_value = _make_run_record(status="RATE_LIMIT")
        dispatcher = TaskMessageDispatcher(run_repository=repo)

        async def _stream(**kwargs: Any):
            yield StreamChunk(
                type="rate_limit",
                content="本次模型调用失败，请更换模型或稍后重试。",
                metadata={"stopReason": "rate_limit"},
            )

        bot_service = MagicMock()
        bot_service.send_message_stream = _stream

        chunks = [
            c
            async for c in dispatcher.dispatch_send_stream(
                bot_service=bot_service,
                run_id="run-stream-rl",
                session_id="sess-1",
                message="hi",
                binding_info=BotBindingInfo(
                    bot_id="b1", entity_id="e1", device_id="d1"
                ),
                timeout=30.0,
            )
        ]

        assert [c.type for c in chunks] == ["rate_limit"]
        repo.update_rate_limit.assert_called_once_with(
            run_id="run-stream-rl",
            error="本次模型调用失败，请更换模型或稍后重试。",
            error_code="LLM_CALL_RATE_LIMIT_EXCEEDED",
        )
        repo.update_result.assert_not_called()


class TestSseAndBcnUplinkRateLimit:
    def test_sse_converter_emits_rate_limit_chat_event_without_top_level_error(
        self,
    ) -> None:
        converter = DefaultStreamConverter()
        event = converter.convert(
            StreamChunk(
                type="rate_limit",
                content="本次模型调用失败，请更换模型或稍后重试。",
                metadata={"stopReason": "rate_limit"},
            ),
            run_id="run-sse-1",
        )
        assert event is not None
        assert event.event == "chat"
        data = json.loads(event.data)
        assert data["state"] == "rate_limit"
        assert data["errorMessage"] == "本次模型调用失败，请更换模型或稍后重试。"
        assert data["stopReason"] == "rate_limit"
        assert "error" not in data

    @pytest.mark.asyncio
    async def test_bcn_uplink_callback_treats_rate_limit_as_terminal(self) -> None:
        record = _make_run_record(
            run_id="run-bcn-1",
            status="RATE_LIMIT",
            error="当前 Bot 的活跃会话数已达到上限，请稍后重试。",
        )
        event = _build_chat_event(record, None)
        assert event.state == "rate_limit"
        assert event.message is not None
        assert event.message.text == "当前 Bot 的活跃会话数已达到上限，请稍后重试。"

        uplink = MagicMock()
        uplink.send_event = AsyncMock(
            return_value=MagicMock(ok=True, deduplicated=False)
        )
        repo = MagicMock()
        repo.get_by_run_id.return_value = record
        cb = BcnUplinkCallback(uplink_client=uplink, run_repository=repo)
        await cb("run-bcn-1")
        uplink.send_event.assert_awaited_once()

    def test_rate_limit_error_helpers(self) -> None:
        err = build_chat_request_error(
            WsFrame(
                {
                    "ok": False,
                    "error": {
                        "code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                        "message": "限流",
                        "retryable": True,
                        "details": {"scope": "bot"},
                        "retryAfterMs": 1500,
                    },
                },
                connection=object(),
            )
        )
        assert isinstance(err, RateLimitChatRequestError)
        assert is_rate_limit_error(err) is True
        assert exception_ws_error_code(err) == "ACTIVE_SESSION_LIMIT_EXCEEDED"

        # Pure type-driven check: plain ChatRequestError is NOT treated as rate limit
        plain = ChatRequestError(
            "chat.send failed", error_code="ACTIVE_SESSION_LIMIT_EXCEEDED"
        )
        assert is_rate_limit_error(plain) is False

        # inject path uses the same wire classifier
        inject_err = build_chat_request_error(
            WsFrame(
                {
                    "ok": False,
                    "error": {
                        "code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                        "message": "限流",
                    },
                },
                connection=object(),
            ),
            method="chat.inject",
        )
        assert isinstance(inject_err, RateLimitChatRequestError)
        assert "chat.inject failed" in str(inject_err)


class TestRouterHttp429Propagation:
    @pytest.mark.asyncio
    async def test_open_api_deliver_message_propagates_429_and_retry_after(
        self,
    ) -> None:
        from secbaas.community.adapters.web.routers.open_api.message_router import (
            deliver_message,
        )
        from secbaas.community.adapters.web.routers.open_api.model import (
            MessageRequest,
        )

        bot_runner = MagicMock()
        bot_runner.deliver_message = AsyncMock(
            side_effect=BotRateLimitError(
                "当前 Bot 的活跃会话数已达到上限，请稍后重试。",
                error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
                retry_after_ms=1501,
                retry_after_seconds=2,
            )
        )
        api_key_record = MagicMock(
            app_id="bot-1",
            api_key_prefix="ak_test",
            policy='{"allowed_bots": ["*"]}',
            app_type="app",
            tenant="t1",
        )
        req = MessageRequest(bot_id="bot-1", message="hi")
        ctx = MagicMock()
        eval_log = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await deliver_message(
                request=req,
                api_key_record=api_key_record,
                context=ctx,
                bot_runner=bot_runner,
                eval_session_log=eval_log,
            )

        assert exc_info.value.status_code == 429
        assert exc_info.value.headers == {"Retry-After": "2"}
        assert exc_info.value.detail["error_code"] == "ACTIVE_SESSION_LIMIT_EXCEEDED"


class TestReviewRegressions:
    @pytest.mark.asyncio
    async def test_rate_limit_followed_by_final_same_tick_does_not_overwrite_terminal_state(
        self,
    ) -> None:
        """P2-2: rate_limit -> final in same tick must keep terminal rate_limit."""
        transport = MagicMock()
        transport.is_connected = True
        client = AsyncChatClient(transport=transport)

        async def _fake_send(**kwargs: Any) -> dict[str, Any]:
            session_key = kwargs["session_key"]

            async def _emit_both() -> None:
                await asyncio.sleep(0)
                client._on_chat(
                    {
                        "runId": "run-race-1",
                        "sessionKey": session_key,
                        "seq": 4,
                        "state": "rate_limit",
                        "errorMessage": "本次模型调用失败，请更换模型或稍后重试。",
                        "errorCode": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                        "stopReason": "rate_limit",
                    }
                )
                # Subsequent final arrives before send_message resumes
                client._on_chat(
                    {
                        "runId": "run-race-1",
                        "sessionKey": session_key,
                        "seq": 5,
                        "state": "final",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "后到正文"}],
                        },
                        "completed": True,
                    }
                )

            asyncio.create_task(_emit_both())
            return {"ok": True, "payload": {"runId": "run-race-1", "status": "started"}}

        transport.send = AsyncMock(side_effect=_fake_send)

        result = await client.send_message("hi", session_key="sess-race", timeout=5.0)
        assert result.failure is not None
        assert result.failure.category == "rate_limit"
        assert result.failure.message == "本次模型调用失败，请更换模型或稍后重试。"
        assert result.failure.error_code == "ACTIVE_SESSION_LIMIT_EXCEEDED"

    def test_queue_fallback_maps_rate_limit_status_to_rate_limit_chunk(self) -> None:
        """P3-1: Queue fallback must preserve rate_limit semantics."""
        from secbaas.community.core.service.bot_run._queue_task_message_dispatcher import (
            _fallback_terminal_chunk,
        )

        record = _make_run_record(
            status="RATE_LIMIT", error="当前 Bot 的活跃会话数已达到上限，请稍后重试。"
        )
        chunk = _fallback_terminal_chunk(record)
        assert chunk.type == "rate_limit"
        assert chunk.content == "当前 Bot 的活跃会话数已达到上限，请稍后重试。"
        assert chunk.metadata == {"stopReason": "rate_limit"}

    @pytest.mark.asyncio
    async def test_teclaw_adapter_parses_string_retryable_and_http_date_retry_after(
        self,
    ) -> None:
        """P3-4: retryable='false' and HTTP-date Retry-After are parsed accurately."""
        from datetime import UTC, timedelta
        from email.utils import format_datetime

        future_http_date = format_datetime(
            datetime.now(UTC) + timedelta(seconds=5), usegmt=True
        )
        adapter = TeClawAdapter()
        session_client = MagicMock()
        session_client.get_session = AsyncMock(side_effect=RuntimeError("not found"))
        session_client.create_session = AsyncMock(
            side_effect=SessionClientHttpError(
                request_info=_make_request_info(),
                history=(),
                status=429,
                message="限流",
                headers=CIMultiDict({"Retry-After": future_http_date}),
                response_body={
                    "detail": "限流",
                    "error": {
                        "code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
                        "message": "限流",
                        "retryable": "false",
                    },
                },
            )
        )

        with pytest.raises(BotRateLimitError) as exc_info:
            await adapter.create_adapter_session(
                session_client=session_client,
                planned_id="agent:main:default:r1:user:u1",
                user_id="u1",
                metadata={},
                bot_id="b1",
            )

        assert exc_info.value.retryable is False
        assert exc_info.value.retry_after_seconds is not None
        assert 1 <= exc_info.value.retry_after_seconds <= 6


class TestCoverageEdgeCases:
    def test_build_rate_limit_http_exception_for_too_many_requests(self) -> None:
        from secbaas.community.adapters.web.rate_limit import (
            build_rate_limit_http_exception,
        )
        from secbaas.community.api.bot_runtime import TooManyRequestsError

        exc = build_rate_limit_http_exception(
            TooManyRequestsError(bot_id="b1", active=2, limit=2)
        )
        assert exc.status_code == 429
        assert exc.detail["code"] == 42901

    def test_chat_errors_helpers_and_send_error_translation(self) -> None:
        from secbaas.community.api.bot_runtime import BotServiceError
        from secbaas.community.core.service.bot_run._chat_errors import (
            _parse_retryable,
            chat_request_error_chunk,
            to_bot_rate_limit_error,
            translate_send_error,
        )

        # _parse_retryable branches
        assert _parse_retryable(None, default=True) is True
        assert _parse_retryable(False) is False
        assert _parse_retryable("false") is False
        assert _parse_retryable("true") is True
        assert _parse_retryable("custom") is True

        # wrapped BotRateLimitError unwrapping
        wrapped = BotServiceError("wrap")
        wrapped.__cause__ = BotRateLimitError(
            "rl", error_code="ACTIVE_SESSION_LIMIT_EXCEEDED"
        )
        assert exception_ws_error_code(wrapped) == "ACTIVE_SESSION_LIMIT_EXCEEDED"
        assert is_rate_limit_error(wrapped) is True

        # to_bot_rate_limit_error: RateLimitChatRequestError vs plain ChatRequestError
        rl_req_err = RateLimitChatRequestError(
            "fail",
            error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
            error_message="满",
            retryable="false",
            retry_after_ms=1000,
        )
        converted = to_bot_rate_limit_error(rl_req_err)
        assert isinstance(converted, BotRateLimitError)
        assert converted.retryable is False

        plain_req_err = ChatRequestError(
            "fail", error_code="OTHER", error_message="err"
        )
        assert to_bot_rate_limit_error(plain_req_err) is None

        # translate_chat_failure & translate_send_error branches
        from secbaas.community.core.service.bot_run._chat_errors import (
            translate_chat_failure,
        )

        mark_failed = MagicMock()
        res_session_rl = translate_chat_failure(
            ChatFailure(category="rate_limit", message="llm rl"),
            session_id="s1",
            baas_session_id="bs1",
            mark_failed=mark_failed,
        )
        assert isinstance(res_session_rl, BotRateLimitError)
        assert res_session_rl.error_code == "LLM_CALL_RATE_LIMIT_EXCEEDED"

        res_chat_rl = translate_send_error(
            rl_req_err, "s1", "bs1", mark_failed, str, RuntimeError
        )
        assert isinstance(res_chat_rl, BotRateLimitError)

        # chat_request_error_chunk without verified ws_error_code (e.g. A2A synthetic code)
        no_code_chunk = chat_request_error_chunk(ChatRequestError("fail"))
        assert no_code_chunk.type == "error"
        assert no_code_chunk.metadata is None

        a2a_chunk = chat_request_error_chunk(
            ChatRequestError(
                "chat.send failed: TRANSPORT_ERROR - boom",
                error_code="TRANSPORT_ERROR",
                error_message="boom",
                ws_error_code=None,
            )
        )
        assert a2a_chunk.type == "error"
        assert a2a_chunk.metadata is None

    def test_run_outcome_tracker_and_duplicate_terminal_guard(self) -> None:
        from secbaas.community.core.service.bot_run._run_outcome import (
            StreamRunOutcomeTracker,
            apply_terminal_failure,
        )
        from secbaas.community.core.service.bot_run._session_state import SessionState

        # apply_terminal_failure no-op when chat_complete already set
        state = SessionState()
        state.chat_complete.set()
        emit = MagicMock()
        apply_terminal_failure(
            state,
            "sk",
            ChatFailure(category="error", message="msg", source="chat"),
            emit,
            tracer=MagicMock(),
        )
        emit.assert_not_called()

        # ChatFailure.category single-source-of-truth normalization:
        # error + rate-limit code -> upgrades to rate_limit (direct & via with_error_code)
        upgraded = ChatFailure(
            category="error",
            message="rl",
            error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
        )
        assert upgraded.category == "rate_limit"
        assert upgraded.is_rate_limit is True
        chunk = upgraded.to_stream_chunk()
        assert chunk.type == "rate_limit"
        assert chunk.metadata == {
            "stopReason": "rate_limit",
            "error_code": "ACTIVE_SESSION_LIMIT_EXCEEDED",
        }

        upgraded_via_with = ChatFailure(category="error", message="rl").with_error_code(
            "LLM_CALL_RATE_LIMIT_EXCEEDED"
        )
        assert upgraded_via_with.category == "rate_limit"
        assert upgraded_via_with.is_rate_limit is True

        # Normalization never fabricates a code when rate_limit has no code
        bare_rl = ChatFailure(category="rate_limit", message="rl")
        assert bare_rl.error_code is None

        # StreamRunOutcomeTracker: upgraded rate-limit chunk -> update_rate_limit
        repo = MagicMock()
        tracker = StreamRunOutcomeTracker()
        tracker.observe(upgraded.to_stream_chunk())
        tracker.finalize(repo, "r1", extra=None)
        repo.update_rate_limit.assert_called_once_with(
            run_id="r1", error="rl", error_code="ACTIVE_SESSION_LIMIT_EXCEEDED"
        )

        # record_deliver_failure: rate-limit keeps user-facing message (no class prefix),
        # while plain errors keep type-name prefix for diagnostics
        from secbaas.community.core.service.bot_run._run_outcome import (
            record_deliver_failure,
        )

        repo_rl = MagicMock()
        record_deliver_failure(
            repo_rl,
            "r-rl",
            BotRateLimitError(
                "当前限流，请稍后重试", error_code="ACTIVE_SESSION_LIMIT_EXCEEDED"
            ),
        )
        repo_rl.update_rate_limit.assert_called_once_with(
            run_id="r-rl",
            error="当前限流，请稍后重试",
            error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
        )

        repo_err = MagicMock()
        record_deliver_failure(repo_err, "r-err", RuntimeError("boom"))
        repo_err.update_error.assert_called_once_with(
            run_id="r-err", error="RuntimeError: boom"
        )

        # StreamRunOutcomeTracker: plain error without update_error_fn -> repo.update_error
        repo2 = MagicMock()
        tracker2 = StreamRunOutcomeTracker()
        tracker2.observe(StreamChunk(type="error", content="boom"))
        tracker2.finalize(repo2, "r2", extra=None)
        repo2.update_error.assert_called_once_with(run_id="r2", error="boom")

    def test_teclaw_retry_after_and_retryable_helpers(self) -> None:
        from secbaas.community.plugins.bot.engine_adapter.teclaw.real._real_teclaw import (
            _parse_retry_after_seconds,
            _parse_retryable,
        )

        assert _parse_retryable(None) is True
        assert _parse_retryable("true") is True
        assert _parse_retryable(1) is True
        assert _parse_retry_after_seconds({"Retry-After": "not-a-date"}, 1500) == 2
        assert _parse_retry_after_seconds({"Retry-After": "not-a-date"}, None) is None
        assert _parse_retry_after_seconds(None, None) is None

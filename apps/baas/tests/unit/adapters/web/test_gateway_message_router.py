"""Unit tests for the gateway message result route."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from secbaas.community.adapters.web.routers.gateway.dependencies import (
    GatewayAuthContext,
)
from secbaas.community.adapters.web.routers.gateway.message_router import (
    deliver_message,
    deliver_message_stream,
    get_message_result,
)
from secbaas.community.adapters.web.routers.open_api.model import (
    MessageRequest,
    StreamMessageRequest,
)
from secbaas.community.api.bot_runtime import (
    BotBindingNotFoundError,
    BotServiceError,
)
from secbaas.community.core.repository.bot_run import BotRunRecord


def _make_run_record(**overrides):
    defaults = {
        "id": 1,
        "gmt_create": datetime.now(),
        "gmt_modified": datetime.now(),
        "run_id": "msg-001",
        "bot_id": "bot-1:entity-1",
        "api_key_prefix": "kp-001",
        "message": "hello",
        "message_long": "hello",
        "metadata": {"session_id": None},
        "status": "COMPLETED",
        "result_content": "reply",
        "result_content_long": "reply",
        "result_extra": {"session_id": "sess-from-extra", "usage": None},
        "error": None,
        "completed_at": datetime.now(),
    }
    defaults.update(overrides)
    return BotRunRecord(**defaults)


@pytest.mark.asyncio
async def test_message_result_uses_valid_session_id_when_metadata_is_null():
    auth_ctx = GatewayAuthContext(
        resource_key="resource-key",
        resource_key_id=1,
        tenant="tenant",
        app="app",
    )
    bot_runner = MagicMock()
    bot_runner.get_result.return_value = _make_run_record()
    repository = MagicMock()

    with patch(
        "secbaas.community.adapters.web.routers.gateway.message_router.check_bot_access",
        return_value="bot-1:entity-1",
    ):
        result = await get_message_result(
            message_id="msg-001",
            auth_ctx=auth_ctx,
            bot_runner=bot_runner,
            resource_key_repository=repository,
        )

    assert result.data.session_id == "sess-from-extra"


def _make_gateway_auth_ctx():
    return GatewayAuthContext(
        resource_key="resource-key",
        resource_key_id=1,
        tenant="tenant",
        app="app",
    )


_GATEWAY_CHECK_ACCESS = (
    "secbaas.community.adapters.web.routers.gateway.message_router.check_bot_access"
)


@pytest.mark.asyncio
async def test_deliver_message_bot_binding_not_found_returns_404():
    """BotBindingNotFoundError → 404（对齐 session 姊妹与异常契约 http_status=404）。"""
    req = MessageRequest(bot_id="bot-1:entity-1", message="hello")
    bot_runner = AsyncMock()
    bot_runner.deliver_message = AsyncMock(
        side_effect=BotBindingNotFoundError("bot-1:entity-1")
    )

    with patch(_GATEWAY_CHECK_ACCESS, return_value="bot-1:entity-1"):
        with pytest.raises(HTTPException) as exc:
            await deliver_message(
                request=req,
                auth_ctx=_make_gateway_auth_ctx(),
                context=MagicMock(),
                bot_runner=bot_runner,
                resource_key_repository=MagicMock(),
            )
    assert exc.value.status_code == 404
    assert exc.value.detail["code"] == 60001
    assert "bot-1:entity-1" in exc.value.detail["message"]


@pytest.mark.asyncio
async def test_deliver_message_bot_service_error_returns_400():
    """负向：通用 BotServiceError 仍 400（不被新 binding 分支误收）。"""
    req = MessageRequest(bot_id="bot-1:entity-1", message="hello")
    bot_runner = AsyncMock()
    bot_runner.deliver_message = AsyncMock(
        side_effect=BotServiceError("tenant is required")
    )

    with patch(_GATEWAY_CHECK_ACCESS, return_value="bot-1:entity-1"):
        with pytest.raises(HTTPException) as exc:
            await deliver_message(
                request=req,
                auth_ctx=_make_gateway_auth_ctx(),
                context=MagicMock(),
                bot_runner=bot_runner,
                resource_key_repository=MagicMock(),
            )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_deliver_message_stream_bot_binding_not_found_returns_404():
    """BotBindingNotFoundError → 404（stream 变体同契约）。"""
    req = StreamMessageRequest(bot_id="bot-1:entity-1", message="hello")
    bot_runner = AsyncMock()
    bot_runner.deliver_message_stream = AsyncMock(
        side_effect=BotBindingNotFoundError("bot-1:entity-1")
    )

    with patch(_GATEWAY_CHECK_ACCESS, return_value="bot-1:entity-1"):
        with pytest.raises(HTTPException) as exc:
            await deliver_message_stream(
                request=req,
                auth_ctx=_make_gateway_auth_ctx(),
                context=MagicMock(),
                bot_runner=bot_runner,
                converter_factory=MagicMock(),
                resource_key_repository=MagicMock(),
            )
    assert exc.value.status_code == 404
    assert exc.value.detail["code"] == 60001
    assert "bot-1:entity-1" in exc.value.detail["message"]


@pytest.mark.asyncio
async def test_deliver_message_stream_bot_service_error_returns_400():
    """负向：通用 BotServiceError 仍 400（stream 变体保留分支）。"""
    req = StreamMessageRequest(bot_id="bot-1:entity-1", message="hello")
    bot_runner = AsyncMock()
    bot_runner.deliver_message_stream = AsyncMock(
        side_effect=BotServiceError("tenant is required")
    )

    with patch(_GATEWAY_CHECK_ACCESS, return_value="bot-1:entity-1"):
        with pytest.raises(HTTPException) as exc:
            await deliver_message_stream(
                request=req,
                auth_ctx=_make_gateway_auth_ctx(),
                context=MagicMock(),
                bot_runner=bot_runner,
                converter_factory=MagicMock(),
                resource_key_repository=MagicMock(),
            )
    assert exc.value.status_code == 400

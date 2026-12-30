"""Client disconnects during the bot search body read must not surface as
empty-message ERROR noise (the production error-monitoring symptom), while
genuine parse/service failures keep their 500 error classification.
"""

import json

import pytest
from starlette.requests import ClientDisconnect
from unittest.mock import AsyncMock, MagicMock, patch

from agentclaw.community.adapters.http.bot_management.router import search_bots
import agentclaw.community.adapters.http.bot_management.router as router_module
from tests.community.api.bot_management._bot_router_test_support import (
    _make_ctx,
)


@pytest.mark.asyncio
async def test_client_disconnect_is_not_search_error():
    """调用方断连（starlette ClientDisconnect，str 为空）按“调用方放弃”分类。

    不再落入通用 except 产生空消息 ERROR 噪音（线上错误监控症状）。
    """
    request = MagicMock()
    request.json = AsyncMock(side_effect=ClientDisconnect())
    svc = MagicMock()

    logger = MagicMock()
    with patch.object(router_module, "logger", logger):
        response = await search_bots(request=request, ctx=_make_ctx(), bot_service=svc)

    assert response.success is False
    assert response.error_code == 400
    assert response.data is None
    assert "断开" in response.message
    svc.search_bots.assert_not_called()
    logger.error.assert_not_called()
    logger.warning.assert_called_once_with(
        "[bot_router.search_bots] Caller disconnected before body was read"
    )


@pytest.mark.asyncio
async def test_malformed_json_keeps_unexpected_error_classification():
    """真实解析失败（非空异常）仍走通用 except：ERROR + 500，不被窄捕获吞掉。"""
    request = MagicMock()
    request.json = AsyncMock(
        side_effect=json.JSONDecodeError("Expecting value", "x", 0)
    )
    svc = MagicMock()

    logger = MagicMock()
    with patch.object(router_module, "logger", logger):
        response = await search_bots(request=request, ctx=_make_ctx(), bot_service=svc)

    assert response.success is False
    assert response.error_code == 500
    svc.search_bots.assert_not_called()
    logger.error.assert_called_once()


@pytest.mark.asyncio
async def test_service_failure_keeps_unexpected_error_classification():
    """搜索服务真实异常仍为 ERROR + 500（回归保护）。"""
    request = MagicMock()
    request.json = AsyncMock(return_value={"key": "abc"})
    svc = MagicMock()
    svc.search_bots.side_effect = RuntimeError("boom")

    logger = MagicMock()
    with patch.object(router_module, "logger", logger):
        response = await search_bots(request=request, ctx=_make_ctx(), bot_service=svc)

    assert response.success is False
    assert response.error_code == 500
    assert "boom" in response.message
    logger.error.assert_called_once()


@pytest.mark.asyncio
async def test_normal_search_path_unaffected():
    """正常 JSON body 的搜索路径不受断连分支影响。"""
    request = MagicMock()
    request.json = AsyncMock(return_value={"key": "abc", "page": 1, "page_size": 20})
    svc = MagicMock()
    svc.search_bots.return_value = {"total": 0, "items": []}

    response = await search_bots(request=request, ctx=_make_ctx(), bot_service=svc)

    assert response.success is True
    assert response.data == {"total": 0, "items": []}
    svc.search_bots.assert_called_once()

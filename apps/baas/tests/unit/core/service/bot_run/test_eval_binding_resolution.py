from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.core.service.bot_run import BotBindingResolver

BOT_ID = "test-bot-000001"
ENTITY_ID = "test-entity-001"


@pytest.mark.asyncio
class TestBindingResolution:
    async def test_not_found_binding_miss_degrades_to_none(self):
        """get_binding 抛 NOT_FOUND（如评测环境绑定缺失归类）→ resolve_binding 返回 None。

        降级终点守护：binding miss 经归类为 NOT_FOUND 后，解析层必须安静
        降级为 None（运行记录写 binding not found），而非把内部 500 向上抛。
        错误由真实生产归类函数 binding_envelope_error 构造，锁住
        插件归类 → resolver 降级整条链路。
        """
        from secbaas.community.plugins.bot_service.real._binding_errors import (
            binding_envelope_error,
        )

        classified = binding_envelope_error(
            500,
            "未找到 bot_id=test-bot-000001 的评测环境绑定信息"
            "（task_uuid=t-1, 两条路径均无结果）",
        )
        assert classified.code == ErrorCode.NOT_FOUND
        assert classified.code != ErrorCode.PLATFORM_ERROR

        plugin = MagicMock()
        plugin.get_binding = AsyncMock(side_effect=classified)
        resolver = BotBindingResolver(plugin)
        info = await resolver.resolve_binding(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            metadata={},
        )
        assert info is None
        plugin.get_binding.assert_awaited_once()

    async def test_platform_error_binding_failure_propagates(self):
        """get_binding 抛 PLATFORM_ERROR → resolve_binding 原样上抛，不降级。"""
        plugin = MagicMock()
        plugin.get_binding = AsyncMock(
            side_effect=PaasError(
                ErrorCode.PLATFORM_ERROR,
                "AgentClaw binding API error (code=500): upstream boom",
            )
        )
        resolver = BotBindingResolver(plugin)
        with pytest.raises(PaasError) as exc_info:
            await resolver.resolve_binding(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                metadata={},
            )
        assert exc_info.value.code == ErrorCode.PLATFORM_ERROR

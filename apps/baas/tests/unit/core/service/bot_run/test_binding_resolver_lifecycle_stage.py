"""binding 解析到并发记账桶的映射测试（AC-1）。

正常解析与 caller 解析都必须把 metadata 的 lifecycle_stage 归一后写到
BotBindingInfo.lifecycle_stage，供入队 dispatcher 打标。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.core.service.bot_run._binding_resolver import (
    BotBindingResolver,
)
from secbaas.community.spi.bot_service import BotBindingData

BOT_ID = "test-bot-000001"
ENTITY_ID = "test-entity-001"


def _binding_data() -> BotBindingData:
    return BotBindingData(
        bot_id=BOT_ID,
        owner_id=ENTITY_ID,
        bot_type="service",
        engine_type="teclaw",
        publish_id=None,
        publish_status=None,
        binding_id=1,
        device_provider="teclaw",
        device_id="dev-1",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_stage", "expected"),
    [
        ("draft", "draft"),
        ("verify", "verify"),
        ("online", "online"),
        ("eval", "online"),
        ("all", "online"),
    ],
)
async def test_resolve_binding_maps_lifecycle_stage(raw_stage, expected):
    plugin = MagicMock()
    plugin.get_binding = AsyncMock(return_value=_binding_data())
    resolver = BotBindingResolver(plugin)

    info = await resolver.resolve_binding(
        bot_id=f"{BOT_ID}:{ENTITY_ID}",
        metadata={"bot_options": {"lifecycle_stage": raw_stage}},
    )

    assert info is not None
    assert info.lifecycle_stage == expected


@pytest.mark.asyncio
async def test_resolve_binding_without_metadata_defaults_online():
    plugin = MagicMock()
    plugin.get_binding = AsyncMock(return_value=_binding_data())
    resolver = BotBindingResolver(plugin)

    info = await resolver.resolve_binding(bot_id=f"{BOT_ID}:{ENTITY_ID}", metadata={})

    assert info is not None
    assert info.lifecycle_stage == "online"

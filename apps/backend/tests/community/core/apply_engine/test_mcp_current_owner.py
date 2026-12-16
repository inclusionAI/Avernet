from dataclasses import replace
from unittest.mock import MagicMock, call, patch

import pytest

from agentclaw.community.core.apply_engine.desired_state import DesiredMcpServer
from agentclaw.community.core.apply_engine.materialisers import identity, resources
from agentclaw.community.core.apply_engine.materialisers.capabilities import CapabilitiesMaterialiser
from agentclaw.community.core.apply_engine.materialisers.mcp import McpMaterialiser
from agentclaw.community.core.apply_engine.run.context_builder import build_apply_context


@pytest.fixture
def ctx():
    return build_apply_context(
        MagicMock(), bot_id="bot-1", owner_id="original-creator", entity_id="original-creator",
        actor_id="collaborator", env="dev",
        bot={"owner_id": "new-owner", "active_engine": "openclaw", "bot_type": "personal"},
    )


def test_transfer_preserves_storage_coordinates(ctx):
    assert ctx.actor_id == "collaborator"
    assert ctx.owner_id == ctx.entity_id == "original-creator"
    assert identity._coords(ctx)[1] == resources._coords(ctx)[1] == "original-creator"
    assert ctx.current_owner_id == ctx.mcp_owner_id == "new-owner"
    assert replace(ctx, current_owner_id=None).mcp_owner_id == "new-owner"
    assert replace(ctx, current_owner_id=None, bot={}).mcp_owner_id == "original-creator"


@pytest.mark.asyncio
async def test_mcp_materialisers_use_owner_at_execution_after_transfer(ctx):
    auth, config = MagicMock(), MagicMock()
    auth.check_mcp_permission_detail.return_value = {"has_permission": False, "access_level": ""}
    mcp = McpMaterialiser(MagicMock(), auth, config, MagicMock())
    assert (await mcp.resolve(ctx, [DesiredMcpServer("direct")])).failures
    caps = CapabilitiesMaterialiser(*(MagicMock() for _ in range(7)), auth, config)
    with pytest.raises(ValueError, match="permission"):
        caps._validate_mcp(ctx, "ordinary", None)
    with pytest.raises(ValueError, match="incomplete"):
        caps._validate_set_mcp(ctx, "default", None, default=True)
    assert auth.check_mcp_permission_detail.call_args_list == [
        call("new-owner", code) for code in ("direct", "ordinary", "default")
    ]
    config.validate_bot_override.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_personal_config_and_bot_override_use_distinct_addresses(ctx):
    auth, config = MagicMock(), MagicMock()
    auth.check_mcp_permission_detail.return_value = {"has_permission": True, "access_level": "full"}
    config.validate_bot_override.return_value = {"valid": True, "mcp_data": {"run_mode": "REMOTE"}}
    config.build_mcp_sync_payload.return_value = ({}, {}, "prod", "SSE")
    mcp = McpMaterialiser(MagicMock(), auth, config, MagicMock())
    assert not (await mcp.resolve(ctx, [DesiredMcpServer("direct")])).failures
    caps = CapabilitiesMaterialiser(*(MagicMock() for _ in range(7)), auth, config)
    with patch("agentclaw.community.core.skill_center.services.mcp_admission.select_mcp_endpoint"):
        caps._validate_set_mcp(ctx, "ordinary", None)
    assert config.validate_bot_override.call_args_list == [
        call(user_id="new-owner", server_code=code, config=None, engine_type="openclaw")
        for code in ("direct", "ordinary")
    ]
    assert config.build_mcp_sync_payload.call_args.kwargs["user_id"] == "new-owner"
    config.get_bot_override.assert_called_once_with(
        bot_id="bot-1", owner_id="original-creator", server_code="ordinary"
    )

from unittest.mock import MagicMock, call

import pytest

from agentclaw.community.core.apply_engine.desired_state import DesiredMcpServer
from agentclaw.community.core.apply_engine.materialisers.capabilities import CapabilitiesMaterialiser
from agentclaw.community.core.apply_engine.materialisers.mcp import McpMaterialiser
from agentclaw.community.core.apply_engine.run.context_builder import build_apply_context


@pytest.mark.asyncio
async def test_mcp_materialisers_use_owner_at_execution_after_transfer():
    ctx = build_apply_context(
        MagicMock(), bot_id="bot-1", owner_id="previous-owner", entity_id="original-creator",
        actor_id="collaborator", env="dev",
        bot={"owner_id": "true-owner", "active_engine": "openclaw", "bot_type": "personal"},
    )
    assert (ctx.owner_id, ctx.actor_id, ctx.entity_id) == ("true-owner", "collaborator", "original-creator")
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
        call("true-owner", code) for code in ("direct", "ordinary", "default")
    ]
    config.validate_bot_override.assert_not_called()

from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.apply_engine.desired_state import DesiredMcpServer
from agentclaw.community.core.apply_engine.materialisers import identity, resources
from agentclaw.community.core.apply_engine.materialisers.mcp import McpMaterialiser
from agentclaw.community.core.apply_engine.registry import Intent
from agentclaw.community.core.ports.identity_file_port import IdentityFileSnapshotPort
from agentclaw.community.core.ports.resource_file_port import ResourceFilePort, WorkspaceEntry
from agentclaw.community.core.apply_engine.run.context_builder import build_apply_context
from agentclaw.community.core.bot_genome.models import BotRef
from agentclaw.community.core.bot_genome.promotion.direct_applier import DirectApplier


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["original-creator", "new-owner"])
async def test_transferred_bot_promotes_into_original_workspace(address):
    bot = BotRef("original-creator", "bot-1", address, "openclaw", "personal", current_owner_id="new-owner")
    bots, applies = MagicMock(), MagicMock()
    bots.get_by_id_and_entity.return_value = {
        "entity_id": bot.entity_id, "owner_id": "new-owner", "active_engine": "openclaw", "bot_type": "personal"
    }
    DirectApplier(applies=applies, bots=bots).start(
        bot, promotion_id="p1", principal_id="collaborator", audit_actor="collaborator"
    )
    bots.get_by_id_and_entity.assert_called_once_with("bot-1", "original-creator")
    args = applies.start_apply.call_args.kwargs
    assert args["entity_id"] == args["owner_id"] == "original-creator"
    ctx = build_apply_context(
        MagicMock(), env="dev", **{k: args[k] for k in ("bot_id", "bot", "owner_id", "actor_id", "entity_id")}
    )
    assert identity._coords(ctx)[1] == resources._coords(ctx)[1] == "original-creator"
    files = MagicMock(spec=IdentityFileSnapshotPort)
    files.read_bot_file_contents.return_value = {"OKR.md": "old"}
    persona = identity.IdentityMaterialiser(files, MagicMock())
    await persona.write(ctx, await persona.plan(ctx, [Intent("SOUL.md", "new")]))
    files.read_bot_file_contents.assert_awaited_once_with("staff", "original-creator", "bot-1", "new-owner")
    assert [call.args[1:5] for call in files.update_bot_file.await_args_list] == [
        ("original-creator", "bot-1", "SOUL.md", "new"),
        ("original-creator", "bot-1", "OKR.md", ""),
    ]
    workspace, rows = MagicMock(spec=ResourceFilePort), MagicMock()
    workspace.list_entries.return_value = [WorkspaceEntry("old.txt", False)]
    workspace.delete.return_value = True
    rows.return_value.replace_rows = AsyncMock()
    assets = resources.ResourcesMaterialiser(workspace, MagicMock(), rows)
    await assets.write(ctx, await assets.plan(ctx, [Intent("new.txt", b"new")]))
    assert workspace.delete.await_args.kwargs["entity_id"] == "original-creator"
    assert workspace.upload_file.await_args.kwargs["entity_id"] == "original-creator"
    assert rows.return_value.replace_rows.await_args.kwargs["owner_id"] == "original-creator"

    auth = MagicMock()
    auth.check_mcp_permission_detail.return_value = {"has_permission": False}
    mcp = McpMaterialiser(MagicMock(), auth, MagicMock(), MagicMock())
    assert (await mcp.resolve(ctx, [DesiredMcpServer("direct")])).failures
    auth.check_mcp_permission_detail.assert_called_once_with("new-owner", "direct")

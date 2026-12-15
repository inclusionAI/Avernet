"""Per-Bot sync conflicts retain diagnostics and do not fail sibling delivery."""

from unittest.mock import MagicMock

import pytest

from .test_sync_service import _make_ctx, _make_plugin, _make_resolver_and_dispatcher, _make_sync_service


@pytest.mark.asyncio
async def test_multi_bot_projection_conflict_preserves_reason_context_and_sibling_success(caplog):
    from agentclaw.community.core.skill_center.errors import (
        ConflictingSkillSet, SkillSetConflictContext, SkillSetControlPlaneConflictError,
    )
    context = SkillSetConflictContext(
        "bad", "skill", "101", None, "default-skill", (ConflictingSkillSet(20, "ordinary"),),
    )
    good, bad = _make_plugin(), _make_plugin()
    bad.sync_single_mcp.side_effect = SkillSetControlPlaneConflictError(
        "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET", conflict_context=context,
    )
    resolver, dispatcher, _ = _make_resolver_and_dispatcher()
    resolver.resolve_for_bot.side_effect = lambda bot_id, owner: _make_ctx(bot_id, owner)
    dispatcher.dispatch.side_effect = lambda ctx: bad if ctx.bot_id == "bad" else good
    bots = MagicMock()
    bots.list_by_entity.return_value = (2, [{"bot_id": "bad"}, {"bot_id": "good"}])
    service = _make_sync_service(bot_repository=bots, resolver=resolver, dispatcher=dispatcher)
    result = await service.sync_mcp_detail_to_all_bots(
        user_id="u1", server_code="weather", mcp_data={"server_code": "weather"},
        entity_id="u1", entity_type="staff", custom_headers={"X-Example": "synthetic-secret"},
    )
    by_bot = {item["bot_id"]: item for item in result["sync_results"]}
    assert result["success"] is True
    assert by_bot["good"]["synced"] is True
    assert by_bot["bad"] == {
        "bot_id": "bad", "synced": False, "reason": "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET",
        "conflict_context": context.to_dict(),
    }
    assert "synthetic-secret" not in caplog.text

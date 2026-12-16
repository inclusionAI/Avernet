"""Only ordinary Team Space personal cloud Bots gain inventory lock state."""
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.bot_inventory.services.bot_inventory_service import BotInventoryService
from agentclaw.community.core.bot_inventory.services.lifecycle_view import BotLifecycleView
from agentclaw.community.core.bot_inventory.adapters.noop_service_lifecycle import NoopServiceLifecyclePort
from agentclaw.community.core.bot_inventory.adapters.noop_business_space import NoopBusinessSpaceContext
from agentclaw.community.core.bot_inventory.types import BusinessSpaceRef, DeployMode, ServiceEditLockState
from agentclaw.community.core.bot_collaborator.models import PermissionLevel


@pytest.mark.parametrize('viewer_level,explicit', [(PermissionLevel.OWNER, True), (PermissionLevel.ADMIN, True), (PermissionLevel.MEMBER, False)])
def test_only_team_personal_bots_are_enriched_and_space_readers_cannot_edit(viewer_level, explicit):
    rows = [{"id": i, "bot_id": name, "owner_id": "owner", "bot_type": "personal",
             "status": "ACTIVE", "space_id": 22, "active_engine": engine}
            for i, (name, engine) in enumerate([("ordinary", "openclaw"), ("coding", "aicoding"), ("cc", "claude_code")], 1)]
    bots = MagicMock()
    bots.list_bots_by_conditions.return_value = {"items": rows, "total": len(rows)}
    access = MagicMock()
    access.get_operable_permission_levels.return_value = {i: viewer_level for i in range(1, 4)}
    access.has_explicit_membership.return_value = frozenset(range(1, 4)) if explicit else frozenset()
    locks = MagicMock()
    locks.states_for_bots.return_value = {("ordinary", "owner"): ServiceEditLockState(
        locked=True, holder_user_id="owner", holder_name="Owner", has_collaborators=True, is_owner_holder=True)}
    templates = MagicMock()
    templates.list_template_configs_by_bot_ids.return_value = {}
    service = BotInventoryService(bot_service=bots, desktop_service=MagicMock(), access_service=access,
        business_space=NoopBusinessSpaceContext(), lifecycle_view=BotLifecycleView(NoopServiceLifecyclePort()),
        edit_lock_view=locks, template_port=templates)
    cards, _ = service.list_items(owner_id="owner" if viewer_level == PermissionLevel.OWNER else "viewer",
        space=BusinessSpaceRef(space_id="22", name="Team", kind="team"), keyword=None, engine=None,
        deploy_mode=DeployMode.CLOUD, page=1, page_size=10)
    by_id = {card.bot_id: card for card in cards}
    assert by_id["ordinary"].edit_lock.need_lock
    assert by_id["coding"].edit_lock is None
    assert by_id["cc"].edit_lock is None
    locks.states_for_bots.assert_called_once_with(bots=[rows[0]])
    if explicit and viewer_level < PermissionLevel.OWNER:
        assert 'edit' in {a.value for a in by_id['ordinary'].actions}
    if not explicit:
        assert {a.value for a in by_id["ordinary"].actions} == {"view", "chat"}


def test_approved_personal_editor_keeps_standing_when_edit_action_is_absent():
    from agentclaw.community.core.bot_inventory.types import BotAction, BotInventoryKind
    actions, _ = BotInventoryService._actions_for_level(kind=BotInventoryKind.PERSONAL_CLOUD,
        actions=(BotAction.VIEW,), disabled={}, level=PermissionLevel.ADMIN, explicit=True, team_personal=True)
    assert actions == (BotAction.VIEW, BotAction.VIEW_CONFIG)

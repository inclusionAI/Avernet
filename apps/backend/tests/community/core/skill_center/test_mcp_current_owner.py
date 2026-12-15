"""A transferred Bot has three distinct identities at every permission gate."""
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.skill_center.errors import McpPermissionDeniedError
from agentclaw.community.core.skill_center.services.skill_set_management_service import SkillSetManagementService
from tests.community.core.skill_center._test_skill_set_management_service_support import (
    _Authorization, _Bots, _McpAuth, _McpCenter, _McpConfig, _Repository, _SuccessfulRuntime,
)


class TransferredBots(_Bots):
    def list_matches_by_legacy_locator(self, bot_id, locator):
        if locator == "original-creator":
            return [self.get_unique_by_id(bot_id)]
        return super().list_matches_by_legacy_locator(bot_id, locator)

    def get_unique_by_id(self, bot_id):
        return {**super().get_unique_by_id(bot_id), "entity_id": "original-creator"}


class Sets(_Repository):
    def list_mcps(self, **kwargs):
        assert kwargs["owner_id"] == "original-creator"
        return [{"server_code": "weather"}]


@pytest.fixture
def transferred():
    repo, audit, center = Sets(), MagicMock(), _McpCenter(True)
    svc = SkillSetManagementService(
        repository=repo, bot_repo=TransferredBots(), runtime=_SuccessfulRuntime(),
        legacy_factory=MagicMock(), passport=MagicMock(), authorization=_Authorization(),
        audit_log_repo=audit, mcp_center=center, mcp_auth=_McpAuth(True),
        mcp_config=_McpConfig(), ext_info_provider=lambda _: None, recovery=MagicMock(),
    )
    return svc, repo, audit, center


ADDRESS = dict(bot_id="bot-1", owner_id="true-owner", set_id="set-1")


@pytest.mark.asyncio
async def test_transferred_set_checks_owner_and_audits_collaborator(transferred):
    svc, repo, audit, center = transferred
    await svc.add_mcp(**ADDRESS, user_id="collaborator", server_code="weather")
    await svc.activate(**ADDRESS, user_id="collaborator")
    await svc.legacy_activate(**ADDRESS, actor_id="collaborator")
    svc.list_mcp_permissions(**ADDRESS, user_id="collaborator")
    assert center.calls == [("true-owner", "weather")] * 4
    assert repo.add_mcp_calls[0]["owner_id"] == "original-creator"
    assert [row.args[0]["operator_id"] for row in audit.insert.call_args_list] == ["collaborator"] * 3


@pytest.mark.asyncio
async def test_legacy_sync_denial_precedes_write_but_default_is_exempt(transferred):
    svc, repo, audit, center = transferred
    center.allowed = False
    with pytest.raises(McpPermissionDeniedError):
        await svc.legacy_activate(**ADDRESS, actor_id="collaborator")
    assert not repo.set_active_calls
    audit.insert.assert_not_called()
    repo.get_set = MagicMock(return_value={"id": "set-1", "is_default": True})
    await svc.legacy_activate(**ADDRESS, actor_id="collaborator")
    assert len(repo.set_active_calls) == 1
    assert center.calls == [("true-owner", "weather")]


@pytest.mark.asyncio
async def test_bulk_set_apply_denies_before_mutation_using_current_owner(transferred):
    from agentclaw.community.core.skill_center.skill_set_apply import DefaultExclusionChange, ResolvedSkillSetWrite

    svc, repo, audit, center = transferred
    center.allowed = False
    repo.read_apply_snapshot = lambda **kwargs: kwargs
    snapshot = svc.read_apply_snapshot(bot_id="bot-1", owner_id="true-owner", actor_id="collaborator")
    scope = snapshot["scope"]
    assert scope.owner_id == "original-creator"
    with pytest.raises(McpPermissionDeniedError):
        await svc.replace_apply_skill_sets(
            scope=scope, actor_id="collaborator", sets=(ResolvedSkillSetWrite("set", mcp_codes=("weather",)),),
            remove_names=(), default_change=DefaultExclusionChange(), platform_default_codes=snapshot["platform_default_codes"], project=False,
        )
    assert center.calls == [("true-owner", "weather")]
    audit.insert.assert_not_called()


def test_install_owner_requires_unambiguous_address(transferred):
    from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
    from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneNotFoundError

    service = transferred[0]
    args = dict(bot_id="bot-1", entity_id=None, actor_id="collaborator")
    assert service.mcp_install_owner(**args) == "true-owner"
    service._bot_repo.get_unique_by_id = MagicMock(side_effect=BotLookupAmbiguousError("duplicate"))
    with pytest.raises(SkillSetControlPlaneNotFoundError):
        service.mcp_install_owner(**args)

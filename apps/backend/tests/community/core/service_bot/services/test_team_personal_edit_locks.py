"""Personal Team Space lock scope and permission/revocation contract."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.requests import Request
from fastapi import FastAPI

from agentclaw.community.core.bot_collaborator.collaboration_scope import is_team_personal_collaboration
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_management.addressing import ResolvedBotContext
from agentclaw.community.core.service_bot.errors import ServicePublicationNotFoundError, ServicePublicationUnsupportedError
from agentclaw.community.core.service_bot.services.service_edit_lock_service import ServiceEditLockService
from agentclaw.community.core.spaces.models import SpaceType
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.bot_collaborator.collaborator_lock_service_protocol import CollaboratorLockServiceProtocol
from agentclaw.community.adapters.http.openapi_v1.bot_access import require_team_personal_edit_lock
from agentclaw.community.adapters.http.openapi_v1.errors import BotEditLockRequiredError


class Permissions:
    def __init__(self):
        self.editors = {"editor"}
        self.members = {"editor", "reader"}

    def get_operable_permission_level(self, *, bot, user_id, env=None):
        return PermissionLevel.MEMBER if user_id in self.members else PermissionLevel.NONE

    def get_explicit_permission_level(self, *, bot, user_id, env=None):
        return PermissionLevel.ADMIN if user_id in self.editors and user_id in self.members else PermissionLevel.NONE


@pytest.fixture
def setup():
    bot = {"id": 10, "bot_id": "personal", "entity_id": "owner", "owner_id": "owner",
           "bot_type": "personal", "active_engine": "openclaw", "space_id": 22, "env": "dev"}
    repo = Mock()
    repo.list_matches_by_legacy_locator.side_effect = lambda *_: [dict(bot)]
    spaces = Mock()
    spaces.require_space_reference.return_value = SimpleNamespace(space_type=SpaceType.TEAM)
    locks = Mock()
    locks.get_lock_info.return_value = SimpleNamespace(lock=None, holder_name=None, has_collaborators=True, is_owner=False)
    permissions = Permissions()
    service = ServiceEditLockService(bot_repo=repo, collaborator_service=permissions, lock_service=locks, space_access=spaces)
    return SimpleNamespace(bot=bot, spaces=spaces, locks=locks, permissions=permissions, service=service)


@pytest.mark.parametrize("engine", ["openclaw", "teclaw", "hermes"])
def test_owner_and_editor_can_use_shared_locks(setup, engine):
    setup.bot["active_engine"] = engine
    assert setup.service.get_lock("personal", owner_id="owner", actor_id="editor").can_edit
    setup.service.acquire_lock("personal", owner_id="owner", actor_id="editor")
    setup.service.steal_lock("personal", owner_id="owner", actor_id="owner")
    setup.service.release_lock("personal", owner_id="owner", actor_id="owner")
    setup.locks.acquire_lock.assert_called_once_with("personal", "owner", "editor")
    setup.locks.steal_lock.assert_called_once_with("personal", "owner", "owner")
    setup.locks.release_lock.assert_called_once_with("personal", "owner", "owner", False)


@pytest.mark.parametrize("operation", ["acquire_lock", "steal_lock", "release_lock"])
def test_space_reader_cannot_mutate_locks(setup, operation):
    assert not setup.service.get_lock("personal", owner_id="owner", actor_id="reader").can_edit
    with pytest.raises(ServicePublicationNotFoundError):
        getattr(setup.service, operation)("personal", owner_id="owner", actor_id="reader")
    getattr(setup.locks, operation).assert_not_called()


def test_space_removal_revokes_existing_editor(setup):
    setup.permissions.members.remove("editor")
    with pytest.raises(ServicePublicationNotFoundError):
        setup.service.steal_lock("personal", owner_id="owner", actor_id="editor")
    setup.locks.steal_lock.assert_not_called()


@pytest.mark.parametrize("change", [
    {"active_engine": "aicoding"}, {"active_engine": "claude_code"},
    {"active_engine": "Claude-Code"}, {"active_engine": "applicationCoding"},
    {"template_type": "personalCoding"}, {"bot_type": "desktop"}, {"space_id": None},
])
def test_excluded_assets_do_not_gain_shared_locks(setup, change):
    setup.bot.update(change)
    with pytest.raises(ServicePublicationUnsupportedError):
        setup.service.acquire_lock("personal", owner_id="owner", actor_id="owner")
    setup.locks.acquire_lock.assert_not_called()


def test_personal_space_does_not_qualify(setup):
    setup.spaces.require_space_reference.return_value.space_type = SpaceType.PERSONAL
    assert not is_team_personal_collaboration(setup.bot, setup.spaces)
    with pytest.raises(ServicePublicationUnsupportedError):
        setup.service.get_lock("personal", owner_id="owner", actor_id="owner")


@pytest.mark.asyncio
async def test_config_write_guard_refuses_after_steal_and_release(setup):
    app = FastAPI()
    dependencies = {SpaceAccessServiceProtocol: setup.spaces, CollaboratorLockServiceProtocol: setup.locks}
    app.state.injector = SimpleNamespace(get=lambda contract: dependencies.get(contract))
    request = Request({"type": "http", "app": app, "method": "PUT", "path": "/"})
    bot = ResolvedBotContext(10, "personal", "owner", "owner", setup.bot)
    setup.locks.get_lock_info.return_value.lock = SimpleNamespace(holder_user_id="editor")
    await require_team_personal_edit_lock(request, caller_id="editor", bot=bot)
    for holder in ("owner", None):
        setup.locks.get_lock_info.return_value.lock = SimpleNamespace(holder_user_id=holder) if holder else None
        with pytest.raises(BotEditLockRequiredError):
            await require_team_personal_edit_lock(request, caller_id="editor", bot=bot)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"bot_type": "service"}, {"bot_type": "desktop"}, {"active_engine": "aicoding"}, {"active_engine": "claude_code"}, {"space_id": None}])
async def test_extra_guard_preserves_other_flows(setup, change):
    setup.bot.update(change)
    request = Request({"type": "http", "app": FastAPI(), "method": "PUT", "path": "/"})
    bot = ResolvedBotContext(10, "personal", "owner", "owner", setup.bot)
    await require_team_personal_edit_lock(request, caller_id="owner", bot=bot)
    setup.locks.get_lock_info.assert_not_called()


@pytest.mark.asyncio
async def test_owner_config_lock_cannot_be_redirected_by_entity_query(setup):
    from agentclaw.community.adapters.http.openapi_v1.bot_access import require_owned_team_personal_edit_lock
    from agentclaw.community.core.repository.protocols.bot import BotRepository

    repo = Mock()
    repo.list_matches_by_legacy_locator.side_effect = lambda bot_id, actor: [dict(setup.bot)] if actor == 'owner' else []
    app = FastAPI()
    dependencies = {BotRepository: repo, SpaceAccessServiceProtocol: setup.spaces,
                    CollaboratorLockServiceProtocol: setup.locks}
    app.state.injector = SimpleNamespace(get=lambda contract: dependencies.get(contract))
    request = Request({'type': 'http', 'app': app, 'method': 'PUT', 'path': '/',
                       'query_string': b'entity_id=another-owner'})
    setup.locks.get_lock_info.return_value.lock = SimpleNamespace(holder_user_id='editor')
    with pytest.raises(BotEditLockRequiredError):
        await require_owned_team_personal_edit_lock(request, bot_id='personal', caller_id='owner')
    repo.list_matches_by_legacy_locator.assert_called_once_with('personal', 'owner')

"""Real test-profile DI, SQLite, public authentication and collaboration routes."""
import pytest

from fastapi.testclient import TestClient

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.space_service import SpaceServiceProtocol, SpaceMemberServiceProtocol
from agentclaw.community.core.spaces.models import SpaceRole
from agentclaw.community.core.repository.protocols.bot import BotRepository
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import fixtures

from tests.community.adapters.http.openapi_v1.test_principal_seam import KEY, boot_with_key, mint, signing_key  # noqa: F401

app_with_testing_modules = fixtures.app_with_testing_modules
world = fixtures.world


@pytest.mark.usefixtures("signing_key")
def test_team_personal_collaboration_roundtrip(world, app_with_testing_modules):
    owner, editor, reader = 'team-personal-owner', 'team-personal-editor', 'team-personal-reader'
    space = world.get(SpaceServiceProtocol).create_team(name='Personal collaboration', creator_id=owner, create_sc_team=False)
    for user in (editor, reader):
        world.get(SpaceMemberServiceProtocol).add_member(space_id=space.id, actor_id=owner, user_id=user, role=SpaceRole.MEMBER)
    bot = make_bot(world, bot_id='team-personal-lock-flow', owner_id=owner, bot_type='personal', active_engine='openclaw')
    world.get(BotRepository).update_space_by_owner(bot_id=bot['bot_id'], owner_id=owner, space_id=space.id)
    base = '/openapi/v1/bots/' + bot['bot_id']

    with TestClient(app_with_testing_modules, raise_server_exceptions=False) as client:
        boot_with_key(KEY)
        def call(method, suffix='', *, user=owner, status=200, body=None, query=None):
            response = client.request(method, base + suffix,
                params={'user_id': user, 'owner_id': owner, **(query or {})}, json=body,
                headers={PRINCIPAL_HEADER: mint(tenant=None, user_id=user)})
            assert response.status_code == status, response.text
            return response.json().get('data')

        assert call('GET')['space']['kind'] == 'team'
        assert call('GET', '/edit-lock')['can_edit'] is True
        assert call('GET', '/edit-lock', user=reader)['can_edit'] is False
        call('POST', '/edit-lock', user=reader, status=404)
        row = call('POST', '/editors', status=201, body={'editor_user_id': editor, 'role': 'admin'})
        assert call('GET', '/edit-lock', user=editor)['can_edit'] is True
        assert call('POST', '/edit-lock/steal', user=editor)['acquired'] is True
        # Owner-only metadata still requires the same Bot's lock, even with a spoofed locator.
        call('PUT', status=423, body={'bot_desc': 'blocked'}, query={'entity_id': reader})
        assert call('POST', '/edit-lock/steal')['acquired'] is True
        call('POST', '/skill-sets', user=editor, status=423, body={'name': 'stale editor'})
        call('DELETE', '/edit-lock')
        assert call('POST', '/edit-lock', user=editor)['acquired'] is True
        assert call('DELETE', '/edit-lock', user=editor)['released'] is True
        call('DELETE', f"/editors/{row['id']}")
        call('POST', '/edit-lock/steal', user=editor, status=404)

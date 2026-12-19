"""HTTP mode selection preserves old fields and rejects malformed new requests."""
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.cron.router import router
from agentclaw.community.api.cron_relay_service import CronRelayServiceProtocol
from agentclaw.community.api.bot_service import BotServiceProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from tests.community.core.cron.services.test_cron_bot_page import make_service


@pytest.fixture
def client(test_injector):
    service, repo, bots, devices, resolver, transport, _, _ = make_service()
    app = FastAPI()
    app.include_router(router)
    injector = Injector(parent=test_injector)
    injector.binder.bind(CronRelayServiceProtocol, to=service)
    injector.binder.bind(BotServiceProtocol, to=MagicMock())
    repo.list_matches_by_legacy_locator.return_value = []
    injector.binder.bind(BotRepository, to=repo)
    attach_injector(app, injector)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id='actor', staffId='actor', operatorName='Actor')
    return TestClient(app), service, repo, bots, transport


def test_old_and_new_http_fields_use_real_service(client):
    http, _, repo, _, transport = client
    old = http.get('/api/cron').json()
    assert set(old) == {'success', 'data', 'failed_targets', 'message', 'error_code'}
    assert len(old['data']) == 200
    repo.list_for_bot_pagination.assert_not_called()
    transport.reset_mock()
    new = http.get('/api/cron?bot_page=21&bot_page_size=5').json()
    assert set(new) == set(old) | {'total'}
    assert new['total'] == 105 and len(new['data']) == 10
    assert transport.invoke.await_count == 5


@pytest.mark.parametrize('query', [
    'bot_page=1', 'bot_page_size=5', 'bot_page=&bot_page_size=5',
    'bot_page=0&bot_page_size=5', 'bot_page=1&bot_page_size=21',
    'bot_page=1&bot_page_size=5&bot_id=b-1',
    'bot_page=1&bot_page_size=5&owner_id=owner',
    'bot_page=1&bot_page_size=5&device_uuid=device',
    'bot_page=1&bot_page_size=5&operator_id=actor',
    'bot_page=1&bot_page_size=5&runtime_stage=bad',
])
def test_invalid_new_query_never_falls_back(client, query):
    http, _, repo, bots, transport = client
    assert http.get('/api/cron?' + query).status_code == 422
    repo.list_for_bot_pagination.assert_not_called()
    bots.list_bots_by_owner_or_collaborator.assert_not_called()
    transport.invoke.assert_not_called()


def test_metadata_failure_has_no_fabricated_total(client):
    http, _, repo, _, _ = client
    repo.list_for_bot_pagination.side_effect = RuntimeError('metadata down')
    result = http.get('/api/cron?bot_page=1&bot_page_size=5')
    assert result.status_code == 500
    assert 'total' not in result.json()

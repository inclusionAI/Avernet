"""Explicit Notify queries are separate from the historical no-query mode."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from agentclaw.community.core.notify.protocol import NotifyTarget
from agentclaw.community.core.notify.selection import NotifyBotPage, NotifyBotSelection
from agentclaw.community.adapters.http.aicoding.notify_router import BotNotifySummary
from tests.community.api.aicoding.test_notify_router import (
    _create_notify_client, mock_bot_lister as mock_bot_lister, mock_user as mock_user,
)


@pytest.fixture(autouse=True)
def selection_service(test_injector):
    selection = MagicMock(spec=NotifyBotSelection)
    test_injector.binder.bind(NotifyBotSelection, to=selection)
    return selection


@pytest.mark.parametrize('query', [
    'bot_page=1', 'bot_page_size=5', 'bot_page=&bot_page_size=5',
    'bot_page=1&bot_page_size=21', 'bot_page=0&bot_page_size=5',
    'bot_page=1&bot_page_size=5&bot_id=one',
    'bot_page=1&bot_page_size=5&owner_id=owner',
    'bot_id=', 'owner_id=', 'owner_id=owner', 'bot_id=all&owner_id=owner',
])
def test_invalid_query_does_not_enumerate(test_injector, mock_user, mock_bot_lister, query, selection_service):
    client = _create_notify_client(test_injector, mock_user, mock_bot_lister)
    assert client.get('/api/v1/notify?' + query).status_code == 422
    assert mock_bot_lister.mock_calls == []
    assert selection_service.mock_calls == []


def test_modes_preserve_legacy_and_new_owner_fields(test_injector, mock_user, mock_bot_lister, selection_service):
    target = NotifyTarget('one', 'One', 'owner', 'sandbox')
    mock_bot_lister.list_bot_mappings.return_value = [target]
    selection_service.select_bot.return_value = [target]
    selection_service.select_bot_page.return_value = NotifyBotPage([target], 105)
    client = _create_notify_client(test_injector, mock_user, mock_bot_lister)
    summary = BotNotifySummary(bot_id='one', bot_name='One', sandbox_id='sandbox', notifications=[])
    with patch('agentclaw.community.adapters.http.aicoding.notify_router._probe_bot_notify', AsyncMock(return_value=summary)) as probe:
        old = client.get('/api/v1/notify').json()
        assert set(old) == {'success', 'data'} and 'owner_id' not in old['data'][0]
        selection_service.select_bot.assert_not_called()
        selection_service.select_bot_page.assert_not_called()
        mock_bot_lister.reset_mock()
        single = client.get('/api/v1/notify?bot_id=one&owner_id=owner').json()
        assert set(single) == {'success', 'data'} and single['data'][0]['owner_id'] == 'owner'
        selection_service.select_bot.assert_called_once_with('testuser', 'one', 'owner')
        mock_bot_lister.list_bot_mappings.assert_not_called()
        paged = client.get('/api/v1/notify?bot_page=21&bot_page_size=5').json()
        assert paged['total'] == 105 and paged['data'][0]['owner_id'] == 'owner'
        selection_service.select_bot_page.assert_called_once_with('testuser', 21, 5)
        selection_service.select_bot_page.return_value = NotifyBotPage([], 105)
        probe.reset_mock()
        assert client.get('/api/v1/notify?bot_page=22&bot_page_size=5').json() == {'success': True, 'data': [], 'total': 105}
        probe.assert_not_called()


@pytest.mark.parametrize('query', ['bot_id=one', 'bot_page=1&bot_page_size=5'])
@pytest.mark.parametrize('error,status', [
    (PermissionError('unavailable'), 403),
    (RuntimeError('metadata unavailable'), 500),
])
def test_selection_failure_has_no_fabricated_total(
    test_injector, mock_user, mock_bot_lister, query, error, status, selection_service,
):
    selection_service.select_bot.side_effect = error
    selection_service.select_bot_page.side_effect = error
    client = _create_notify_client(test_injector, mock_user, mock_bot_lister)
    with patch('agentclaw.community.adapters.http.aicoding.notify_router._probe_bot_notify', AsyncMock()) as probe:
        response = client.get('/api/v1/notify?' + query)
        assert response.status_code == status
        assert 'total' not in response.json()
        probe.assert_not_called()


def test_real_selection_only_resolves_and_queries_requested_page(test_injector, mock_user):
    from types import SimpleNamespace
    from unittest.mock import call
    from agentclaw.community.core.devices.services.device_context_resolver import DeviceContextResolver
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
    from agentclaw.community.utils.env_utils import get_current_env

    bots, bindings, resolver = MagicMock(), MagicMock(), MagicMock()
    bots.list_for_bot_pagination.return_value = [
        dict(
            id=i, bot_id=f'b-{i}', owner_id='owner',
            active_engine='aicoding', binding_id=i + 1,
        )
        for i in range(105)
    ]
    bindings.get_by_ids.side_effect = lambda ids: [
        SimpleNamespace(
            id=i, status='ACTIVE', env=get_current_env(),
            entity_type='staff', device_id='sandbox', device_props={},
        )
        for i in ids
    ]
    resolver.resolve_for_bot.return_value = SimpleNamespace(
        provider='arca', bot_type='personal', conn_info={'url': 'http://unused'},
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(return_value={'success': True, 'data': []})
    test_injector.binder.bind(DeviceContextResolver, to=resolver)
    test_injector.binder.bind(DeviceAdapterTransport, to=transport)
    test_injector.binder.bind(NotifyBotSelection, to=NotifyBotSelection(bots, bindings))
    legacy = MagicMock()
    client = _create_notify_client(test_injector, mock_user, legacy)
    response = client.get('/api/v1/notify?bot_page=21&bot_page_size=5')
    assert response.status_code == 200
    assert response.json()['total'] == 105
    assert resolver.resolve_for_bot.call_args_list == [call(f'b-{i}', 'owner') for i in range(100, 105)]
    assert transport.invoke.await_count == 5
    assert bindings.get_by_ids.call_count == 1
    resolver.reset_mock()
    transport.invoke.reset_mock()

    # A same-owner namesake with an unsupported engine must not poison the page.
    bots.list_for_bot_pagination.return_value = [
        dict(id=1, bot_id='default', owner_id='owner',
             active_engine='aicoding', binding_id=1),
        dict(id=2, bot_id='default', owner_id='owner',
             active_engine='openclaw', binding_id=2),
    ]
    response = client.get('/api/v1/notify?bot_page=1&bot_page_size=5')
    assert response.status_code == 200
    assert response.json()['total'] == 1
    resolver.reset_mock()
    transport.invoke.reset_mock()
    bindings.reset_mock()

    bots.list_for_bot_pagination.return_value = [
        dict(id=1, bot_id='one', owner_id='owner',
             active_engine='openclaw', binding_id=1),
    ]
    response = client.get('/api/v1/notify?bot_id=one&owner_id=owner')
    assert response.json() == {'success': True, 'data': []}
    bots.list_for_bot_pagination.assert_called_with('testuser', bot_id='one', owner_id='owner')
    bindings.get_by_ids.assert_not_called()
    resolver.resolve_for_bot.assert_not_called()
    transport.invoke.assert_not_called()

    legacy.list_bot_mappings.assert_not_called()

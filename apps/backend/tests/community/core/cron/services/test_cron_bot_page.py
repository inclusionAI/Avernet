"""Real aggregation with dependency replacements, not mocked relay internals."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.cron.errors import CronRelayError
from agentclaw.community.core.cron.services.cron_relay import CronRelayService


def make_service():
    bots, repo, devices, resolver, bindings, publishes = [MagicMock() for _ in range(6)]
    devices.get_device.return_value = {'status': 'ACTIVE', 'device_provider': 'local'}
    resolver.resolve_for_bot.side_effect = lambda bot, owner: SimpleNamespace(conn_info={'bot': bot})
    transport = MagicMock()
    transport.invoke = AsyncMock(side_effect=lambda *a, **kw: {'success': True, 'data': [{'id': 't1'}, {'id': 't2'}]})
    service = CronRelayService(bots, devices, transport, resolver, MagicMock(), publishes, bindings, MagicMock(), repo)
    rows = [dict(id=i, bot_id=f'b-{i}', owner_id='owner', bot_type='personal', binding_id=i+1) for i in range(105)]
    repo.list_for_bot_pagination.return_value = rows
    bots.list_bots_by_owner_or_collaborator.return_value = {'items': rows[:100]}
    return service, repo, bots, devices, resolver, transport, bindings, publishes


@pytest.mark.asyncio
async def test_only_selected_page_prepares_and_queries_and_total_counts_bots():
    svc, repo, bots, devices, resolver, transport, bindings, publishes = make_service()
    for row in repo.list_for_bot_pagination.return_value[:100]:
        row.update(bot_type='service', call_type='caller')
    result = await svc.list_crons_by_bot_page('actor', 'actor', 21, 5)
    assert result['total'] == 105 and len(result['data']) == 10
    assert {c.args[0] for c in resolver.resolve_for_bot.call_args_list} == {f'b-{i}' for i in range(100, 105)}
    assert devices.get_device.call_count == transport.invoke.await_count == 5
    bots.list_bots_by_owner_or_collaborator.assert_not_called()
    bindings.resolve.assert_not_called()
    publishes.get_latest_by_source_bot_and_status.assert_not_called()
    for dep in (devices, resolver, transport):
        dep.reset_mock()
    assert await svc.list_crons_by_bot_page('actor', 'actor', 22, 5) == {
        'success': True, 'data': [], 'total': 105, 'failed_targets': []}
    assert devices.mock_calls == resolver.mock_calls == transport.mock_calls == []


@pytest.mark.asyncio
async def test_page_prefetches_only_selected_bindings_and_keeps_bot_total():
    svc, _, _, devices, _, transport, _, _ = make_service()
    devices.get_devices_by_ids.return_value = {
        key: {'status': 'ACTIVE', 'device_provider': 'local'} for key in (3, 4)
    }

    result = await svc.list_crons_by_bot_page('actor', 'actor', 2, 2)

    devices.get_devices_by_ids.assert_called_once_with(binding_ids=[3, 4])
    devices.get_device.assert_not_called()
    assert transport.invoke.await_count == 2
    assert {item['bot_id'] for item in result['data']} == {'b-2', 'b-3'}
    assert len(result['data']) == 4
    assert result['total'] == 105


@pytest.mark.asyncio
async def test_legacy_still_uses_old_enumeration_and_task_total():
    svc, repo, bots, _, _, transport, _, _ = make_service()
    result = await svc.list_all_crons('actor', 'actor')
    assert len(result['data']) == result['total'] == 200
    assert transport.invoke.await_count == 100
    bots.list_bots_by_owner_or_collaborator.assert_called_once_with('actor', page=1, page_size=100)
    repo.list_for_bot_pagination.assert_not_called()
    bots.list_bots_by_owner_or_collaborator.return_value = {'items': []}
    assert await svc.list_all_crons('actor', 'actor') == {'success': True, 'data': [], 'total': 0}


@pytest.mark.asyncio
async def test_failure_and_empty_content_do_not_change_total_or_fill_page():
    svc, repo, _, devices, _, transport, _, _ = make_service()
    repo.list_for_bot_pagination.return_value[0]['active_engine'] = 'hermes'
    devices.get_device.side_effect = RuntimeError('offline')
    result = await svc.list_crons_by_bot_page('actor', 'actor', 1, 5)
    assert result['total'] == 104 and result['data'] == [] and len(result['failed_targets']) == 5
    assert devices.get_device.call_count == 5
    transport.invoke.assert_not_called()
    repo.list_for_bot_pagination.side_effect = RuntimeError('metadata unavailable')
    with pytest.raises(RuntimeError, match='metadata unavailable'):
        await svc.list_crons_by_bot_page('actor', 'actor', 1, 5)


@pytest.mark.asyncio
async def test_same_owner_personal_and_service_default_are_distinct():
    svc, repo, _, _, _, transport, _, _ = make_service()
    repo.list_for_bot_pagination.return_value = [
        dict(id=1, bot_id='default', owner_id='owner', bot_type='personal',
             binding_id=1, active_engine='openclaw'),
        dict(id=2, bot_id='default', owner_id='owner', bot_type='service',
             binding_id=2, active_engine='openclaw'),
    ]

    result = await svc.list_crons_by_bot_page('actor', 'actor', 1, 1)

    assert result['total'] == 2
    assert len(result['data']) == 2
    assert transport.invoke.await_count == 1


@pytest.mark.asyncio
async def test_ineligible_namesake_is_filtered_before_the_locator_guard():
    svc, repo, _, _, _, transport, _, _ = make_service()
    repo.list_for_bot_pagination.return_value = [
        dict(id=1, bot_id='default', owner_id='owner', bot_type='personal',
             binding_id=1, active_engine='openclaw'),
        dict(id=2, bot_id='default', owner_id='owner', bot_type='service',
             binding_id=2, active_engine='hermes'),
    ]

    result = await svc.list_crons_by_bot_page('actor', 'actor', 1, 5)

    assert result['total'] == 1
    assert len(result['data']) == 2
    assert transport.invoke.await_count == 1


@pytest.mark.asyncio
async def test_same_owner_same_type_duplicate_still_fails_closed():
    svc, repo, _, _, _, _, _, _ = make_service()
    repo.list_for_bot_pagination.return_value = [
        dict(id=1, bot_id='default', owner_id='owner', bot_type='personal',
             binding_id=1, active_engine='openclaw'),
        dict(id=2, bot_id='default', owner_id='owner', bot_type='personal',
             binding_id=2, active_engine='openclaw'),
    ]

    with pytest.raises(CronRelayError) as exc:
        await svc.list_crons_by_bot_page('actor', 'actor', 1, 5)

    assert exc.value.error_code == 409


@pytest.mark.asyncio
async def test_runtime_stage_filters_only_the_selected_page_without_backfill():
    svc, _, _, _, _, transport, _, _ = make_service()

    result = await svc.list_crons_by_bot_page(
        'actor', 'actor', 1, 5, runtime_stage='online',
    )

    assert result == {
        'success': True, 'data': [], 'total': 105, 'failed_targets': [],
    }
    assert transport.invoke.await_count == 0

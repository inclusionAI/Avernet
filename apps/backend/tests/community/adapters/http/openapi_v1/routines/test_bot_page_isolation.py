"""Both OpenAPI lists exercise real old aggregation and retain task pagination."""

import pytest
from starlette.requests import Request
from agentclaw.community.adapters.http.openapi_v1.contracts import PageParams
from agentclaw.community.adapters.http.openapi_v1.routines.owner_router import list_owner_routines
from agentclaw.community.adapters.http.openapi_v1.routines.router import list_routines
from tests.community.adapters.http.openapi_v1.routines.test_owner_routines import _human
from tests.community.core.cron.services.test_cron_bot_page import make_service


@pytest.mark.asyncio
async def test_owner_openapi_still_counts_and_pages_converted_tasks():
    service, repo, _, _, _, transport, _, _ = make_service()
    result = await list_owner_routines(
        page=PageParams(page=40, page_size=5), owner_id='owner', caller=_human('owner'),
        request=Request({'type': 'http', 'method': 'GET', 'path': '/openapi/v1/bots/single/routines', 'headers': []}), factory=service,
    )
    data = result.model_dump()['data']
    assert set(data) == {'total', 'items'}
    assert data['total'] == 200 and len(data['items']) == 5
    assert data['items'][-1]['bot_id'] == 'b-99'
    assert data['items'][-1]['routine_id'] == 't2'
    assert data['items'][-1]['runtime_stage'] is None  # Legacy personal-Bot shaping.
    assert transport.invoke.await_count == 100
    repo.list_for_bot_pagination.assert_not_called()


@pytest.mark.asyncio
async def test_single_openapi_keeps_task_total_stage_conversion_and_failure_field():
    service, repo, bots, _, _, transport, _, publishes = make_service()
    publishes.get_latest_by_source_bot_and_status.return_value = None
    bots.get_bot.return_value = dict(id=1, bot_id='single', owner_id='owner', bot_type='service', binding_id=1)
    result = await list_routines(
        page=PageParams(page=2, page_size=1), user_id='actor', owner_id='owner',
        bot_id='single', runtime_stage='draft', request=Request({'type': 'http', 'method': 'GET', 'path': '/openapi/v1/bots/single/routines', 'headers': []}), factory=service,
    )
    data = result.model_dump()['data']
    assert set(data) == {'total', 'items', 'failed_targets'}
    assert data['total'] == 2 and data['failed_targets'] == []
    assert len(data['items']) == 1
    assert data['items'][0]['routine_id'] == 't2'
    assert data['items'][0]['owner_id'] == 'owner'
    assert data['items'][0]['runtime_stage'] == 'draft'
    assert transport.invoke.await_count == 1
    repo.list_for_bot_pagination.assert_not_called()

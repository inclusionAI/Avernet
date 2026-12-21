from __future__ import annotations

from datetime import date

import pytest
from fastapi import Request, Response

from agentclaw.community.adapters.http.openapi_v1.task.todos.usage_stats_router import (
    get_todo_usage_stats,
    record_todo_usage_event,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.usage_stats_schemas import (
    RecordTodoUsageEventRequest,
    parse_usage_dimensions,
)
from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.usage_stats_models import (
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventRecord,
    TodoUsageQueryResult,
    TodoUsageStat,
)


class FakeService:
    def __init__(self) -> None:
        self.recorded: dict[str, object] | None = None
        self.queried: dict[str, object] | None = None

    def record_event(self, **kwargs) -> TodoUsageEventRecord:
        self.recorded = kwargs
        return TodoUsageEventRecord(
            event_id="todouse_1",
            action=kwargs["action"],
            space_id=kwargs["space_id"],
            user_id=kwargs["user_id"],
            event_date=date(2026, 12, 21),
            todo_id=kwargs["todo_id"],
        )

    def query(self, **kwargs) -> TodoUsageQueryResult:
        self.queried = kwargs
        return TodoUsageQueryResult(
            buckets=(
                TodoUsageStat(
                    pv=3,
                    uv=2,
                    event_date=date(2026, 12, 21),
                    action=TodoUsageAction.LIST_VIEW,
                ),
            ),
            total_pv=3,
            total_uv=2,
        )


def _request(method: str, path: str) -> Request:
    request = Request(scope={"type": "http", "method": method, "path": path})
    request.state.trace_id = "trace-usage"
    return request


def test_parse_usage_dimensions_supports_aliases_and_module_summary():
    assert parse_usage_dimensions(None) == (
        TodoUsageDimension.DATE,
        TodoUsageDimension.ACTION,
    )
    assert parse_usage_dimensions("") == ()
    assert parse_usage_dimensions("date, space_id,todo,action_type") == (
        TodoUsageDimension.DATE,
        TodoUsageDimension.ACTION,
        TodoUsageDimension.SPACE,
        TodoUsageDimension.TODO,
    )
    with pytest.raises(ValidationError):
        parse_usage_dimensions("user")


@pytest.mark.asyncio
async def test_record_usage_event_uses_verified_principal_identity():
    service = FakeService()
    response = Response()

    payload = await record_todo_usage_event(
        body=RecordTodoUsageEventRequest(
            action=TodoUsageAction.DETAIL_VIEW,
            space_id=7,
            todo_id="todo_1",
            client_event_id="client_1",
        ),
        request=_request("POST", "/openapi/v1/collaboration/tasks/todos/usage-events"),
        response=response,
        principal={"user_id": "user_1"},
        user_id="user_1",
        service=service,
    )

    assert response.status_code == 201
    assert payload.code == 201000
    assert payload.data.action is TodoUsageAction.DETAIL_VIEW
    assert payload.data.todo_id == "todo_1"
    assert service.recorded == {
        "action": TodoUsageAction.DETAIL_VIEW,
        "space_id": 7,
        "user_id": "user_1",
        "todo_id": "todo_1",
        "client_event_id": "client_1",
    }


@pytest.mark.asyncio
async def test_usage_stats_query_returns_totals_and_buckets():
    service = FakeService()

    payload = await get_todo_usage_stats(
        request=_request("GET", "/openapi/v1/collaboration/tasks/todos/usage-stats"),
        principal={"user_id": "user_1"},
        user_id="user_1",
        date_from=date(2026, 12, 21),
        date_to=date(2026, 12, 21),
        action=TodoUsageAction.LIST_VIEW,
        space_id=7,
        todo_id=None,
        group_by="date,action",
        service=service,
    )

    assert payload.code == 200000
    assert payload.data.totals.pv == 3
    assert payload.data.totals.uv == 2
    assert payload.data.group_by == ["date", "action"]
    assert payload.data.buckets[0].pv == 3
    assert payload.data.buckets[0].uv == 2
    assert service.queried == {
        "actor_id": "user_1",
        "date_from": date(2026, 12, 21),
        "date_to": date(2026, 12, 21),
        "dimensions": (TodoUsageDimension.DATE, TodoUsageDimension.ACTION),
        "action": TodoUsageAction.LIST_VIEW,
        "space_id": 7,
        "todo_id": None,
    }

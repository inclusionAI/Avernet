from __future__ import annotations

from typing import Any

import pytest

from agentclaw.community.adapters.http.openapi_v1.task.todos.user_action_event_router import (
    create_todo_user_action_event,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.user_action_event_schemas import (
    CreateTodoUserActionEventRequest,
)
from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventAppendResult,
    TodoUserActionEventName,
    TodoUserActionEventRecord,
)
from datetime import date, datetime


def _request() -> Any:
    from fastapi import Request

    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/openapi/v1/collaboration/tasks/todos/user-action-events",
        }
    )
    request.state.trace_id = "trace-todo-user-action"
    return request


class _Service:
    def __init__(self, created: bool) -> None:
        self.created = created

    async def record_event(self, **kwargs):
        return TodoUserActionEventAppendResult(
            TodoUserActionEventRecord(
                event_id=kwargs["event_id"],
                event_name=TodoUserActionEventName.DETAIL_VIEW,
                actor_id=kwargs["actor_id"],
                space_id=kwargs.get("space_id"),
                todo_id=kwargs.get("todo_id"),
                occurred_at=datetime(2026, 12, 21, 8, 30),
                stat_date=date(2026, 12, 21),
            ),
            self.created,
        )


@pytest.mark.asyncio
async def test_route_uses_principal_actor_and_returns_created() -> None:
    result = await create_todo_user_action_event(
        body=CreateTodoUserActionEventRequest(
            event_id="evt_route",
            event_name="todo_detail_view",
            space_id=7,
            todo_id="todo_1",
        ),
        request=_request(),
        principal={"user_id": "149844"},
        user_id="149844",
        service=_Service(created=True),
    )

    assert result.data.event_id == "evt_route"
    assert result.data.event_name == "todo_detail_view"
    assert result.data.created is True


@pytest.mark.asyncio
async def test_route_reports_retries_as_not_created() -> None:
    result = await create_todo_user_action_event(
        body=CreateTodoUserActionEventRequest(
            event_id="evt_route",
            event_name="todo_detail_view",
            space_id=7,
            todo_id="todo_1",
        ),
        request=_request(),
        principal={"user_id": "149844"},
        user_id="149844",
        service=_Service(created=False),
    )

    assert result.data.created is False

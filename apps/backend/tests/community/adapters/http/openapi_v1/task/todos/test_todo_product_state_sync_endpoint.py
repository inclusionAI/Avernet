from __future__ import annotations

from typing import Any

import pytest

from agentclaw.community.adapters.http.openapi_v1.task.todos.state_sync_router import (
    sync_todo_product_state,
)
from agentclaw.community.core.task.todos.notification_models import (
    TodoNotificationPublishStatus,
)
from agentclaw.community.core.task.todos.product_state_sync_models import (
    TodoProductStateSyncResult,
)


def _request() -> Any:
    from fastapi import Request

    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/openapi/v1/collaboration/tasks/todos/todo_1/product-state/sync",
        }
    )
    request.state.trace_id = "trace-todo"
    return request


class _TodoReference:
    pass


class _TodoService:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] | None = None
        self.todo = _TodoReference()

    def get_todo(self, **kwargs: Any):
        self.kwargs = kwargs
        return self.todo


class _StateSyncService:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] | None = None

    async def sync_todo(self, **kwargs: Any):
        self.kwargs = kwargs
        return TodoProductStateSyncResult(
            todo_id="todo_1",
            synced=True,
            transitioned=True,
            notification_status=TodoNotificationPublishStatus.PUBLISHED,
        )


@pytest.mark.asyncio
async def test_product_state_sync_route_loads_todo_for_the_verified_user():
    todo_service = _TodoService()
    state_sync_service = _StateSyncService()

    result = await sync_todo_product_state(
        todo_id="todo_1",
        request=_request(),
        principal={"user_id": "human_1"},
        user_id="human_1",
        todo_service=todo_service,
        state_sync_service=state_sync_service,
    )

    assert todo_service.kwargs == {"todo_id": "todo_1", "actor_id": "human_1"}
    assert state_sync_service.kwargs is not None
    assert state_sync_service.kwargs["todo"] is todo_service.todo
    assert state_sync_service.kwargs["now"].tzinfo is not None
    assert result.data.todo_id == "todo_1"
    assert result.data.synced is True
    assert result.data.transitioned is True
    assert result.data.notification_status == "published"

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import Request

from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
    ProcessTodoAutoImportItemRequest,
)
from agentclaw.community.adapters.http.task.todos.auto_import_agent_internal_router import (
    process_dima_auto_import_item,
)
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportProcessResult,
    TodoAutoImportProgressRecord,
    TodoAutoImportProgressStatus,
)


class _ProcessService:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def process_item(self, **kwargs: Any) -> TodoAutoImportProcessResult:
        self.calls.append(kwargs)
        progress = TodoAutoImportProgressRecord(
            progress_id="progress_1",
            rule_id=kwargs["rule_id"],
            source_container_id=kwargs["source"].container_id,
            source_item_id=kwargs["source"].item_id,
            source_updated_at=datetime(2026, 11, 29, tzinfo=timezone.utc),
            status=TodoAutoImportProgressStatus.IMPORTED,
            todo_id="todo_1",
            detail="created",
            created_at=datetime(2026, 11, 29, tzinfo=timezone.utc),
            updated_at=datetime(2026, 11, 29, tzinfo=timezone.utc),
        )
        return TodoAutoImportProcessResult(todo_id="todo_1", progress=progress)


def test_process_item_route_delegates_to_service() -> None:
    import asyncio

    service = _ProcessService()
    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/rule_1/items/process",
        }
    )
    request.state.trace_id = "trace_1"
    body = ProcessTodoAutoImportItemRequest(
        title="Imported task",
        description="Created by the scheduler Bot",
        source={
            "type": "dima",
            "container_id": "W1",
            "item_id": "item_1",
            "updated_at": "2026-11-29T08:00:00+00:00",
            "metadata": {"processor_id": "user_1"},
        },
        cursor_updated_at="2026-11-29T08:00:00+00:00",
    )

    result = asyncio.run(
        process_dima_auto_import_item(
            rule_id="rule_1", body=body, request=request, service=service
        )
    )

    assert service.calls[0]["rule_id"] == "rule_1"
    assert service.calls[0]["title"] == "Imported task"
    assert result.data is not None
    assert result.data.status == "imported"
    assert result.data.todo_id == "todo_1"

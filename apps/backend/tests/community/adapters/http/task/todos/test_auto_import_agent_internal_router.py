from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from fastapi import Request

from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
    CompleteTodoAutoImportScanRequest,
    ProcessTodoAutoImportItemRequest,
)
from agentclaw.community.adapters.http.task.todos.auto_import_agent_internal_router import (
    complete_dima_auto_import_scan,
    process_dima_auto_import_item,
)
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportProcessResult,
    TodoAutoImportProgressRecord,
    TodoAutoImportProgressStatus,
    TodoAutoImportRuleRecord,
    TodoAutoImportRuleStatus,
    TodoAutoImportScheduleType,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def _rule() -> TodoAutoImportRuleRecord:
    return TodoAutoImportRuleRecord(
        rule_id="rule_1",
        space_id=7,
        name="自动导入",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
        trigger_interval_seconds=1800,
        schedule_type=TodoAutoImportScheduleType.INTERVAL,
        cron_expression="*/30 * * * *",
        timeout_secs=1800,
        status=TodoAutoImportRuleStatus.ENABLED,
        cursor_updated_at=NOW,
        created_by="user_1",
        created_at=NOW,
        updated_at=NOW,
    )


class _Service:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.complete_scan_calls: list[dict[str, Any]] = []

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

    def complete_scan(self, **kwargs: Any) -> TodoAutoImportRuleRecord:
        self.complete_scan_calls.append(kwargs)
        return replace(_rule(), cursor_updated_at=kwargs["cursor_updated_at"])


def test_process_item_route_delegates_to_service() -> None:
    import asyncio

    service = _Service()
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
            "metadata": {
                "processor_id": "user_1",
                "processor_name": "负责人",
            },
        },
    )

    result = asyncio.run(
        process_dima_auto_import_item(
            rule_id="rule_1", body=body, request=request, service=service
        )
    )

    assert service.calls[0]["rule_id"] == "rule_1"
    assert service.calls[0]["title"] == "Imported task"
    assert "cursor_updated_at" not in service.calls[0]
    assert result.data is not None
    assert result.data.status == "imported"
    assert result.data.todo_id == "todo_1"


def test_complete_scan_route_delegates_to_service() -> None:
    import asyncio

    service = _Service()
    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/rule_1/scan-complete",
        }
    )
    request.state.trace_id = "trace_1"
    body = CompleteTodoAutoImportScanRequest(
        cursor_updated_at="2026-11-29T08:00:00+00:00",
    )

    result = asyncio.run(
        complete_dima_auto_import_scan(
            rule_id="rule_1", body=body, request=request, service=service
        )
    )

    assert service.complete_scan_calls == [
        {"rule_id": "rule_1", "cursor_updated_at": body.cursor_updated_at}
    ]
    assert result.data is not None
    assert result.data.status == "enabled"

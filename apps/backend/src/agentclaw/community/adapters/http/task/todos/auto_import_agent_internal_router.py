"""Trusted internal facade for automatic Dima Todo item processing."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Request
from fastapi.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
    CompleteTodoAutoImportScanRequest,
    ProcessTodoAutoImportItemRequest,
    TodoAutoImportProcessItemResponse,
    TodoAutoImportRuleResponse,
)
from agentclaw.community.api.task.todo_auto_import_service import (
    TodoAutoImportServiceProtocol,
)
from agentclaw.community.core.task.todos.source_models import TodoSourceInput
from agentclaw.community.di import Injected

router = APIRouter(
    prefix="/todos",
    tags=["todo-auto-import-agent-internal"],
)


@router.post(
    "/sources/dima/auto-import-rules/{rule_id}/items/process",
    response_model=Envelope[TodoAutoImportProcessItemResponse],
)
@envelope_errors
async def process_dima_auto_import_item(
    rule_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=64,
            description="Automatic Dima import rule identifier.",
        ),
    ],
    body: ProcessTodoAutoImportItemRequest,
    request: Request,
    service: TodoAutoImportServiceProtocol = Injected(TodoAutoImportServiceProtocol),
) -> Envelope[TodoAutoImportProcessItemResponse]:
    """Create one rule-bound Todo and persist its source-version checkpoint."""
    result = await run_in_threadpool(
        service.process_item,
        rule_id=rule_id,
        title=body.title,
        description=body.description,
        trace_id=(
            getattr(request.state, "trace_id", None)
            or request.headers.get("x-trace-id")
        ),
        source=TodoSourceInput(
            source_type=body.source.type,
            container_id=body.source.container_id,
            item_id=body.source.item_id,
            url=body.source.url,
            updated_at=body.source.updated_at,
            source_owner_id=body.source.source_owner_id,
            source_owner_name=body.source.source_owner_name,
            source_status=body.source.source_status,
            priority=body.source.priority,
            created_at=body.source.created_at,
            completed_at=body.source.completed_at,
            metadata=body.source.metadata,
        ),
    )
    return envelope(TodoAutoImportProcessItemResponse.from_result(result), request)


@router.post(
    "/sources/dima/auto-import-rules/{rule_id}/scan-complete",
    response_model=Envelope[TodoAutoImportRuleResponse],
)
@envelope_errors
async def complete_dima_auto_import_scan(
    rule_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=64,
            description="Automatic Dima import rule identifier.",
        ),
    ],
    body: CompleteTodoAutoImportScanRequest,
    request: Request,
    service: TodoAutoImportServiceProtocol = Injected(TodoAutoImportServiceProtocol),
) -> Envelope[TodoAutoImportRuleResponse]:
    """Advance the rule cursor after the agent completes the configured scan."""
    rule = await run_in_threadpool(
        service.complete_scan,
        rule_id=rule_id,
        cursor_updated_at=body.cursor_updated_at,
    )
    return envelope(TodoAutoImportRuleResponse.from_record(rule), request)


__all__ = ["router"]

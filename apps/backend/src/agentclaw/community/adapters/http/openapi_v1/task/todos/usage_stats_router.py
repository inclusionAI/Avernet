"""Public Todo usage PV/UV telemetry and aggregation routes."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    USER_ID_DESCRIPTION,
    call_user,
    refuse_app_only_caller,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    created,
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.todo_usage_stats_service import (
    TodoUsageStatsServiceProtocol,
)
from agentclaw.community.core.task.todos.usage_stats_models import (
    MAX_USAGE_TODO_ID_LENGTH,
    TodoUsageAction,
    business_today,
)
from agentclaw.community.di import Injected

from .usage_stats_schemas import (
    RecordTodoUsageEventRequest,
    TodoUsageEventResponse,
    TodoUsageStatsResponse,
    parse_usage_dimensions,
)

router = APIRouter(
    prefix="/openapi/v1/collaboration/tasks/todos",
    tags=["todos"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)
PrincipalDep = Annotated[Principal, Depends(require_principal)]


@router.post("/usage-events", response_model=Envelope[TodoUsageEventResponse])
@envelope_errors
async def record_todo_usage_event(
    body: RecordTodoUsageEventRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoUsageStatsServiceProtocol = Injected(TodoUsageStatsServiceProtocol),
) -> Envelope[TodoUsageEventResponse]:
    """Record one explicit user-initiated Todo workbench action.

    The frontend calls this exactly once per user action. Background list or
    detail polling never calls it, and failed create/import operations do not
    reach it, so PV/UV stay free of automatic traffic.
    """
    actor_id = call_user(user_id=user_id, principal=principal)
    record = await run_in_threadpool(  # allow-run-in-threadpool
        service.record_event,
        action=body.action,
        space_id=body.space_id,
        user_id=actor_id,
        todo_id=body.todo_id,
        client_event_id=body.client_event_id,
    )
    response.status_code = 201
    return created(TodoUsageEventResponse.from_record(record), request)


@router.get("/usage-stats", response_model=Envelope[TodoUsageStatsResponse])
@envelope_errors
async def get_todo_usage_stats(
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    date_from: date | None = Query(
        default=None,
        description="First natural day (inclusive) in the product business timezone.",
    ),
    date_to: date | None = Query(
        default=None,
        description="Last natural day (inclusive) in the product business timezone.",
    ),
    action: TodoUsageAction | None = Query(
        default=None,
        description="Only aggregate this user-initiated behaviour.",
    ),
    space_id: int | None = Query(
        default=None,
        gt=0,
        description="Only aggregate usage inside this Product Space.",
    ),
    todo_id: str | None = Query(
        default=None,
        max_length=MAX_USAGE_TODO_ID_LENGTH,
        description="Only aggregate usage for this Todo.",
    ),
    group_by: str | None = Query(
        default=None,
        description=(
            "Comma-separated dimensions from date,action,space,todo. "
            "Omit for date+action; pass an empty value for one module summary bucket."
        ),
    ),
    service: TodoUsageStatsServiceProtocol = Injected(TodoUsageStatsServiceProtocol),
) -> Envelope[TodoUsageStatsResponse]:
    """Return module totals and buckets for the requested dimensions."""
    actor_id = call_user(user_id=user_id, principal=principal)
    dimensions = parse_usage_dimensions(group_by)
    result = await run_in_threadpool(  # allow-run-in-threadpool
        service.query,
        actor_id=actor_id,
        date_from=date_from,
        date_to=date_to,
        dimensions=dimensions,
        action=action,
        space_id=space_id,
        todo_id=todo_id,
    )
    effective_from = date_from or business_today()
    effective_to = date_to or business_today()
    return envelope(
        TodoUsageStatsResponse.from_result(
            result,
            date_from=effective_from,
            date_to=effective_to,
            dimensions=dimensions,
        ),
        request,
    )


__all__ = ["router"]

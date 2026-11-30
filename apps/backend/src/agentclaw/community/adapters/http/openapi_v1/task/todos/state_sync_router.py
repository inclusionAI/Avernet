"""Targeted Product state synchronization route for one Todo."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    call_user,
    USER_ID_DESCRIPTION,
    refuse_app_only_caller,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.todo_product_state_sync_service import (
    TodoProductStateSyncServiceProtocol,
)
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.di import Injected

from .schemas import TodoProductStateSyncResponse

router = APIRouter(
    prefix="/openapi/v1/collaboration/tasks/todos",
    tags=["todos"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)

PrincipalDep = Annotated[Principal, Depends(require_principal)]


@router.post(
    "/{todo_id}/product-state/sync",
    response_model=Envelope[TodoProductStateSyncResponse],
)
@envelope_errors
async def sync_todo_product_state(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    todo_service: TodoServiceProtocol = Injected(TodoServiceProtocol),
    state_sync_service: TodoProductStateSyncServiceProtocol = Injected(
        TodoProductStateSyncServiceProtocol
    ),
) -> Envelope[TodoProductStateSyncResponse]:
    """Synchronously reconcile one visible Product Todo and its notifications."""
    actor_id = call_user(user_id=user_id, principal=principal)
    todo = await run_in_threadpool(  # allow-run-in-threadpool
        todo_service.get_todo,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    result = await state_sync_service.sync_todo(
        todo=todo,
        now=datetime.now(timezone.utc),
    )
    return envelope(TodoProductStateSyncResponse.from_record(result), request)

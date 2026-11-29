"""Non-production Todo status preview route.

This is a debug-only product display aid: it persists the six A-owned Todo
states without preparing or executing any Product runtime stage.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    Envelope,
    USER_SCOPED_ERROR_RESPONSES,
)
from agentclaw.community.adapters.http.openapi_v1.errors import UserIdMismatchError
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    USER_ID_DESCRIPTION,
    caller_owner_id,
    refuse_app_only_caller,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.di import Injected
from agentclaw.community.utils.env_utils import get_current_env

from .schemas import TodoResponse, TodoStatusSchema

PrincipalDep = Annotated[Principal, Depends(require_principal)]


def call_user(*, user_id: str, principal: Principal) -> str:
    """Confirm the named owner is the verified Human and return it."""
    owner_id = caller_owner_id(principal)
    if user_id != owner_id:
        raise UserIdMismatchError(
            f"named user_id does not match authenticated owner {owner_id}"
        )
    return owner_id


router = APIRouter(
    prefix="/openapi/v1/collaboration/tasks/todos",
    tags=["todos"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)


@router.post(
    "/{todo_id}/simulate-status",
    response_model=Envelope[TodoResponse],
    responses=USER_SCOPED_ERROR_RESPONSES,
)
@envelope_errors
async def simulate_todo_status(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    status: TodoStatusSchema = Query(
        description="Target A-owned product state for display preview only."
    ),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[TodoResponse]:
    """Change only the stored Todo product state outside production."""
    if get_current_env() == "prod":
        raise HTTPException(
            status_code=403,
            detail="status preview is disabled in production",
        )
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(
        service.simulate_status,
        todo_id=todo_id,
        actor_id=actor_id,
        status=status,
    )
    return envelope(TodoResponse.from_record(result), request)

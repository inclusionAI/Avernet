"""Todo detail and caller-relative follower routes."""

from __future__ import annotations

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
    refuse_app_only_caller,
    USER_ID_DESCRIPTION,
    caller_user_display_name,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.todo_follower_service import (
    TodoFollowerServiceProtocol,
)
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.api.task.todo_stage_service import TodoStageServiceProtocol
from agentclaw.community.di import Injected

from .detail_schemas import TodoDetailResponse
from .follower_schemas import TodoFollowerStateResponse

router = APIRouter(
    prefix="/openapi/v1/collaboration/tasks/todos",
    tags=["todos"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)
PrincipalDep = Annotated[Principal, Depends(require_principal)]


@router.get("/{todo_id}", response_model=Envelope[TodoDetailResponse])
@envelope_errors
async def get_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
    stage_service: TodoStageServiceProtocol = Injected(TodoStageServiceProtocol),
    follower_service: TodoFollowerServiceProtocol = Injected(
        TodoFollowerServiceProtocol
    ),
) -> Envelope[TodoDetailResponse]:
    """Return one Todo visible to the authenticated Human."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(  # allow-run-in-threadpool
        service.get_todo, todo_id=todo_id, actor_id=actor_id
    )
    can_cancel = await run_in_threadpool(  # allow-run-in-threadpool
        stage_service.can_cancel, todo_id=todo_id, actor_id=actor_id
    )
    follower_state = await run_in_threadpool(  # allow-run-in-threadpool
        follower_service.get_follower_state,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    detail = TodoDetailResponse.from_record(
        result,
        can_cancel=can_cancel,
        follower_state=TodoFollowerStateResponse.from_state(follower_state),
    )
    return envelope(detail, request)


@router.post(
    "/{todo_id}/follow", response_model=Envelope[TodoFollowerStateResponse]
)
@envelope_errors
async def follow_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoFollowerServiceProtocol = Injected(TodoFollowerServiceProtocol),
) -> Envelope[TodoFollowerStateResponse]:
    """Follow one Todo as the authenticated Human only."""
    actor_id = call_user(user_id=user_id, principal=principal)
    state = await run_in_threadpool(  # allow-run-in-threadpool
        service.follow_todo,
        todo_id=todo_id,
        actor_id=actor_id,
        actor_name=caller_user_display_name(principal),
    )
    return envelope(TodoFollowerStateResponse.from_state(state), request)


@router.delete(
    "/{todo_id}/follow", response_model=Envelope[TodoFollowerStateResponse]
)
@envelope_errors
async def unfollow_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoFollowerServiceProtocol = Injected(TodoFollowerServiceProtocol),
) -> Envelope[TodoFollowerStateResponse]:
    """Cancel the authenticated Human's own follower relation only."""
    actor_id = call_user(user_id=user_id, principal=principal)
    state = await run_in_threadpool(  # allow-run-in-threadpool
        service.unfollow_todo,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    return envelope(TodoFollowerStateResponse.from_state(state), request)


__all__ = ["router", "get_todo", "follow_todo", "unfollow_todo"]

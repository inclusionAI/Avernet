"""Public route for product-level Todo user-action metrics."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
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
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.todo_user_action_event_service import (
    TodoUserActionEventServiceProtocol,
)
from agentclaw.community.di import Injected
from .user_action_event_schemas import (
    CreateTodoUserActionEventRequest,
    TodoUserActionEventResponse,
)

router = APIRouter(
    prefix="/openapi/v1/collaboration/tasks/todos",
    tags=["todos"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)
PrincipalDep = Annotated[Principal, Depends(require_principal)]


@router.post("/user-action-events", response_model=Envelope[TodoUserActionEventResponse])
@envelope_errors
async def create_todo_user_action_event(
    body: CreateTodoUserActionEventRequest,
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoUserActionEventServiceProtocol = Injected(
        TodoUserActionEventServiceProtocol
    ),
) -> Envelope[TodoUserActionEventResponse]:
    """Record one successful Human product action for daily PV/UV analytics."""

    result = await service.record_event(
        event_id=body.event_id,
        event_name=body.event_name,
        actor_id=call_user(user_id=user_id, principal=principal),
        space_id=body.space_id,
        todo_id=body.todo_id,
    )
    response = TodoUserActionEventResponse(
        event_id=result.event.event_id,
        event_name=result.event.event_name.value,
        created=result.created,
    )
    return envelope(response, request)

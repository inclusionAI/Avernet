"""Authenticated internal HTTP mirror of unified work-order event creation."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel

from agentclaw.community.adapters.http.org.dependencies import require_user_caller
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    created,
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.openapi_v1.work_orders.schemas import (
    CreateWorkOrderEventRequest,
    WorkOrderEventCreated,
)
from agentclaw.community.api.work_order_service import WorkOrderServiceProtocol
from agentclaw.community.adapters.http.work_orders.converter import (
    create_work_order_event_data,
)
from agentclaw.community.core.gateway_principal import VerifiedCaller
from agentclaw.community.core.work_orders.callbacks import WorkOrderCallbackCredential
from agentclaw.community.core.work_orders.errors import (
    WorkOrderNotificationNotFoundError,
)
from agentclaw.community.core.work_orders.models import WorkOrderBizType
from agentclaw.community.core.work_orders.work_order_service_protocol import (
    WorkOrderNotificationServiceProtocol,
)
from agentclaw.community.di import Injected

_CALLBACK_HEADER_NAMES = {
    "authorization",
    "x-avernet-principal",
    "x-request-id",
    "x-trace-id",
}

router = APIRouter(prefix="/api/v1/work-orders", tags=["work-orders"])


@router.post(
    "/events",
    status_code=201,
    response_model=Envelope[WorkOrderEventCreated],
)
@envelope_errors
async def create_work_order_event_http(
    body: CreateWorkOrderEventRequest,
    request: Request,
    caller: VerifiedCaller = Depends(require_user_caller),
    service: WorkOrderServiceProtocol = Injected(WorkOrderServiceProtocol),
) -> Envelope[WorkOrderEventCreated]:
    """Create an approval or notice event for the authenticated user."""
    data = create_work_order_event_data(
        body=body,
        actor_id=caller.user_id,
        service=service,
        callback_auth=WorkOrderCallbackCredential(
            headers={
                key: value
                for key, value in request.headers.items()
                if key.lower() in _CALLBACK_HEADER_NAMES
            }
        ),
    )
    return created(data, request)


class AgentTodoNotificationResponse(BaseModel):
    """API-only payload exposing the Todo linked to one user notification.

    Created so a signed Agent caller can resolve ``notification_id`` to a
    ``todo_id`` without depending on the browser/OpenAPI surface.
    """

    notification_id: int
    todo_id: str
    title: str
    content: str | dict[str, Any] | None
    is_read: bool
    read_at: datetime | None


@router.get(
    "/notifications/{notification_id}/todo",
    response_model=Envelope[AgentTodoNotificationResponse],
)
@envelope_errors
async def get_todo_notification_http(
    notification_id: Annotated[int, Path(ge=1)],
    request: Request,
    caller: VerifiedCaller = Depends(require_user_caller),
    service: WorkOrderNotificationServiceProtocol = Injected(
        WorkOrderNotificationServiceProtocol
    ),
) -> Envelope[AgentTodoNotificationResponse]:
    """Resolve the Todo target of one notification for the current user.

    This is the Agent-side, cookieless mirror of a Todo notification link; the
    caller must be the recipient identified by the gateway principal.
    """
    detail = service.get_detail(
        notification_id=notification_id,
        actor_id=caller.user_id,
    )
    if detail.notification.biz_type != WorkOrderBizType.TODO.value:
        raise WorkOrderNotificationNotFoundError(
            "notification is not a Todo notification"
        )
    record = detail.notification
    return envelope(
        AgentTodoNotificationResponse(
            notification_id=record.id,
            todo_id=record.biz_id,
            title=record.title,
            content=record.content,
            is_read=record.is_read,
            read_at=record.read_at,
        ),
        request,
    )

"""Authenticated internal HTTP mirror of unified work-order event creation."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from fastapi.concurrency import run_in_threadpool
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


class AgentTodoNotificationOpenFact(BaseModel):
    """One recorded source-specific open fact."""

    source: str
    first_opened_at: datetime
    last_opened_at: datetime
    open_count: int


class AgentTodoNotificationLinkItem(BaseModel):
    """One notification related to a Todo, including its open facts."""

    notification_id: int
    event_type: str
    title: str
    is_read: bool
    opens: list[AgentTodoNotificationOpenFact]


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
    detail = service.get_todo_notification(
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


@router.get(
    "/todos/{todo_id}/notifications",
    response_model=Envelope[list[AgentTodoNotificationLinkItem]],
)
@envelope_errors
async def list_todo_notification_links_http(
    todo_id: Annotated[str, Path(min_length=1, max_length=128)],
    request: Request,
    caller: VerifiedCaller = Depends(require_user_caller),
    service: WorkOrderNotificationServiceProtocol = Injected(
        WorkOrderNotificationServiceProtocol
    ),
) -> Envelope[list[AgentTodoNotificationLinkItem]]:
    """List the recipient's notifications linked to one Todo.

    This is the reverse of ``/notifications/{notification_id}/todo`` and is
    intended for a signed Agent caller that already knows the Todo id. It
    includes open facts so callers can distinguish inbox and DingTalk entry
    surfaces. It never mutates a notification.
    """
    links = await run_in_threadpool(
        service.list_notification_links,
        actor_id=caller.user_id,
        biz_type=WorkOrderBizType.TODO.value,
        biz_id=todo_id,
    )
    return envelope(
        [
            AgentTodoNotificationLinkItem(
                notification_id=link.notification.id,
                event_type=link.notification.event_type,
                title=link.notification.title,
                is_read=link.notification.is_read,
                opens=[
                    AgentTodoNotificationOpenFact(
                        source=open_.source,
                        first_opened_at=open_.first_opened_at,
                        last_opened_at=open_.last_opened_at,
                        open_count=open_.open_count,
                    )
                    for open_ in link.opens
                ],
            )
            for link in links
        ],
        request,
    )

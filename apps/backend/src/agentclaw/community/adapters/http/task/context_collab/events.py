"""Product progress ingress using the normal internal user authentication."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.api.task.rollout_progress_service import (
    RolloutProgressServiceProtocol,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
)
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from agentclaw.community.log import get_logger
from agentclaw.community.di import Injected
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant

logger = get_logger()

router = APIRouter(
    prefix="/context_collab",
    tags=["product-progress"],
    route_class=ProductBodyLimitRoute,
)


class ProgressReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    event: dict = Field(
        description="Closed ProgressEvent value; no actor or tenant fields."
    )
    request_id: str = Field(
        min_length=1, max_length=128, description="Scoped report idempotency key."
    )
    attempt: str = Field(
        min_length=1,
        max_length=128,
        description="Claimed attempt; checked against persisted allocation.",
    )
    expected_revision: int = Field(
        gt=0, description="Claimed current aggregate revision; checked by CAS."
    )


@router.post(
    "/events",
    response_model=Envelope[dict],
    summary="Report a stage event as the product owner and advance eligible work",
)
@envelope_errors
async def report_progress(
    private_body: ProgressReport,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    service: RolloutProgressServiceProtocol = Injected(RolloutProgressServiceProtocol),
) -> Envelope[dict]:
    # Actor comes from normal internal authentication; tenant remains scoped by
    # the shared middleware. Neither is accepted from the report body.
    actor = ActorContext(PrincipalRef("human", user.staffId), "product_progress")
    logger.info(
        "CONTEXT_COLLAB， http.progress.entered path=%s request_id=%r actor_id=%r tenant=%r expected_revision=%d",
        request.url.path,
        private_body.request_id,
        user.staffId,
        get_current_avernet_tenant(),
        private_body.expected_revision,
    )
    try:
        with actor_context_scope(actor):
            result = await service.report(
                ProgressEvent.from_dict(private_body.event),
                ReportContext(
                    actor,
                    private_body.request_id,
                    private_body.attempt,
                    private_body.expected_revision,
                ),
            )
    except Exception as exc:
        logger.info(
            "CONTEXT_COLLAB， http.progress.failed request_id=%r error_type=%s",
            private_body.request_id,
            type(exc).__name__,
        )
        raise
    logger.info(
        "CONTEXT_COLLAB， http.progress.returned request_id=%r stage_id=%s event_type=%s revision=%s advanced_after_progress=%s",
        private_body.request_id,
        result.get("stage_rollout_id"),
        result.get("type"),
        result.get("revision"),
        result.get("advanced_after_progress", "not_attempted"),
    )
    return envelope(result, request)

"""Product progress ingress from trusted internal runtime callers."""

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.rollout_progress_service import (
    RolloutProgressServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    parse_rollout_event,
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


@router.post(
    "/events",
    response_model=Envelope[dict],
    summary="Report a stage event as trusted internal runtime and advance eligible work",
)
@envelope_errors
async def report_progress(
    private_body: ProgressReport,
    request: Request,
    service: RolloutProgressServiceProtocol = Injected(RolloutProgressServiceProtocol),
) -> Envelope[dict]:
    # This is a deployment-network trusted ingress. The service derives the
    # persisted product owner internally; no caller actor is accepted here.
    logger.info(
        "CONTEXT_COLLAB， http.progress.entered path=%s request_id=%r tenant=%r",
        request.url.path,
        private_body.request_id,
        get_current_avernet_tenant(),
    )
    try:
        result = await service.report_internal(
            parse_rollout_event(private_body.event),
            private_body.request_id,
        )
    except Exception as exc:
        logger.error(
            "CONTEXT_COLLAB_ERROR, http.progress.failed request_id=%r error_type=%s",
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

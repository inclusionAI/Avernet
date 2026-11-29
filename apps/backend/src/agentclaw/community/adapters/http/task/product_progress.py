"""Signed Bot-only progress ingress, separate from the five product operations."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.task.commission_a2a_auth import (
    require_commission_bot,
)
from agentclaw.community.api.task.rollout_progress_service import (
    RolloutProgressServiceProtocol,
)
from agentclaw.community.core.gateway_principal import GatewayBot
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
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

logger = get_logger()

router = APIRouter(tags=["product-progress"], route_class=ProductBodyLimitRoute)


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
    "/api/v1/collaboration/task/product-progress",
    response_model=Envelope[dict],
    openapi_extra={"x-avernet-security": {"bot": "required"}},
)
@envelope_errors
async def report_progress(
    private_body: ProgressReport,
    request: Request,
    bot: GatewayBot = Depends(require_commission_bot),
    service: RolloutProgressServiceProtocol = Injected(RolloutProgressServiceProtocol),
) -> Envelope[dict]:
    # The dependency verifies issuer/audience/signature/expiry and exactly one
    # Bot. Never promote its owner, nor accept a body or query tenant/actor.
    actor = ActorContext(
        PrincipalRef("bot", bot.bot_uuid),
        "product_progress",
        accountable_principal_ref=PrincipalRef("human", bot.owner_id),
    )
    logger.info(
        "CONTEXT_COLLAB， http.progress.entered path=%s request_id=%r bot_id=%r tenant=%r expected_revision=%d",
        request.url.path,
        private_body.request_id,
        bot.bot_uuid,
        bot.tenant,
        private_body.expected_revision,
    )
    try:
        with avernet_tenant_scope(bot.tenant), actor_context_scope(actor):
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

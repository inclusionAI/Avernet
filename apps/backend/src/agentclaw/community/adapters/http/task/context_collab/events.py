"""Signed product progress reports, not the legacy L4 event append API."""

from fastapi import APIRouter

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from agentclaw.community.adapters.http.task.product_progress import report_progress

router = APIRouter(
    prefix="/context_collab",
    tags=["product-progress"],
    route_class=ProductBodyLimitRoute,
)
router.add_api_route(
    "/events",
    report_progress,
    methods=["POST"],
    response_model=Envelope[dict],
    summary="Report a signed stage event and advance eligible product work",
    openapi_extra={"x-avernet-security": {"bot": "required"}},
)

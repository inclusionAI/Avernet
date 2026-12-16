"""Context-collab product endpoints sharing the existing ProductProfile adapter.

The handlers delegate to ProductProfileServiceProtocol through DI. Sharing them
retains strict schemas, redaction and error mapping. The rollout GET aliases and
the original stage-message GET use deployment-network trust instead of
browser-login identity; the original interactive feedback now uses that same
deployment-network trust, while this context-collab alias remains authenticated.
"""

from fastapi import APIRouter, Depends

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from agentclaw.community.adapters.http.task.product_profiles import (
    authenticated_actor,
    create_collet,
    create_profile,
    internal_rollout_reader,
    interactive,
    query_rollouts,
    stage_messages,
)
from agentclaw.community.adapters.http.task.product_rollout_schemas import (
    RolloutQueryResponse,
)

router = APIRouter(
    prefix="/context_collab",
    tags=["product-profiles"],
    route_class=ProductBodyLimitRoute,
)
_authenticated_routes = APIRouter(
    route_class=ProductBodyLimitRoute,
    dependencies=[Depends(authenticated_actor)],
)
_authenticated_routes.add_api_route(
    "/product_profiles",
    create_profile,
    methods=["POST"],
    response_model=Envelope[dict],
    summary="Create a product profile with the default static Swarm composition",
)
_authenticated_routes.add_api_route(
    "/collets",
    create_collet,
    methods=["POST"],
    response_model=Envelope[dict],
    summary="Create a product collet from a Profile or explicit standard mode",
)
_authenticated_routes.add_api_route(
    "/stages/{stage_rollout_id}/messages",
    stage_messages,
    methods=["GET"],
    response_model=Envelope[dict],
    summary="Query stage rollout details and persisted-session messages",
)
router.add_api_route(
    "/collets/{collet_id}/rollouts",
    query_rollouts,
    methods=["GET"],
    response_model=Envelope[RolloutQueryResponse],
    dependencies=[Depends(internal_rollout_reader)],
    summary="Query a Collet's rollouts, aggregate revision and MultiRollout control",
)
_authenticated_routes.add_api_route(
    "/rollouts/{rollout_id}/interactive",
    interactive,
    methods=["POST"],
    response_model=Envelope[dict],
    summary="Deliver an authenticated intervention with a stable idempotent UUID",
)

router.include_router(_authenticated_routes)

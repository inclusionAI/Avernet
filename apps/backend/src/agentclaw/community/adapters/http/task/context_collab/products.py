"""Context-collab product endpoints sharing the existing ProductProfile adapter.

The handlers delegate to ProductProfileServiceProtocol through DI. Sharing them
retains strict schemas, redaction and error mapping. Only the rollout GET alias
uses deployment-network trust instead of browser-login identity.
"""

from typing import AsyncIterator

from fastapi import APIRouter, Depends

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from agentclaw.community.adapters.http.task.product_profiles import (
    authenticated_actor,
    create_collet,
    create_profile,
    create_relay_profile,
    interactive,
    query_rollouts,
    stage_messages,
)
from agentclaw.community.adapters.http.task.product_rollout_schemas import (
    RolloutQueryResponse,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)


async def internal_rollout_reader() -> AsyncIterator[None]:
    """Bind a fixed read actor for trusted deployment ingress, never caller claims.

    Deployment must restrict this endpoint; this dependency does not enforce a
    network ACL. Tenant/environment and the service's G1 read checks still apply.
    """
    with actor_context_scope(
        ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_query")
    ):
        yield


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
    "/product_profiles/relay",
    create_relay_profile,
    methods=["POST"],
    response_model=Envelope[dict],
    summary="Create a goal-only Relay product profile (no workflow/stage graph)",
)
_authenticated_routes.add_api_route(
    "/collets",
    create_collet,
    methods=["POST"],
    response_model=Envelope[dict],
    summary="Create a product collet from a persisted profile",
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

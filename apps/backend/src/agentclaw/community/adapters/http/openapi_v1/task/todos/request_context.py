"""Request-scoped auth context shared by the Todo route module."""

from __future__ import annotations

from fastapi import Request

from agentclaw.community.adapters.http.openapi_v1.dependencies import Principal
from agentclaw.community.adapters.http.openapi_v1.principal import caller_owner_id
from agentclaw.community.plugin_api.auth import AuthRequestContext


def auth_request(request: Request, principal: Principal) -> AuthRequestContext:
    return AuthRequestContext(
        cookies=dict(request.cookies),
        headers=dict(request.headers),
        query_params=dict(request.query_params),
        base_url=str(request.base_url),
        verified_actor_user_id=caller_owner_id(principal),
    )

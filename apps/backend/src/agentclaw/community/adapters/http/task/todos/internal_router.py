"""Internal mirrors of the public Todo product routes.

The endpoint functions stay owned by the public Todo adapter so request/response
contracts and service delegation cannot drift. This module changes only the
transport boundary: ``/openapi/v1`` becomes ``/api/v1``. Most requests keep the
browser login and cache an equivalent verified user; the Todo list and detail
reads may instead present a gateway-signed user, and the artifact/source reads
remain owned by the execution-credential routes.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.routing import APIRoute

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.openapi_v1.bots.router_listings import (
    router as public_bot_inventory_router,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    resolve_caller,
)
from agentclaw.community.adapters.http.openapi_v1.spaces.router import (
    router as public_space_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.auto_import_agent_router import (
    router as public_auto_import_agent_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.bot_team_router import (
    router as public_bot_team_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.router import (
    router as public_todo_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.state_sync_router import (
    router as public_todo_state_sync_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.template_capability_router import (
    router as public_template_capability_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.template_router import (
    router as public_template_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.user_action_event_router import (
    router as public_user_action_event_router,
)
from agentclaw.community.core.gateway_principal import (
    GatewayUser,
    UserPrincipal,
    VerifiedCaller,
)

_PUBLIC_PREFIX = "/openapi/v1/collaboration/tasks"
_PUBLIC_CALLER_STATE_ATTR = "avernet_public_caller"
_AGENT_PRINCIPAL_READ_PATHS = frozenset(
    {
        "/openapi/v1/collaboration/tasks/todos",
        "/openapi/v1/collaboration/tasks/todos/{todo_id}",
    }
)
_EXECUTION_CREDENTIAL_READ_PATHS = frozenset(
    {
        "/openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts",
        "/openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    }
)


async def _bridge_internal_login_to_principal(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> None:
    """Make reused public handlers see the authenticated browser user.

    Public Todo handlers scope ``user_id`` through the verified-principal seam.
    Internal requests already have an authenticated user, so cache an
    equivalent user-only caller before the reused handler dependencies execute.
    The internal login always wins over any caller-supplied public-principal
    header.
    """
    gateway_user = GatewayUser(
        id=user.staffId,
        username=user.operatorName,
        display_name=user.nickName,
        full_name=user.nickName,
        tenant_id=user.tenantId,
    )
    setattr(
        request.state,
        _PUBLIC_CALLER_STATE_ATTR,
        VerifiedCaller(principals=(UserPrincipal(subject=gateway_user),)),
    )


async def _bridge_internal_agent_principal_to_principal(
    request: Request,
) -> None:
    """Make the two Agent Todo reads see their gateway-signed user.

    These transport mirrors are callable without a browser Cookie, but they are
    **not anonymous**: the gateway must sign a principal naming a user. The
    reused public handlers keep their normal ``user_id`` match and
    Space-membership checks.
    """
    caller = resolve_caller(request)
    if caller is None or not caller.has_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    setattr(request.state, _PUBLIC_CALLER_STATE_ATTR, caller)


def _bridge_dependency(source: APIRoute) -> object:
    """Select the transport bridge for one copied route.

    Only the Todo list and detail reads use the gateway-signed principal. Every
    other copied route keeps the browser-login bridge and therefore has the same
    auth boundary as before.
    """
    if source.path in _AGENT_PRINCIPAL_READ_PATHS and "GET" in (
        source.methods or set()
    ):
        return Depends(_bridge_internal_agent_principal_to_principal)
    return Depends(_bridge_internal_login_to_principal)


def _copy_route(target: APIRouter, source: APIRoute, *, path: str) -> None:
    target.add_api_route(
        path,
        source.endpoint,
        response_model=source.response_model,
        status_code=source.status_code,
        tags=source.tags,
        dependencies=[_bridge_dependency(source), *source.dependencies],
        summary=source.summary,
        description=source.description,
        response_description=source.response_description,
        responses=source.responses,
        deprecated=source.deprecated,
        methods=source.methods,
        operation_id=source.operation_id,
        response_model_include=source.response_model_include,
        response_model_exclude=source.response_model_exclude,
        response_model_by_alias=source.response_model_by_alias,
        response_model_exclude_unset=source.response_model_exclude_unset,
        response_model_exclude_defaults=source.response_model_exclude_defaults,
        response_model_exclude_none=source.response_model_exclude_none,
        include_in_schema=source.include_in_schema,
        response_class=source.response_class,
        name=source.name,
        callbacks=source.callbacks,
        openapi_extra=source.openapi_extra,
        generate_unique_id_function=source.generate_unique_id_function,
        strict_content_type=source.strict_content_type,
    )


def _add_router(target: APIRouter, source: APIRouter) -> None:
    for route in source.routes:
        if not isinstance(route, APIRoute):
            raise TypeError(f"Unsupported Todo route type: {type(route).__name__}")
        if not route.path.startswith(_PUBLIC_PREFIX):
            raise ValueError(
                f"Todo route is outside the public task prefix: {route.path}"
            )
        if route.path in _EXECUTION_CREDENTIAL_READ_PATHS and "GET" in (
            route.methods or set()
        ):
            # These two /api reads are owned by artifact_routes.py. Agents use
            # the active Todo execution credential without a browser login;
            # that adapter also preserves the logged-in browser compatibility
            # path. Copying the OpenAPI handlers here would register a login-
            # only route first and make the Agent route unreachable.
            continue
        _copy_route(
            target,
            route,
            path=route.path.removeprefix(_PUBLIC_PREFIX),
        )


def _find_route(source: APIRouter, *, path: str, method: str) -> APIRoute:
    for route in source.routes:
        if (
            isinstance(route, APIRoute)
            and route.path == path
            and method in (route.methods or set())
        ):
            return route
    raise LookupError(f"Missing source route: {method} {path}")


router = APIRouter(
    tags=["todos-internal"],
)

for _public_router in (
    public_template_capability_router,
    public_template_router,
    public_bot_team_router,
    public_auto_import_agent_router,
    public_todo_router,
    public_todo_state_sync_router,
    public_user_action_event_router,
):
    _add_router(router, _public_router)


# Todo consumes two established product reads outside the public Task namespace.
# Re-export only the narrow surfaces used by the Todo UI so browser traffic stays
# on the authenticated Task Engine boundary instead of depending on OpenAPI.
_copy_route(
    router,
    _find_route(
        public_space_router,
        path="/openapi/v1/bots/spaces/{space_id}/members",
        method="GET",
    ),
    path="/spaces/{space_id}/members",
)
_copy_route(
    router,
    _find_route(
        public_bot_inventory_router,
        path="/openapi/v1/bots/all",
        method="GET",
    ),
    path="/bots",
)

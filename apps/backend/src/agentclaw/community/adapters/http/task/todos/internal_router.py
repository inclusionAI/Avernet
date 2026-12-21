"""Internal mirrors of the public Todo product routes.

The internal routes mirror the public Todo contracts while keeping their
transport-specific authentication boundary. Most requests keep browser login;
Todo list/detail reads also accept a BOT viewer without Cookie or JWT when the
Bot owner is a member of the addressed Space. Artifact/source reads remain
owned by the execution-credential routes.
"""

from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.routing import APIRoute

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.openapi_v1.bots.router_listings import (
    router as public_bot_inventory_router,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    resolve_caller,
)
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    Envelope,
    Page,
    PageParamsDep,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    USER_ID_DESCRIPTION,
    call_user,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
    page as page_envelope,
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
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.api.task.todo_stage_service import TodoStageServiceProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.bot_scope import (
    require_todo_bot_owner_id,
)
from agentclaw.community.core.task.todos.errors import (
    TodoBotAmbiguousError,
    TodoBotScopeError,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_BOT_ID_LENGTH,
    MAX_TITLE_LENGTH,
)
from agentclaw.community.di import Injected
from agentclaw.community.adapters.http.openapi_v1.task.todos.detail_schemas import (
    TodoDetailResponse,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
    TodoResponse,
    TodoStatusSchema,
)
from agentclaw.community.core.gateway_principal import (
    GatewayUser,
    UserPrincipal,
    VerifiedCaller,
)

_PUBLIC_PREFIX = "/openapi/v1/collaboration/tasks"
_PUBLIC_CALLER_STATE_ATTR = "avernet_public_caller"
_BOT_VIEWER_READ_PATHS = frozenset(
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


def _require_signed_user(request: Request, user_id: str | None) -> str:
    """Resolve the legacy signed-principal read mode for internal callers."""
    caller = resolve_caller(request)
    if caller is None or not caller.has_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if user_id is None:
        raise HTTPException(status_code=422, detail="user_id is required")
    setattr(request.state, _PUBLIC_CALLER_STATE_ATTR, caller)
    return call_user(user_id=user_id, principal=caller)


def _resolve_bot_viewer_actor(
    *,
    viewer_author_id: str,
    space_id: int,
    bot_repository: BotRepository,
    space_access: SpaceAccessServiceProtocol,
) -> str:
    """Resolve a BOT viewer by owner membership, not Bot placement."""
    space_access.require_space(space_id=space_id)
    candidates = bot_repository.list_live_by_bot_id(viewer_author_id)
    if not candidates:
        raise TodoBotScopeError("Bot is not available in this Space")
    if len(candidates) > 1:
        raise TodoBotAmbiguousError("Bot id is ambiguous")
    bot = candidates[0]
    owner_id = require_todo_bot_owner_id(bot)
    space_access.require_space_member(space_id=space_id, user_id=owner_id)
    return owner_id


def _normalize_bot_viewer(
    *, viewer_author_type: str | None, viewer_author_id: str | None
) -> str:
    if viewer_author_type is None or viewer_author_id is None:
        raise HTTPException(
            status_code=422,
            detail="viewer_author_type and viewer_author_id must be provided together",
        )
    if viewer_author_type.strip().upper() != "BOT":
        raise HTTPException(status_code=422, detail="viewer_author_type must be BOT")
    normalized_bot_id = viewer_author_id.strip()
    if not normalized_bot_id:
        raise HTTPException(
            status_code=422, detail="viewer_author_id must not be empty"
        )
    return normalized_bot_id


def _resolve_viewer_actor(
    *,
    request: Request,
    user_id: str | None,
    space_id: int,
    viewer_author_type: str | None,
    viewer_author_id: str | None,
    bot_repository: BotRepository,
    space_access: SpaceAccessServiceProtocol,
) -> str:
    """Resolve either the existing signed user or a member-owned BOT viewer."""
    if viewer_author_type is None and viewer_author_id is None:
        return _require_signed_user(request, user_id)
    normalized_bot_id = _normalize_bot_viewer(
        viewer_author_type=viewer_author_type,
        viewer_author_id=viewer_author_id,
    )
    return _resolve_bot_viewer_actor(
        viewer_author_id=normalized_bot_id,
        space_id=space_id,
        bot_repository=bot_repository,
        space_access=space_access,
    )


@envelope_errors
async def _list_todos_with_bot_viewer(
    request: Request,
    page_params: PageParamsDep,
    user_id: str | None = Query(default=None, description=USER_ID_DESCRIPTION),
    space_id: int = Query(gt=0, description="Product Space whose Todos are listed."),
    viewer_author_type: str | None = Query(default=None, max_length=32),
    viewer_author_id: str | None = Query(default=None, max_length=MAX_BOT_ID_LENGTH),
    keyword: str | None = Query(
        default=None,
        max_length=MAX_TITLE_LENGTH,
        description="Case-insensitive text matched against the Todo title.",
    ),
    status: TodoStatusSchema | None = Query(default=None),
    bot_id: str | None = Query(default=None, max_length=MAX_BOT_ID_LENGTH),
    template_id: str | None = Query(default=None, max_length=MAX_BOT_ID_LENGTH),
    owner_user_id: str | None = Query(default=None, max_length=MAX_ACTOR_ID_LENGTH),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
    bot_repository: BotRepository = Injected(BotRepository),
    space_access: SpaceAccessServiceProtocol = Injected(SpaceAccessServiceProtocol),
) -> Envelope[Page[TodoResponse]]:
    """List Todos for a Space member or a trusted BOT viewer."""
    actor_id = await run_in_threadpool(
        _resolve_viewer_actor,
        request=request,
        user_id=user_id,
        space_id=space_id,
        viewer_author_type=viewer_author_type,
        viewer_author_id=viewer_author_id,
        bot_repository=bot_repository,
        space_access=space_access,
    )
    result = await run_in_threadpool(  # allow-run-in-threadpool
        service.list_todos,
        space_id=space_id,
        actor_id=actor_id,
        keyword=keyword,
        status=status,
        bot_id=bot_id,
        template_id=template_id,
        owner_id=owner_user_id,
        page=page_params.page,
        page_size=page_params.page_size,
    )
    return page_envelope(
        result.total,
        [TodoResponse.from_record(item) for item in result.items],
        request,
    )


@envelope_errors
async def _get_todo_with_bot_viewer(
    todo_id: str,
    request: Request,
    user_id: str | None = Query(default=None, description=USER_ID_DESCRIPTION),
    viewer_author_type: str | None = Query(default=None, max_length=32),
    viewer_author_id: str | None = Query(default=None, max_length=MAX_BOT_ID_LENGTH),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
    stage_service: TodoStageServiceProtocol = Injected(TodoStageServiceProtocol),
    todo_repository: TodoRepositoryProtocol = Injected(TodoRepositoryProtocol),
    bot_repository: BotRepository = Injected(BotRepository),
    space_access: SpaceAccessServiceProtocol = Injected(SpaceAccessServiceProtocol),
) -> Envelope[TodoDetailResponse]:
    """Return one Todo for a Space member or a trusted BOT viewer."""
    if viewer_author_type is not None or viewer_author_id is not None:
        _normalize_bot_viewer(
            viewer_author_type=viewer_author_type,
            viewer_author_id=viewer_author_id,
        )
        todo = await run_in_threadpool(  # allow-run-in-threadpool
            todo_repository.get_todo, todo_id=todo_id
        )
        actor_id = await run_in_threadpool(
            _resolve_viewer_actor,
            request=request,
            user_id=user_id,
            space_id=todo.space_id,
            viewer_author_type=viewer_author_type,
            viewer_author_id=viewer_author_id,
            bot_repository=bot_repository,
            space_access=space_access,
        )
    else:
        actor_id = _require_signed_user(request, user_id)
    result = await run_in_threadpool(  # allow-run-in-threadpool
        service.get_todo, todo_id=todo_id, actor_id=actor_id
    )
    can_cancel = await run_in_threadpool(
        stage_service.can_cancel, todo_id=todo_id, actor_id=actor_id
    )
    return envelope(
        TodoDetailResponse.from_record(result, can_cancel=can_cancel), request
    )


def _bridge_dependency(source: APIRoute) -> object:
    """Select the transport bridge for one copied route.

    Only the Todo list and detail reads use the gateway-signed principal. Every
    other copied route keeps the browser-login bridge and therefore has the same
    auth boundary as before.
    """
    if source.path in _BOT_VIEWER_READ_PATHS and "GET" in (source.methods or set()):
        return Depends(_bridge_internal_agent_principal_to_principal)
    return Depends(_bridge_internal_login_to_principal)


def _copy_route(
    target: APIRouter,
    source: APIRoute,
    *,
    path: str,
    endpoint: Callable[..., object] | None = None,
    dependencies: list[object] | None = None,
) -> None:
    target.add_api_route(
        path,
        endpoint or source.endpoint,
        response_model=source.response_model,
        status_code=source.status_code,
        tags=source.tags,
        dependencies=(
            [_bridge_dependency(source), *source.dependencies]
            if dependencies is None
            else dependencies
        ),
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
        target_path = route.path.removeprefix(_PUBLIC_PREFIX)
        if route.path == "/openapi/v1/collaboration/tasks/todos" and "GET" in (
            route.methods or set()
        ):
            _copy_route(
                target,
                route,
                path=target_path,
                endpoint=_list_todos_with_bot_viewer,
                dependencies=[],
            )
        elif (
            route.path == "/openapi/v1/collaboration/tasks/todos/{todo_id}"
            and "GET" in (route.methods or set())
        ):
            _copy_route(
                target,
                route,
                path=target_path,
                endpoint=_get_todo_with_bot_viewer,
                dependencies=[],
            )
        else:
            _copy_route(target, route, path=target_path)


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

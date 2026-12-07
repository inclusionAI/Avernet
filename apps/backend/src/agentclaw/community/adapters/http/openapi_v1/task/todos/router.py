"""Human-only Todo workbench routes owned by the A-side product surface."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    Envelope,
    Page,
    PageParamsDep,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    OwnerNameDep,
    call_user,
    USER_ID_DESCRIPTION,
    caller_owner_id,
    refuse_app_only_caller,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    created,
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    page as page_envelope,
)
from agentclaw.community.api.task.todo_artifact_query_service import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.api.task.todo_auto_import_service import (
    TodoAutoImportServiceProtocol,
)
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportScheduleType,
)
from agentclaw.community.api.task.todo_product_creation_service import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.api.task.todo_product_progress_service import (
    TodoProductProgressServiceProtocol,
)
from agentclaw.community.api.task.todo_product_interaction_service import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.api.task.todo_source_service import TodoSourceServiceProtocol
from agentclaw.community.api.task.todo_stage_service import TodoStageServiceProtocol
from agentclaw.community.api.task.todo_template_creation_service import (
    TodoTemplateCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.models import (
    MAX_BOT_ID_LENGTH,
    MAX_TITLE_LENGTH,
    TodoAcceptanceTarget,
    TodoAcceptanceTargetKind,
    TodoInteractionMention,
    TodoInteractionMentionActorType,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoExecutorKind,
    TodoExecutorSelection,
    TodoOwnerInput,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteractionPage,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.staff_dept import StaffDeptPlugin
from agentclaw.community.utils.work_no import normalize_work_no_for_lookup
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoDimaImportItem,
)
from agentclaw.community.core.task.todos.source_models import TodoSourceInput
from agentclaw.community.core.task.todos.stage_models import TodoParticipantBindingInput
from agentclaw.community.di import Injected
from agentclaw.community.plugin_api.auth import AuthRequestContext
from .progress_schemas import TodoProgressResponse
from .product_interaction_schemas import (
    CreateTodoProductInteractionRequest,
    TodoProductInteractionPageResponse,
    TodoProductInteractionResponseSchema,
)
from .dima_import_schemas import (
    ImportDimaTodosRequest,
    ImportDimaTodosResponse,
)

from .schemas import (
    CancelTodoRequest,
    CompleteTodoStageRequest,
    CreateTodoAutoImportRuleRequest,
    CreateTodoFromTemplateRequest,
    CreateTodoInteractionRequest,
    CreateTodoRequest,
    SubmitTodoAcceptanceRequest,
    TodoArtifactRecordResponse,
    TodoAutoImportRuleResponse,
    TodoEventResponse,
    TodoInteractionResponse,
    TodoResponse,
    TodoSourceDraftResponse,
    TodoSourceProjectResponse,
    TodoSourceWorkItemResponse,
    TodoStageResponse,
    TodoStatusSchema,
    UpdateTodoAutoImportRuleRequest,
)

OwnersDep = Annotated[str, Query(min_length=1, description=USER_ID_DESCRIPTION)]

logger = get_logger()


def _staff_dept_reader(request: Request) -> StaffDeptPlugin | None:
    """The staff-directory reader for this app, or ``None`` when not wired."""
    app = request.scope.get("app")
    injector = getattr(getattr(app, "state", None), "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(StaffDeptPlugin)
    except Exception:  # noqa: BLE001 — any resolution failure means "not wired"
        logger.warning(
            "no %s bound; historical interaction names stay unresolved",
            StaffDeptPlugin.__name__,
        )
        return None


def _resolve_nickname(reader: StaffDeptPlugin | None, user_id: str) -> str | None:
    """Resolve a display nickname for a stable actor id; failures degrade to None."""
    if reader is None or not user_id:
        return None
    try:
        profile = reader.get_profile_by_work_no(
            work_no=normalize_work_no_for_lookup(user_id)
        )
    except Exception:  # noqa: BLE001 — display enrichment only
        logger.warning(
            "staff profile lookup failed for historical interaction user_id=%s",
            user_id,
            exc_info=True,
        )
        return None
    nickname = (profile.nick_name or "").strip()
    return nickname or None


def _is_identity_like_name(value: str | None, actor_id: str | None) -> bool:
    """Whether a stored actor name is really a stable identity, not a display name.

    Product interactions written by the previous sender-name change persisted
    ``caller_user_display_name`` while the gateway only supplied ``username``,
    so historical rows can carry a work number in ``actor_name``. Such a value
    must be treated as "no readable snapshot" so the directory nickname can
    replace it; a genuine stored display name never equals the stable actor id.
    """
    candidate = (value or "").strip()
    identifier = (actor_id or "").strip()
    if not candidate:
        return True
    if not identifier:
        return False
    if candidate == identifier:
        return True
    return normalize_work_no_for_lookup(candidate) == normalize_work_no_for_lookup(
        identifier
    )


def _enrich_product_interaction_page(
    page: TodoProductInteractionPage,
    reader: StaffDeptPlugin | None,
) -> TodoProductInteractionPage:
    """Fill identity-like historical actor names without overwriting snapshots."""
    if reader is None:
        return page
    cache: dict[str, str | None] = {}

    def nickname(user_id: str | None) -> str | None:
        if not user_id:
            return None
        if user_id not in cache:
            cache[user_id] = _resolve_nickname(reader, user_id)
        return cache[user_id]

    def enrich(record):
        if not _is_identity_like_name(record.actor_name, record.actor_id):
            return record
        resolved = nickname(record.actor_id)
        return record if resolved is None else replace(record, actor_name=resolved)

    items = tuple(enrich(item) for item in page.items)
    sessions = tuple(enrich(session) for session in page.timeline.sessions)
    return replace(
        page,
        items=items,
        timeline=replace(page.timeline, sessions=sessions),
    )


def _enrich_legacy_interaction_events(events, reader: StaffDeptPlugin | None):
    """Backfill ``payload.author_name`` for historical Human interactions.

    Applies the same identity-like rule as Product interactions so a historical
    work number is replaced by the directory nickname while a real snapshot is
    left untouched. The request body never supplies this value.
    """
    if reader is None:
        return tuple(events)
    cache: dict[str, str | None] = {}
    enriched = []
    for event in events:
        if event.actor_type == "human":
            payload = dict(event.payload)
            if _is_identity_like_name(
                str(payload.get("author_name") or ""), event.actor_id
            ):
                actor_id = event.actor_id
                if actor_id not in cache:
                    cache[actor_id] = _resolve_nickname(reader, actor_id)
                nickname = cache[actor_id]
                if nickname:
                    payload["author_name"] = nickname
                    enriched.append(replace(event, payload=payload))
                    continue
        enriched.append(event)
    return tuple(enriched)


def _auth_request(request: Request, principal: Principal) -> AuthRequestContext:
    return AuthRequestContext(
        cookies=dict(request.cookies),
        headers=dict(request.headers),
        query_params=dict(request.query_params),
        base_url=str(request.base_url),
        verified_actor_user_id=caller_owner_id(principal),
    )


router = APIRouter(
    prefix="/openapi/v1/collaboration/tasks/todos",
    tags=["todos"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)

PrincipalDep = Annotated[Principal, Depends(require_principal)]


@router.get("", response_model=Envelope[Page[TodoResponse]])
@envelope_errors
async def list_todos(
    request: Request,
    page_params: PageParamsDep,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    space_id: int = Query(
        gt=0,
        description="Product Space whose Todos are listed.",
    ),
    keyword: str | None = Query(
        default=None,
        max_length=MAX_TITLE_LENGTH,
        description=(
            "Case-insensitive text matched against title, description, and Bot name."
        ),
    ),
    status: TodoStatusSchema | None = Query(
        default=None,
        description="Only return Todos in this A-owned product state.",
    ),
    bot_id: str | None = Query(
        default=None,
        max_length=MAX_BOT_ID_LENGTH,
        description="Only return Todos assigned to this Bot.",
    ),
    template_id: str | None = Query(
        default=None,
        max_length=MAX_BOT_ID_LENGTH,
        description="Only return Todos created from this Bot team template.",
    ),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[Page[TodoResponse]]:
    """List the caller's Todos in the selected product Space."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(  # allow-run-in-threadpool
        service.list_todos,
        space_id=space_id,
        actor_id=actor_id,
        keyword=keyword,
        status=status,
        bot_id=bot_id,
        template_id=template_id,
        page=page_params.page,
        page_size=page_params.page_size,
    )
    return page_envelope(
        result.total,
        [TodoResponse.from_record(item) for item in result.items],
        request,
    )


@router.post("", response_model=Envelope[TodoResponse])
@envelope_errors
async def create_todo(
    body: CreateTodoRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
    product_service: TodoProductCreationServiceProtocol = Injected(
        TodoProductCreationServiceProtocol
    ),
) -> Envelope[TodoResponse]:
    """Create one pending Todo for a Space-eligible Bot or Bot team."""
    actor_id = call_user(user_id=user_id, principal=principal)
    source = None
    if body.source is not None:
        source = TodoSourceInput(
            source_type=body.source.type,
            container_id=body.source.container_id,
            item_id=body.source.item_id,
            url=body.source.url,
            updated_at=body.source.updated_at,
            metadata=body.source.metadata,
        )

    if body.executor is None and body.owner is None:
        result = await run_in_threadpool(  # allow-run-in-threadpool
            service.create_todo,
            space_id=body.space_id,
            actor_id=actor_id,
            title=body.title,
            description=body.description,
            bot_id=body.bot_id,
            **({"source": source} if source is not None else {}),
        )
        response_object = TodoResponse.from_record(result)
    else:
        request_executor = body.executor
        executor = TodoExecutorSelection(
            type=(
                TodoExecutorKind(request_executor.type)
                if request_executor is not None
                else TodoExecutorKind.BOT
            ),
            id=request_executor.id
            if request_executor is not None
            else body.bot_id or "",
            revision_id=(
                request_executor.revision_id if request_executor is not None else None
            ),
        )
        if body.owner is None:
            raise ValueError("owner is required for product Todo creation")
        product_args: dict[str, object] = {
            "space_id": body.space_id,
            "actor_id": actor_id,
            "title": body.title,
            "description": body.description,
            "executor": executor,
            "owner": TodoOwnerInput(
                user_id=body.owner.user_id,
                user_name=body.owner.user_name,
            ),
        }
        if source is not None:
            product_args["source"] = source
        result = await run_in_threadpool(  # allow-run-in-threadpool
            product_service.create_todo,
            **product_args,
        )
        response_object = TodoResponse.from_record(result)
    response.status_code = 201
    return created(response_object, request)


@router.post(
    "/products/dima-imports",
    response_model=Envelope[ImportDimaTodosResponse],
)
@envelope_errors
async def import_dima_todos(
    body: ImportDimaTodosRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoProductCreationServiceProtocol = Injected(
        TodoProductCreationServiceProtocol
    ),
) -> Envelope[ImportDimaTodosResponse]:
    """Import up to twenty Dima items and return one independent result each."""
    actor_id = call_user(user_id=user_id, principal=principal)
    results = await service.import_dima_todos(
        space_id=body.space_id,
        actor_id=actor_id,
        executor=TodoExecutorSelection(
            type=TodoExecutorKind(body.executor.type),
            id=body.executor.id,
            revision_id=body.executor.revision_id,
        ),
        owner=TodoOwnerInput(
            user_id=body.owner.user_id,
            user_name=body.owner.user_name,
        ),
        items=tuple(
            TodoDimaImportItem(
                title=item.title,
                description=item.description,
                source=TodoSourceInput(
                    source_type=item.source.type,
                    container_id=item.source.container_id,
                    item_id=item.source.item_id,
                    url=item.source.url,
                    updated_at=item.source.updated_at,
                    metadata=item.source.metadata,
                ),
            )
            for item in body.items
        ),
    )
    response.status_code = 201
    return created(ImportDimaTodosResponse.from_records(results), request)


@router.get(
    "/sources/dima/projects",
    response_model=Envelope[list[TodoSourceProjectResponse]],
)
@envelope_errors
async def list_dima_projects(
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoSourceServiceProtocol = Injected(TodoSourceServiceProtocol),
) -> Envelope[list[TodoSourceProjectResponse]]:
    """List Dima projects visible through the authenticated Human identity."""
    actor_id = call_user(user_id=user_id, principal=principal)
    projects = await run_in_threadpool(
        service.list_projects,
        actor_id=actor_id,
        auth_request=_auth_request(request, principal),
    )
    return envelope(
        [TodoSourceProjectResponse.from_record(item) for item in projects], request
    )


@router.get(
    "/sources/dima/projects/{project_id}/work-items",
    response_model=Envelope[list[TodoSourceWorkItemResponse]],
)
@envelope_errors
async def list_dima_work_items(
    project_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=128,
            description="Dima project identifier selected by the authenticated Human.",
        ),
    ],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    query: str | None = Query(
        default=None,
        max_length=MAX_TITLE_LENGTH,
        description="Optional case-insensitive Dima work-item id or title filter.",
    ),
    service: TodoSourceServiceProtocol = Injected(TodoSourceServiceProtocol),
) -> Envelope[list[TodoSourceWorkItemResponse]]:
    """List normalized Dima work items in one selected project."""
    actor_id = call_user(user_id=user_id, principal=principal)
    items = await run_in_threadpool(
        service.list_work_items,
        actor_id=actor_id,
        auth_request=_auth_request(request, principal),
        project_id=project_id,
        query=query,
    )
    return envelope(
        [TodoSourceWorkItemResponse.from_record(item) for item in items], request
    )


@router.get(
    "/sources/dima/projects/{project_id}/work-items/{work_item_id}",
    response_model=Envelope[TodoSourceDraftResponse],
)
@envelope_errors
async def get_dima_work_item_draft(
    project_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=128,
            description="Dima project identifier containing the selected work item.",
        ),
    ],
    work_item_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=128,
            description="Dima Req, Task, or Bug identifier to normalize as a Todo draft.",
        ),
    ],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoSourceServiceProtocol = Injected(TodoSourceServiceProtocol),
) -> Envelope[TodoSourceDraftResponse]:
    """Load one Dima work item as editable Todo fields."""
    actor_id = call_user(user_id=user_id, principal=principal)
    draft = await run_in_threadpool(
        service.load_work_item_draft,
        actor_id=actor_id,
        auth_request=_auth_request(request, principal),
        project_id=project_id,
        work_item_id=work_item_id,
    )
    return envelope(TodoSourceDraftResponse.from_record(draft), request)


@router.post(
    "/sources/dima/auto-import-rules",
    response_model=Envelope[TodoAutoImportRuleResponse],
)
@envelope_errors
async def create_dima_auto_import_rule(
    body: CreateTodoAutoImportRuleRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoAutoImportServiceProtocol = Injected(TodoAutoImportServiceProtocol),
) -> Envelope[TodoAutoImportRuleResponse]:
    """Save one Dima auto-import rule for an external Agent to execute."""
    actor_id = call_user(user_id=user_id, principal=principal)
    rule = await run_in_threadpool(
        service.create_rule,
        space_id=body.space_id,
        actor_id=actor_id,
        name=body.name,
        source_container_ids=tuple(body.source_container_ids),
        filter_text=body.filter_text,
        bot_id=body.bot_id,
        scheduler_bot_id=body.scheduler_bot_id,
        trigger_interval_seconds=body.trigger_interval_seconds,
        schedule_type=TodoAutoImportScheduleType(body.schedule_type),
        cron_expression=body.cron_expression,
        timeout_secs=body.timeout_secs,
    )
    response.status_code = 201
    return created(TodoAutoImportRuleResponse.from_record(rule), request)


@router.get(
    "/sources/dima/auto-import-rules",
    response_model=Envelope[list[TodoAutoImportRuleResponse]],
)
@envelope_errors
async def list_dima_auto_import_rules(
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    space_id: int | None = Query(
        default=None,
        gt=0,
        description="Only return rules owned by this Product Space.",
    ),
    status: Literal["enabled", "disabled"] | None = Query(
        default=None,
        description="Only return rules in this enablement state.",
    ),
    service: TodoAutoImportServiceProtocol = Injected(TodoAutoImportServiceProtocol),
) -> Envelope[list[TodoAutoImportRuleResponse]]:
    """List the authenticated Human's automatic Dima import rules."""
    actor_id = call_user(user_id=user_id, principal=principal)
    rules = await run_in_threadpool(
        service.list_rules,
        actor_id=actor_id,
        space_id=space_id,
        status=status,
    )
    return envelope(
        [TodoAutoImportRuleResponse.from_record(rule) for rule in rules], request
    )


@router.patch(
    "/sources/dima/auto-import-rules/{rule_id}",
    response_model=Envelope[TodoAutoImportRuleResponse],
)
@envelope_errors
async def update_dima_auto_import_rule(
    rule_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=64,
            description="Automatic Dima import rule identifier.",
        ),
    ],
    body: UpdateTodoAutoImportRuleRequest,
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoAutoImportServiceProtocol = Injected(TodoAutoImportServiceProtocol),
) -> Envelope[TodoAutoImportRuleResponse]:
    """Update configuration or enablement for one automatic import rule."""
    actor_id = call_user(user_id=user_id, principal=principal)
    rule = await run_in_threadpool(
        service.update_rule,
        rule_id=rule_id,
        actor_id=actor_id,
        name=body.name,
        source_container_ids=(
            tuple(body.source_container_ids)
            if body.source_container_ids is not None
            else None
        ),
        filter_text=body.filter_text,
        bot_id=body.bot_id,
        scheduler_bot_id=body.scheduler_bot_id,
        trigger_interval_seconds=body.trigger_interval_seconds,
        schedule_type=(
            TodoAutoImportScheduleType(body.schedule_type)
            if body.schedule_type is not None
            else None
        ),
        cron_expression=body.cron_expression,
        timeout_secs=body.timeout_secs,
        status=body.status,
    )
    return envelope(TodoAutoImportRuleResponse.from_record(rule), request)


@router.post("/from-template", response_model=Envelope[TodoResponse])
@envelope_errors
async def create_todo_from_template(
    body: CreateTodoFromTemplateRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    space_id: int = Query(gt=0, description="Product Space that owns the Todo."),
    service: TodoTemplateCreationServiceProtocol = Injected(
        TodoTemplateCreationServiceProtocol
    ),
) -> Envelope[TodoResponse]:
    """Create and expand one Todo from a published product-flow template."""
    actor_id = call_user(user_id=user_id, principal=principal)
    bindings = {
        key: TodoParticipantBindingInput(
            subject_type=value.subject_type,
            subject_id=value.subject_id,
            subject_name=value.subject_name,
        )
        for key, value in body.participant_bindings.items()
    }
    result = await run_in_threadpool(  # allow-run-in-threadpool: TodoTemplateCreationServiceProtocol method is synchronous.
        service.create_todo_from_template,
        space_id=space_id,
        actor_id=actor_id,
        template_id=body.template_id,
        template_version_id=body.template_version_id,
        title=body.title,
        description=body.description,
        bindings=bindings,
    )
    response.status_code = 201
    return created(TodoResponse.from_record(result), request)


@router.get("/{todo_id}", response_model=Envelope[TodoResponse])
@envelope_errors
async def get_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[TodoResponse]:
    """Return one Todo visible to the authenticated Human."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(  # allow-run-in-threadpool
        service.get_todo,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    return envelope(TodoResponse.from_record(result), request)


@router.post("/{todo_id}/run", response_model=Envelope[TodoResponse])
@envelope_errors
async def run_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    product_service: TodoProductCreationServiceProtocol = Injected(
        TodoProductCreationServiceProtocol
    ),
) -> Envelope[TodoResponse]:
    """Prepare and run one still-not-started Todo through Product runtime."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await product_service.start_product_todo(
        todo_id=todo_id,
        actor_id=actor_id,
    )
    return envelope(TodoResponse.from_record(result), request)


@router.get("/{todo_id}/stages", response_model=Envelope[list[TodoStageResponse]])
@envelope_errors
async def list_todo_stages(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[list[TodoStageResponse]]:
    """Return the immutable expanded stage timeline for one Todo."""
    actor_id = call_user(user_id=user_id, principal=principal)
    stages = await run_in_threadpool(
        service.list_stages,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    return envelope([TodoStageResponse.from_record(item) for item in stages], request)


@router.get("/{todo_id}/progress", response_model=Envelope[TodoProgressResponse])
@envelope_errors
async def get_todo_progress(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    expanded_stage_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=256,
        description="Optional persisted stage code whose session details should load.",
    ),
    message_limit: int = Query(
        default=50,
        ge=1,
        le=200,
        description="Bounded number of session messages loaded for the selected stage.",
    ),
    service: TodoProductProgressServiceProtocol = Injected(
        TodoProductProgressServiceProtocol
    ),
) -> Envelope[TodoProgressResponse]:
    """Project the Todo stage skeleton and current Product runtime facts."""
    actor_id = call_user(user_id=user_id, principal=principal)
    progress = await service.get_progress(
        todo_id=todo_id,
        actor_id=actor_id,
        expanded_stage_code=expanded_stage_code,
        limit=message_limit,
    )
    return envelope(TodoProgressResponse.from_record(progress), request)


@router.get(
    "/{todo_id}/product-interactions",
    response_model=Envelope[TodoProductInteractionPageResponse],
)
@envelope_errors
async def list_todo_product_interactions(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    page: int = Query(
        default=1,
        ge=1,
        description="One-based page of Product interactions.",
    ),
    page_size: int = Query(
        default=20,
        ge=1,
        le=100,
        description="Maximum number of Product interactions returned per page.",
    ),
    service: TodoProductInteractionServiceProtocol = Injected(
        TodoProductInteractionServiceProtocol
    ),
) -> Envelope[TodoProductInteractionPageResponse]:
    """Return local Product interaction dialogs for one Todo."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await service.list_interactions(
        todo_id=todo_id,
        actor_id=actor_id,
        page=page,
        page_size=page_size,
    )
    result = await asyncio.to_thread(
        _enrich_product_interaction_page,
        result,
        _staff_dept_reader(request),
    )
    return envelope(TodoProductInteractionPageResponse.from_record(result), request)


@router.post(
    "/{todo_id}/product-interactions",
    response_model=Envelope[TodoProductInteractionResponseSchema],
)
@envelope_errors
async def create_todo_product_interaction(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    body: CreateTodoProductInteractionRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    actor_name: OwnerNameDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoProductInteractionServiceProtocol = Injected(
        TodoProductInteractionServiceProtocol
    ),
) -> Envelope[TodoProductInteractionResponseSchema]:
    """Persist one Human Product interaction for asynchronous delivery."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await service.send_interaction(
        todo_id=todo_id,
        actor_id=actor_id,
        actor_name=actor_name,
        client_request_id=body.client_request_id,
        message=body.message,
        reply_to_interaction_id=body.reply_to_interaction_id,
    )
    response.status_code = 201
    return created(TodoProductInteractionResponseSchema.from_record(result), request)


@router.post(
    "/{todo_id}/product-interactions/{interaction_id}/cancel",
    response_model=Envelope[TodoProductInteractionResponseSchema],
)
@envelope_errors
async def cancel_todo_product_interaction(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    interaction_id: Annotated[str, Path(description="In-flight interaction to stop.")],
    request: Request,
    principal: PrincipalDep,
    actor_name: OwnerNameDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoProductInteractionServiceProtocol = Injected(
        TodoProductInteractionServiceProtocol
    ),
) -> Envelope[TodoProductInteractionResponseSchema]:
    """Send the deterministic stop intent for one in-flight interaction."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await service.cancel_interaction(
        todo_id=todo_id,
        actor_id=actor_id,
        actor_name=actor_name,
        interaction_id=interaction_id,
    )
    return envelope(TodoProductInteractionResponseSchema.from_record(result), request)


@router.post(
    "/{todo_id}/stages/{stage_instance_id}/complete",
    response_model=Envelope[TodoResponse],
)
@envelope_errors
async def complete_human_todo_stage(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    stage_instance_id: Annotated[
        str, Path(description="Current Human stage instance.")
    ],
    body: CompleteTodoStageRequest,
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoStageServiceProtocol = Injected(TodoStageServiceProtocol),
) -> Envelope[TodoResponse]:
    """Complete the current Human stage as its owner or a Space admin."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await service.complete_human_stage(
        todo_id=todo_id,
        stage_instance_id=stage_instance_id,
        actor_id=actor_id,
        summary=body.summary,
        idempotency_key=body.idempotency_key,
        result=body.result,
    )
    return envelope(TodoResponse.from_record(result), request)


@router.post("/{todo_id}/resume", response_model=Envelope[TodoResponse])
@envelope_errors
async def resume_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoStageServiceProtocol = Injected(TodoStageServiceProtocol),
) -> Envelope[TodoResponse]:
    """Resume an interrupted or blocked Todo."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(  # allow-run-in-threadpool: TodoStageServiceProtocol method is synchronous.
        service.resume, todo_id=todo_id, actor_id=actor_id
    )
    return envelope(TodoResponse.from_record(result), request)


@router.post("/{todo_id}/cancel", response_model=Envelope[TodoResponse])
@envelope_errors
async def cancel_todo(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    body: CancelTodoRequest,
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoStageServiceProtocol = Injected(TodoStageServiceProtocol),
) -> Envelope[TodoResponse]:
    """Cancel a Todo explicitly as its creator or a Space admin."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(  # allow-run-in-threadpool: TodoStageServiceProtocol method is synchronous.
        service.cancel, todo_id=todo_id, actor_id=actor_id, reason=body.reason
    )
    return envelope(TodoResponse.from_record(result), request)


@router.get("/{todo_id}/events", response_model=Envelope[list[TodoEventResponse]])
@envelope_errors
async def list_todo_events(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[list[TodoEventResponse]]:
    """Project B events for one Todo, or return empty before dispatch."""
    actor_id = call_user(user_id=user_id, principal=principal)
    events = await run_in_threadpool(
        service.list_events,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    return envelope([TodoEventResponse.from_record(item) for item in events], request)


@router.get(
    "/{todo_id}/interactions",
    response_model=Envelope[list[TodoInteractionResponse]],
)
@envelope_errors
async def list_todo_interactions(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[list[TodoInteractionResponse]]:
    """Return the Human and Bot conversation projection for one Todo."""
    actor_id = call_user(user_id=user_id, principal=principal)
    events = await run_in_threadpool(  # allow-run-in-threadpool: TodoServiceProtocol is synchronous.
        service.list_interactions,
        todo_id=todo_id,
        actor_id=actor_id,
    )
    events = await asyncio.to_thread(
        _enrich_legacy_interaction_events,
        events,
        _staff_dept_reader(request),
    )
    return envelope(
        [TodoInteractionResponse.from_record(item) for item in events], request
    )


@router.post(
    "/{todo_id}/interactions", response_model=Envelope[TodoInteractionResponse]
)
@envelope_errors
async def create_todo_interaction(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    body: CreateTodoInteractionRequest,
    request: Request,
    response: Response,
    principal: PrincipalDep,
    actor_name: OwnerNameDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[TodoInteractionResponse]:
    """Append one Human interaction event while the Todo awaits acceptance."""
    actor_id = call_user(user_id=user_id, principal=principal)
    event = await service.create_interaction(
        todo_id=todo_id,
        actor_id=actor_id,
        author_name=actor_name,
        message=body.message,
        reply_to_event_id=body.reply_to_event_id,
        mentions=tuple(
            TodoInteractionMention(
                actor_type=TodoInteractionMentionActorType(mention.actor_type),
                actor_id=mention.actor_id,
            )
            for mention in body.mentions
        ),
    )
    response.status_code = 201
    return created(TodoInteractionResponse.from_record(event), request)


@router.post("/{todo_id}/acceptance", response_model=Envelope[TodoResponse])
@envelope_errors
async def submit_todo_acceptance(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    body: SubmitTodoAcceptanceRequest,
    request: Request,
    principal: PrincipalDep,
    actor_name: OwnerNameDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[TodoResponse]:
    """Approve or reject the execution currently pending acceptance."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(
        service.submit_acceptance,
        todo_id=todo_id,
        actor_id=actor_id,
        author_name=actor_name,
        verdict=body.verdict,
        decision_id=body.decision_id,
        message=body.message,
        targets=tuple(
            TodoAcceptanceTarget(
                kind=TodoAcceptanceTargetKind(target.kind),
                target_id=target.id,
                floor=target.floor,
            )
            for target in body.targets
        ),
    )
    return envelope(TodoResponse.from_record(result), request)


@router.get(
    "/{todo_id}/artifacts",
    response_model=Envelope[list[TodoArtifactRecordResponse]],
)
@envelope_errors
async def list_todo_artifacts(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoArtifactQueryServiceProtocol = Injected(
        TodoArtifactQueryServiceProtocol
    ),
) -> Envelope[list[TodoArtifactRecordResponse]]:
    """List runtime-owned artifacts for one visible Todo."""
    actor_id = call_user(user_id=user_id, principal=principal)
    records = await service.list_artifacts(
        todo_id=todo_id,
        actor_id=actor_id,
    )
    return envelope(
        [TodoArtifactRecordResponse.from_record(record) for record in records],
        request,
    )


@router.get("/{todo_id}/artifacts/{artifact_id}/content")
@envelope_errors
async def read_todo_artifact_content(
    todo_id: Annotated[str, Path(description="A-owned Todo identifier.")],
    artifact_id: Annotated[str, Path(description="Todo artifact identifier.")],
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    disposition: Literal["inline", "attachment"] = Query(
        default="attachment",
        description="Browser content disposition for preview or download.",
    ),
    service: TodoArtifactQueryServiceProtocol = Injected(
        TodoArtifactQueryServiceProtocol
    ),
) -> Response:
    """Proxy one file artifact for browser preview or download."""
    actor_id = call_user(user_id=user_id, principal=principal)
    download = await service.read_file(
        todo_id=todo_id,
        artifact_id=artifact_id,
        actor_id=actor_id,
    )
    content = download.record.content
    file_name = str(content.get("file_name") or "artifact.bin")
    file_type = str(content.get("file_type") or "application/octet-stream")
    return Response(
        content=download.payload,
        media_type=file_type,
        headers={
            "Content-Disposition": (
                f"{disposition}; filename*=UTF-8''{quote(file_name)}"
            ),
            "Content-Length": str(len(download.payload)),
        },
    )

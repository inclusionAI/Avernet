"""Human-only Todo workbench routes owned by the A-side product surface."""

from __future__ import annotations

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
    call_user,
    USER_ID_DESCRIPTION,
    caller_owner_id,
    caller_user_display_name,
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
from agentclaw.community.api.task.todo_auto_import_service import (
    TodoAutoImportServiceProtocol,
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
from agentclaw.community.core.task.todos.errors import TodoSourceImportError
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoExecutorKind,
    TodoExecutorSelection,
    TodoOwnerInput,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoDimaImportItem,
    TodoDimaImportStatus,
)
from agentclaw.community.core.task.todos.import_models import (
    TodoImportTriggerContext,
    TodoImportTriggerType,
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
    TodoImportAuditResponse,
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
    """List the caller's Todos in the selected product Space.

    Results are ordered by business update time descending, with the Todo row
    identity as a stable tie-breaker for pagination.
    """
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
            source_owner_id=body.source.source_owner_id,
            source_owner_name=body.source.source_owner_name,
            source_status=body.source.source_status,
            priority=body.source.priority,
            created_at=body.source.created_at,
            completed_at=body.source.completed_at,
            metadata=body.source.metadata,
        )

    if source is not None:
        request_executor = body.executor
        executor = TodoExecutorSelection(
            type=(
                TodoExecutorKind(request_executor.type)
                if request_executor is not None
                else TodoExecutorKind.BOT
            ),
            id=(
                request_executor.id
                if request_executor is not None
                else body.bot_id or ""
            ),
            revision_id=(
                request_executor.revision_id if request_executor is not None else None
            ),
        )
        owner = (
            TodoOwnerInput(
                user_id=body.owner.user_id,
                user_name=body.owner.user_name,
            )
            if body.owner is not None
            else TodoOwnerInput(user_id=actor_id, user_name=actor_id)
        )
        import_result = await run_in_threadpool(  # allow-run-in-threadpool
            product_service.import_dima_todo,
            space_id=body.space_id,
            actor_id=actor_id,
            executor=executor,
            owner=owner,
            item=TodoDimaImportItem(
                title=body.title,
                description=body.description,
                source=source,
            ),
            trigger=TodoImportTriggerContext(
                trigger_type=TodoImportTriggerType.MANUAL,
                imported_by=actor_id,
                trace_id=(
                    getattr(request.state, "trace_id", None)
                    or request.headers.get("x-trace-id")
                ),
            ),
        )
        if (
            import_result.status is TodoDimaImportStatus.FAILED
            or import_result.todo is None
        ):
            raise TodoSourceImportError(
                import_result.error_code or "dima_import_failed"
            )
        response_object = TodoResponse.from_record(import_result.todo)
    elif body.executor is None and body.owner is None:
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
                    source_owner_id=item.source.source_owner_id,
                    source_owner_name=item.source.source_owner_name,
                    source_status=item.source.source_status,
                    priority=item.source.priority,
                    created_at=item.source.created_at,
                    completed_at=item.source.completed_at,
                    metadata=item.source.metadata,
                ),
            )
            for item in body.items
        ),
        trigger=TodoImportTriggerContext(
            trigger_type=TodoImportTriggerType.MANUAL,
            imported_by=actor_id,
            trace_id=(
                getattr(request.state, "trace_id", None)
                or request.headers.get("x-trace-id")
            ),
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


@router.get(
    "/import-audits",
    response_model=Envelope[list[TodoImportAuditResponse]],
)
@envelope_errors
async def list_import_audits(
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    space_id: int = Query(
        gt=0,
        description="Product Space whose import audits are queried.",
    ),
    source_item_id: str | None = Query(
        default=None,
        max_length=128,
        description="Locate attempts by the stable Dima work-item id.",
    ),
    trigger_type: Literal["manual", "auto"] | None = Query(
        default=None,
        description="Locate attempts by their trigger type.",
    ),
    imported_by: str | None = Query(
        default=None,
        max_length=256,
        description="Locate attempts by the actual operator or system identity.",
    ),
    trace_id: str | None = Query(
        default=None,
        max_length=128,
        description="Locate attempts by their trace id.",
    ),
    limit: int = Query(default=100, ge=1, le=500),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[list[TodoImportAuditResponse]]:
    """Locate import attempts by source id, trigger type, and operator."""

    actor_id = call_user(user_id=user_id, principal=principal)
    records = await run_in_threadpool(  # allow-run-in-threadpool
        service.list_import_audits,
        actor_id=actor_id,
        space_id=space_id,
        source_item_id=source_item_id,
        trigger_type=trigger_type,
        imported_by=imported_by,
        trace_id=trace_id,
        limit=limit,
    )
    return envelope(
        [TodoImportAuditResponse.from_record(record) for record in records],
        request,
    )


@router.get(
    "/{todo_id}/import-audits",
    response_model=Envelope[list[TodoImportAuditResponse]],
)
@envelope_errors
async def list_todo_import_audits(
    todo_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=64,
            description="Todo whose import audit trail is requested.",
        ),
    ],
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    limit: int = Query(default=100, ge=1, le=500),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[list[TodoImportAuditResponse]]:
    """Return the append-only import history of one Todo."""

    actor_id = call_user(user_id=user_id, principal=principal)
    records = await run_in_threadpool(  # allow-run-in-threadpool
        service.list_import_audits,
        actor_id=actor_id,
        todo_id=todo_id,
        limit=limit,
    )
    return envelope(
        [TodoImportAuditResponse.from_record(record) for record in records],
        request,
    )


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
        actor_name=caller_user_display_name(principal),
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
        actor_name=caller_user_display_name(principal),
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
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[TodoInteractionResponse]:
    """Append one Human interaction event while the Todo awaits acceptance."""
    actor_id = call_user(user_id=user_id, principal=principal)
    event = await service.create_interaction(
        todo_id=todo_id,
        actor_id=actor_id,
        author_name=None,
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
    user_id: str = Query(min_length=1, description=USER_ID_DESCRIPTION),
    service: TodoServiceProtocol = Injected(TodoServiceProtocol),
) -> Envelope[TodoResponse]:
    """Approve or reject the execution currently pending acceptance."""
    actor_id = call_user(user_id=user_id, principal=principal)
    result = await run_in_threadpool(
        service.submit_acceptance,
        todo_id=todo_id,
        actor_id=actor_id,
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

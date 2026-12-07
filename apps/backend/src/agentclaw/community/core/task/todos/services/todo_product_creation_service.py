"""Create product Todos through either a single Bot or a Bot team."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from injector import inject

from agentclaw.community.core.errors import (
    Conflict,
    Forbidden,
    NotFound,
    Unauthorized,
    ValidationError,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_models import BotTeamStatus
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import (
    TodoProductInvalidRuntimeBindingError,
    TodoProductRuntimeNotReadyError,
    TodoProductRuntimeUnavailableError,
    TodoSourceAlreadyImportedError,
    TodoStateConflictError,
    TodoTemplateStateConflictError,
    TodoTemplateValidationError,
)
from agentclaw.community.core.task.todos.import_models import (
    MAX_TODO_IMPORT_ERROR_DETAIL_LENGTH,
    TodoImportAuditInput,
    TodoImportOutcome,
    TodoImportResolution,
    TodoImportTriggerContext,
    TodoImportTriggerType,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_ACTOR_NAME_LENGTH,
    MAX_BOT_ID_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_TITLE_LENGTH,
    TodoRecord,
    TodoStatus,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    build_single_bot_product_profile_spec,
    EnsureProductColletResult,
    TodoExecutorKind,
    TodoExecutorSelection,
    TodoOwnerInput,
    build_product_collet_content,
    resolve_todo_runtime_kind,
    TodoRuntimeKind,
    MAX_DIMA_IMPORT_BATCH_SIZE,
    TodoDimaImportItem,
    TodoDimaImportResult,
    TodoDimaImportStatus,
    TodoProductColletStatus,
)
from agentclaw.community.core.task.todos.product_creation_protocol import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.source_models import TodoSourceInput
from agentclaw.community.core.task.todos.stage_models import (
    TodoParticipantBindingInput,
)
from agentclaw.community.core.task.todos.template_creation_protocol import (
    TodoTemplateCreationServiceProtocol,
)

_MAX_BOT_TEAM_ID_LENGTH = 64
_MAX_BOT_TEAM_REVISION_ID_LENGTH = 64
_OWNER_BINDING_KEY = "todo_owner"


class TodoProductCreationService(TodoProductCreationServiceProtocol):
    """Map product executor language onto the existing Todo/Template services."""

    @inject
    def __init__(
        self,
        todos: TodoServiceProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        template_creation: TodoTemplateCreationServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
        repository: TodoRepositoryProtocol,
    ) -> None:
        self._todos = todos
        self._bot_teams = bot_teams
        self._template_creation = template_creation
        self._product_profiles = product_profiles
        self._repository = repository

    def create_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        title: str,
        description: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        source: TodoSourceInput | None = None,
        import_audit: TodoImportAuditInput | None = None,
        env: str | None = None,
    ) -> TodoRecord:
        normalized_title = self._required_text(title, "title", MAX_TITLE_LENGTH)
        normalized_description = self._text_allow_empty(
            description,
            "description",
            MAX_DESCRIPTION_LENGTH,
        )
        normalized_owner = self._owner(owner)
        executor_kind = self._executor_kind(executor)

        if executor_kind is TodoExecutorKind.BOT:
            if executor.revision_id is not None:
                raise ValidationError("revision_id is not allowed for a Bot executor")
            bot_args: dict[str, object] = {
                "space_id": space_id,
                "actor_id": actor_id,
                "title": normalized_title,
                "description": normalized_description,
                "bot_id": self._required_text(
                    executor.id, "executor id", MAX_BOT_ID_LENGTH
                ),
                "owner": normalized_owner,
                "source": source,
                "env": env,
            }
            if import_audit is not None:
                bot_args["import_audit"] = import_audit
            return self._todos.create_todo(
                **bot_args,
            )

        bot_team_id = self._required_text(
            executor.id,
            "executor id",
            _MAX_BOT_TEAM_ID_LENGTH,
        )
        revision_id = self._required_text(
            executor.revision_id,
            "revision_id",
            _MAX_BOT_TEAM_REVISION_ID_LENGTH,
        )
        detail = self._bot_teams.get_bot_team(
            bot_team_id=bot_team_id,
            actor_id=actor_id,
            env=env,
        )
        if detail.bot_team.space_id != space_id:
            raise TodoTemplateValidationError("Bot team does not belong to space")
        if detail.bot_team.status is not BotTeamStatus.ACTIVE:
            raise TodoTemplateStateConflictError(
                "archived Bot team cannot create Todos"
            )
        if not any(
            revision.bot_team_revision_id == revision_id
            for revision in detail.revisions
        ):
            raise TodoTemplateValidationError(
                "revision does not belong to the selected Bot team"
            )
        template_args: dict[str, object] = {
            "space_id": space_id,
            "actor_id": actor_id,
            "template_id": bot_team_id,
            "template_version_id": revision_id,
            "title": normalized_title,
            "description": normalized_description,
            "bindings": {
                _OWNER_BINDING_KEY: TodoParticipantBindingInput(
                    subject_type="human",
                    subject_id=normalized_owner.user_id,
                    subject_name=normalized_owner.user_name,
                )
            },
            "source": source,
            "env": env,
        }
        if import_audit is not None:
            template_args["import_audit"] = import_audit
        return self._template_creation.create_todo_from_template(
            **template_args,
        )

    def import_dima_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        item: TodoDimaImportItem,
        trigger: TodoImportTriggerContext | None = None,
        env: str | None = None,
    ) -> TodoDimaImportResult:
        """Unified single-item import entry for manual and automatic callers.

        The trigger context is the only branch: snapshot normalization, owner
        mapping, idempotency, refresh rules and the audit write are identical.
        """

        normalized_item = self._dima_import_items((item,))[0]
        trigger_context = self._import_trigger(trigger, actor_id=actor_id)
        existing_todo_id = self._repository.find_imported_todo_id(
            space_id=space_id,
            source_type=normalized_item.source.source_type,
            source_item_id=normalized_item.source.item_id,
        )
        existing_source = (
            self._repository.get_source_binding(todo_id=existing_todo_id)
            if existing_todo_id is not None
            else None
        )
        resolved = self._resolve_import(
            item=normalized_item,
            fallback_owner=owner,
            existing_source=existing_source,
        )
        if existing_todo_id is not None:
            return self._refresh_imported_todo(
                space_id=space_id,
                todo_id=existing_todo_id,
                item=normalized_item,
                resolved=resolved,
                trigger=trigger_context,
            )
        audit = self._import_audit(
            trigger=trigger_context,
            outcome=TodoImportOutcome.CREATED,
            item=normalized_item,
            resolved=resolved,
            platform_status=TodoStatus.NOT_STARTED.value,
        )
        try:
            todo = self.create_todo(
                space_id=space_id,
                actor_id=actor_id,
                title=normalized_item.title,
                description=normalized_item.description,
                executor=executor,
                owner=resolved.owner,
                source=resolved.source,
                import_audit=audit,
                env=env,
            )
        except TodoSourceAlreadyImportedError as exc:
            # Another caller won the unique-constraint race. Refresh the row it
            # created instead of returning a duplicate Todo or a hard failure.
            try:
                existing_source = self._repository.get_source_binding(
                    todo_id=exc.existing_todo_id
                )
                resolved = self._resolve_import(
                    item=normalized_item,
                    fallback_owner=owner,
                    existing_source=existing_source,
                )
                return self._refresh_imported_todo(
                    space_id=space_id,
                    todo_id=exc.existing_todo_id,
                    item=normalized_item,
                    resolved=resolved,
                    trigger=trigger_context,
                )
            except Exception as refresh_exc:  # noqa: BLE001
                return self._failed_import_result(
                    space_id=space_id,
                    todo_id=exc.existing_todo_id,
                    item=normalized_item,
                    trigger=trigger_context,
                    fallback_owner=owner,
                    error_code="dima_refresh_failed",
                    error_detail=f"{type(refresh_exc).__name__}: {refresh_exc}",
                )
        except (ValidationError, Forbidden, Conflict, NotFound, Unauthorized):
            # Keep validation/authorization failures as their real 4xx domain
            # errors for the single-item endpoint.
            raise
        except Exception as exc:  # noqa: BLE001 -- normalized to a retryable result
            return self._failed_import_result(
                space_id=space_id,
                todo_id=None,
                item=normalized_item,
                trigger=trigger_context,
                fallback_owner=owner,
                error_code="dima_import_failed",
                error_detail=f"{type(exc).__name__}: {exc}",
            )
        return TodoDimaImportResult(
            source_work_item_id=resolved.source.item_id,
            status=TodoDimaImportStatus.IMPORTED,
            todo_id=todo.todo_id,
            product_runtime_status=TodoProductColletStatus.NOT_APPLICABLE,
            audit_id=audit.audit_id,
            todo=self._project_imported_todo(todo),
        )

    async def import_dima_todos(
        self,
        *,
        space_id: int,
        actor_id: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        items: tuple[TodoDimaImportItem, ...],
        trigger: TodoImportTriggerContext | None = None,
        env: str | None = None,
    ) -> tuple[TodoDimaImportResult, ...]:
        normalized_items = self._dima_import_items(items)
        trigger_context = self._import_trigger(trigger, actor_id=actor_id)
        results: list[TodoDimaImportResult] = []
        for item in normalized_items:
            try:
                results.append(
                    await asyncio.to_thread(
                        self.import_dima_todo,
                        space_id=space_id,
                        actor_id=actor_id,
                        executor=executor,
                        owner=owner,
                        item=item,
                        trigger=trigger_context,
                        env=env,
                    )
                )
            except (
                ValidationError,
                Forbidden,
                Conflict,
                NotFound,
                Unauthorized,
            ) as exc:
                results.append(
                    self._failed_import_result(
                        space_id=space_id,
                        todo_id=None,
                        item=item,
                        trigger=trigger_context,
                        fallback_owner=owner,
                        error_code=type(exc).__name__,
                        error_detail=f"{type(exc).__name__}: {exc}",
                        retryable=False,
                    )
                )
            except Exception as exc:  # noqa: BLE001 -- one item must not abort a batch
                results.append(
                    self._failed_import_result(
                        space_id=space_id,
                        todo_id=None,
                        item=item,
                        trigger=trigger_context,
                        fallback_owner=owner,
                        error_code="dima_import_failed",
                        error_detail=f"{type(exc).__name__}: {exc}",
                    )
                )
        return tuple(results)

    def _failed_import_result(
        self,
        *,
        space_id: int,
        todo_id: str | None,
        item: TodoDimaImportItem,
        trigger: TodoImportTriggerContext,
        fallback_owner: TodoOwnerInput,
        error_code: str,
        error_detail: str,
        retryable: bool = True,
    ) -> TodoDimaImportResult:
        try:
            resolved = self._resolve_import(
                item=item,
                fallback_owner=fallback_owner,
                existing_source=(
                    self._repository.get_source_binding(todo_id=todo_id)
                    if todo_id is not None
                    else None
                ),
            )
            audit = self._import_audit(
                trigger=trigger,
                outcome=TodoImportOutcome.FAILED,
                item=item,
                resolved=resolved,
                platform_status=None,
                error_code=error_code,
                error_detail=error_detail,
            )
            self._record_import_audit_quietly(
                space_id=space_id,
                todo_id=todo_id,
                audit=audit,
            )
        except Exception:  # noqa: BLE001 -- failure reporting must not mask the failure
            audit = None
        return TodoDimaImportResult(
            source_work_item_id=item.source.item_id,
            status=TodoDimaImportStatus.FAILED,
            todo_id=todo_id,
            product_runtime_status=TodoProductColletStatus.RETRYABLE_FAILURE,
            error_code=error_code,
            retryable=retryable,
            audit_id=(audit.audit_id if audit is not None else None),
        )

    def _refresh_imported_todo(
        self,
        *,
        space_id: int,
        todo_id: str,
        item: TodoDimaImportItem,
        resolved: TodoImportResolution,
        trigger: TodoImportTriggerContext,
    ) -> TodoDimaImportResult:
        existing = self._project_imported_todo(
            self._repository.get_todo(todo_id=todo_id)
        )
        existing_source = self._repository.get_source_binding(todo_id=todo_id)
        unchanged = (
            self._same_source_snapshot(existing_source, resolved.source)
            and existing.title == item.title
            and existing.description == item.description
            and existing.owner_id == resolved.owner.user_id
            and existing.owner_name == resolved.owner.user_name
        )
        if unchanged:
            audit = self._import_audit(
                trigger=trigger,
                outcome=TodoImportOutcome.UNCHANGED,
                item=item,
                resolved=resolved,
                platform_status=existing.status.value,
            )
            record = self._repository.record_import_audit(
                todo_id=todo_id,
                space_id=space_id,
                audit=audit,
            )
            return TodoDimaImportResult(
                source_work_item_id=resolved.source.item_id,
                status=TodoDimaImportStatus.DUPLICATE,
                todo_id=todo_id,
                product_runtime_status=TodoProductColletStatus.NOT_APPLICABLE,
                audit_id=record.audit_id,
                todo=existing,
            )

        audit = self._import_audit(
            trigger=trigger,
            outcome=TodoImportOutcome.UPDATED,
            item=item,
            resolved=resolved,
            platform_status=existing.status.value,
        )
        try:
            todo = self._repository.refresh_imported_todo(
                todo_id=todo_id,
                title=item.title,
                description=item.description,
                source=resolved.source,
                todo_owner_id=resolved.owner.user_id,
                todo_owner_name=resolved.owner.user_name,
                import_audit=audit,
            )
        except Exception as exc:  # noqa: BLE001 -- normalized to a retryable result
            failed = self._import_audit(
                trigger=trigger,
                outcome=TodoImportOutcome.FAILED,
                item=item,
                resolved=resolved,
                platform_status=existing.status.value,
                error_code="dima_refresh_failed",
                error_detail=f"{type(exc).__name__}: {exc}",
            )
            self._record_import_audit_quietly(
                space_id=space_id,
                todo_id=todo_id,
                audit=failed,
            )
            return TodoDimaImportResult(
                source_work_item_id=resolved.source.item_id,
                status=TodoDimaImportStatus.FAILED,
                todo_id=todo_id,
                product_runtime_status=TodoProductColletStatus.RETRYABLE_FAILURE,
                error_code="dima_refresh_failed",
                retryable=True,
                audit_id=failed.audit_id,
                todo=existing,
            )
        return TodoDimaImportResult(
            source_work_item_id=resolved.source.item_id,
            status=TodoDimaImportStatus.UPDATED,
            todo_id=todo.todo_id,
            product_runtime_status=TodoProductColletStatus.NOT_APPLICABLE,
            audit_id=audit.audit_id,
            todo=self._project_imported_todo(todo),
        )

    def _project_imported_todo(self, todo: TodoRecord) -> TodoRecord:
        source = self._repository.get_source_binding(todo_id=todo.todo_id)
        if source is None:
            return todo
        return replace(
            todo,
            source_type="dima",
            source_container_id=source.container_id,
            source_status=source.source_status,
            source_owner_id=source.source_owner_id or "",
            source_owner_name=source.source_owner_name or "",
            priority=source.priority,
            import_trigger_type=source.last_trigger_type,
            imported_by=source.last_imported_by or "",
        )

    @staticmethod
    def _same_source_snapshot(
        left: TodoSourceInput | None,
        right: TodoSourceInput,
    ) -> bool:
        if left is None:
            return False
        return (
            left.source_type == right.source_type
            and left.container_id == right.container_id
            and left.item_id == right.item_id
            and left.url == right.url
            and left.updated_at == right.updated_at
            and left.source_owner_id == right.source_owner_id
            and left.source_owner_name == right.source_owner_name
            and left.source_status == right.source_status
            and left.priority == right.priority
            and left.created_at == right.created_at
            and left.completed_at == right.completed_at
            and left.metadata == right.metadata
        )

    def _resolve_import(
        self,
        *,
        item: TodoDimaImportItem,
        fallback_owner: TodoOwnerInput,
        existing_source: TodoSourceInput | None = None,
    ) -> TodoImportResolution:
        source = self._merge_source_snapshot(item.source, existing_source)
        source_owner_id = source.source_owner_id or source.metadata.get("processor_id")
        source_owner_name = (
            source.source_owner_name
            or source.metadata.get("processor_name")
            or source_owner_id
        )
        if source_owner_id:
            owner = TodoOwnerInput(
                user_id=source_owner_id,
                user_name=source_owner_name or source_owner_id,
            )
        else:
            owner = self._owner(fallback_owner)
        normalized_source = replace(
            source,
            source_owner_id=source_owner_id,
            source_owner_name=source_owner_name if source_owner_id else None,
        )
        return TodoImportResolution(
            owner=owner,
            source=normalized_source,
            source_owner_id=source_owner_id or "",
            source_owner_name=source_owner_name or "",
        )

    @staticmethod
    def _merge_source_snapshot(
        incoming: TodoSourceInput,
        existing: TodoSourceInput | None,
    ) -> TodoSourceInput:
        """Preserve omitted snapshot fields so a partial re-import cannot clobber.

        Manual and automatic callers may omit optional Dima fields on a
        re-sync. A missing value means "not provided by this trigger", not
        "clear the previously captured source facts".
        """

        if existing is None:
            return incoming

        def _pick(new: object, old: object):
            return old if new in (None, "") else new

        incoming_owner_id = incoming.source_owner_id or incoming.metadata.get(
            "processor_id"
        )
        incoming_owner_name = incoming.source_owner_name or incoming.metadata.get(
            "processor_name"
        )
        if incoming_owner_id:
            owner_id = incoming_owner_id
            owner_name = incoming_owner_name or (
                existing.source_owner_name
                if incoming_owner_id == existing.source_owner_id
                else incoming_owner_id
            )
        elif incoming_owner_name:
            owner_id = existing.source_owner_id
            owner_name = incoming_owner_name
        else:
            owner_id = existing.source_owner_id
            owner_name = existing.source_owner_name

        return replace(
            incoming,
            url=_pick(incoming.url, existing.url),
            updated_at=_pick(incoming.updated_at, existing.updated_at),
            source_owner_id=owner_id,
            source_owner_name=owner_name,
            source_status=_pick(incoming.source_status, existing.source_status),
            priority=_pick(incoming.priority, existing.priority),
            created_at=_pick(incoming.created_at, existing.created_at),
            completed_at=_pick(incoming.completed_at, existing.completed_at),
            metadata=(incoming.metadata or existing.metadata),
        )

    @staticmethod
    def _import_trigger(
        trigger: TodoImportTriggerContext | None,
        *,
        actor_id: str,
    ) -> TodoImportTriggerContext:
        if trigger is None:
            return TodoImportTriggerContext(
                trigger_type=TodoImportTriggerType.MANUAL,
                imported_by=actor_id,
            )
        if not isinstance(trigger, TodoImportTriggerContext):
            raise ValidationError("trigger must be a TodoImportTriggerContext")
        return trigger

    @staticmethod
    def _import_audit(
        *,
        trigger: TodoImportTriggerContext,
        outcome: TodoImportOutcome,
        item: TodoDimaImportItem,
        resolved: TodoImportResolution,
        platform_status: str | None,
        error_code: str | None = None,
        error_detail: str = "",
    ) -> TodoImportAuditInput:
        return TodoImportAuditInput(
            audit_id=f"audit_{uuid4().hex}",
            trigger_type=trigger.trigger_type,
            imported_by=trigger.imported_by,
            outcome=outcome,
            source_container_id=resolved.source.container_id,
            source_item_id=resolved.source.item_id,
            source_owner_id=resolved.source_owner_id,
            source_owner_name=resolved.source_owner_name,
            todo_owner_id=resolved.owner.user_id,
            todo_owner_name=resolved.owner.user_name,
            source_status=resolved.source.source_status,
            platform_status=platform_status,
            priority=resolved.source.priority,
            rule_id=trigger.rule_id,
            trace_id=trigger.trace_id,
            triggered_at=trigger.triggered_at or datetime.now(timezone.utc),
            error_code=error_code,
            error_detail=error_detail[:MAX_TODO_IMPORT_ERROR_DETAIL_LENGTH],
        )

    def _record_import_audit_quietly(
        self,
        *,
        space_id: int,
        todo_id: str | None,
        audit: TodoImportAuditInput,
    ) -> None:
        try:
            self._repository.record_import_audit(
                todo_id=todo_id,
                space_id=space_id,
                audit=audit,
            )
        except Exception:  # noqa: BLE001 -- failure audit must not mask the error
            return

    @staticmethod
    def _dima_import_items(
        items: tuple[TodoDimaImportItem, ...],
    ) -> tuple[TodoDimaImportItem, ...]:
        if not isinstance(items, tuple):
            raise ValidationError("dima import items must be a tuple")
        if not 1 <= len(items) <= MAX_DIMA_IMPORT_BATCH_SIZE:
            raise ValidationError(
                "dima import items must contain between 1 and "
                f"{MAX_DIMA_IMPORT_BATCH_SIZE} items"
            )
        normalized: list[TodoDimaImportItem] = []
        for item in items:
            if not isinstance(item, TodoDimaImportItem):
                raise ValidationError("dima import item is invalid")
            if (
                not isinstance(item.source, TodoSourceInput)
                or item.source.source_type != "dima"
            ):
                raise ValidationError("dima import item source must be a Dima source")
            normalized.append(item)
        return tuple(normalized)

    async def ensure_product_collet(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> EnsureProductColletResult:
        normalized_todo_id = self._required_text(todo_id, "todo_id", 64)
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        todo = await asyncio.to_thread(
            self._repository.get_todo,
            todo_id=normalized_todo_id,
        )
        if todo.product_collet_id is not None:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.READY,
                todo=todo,
            )
        if not todo.template_id or not todo.template_version_id:
            return await self._ensure_single_bot_product_runtime(
                todo=todo,
                actor_id=normalized_actor_id,
            )

        detail = await asyncio.to_thread(
            self._bot_teams.get_bot_team,
            bot_team_id=todo.template_id,
            actor_id=normalized_actor_id,
            env=env,
        )
        revision = next(
            (
                revision
                for revision in detail.revisions
                if revision.bot_team_revision_id == todo.template_version_id
            ),
            None,
        )
        if revision is None:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.INVALID_BINDING,
                todo=todo,
                error_code="revision_not_found",
            )
        runtime_kind = resolve_todo_runtime_kind(
            todo,
            product_profile_id=revision.product_profile_id,
        )
        if runtime_kind is TodoRuntimeKind.PRODUCT_COLLET:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.READY,
                todo=todo,
            )
        if runtime_kind is TodoRuntimeKind.INVALID_BINDING:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.INVALID_BINDING,
                todo=todo,
                error_code="invalid_runtime_binding",
            )
        if runtime_kind is not TodoRuntimeKind.PRODUCT_RUNTIME_PENDING:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.NOT_APPLICABLE,
                todo=todo,
            )
        if revision.product_profile_id is None:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.NOT_APPLICABLE,
                todo=todo,
            )

        content = build_product_collet_content(
            todo=todo,
        )
        try:
            with actor_context_scope(
                ActorContext(
                    actor=PrincipalRef("human", normalized_actor_id),
                    source="todo_product",
                )
            ):
                collet = await self._product_profiles.create_product_collet(
                    revision.product_profile_id,
                    content,
                )
        except Exception:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.RETRYABLE_FAILURE,
                todo=todo,
                error_code="product_runtime_unavailable",
            )
        if collet.profile_id != revision.product_profile_id:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.BINDING_CONFLICT,
                todo=todo,
                error_code="product_profile_mismatch",
            )
        try:
            bound = await asyncio.to_thread(
                self._repository.bind_product_collet,
                todo_id=normalized_todo_id,
                product_collet_id=collet.id,
            )
        except TodoStateConflictError:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.BINDING_CONFLICT,
                todo=await asyncio.to_thread(
                    self._repository.get_todo,
                    todo_id=normalized_todo_id,
                ),
                error_code="product_collet_conflict",
            )
        return EnsureProductColletResult(
            status=TodoProductColletStatus.READY,
            todo=bound,
        )

    async def start_product_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoRecord:
        """Prepare the Product runtime and advance one not-started Todo."""

        result = await self.ensure_product_collet(
            todo_id=todo_id,
            actor_id=actor_id,
            env=env,
        )
        if result.status is TodoProductColletStatus.RETRYABLE_FAILURE:
            raise TodoProductRuntimeUnavailableError(
                result.error_code or "product_runtime_unavailable"
            )
        if result.status not in {
            TodoProductColletStatus.READY,
            TodoProductColletStatus.NOT_APPLICABLE,
        }:
            raise TodoProductInvalidRuntimeBindingError(result.error_code)
        todo = result.todo
        if todo.status is not TodoStatus.NOT_STARTED:
            return todo
        if todo.product_collet_id is None:
            raise TodoProductRuntimeNotReadyError()
        try:
            return await asyncio.to_thread(
                self._repository.transition_status,
                todo_id=todo.todo_id,
                expected_status=TodoStatus.NOT_STARTED,
                new_status=TodoStatus.IN_PROGRESS,
            )
        except TodoStateConflictError:
            return await asyncio.to_thread(
                self._repository.get_todo,
                todo_id=todo.todo_id,
            )

    async def _ensure_single_bot_product_runtime(
        self,
        *,
        todo: TodoRecord,
        actor_id: str,
    ) -> EnsureProductColletResult:
        """Create one one-stage Product runtime for a direct-Bot Todo."""

        if not todo.bot_id:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.NOT_APPLICABLE,
                todo=todo,
            )
        spec = build_single_bot_product_profile_spec(todo)
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_product",
        )
        try:
            with actor_context_scope(context):
                profile = await self._product_profiles.create_product_profile(
                    spec.name,
                    spec.stages,
                )
                try:
                    await self._product_profiles.update_product_profile(
                        profile.id,
                        status=ProductProfileStatus.ONLINE,
                    )
                except ContextCollabValidationError as exc:
                    if "Profile status update has no change" not in str(exc):
                        raise
        except Exception:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.RETRYABLE_FAILURE,
                todo=todo,
                error_code="product_runtime_unavailable",
            )
        content = build_product_collet_content(todo=todo)
        try:
            with actor_context_scope(context):
                collet = await self._product_profiles.create_product_collet(
                    profile.id,
                    content,
                )
        except Exception:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.RETRYABLE_FAILURE,
                todo=todo,
                error_code="product_runtime_unavailable",
            )
        try:
            bound = await asyncio.to_thread(
                self._repository.bind_product_collet,
                todo_id=todo.todo_id,
                product_collet_id=collet.id,
            )
        except TodoStateConflictError:
            return EnsureProductColletResult(
                status=TodoProductColletStatus.BINDING_CONFLICT,
                todo=await asyncio.to_thread(
                    self._repository.get_todo,
                    todo_id=todo.todo_id,
                ),
                error_code="product_collet_conflict",
            )
        return EnsureProductColletResult(
            status=TodoProductColletStatus.READY,
            todo=bound,
        )

    @staticmethod
    def _executor_kind(executor: object) -> TodoExecutorKind:
        if not isinstance(executor, TodoExecutorSelection):
            raise ValidationError("executor must be a TodoExecutorSelection")
        try:
            return TodoExecutorKind(executor.type)
        except (TypeError, ValueError) as exc:
            raise ValidationError("executor type is invalid") from exc

    @classmethod
    def _owner(cls, owner: object) -> TodoOwnerInput:
        if not isinstance(owner, TodoOwnerInput):
            raise ValidationError("owner must be a TodoOwnerInput")
        return TodoOwnerInput(
            user_id=cls._required_text(
                owner.user_id,
                "owner user_id",
                MAX_ACTOR_ID_LENGTH,
            ),
            user_name=cls._required_text(
                owner.user_name,
                "owner user_name",
                MAX_ACTOR_NAME_LENGTH,
            ),
        )

    @staticmethod
    def _required_text(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            raise ValidationError(f"{field} must not be empty")
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized

    @staticmethod
    def _text_allow_empty(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized

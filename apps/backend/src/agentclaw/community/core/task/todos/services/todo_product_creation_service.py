"""Create product Todos through either a single Bot or a Bot team."""

from __future__ import annotations

import asyncio

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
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
from agentclaw.community.core.task.todos.source_models import (
    TodoSourceInput,
    normalize_todo_source_input,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoParticipantBindingInput,
)
from agentclaw.community.core.task.todos.template_creation_protocol import (
    TodoTemplateCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.todo_import_models import (
    MAX_IMPORT_DETAIL_LENGTH,
    TodoImportAction,
    TodoImportAuditInput,
    TodoImportOutcome,
    TodoImportSnapshot,
    TodoImportTriggerContext,
    map_todo_import_snapshot,
)

_MAX_BOT_TEAM_ID_LENGTH = 64
_MAX_BOT_TEAM_REVISION_ID_LENGTH = 64
_OWNER_BINDING_KEY = "todo_owner"


def _import_failure_detail(exc: Exception) -> str:
    detail = f"{type(exc).__name__}: {exc}"
    return detail[:MAX_IMPORT_DETAIL_LENGTH].rstrip()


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
        space_access: SpaceAccessServiceProtocol,
    ) -> None:
        self._todos = todos
        self._bot_teams = bot_teams
        self._template_creation = template_creation
        self._product_profiles = product_profiles
        self._repository = repository
        self._space_access = space_access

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
        env: str | None = None,
    ) -> TodoRecord:
        return self._create_todo(
            space_id=space_id,
            actor_id=actor_id,
            title=title,
            description=description,
            executor=executor,
            owner=owner,
            source=source,
            env=env,
        )

    def import_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        title: str,
        description: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        source: TodoSourceInput,
        trigger: TodoImportTriggerContext,
        env: str | None = None,
    ) -> TodoImportOutcome:
        """Create or refresh one Dima Todo through the only import path."""

        if not isinstance(source, TodoSourceInput) or source.source_type != "dima":
            raise ValidationError("source must be a Dima source")
        if not isinstance(trigger, TodoImportTriggerContext):
            raise ValidationError("trigger must be a TodoImportTriggerContext")
        self._space_access.require_space_member(space_id=space_id, user_id=actor_id)
        try:
            source = normalize_todo_source_input(source)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        mapped = map_todo_import_snapshot(
            TodoImportSnapshot(
                title=title,
                description=description,
                source=source,
            ),
            fallback_owner=self._owner(owner),
        )
        mapped_owner = self._owner(mapped.owner)
        normalized_title = self._required_text(
            mapped.title,
            "title",
            MAX_TITLE_LENGTH,
        )
        normalized_description = self._text_allow_empty(
            mapped.description,
            "description",
            MAX_DESCRIPTION_LENGTH,
        )
        existing_todo_id = self._repository.get_source_binding_todo_id(
            space_id=space_id,
            source_type=source.source_type,
            source_item_id=source.item_id,
        )
        if existing_todo_id is not None:
            return self._refresh_existing_import(
                space_id=space_id,
                actor_id=actor_id,
                env=env,
                todo_id=existing_todo_id,
                title=normalized_title,
                description=normalized_description,
                owner=mapped_owner,
                source=source,
                trigger=trigger,
            )
        audit = TodoImportAuditInput(
            trigger=trigger,
            action=TodoImportAction.CREATED,
            detail="created",
        )
        try:
            todo = self._create_todo(
                space_id=space_id,
                actor_id=actor_id,
                title=normalized_title,
                description=normalized_description,
                executor=executor,
                owner=mapped_owner,
                source=source,
                env=env,
                import_audit=audit,
            )
            todo = self._project_import_todo(
                todo=todo,
                actor_id=actor_id,
                env=env,
            )
        except TodoSourceAlreadyImportedError as exc:
            return self._refresh_existing_import(
                space_id=space_id,
                actor_id=actor_id,
                env=env,
                todo_id=exc.existing_todo_id,
                title=normalized_title,
                description=normalized_description,
                owner=mapped_owner,
                source=source,
                trigger=trigger,
            )
        return TodoImportOutcome(
            todo=todo,
            action=TodoImportAction.CREATED,
        )

    def _refresh_existing_import(
        self,
        *,
        space_id: int,
        actor_id: str,
        env: str | None,
        todo_id: str,
        title: str,
        description: str,
        owner: TodoOwnerInput,
        source: TodoSourceInput,
        trigger: TodoImportTriggerContext,
    ) -> TodoImportOutcome:
        outcome = self._repository.update_imported_todo(
            space_id=space_id,
            todo_id=todo_id,
            title=title,
            description=description,
            owner_user_id=owner.user_id,
            owner_user_name=owner.user_name,
            source=source,
            import_audit=TodoImportAuditInput(
                trigger=trigger,
                action=TodoImportAction.UPDATED,
            ),
        )
        return TodoImportOutcome(
            todo=self._project_import_todo(
                todo=outcome.todo,
                actor_id=actor_id,
                env=env,
            ),
            action=outcome.action,
        )

    def _project_import_todo(
        self,
        *,
        todo: TodoRecord,
        actor_id: str,
        env: str | None,
    ) -> TodoRecord:
        try:
            return self._todos.get_todo(
                todo_id=todo.todo_id,
                actor_id=actor_id,
                env=env,
            )
        except Exception:
            return todo

    def _create_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        title: str,
        description: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        source: TodoSourceInput | None = None,
        env: str | None = None,
        import_audit: TodoImportAuditInput | None = None,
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
            create_args: dict[str, object] = {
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
                create_args["import_audit"] = import_audit
            return self._todos.create_todo(
                **create_args,  # type: ignore[arg-type]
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
            **template_args,  # type: ignore[arg-type]
        )

    async def import_dima_todos(
        self,
        *,
        space_id: int,
        actor_id: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        items: tuple[TodoDimaImportItem, ...],
        env: str | None = None,
    ) -> tuple[TodoDimaImportResult, ...]:
        normalized_items = self._dima_import_items(items)
        # Authorize the batch once before any per-item failure audit can run.
        # Otherwise a non-member could reach _import_one_dima_item and pollute
        # ac_todo_import_audit through the best-effort failure path.
        self._space_access.require_space_member(
            space_id=space_id,
            user_id=actor_id,
            env=env,
        )
        results: list[TodoDimaImportResult] = []
        for item in normalized_items:
            results.append(
                await self._import_one_dima_item(
                    space_id=space_id,
                    actor_id=actor_id,
                    executor=executor,
                    owner=owner,
                    item=item,
                    env=env,
                )
            )
        return tuple(results)

    async def _import_one_dima_item(
        self,
        *,
        space_id: int,
        actor_id: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        item: TodoDimaImportItem,
        env: str | None,
    ) -> TodoDimaImportResult:
        status = TodoDimaImportStatus.IMPORTED
        todo_id: str | None = None
        trigger = TodoImportTriggerContext(
            trigger_type="manual",
            imported_by=actor_id,
        )
        try:
            outcome = await asyncio.to_thread(
                self.import_todo,
                space_id=space_id,
                actor_id=actor_id,
                title=item.title,
                description=item.description,
                executor=executor,
                owner=owner,
                source=item.source,
                trigger=trigger,
                env=env,
            )
            todo_id = outcome.todo.todo_id
            if outcome.action is not TodoImportAction.CREATED:
                status = TodoDimaImportStatus.DUPLICATE
        except Exception as exc:
            await asyncio.to_thread(
                self.record_import_failure,
                space_id=space_id,
                source=item.source,
                trigger=trigger,
                detail=_import_failure_detail(exc),
            )
            return TodoDimaImportResult(
                source_work_item_id=item.source.item_id,
                status=TodoDimaImportStatus.FAILED,
                todo_id=None,
                product_runtime_status=TodoProductColletStatus.RETRYABLE_FAILURE,
                error_code="dima_import_failed",
                retryable=True,
            )

        if todo_id is None:
            return TodoDimaImportResult(
                source_work_item_id=item.source.item_id,
                status=TodoDimaImportStatus.FAILED,
                todo_id=None,
                product_runtime_status=TodoProductColletStatus.INVALID_BINDING,
                error_code="todo_id_missing",
                retryable=True,
            )
        return TodoDimaImportResult(
            source_work_item_id=item.source.item_id,
            status=status,
            todo_id=todo_id,
            product_runtime_status=TodoProductColletStatus.NOT_APPLICABLE,
        )

    def record_import_failure(
        self,
        *,
        space_id: int,
        source: TodoSourceInput,
        trigger: TodoImportTriggerContext,
        detail: str,
    ) -> None:
        try:
            self._repository.record_import_failure(
                space_id=space_id,
                source=source,
                import_audit=TodoImportAuditInput(
                    trigger=trigger,
                    action=TodoImportAction.FAILED,
                    detail=detail,
                ),
            )
        except Exception:
            pass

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

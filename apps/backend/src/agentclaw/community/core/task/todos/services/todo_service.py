"""Product policy and authorization orchestration for Todo workbench actions."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Iterable
from urllib.parse import urlsplit

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.models import SpaceRecord
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.bot_scope import (
    require_todo_bot_owner_id,
    resolve_todo_bot,
    todo_bot_name,
)
from agentclaw.community.core.task.todos.errors import (
    TodoNotFoundError,
    TodoStateConflictError,
)
from agentclaw.community.core.task.todos.execution_protocol import (
    TodoExecutionServiceProtocol,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_ACTOR_NAME_LENGTH,
    MAX_ACCEPTANCE_ID_LENGTH,
    MAX_ACCEPTANCE_TARGETS,
    MAX_ARTIFACT_ID_LENGTH,
    MAX_BOT_ID_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_EVENT_ID_LENGTH,
    MAX_INTERACTION_MENTIONS,
    MAX_MESSAGE_LENGTH,
    MAX_TITLE_LENGTH,
    MAX_TODO_ID_LENGTH,
    AcceptanceVerdict,
    TodoAcceptanceTarget,
    TodoAcceptanceTargetKind,
    TodoArtifactRecord as TodoEventArtifactRecord,
    TodoEventRecord,
    TodoInteractionMention,
    TodoInteractionMentionActorType,
    TodoPage,
    TodoRecord,
    TodoSourceType,
    TodoStatus,
)
from agentclaw.community.core.task.todos.product_creation_models import TodoOwnerInput
from agentclaw.community.core.task.todos.stage_models import (
    TodoParticipantBinding,
    TodoStageRecord,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.source_models import (
    MAX_TODO_SOURCE_CONTAINER_ID_LENGTH,
    MAX_TODO_SOURCE_ITEM_ID_LENGTH,
    MAX_TODO_SOURCE_OWNER_ID_LENGTH,
    MAX_TODO_SOURCE_OWNER_NAME_LENGTH,
    MAX_TODO_SOURCE_PRIORITY_LENGTH,
    MAX_TODO_SOURCE_STATUS_LENGTH,
    MAX_TODO_SOURCE_TIMESTAMP_LENGTH,
    MAX_TODO_SOURCE_UPDATED_AT_LENGTH,
    MAX_TODO_SOURCE_URL_LENGTH,
    TodoSourceInput,
    normalize_todo_source_metadata,
)
from agentclaw.community.core.task.todos.import_models import (
    TodoImportAuditInput,
    TodoImportAuditRecord,
    TodoImportTriggerType,
)
from agentclaw.community.core.task.todos.collaboration.protocol import (
    TodoCollaborationEvent,
    TodoCollaborationEventRequest,
    TodoCollaborationError,
    TodoCollaborationPort,
)

_HUMAN_INTERACTION_EVENT = "user_interaction.posted"
_TASK_COMPLETED_EVENT = "task.completed"
_TASK_ACCEPTED_EVENT = "task.accepted"
_TASK_REJECTED_EVENT = "task.rejected"
_ARTIFACT_REPORTED_EVENT = "artifact.reported"
_INTERACTION_EVENT_TYPES = {
    "task.created",
    _HUMAN_INTERACTION_EVENT,
    _TASK_COMPLETED_EVENT,
    _TASK_REJECTED_EVENT,
    _ARTIFACT_REPORTED_EVENT,
}
_REPLYABLE_INTERACTION_EVENT_TYPES = _INTERACTION_EVENT_TYPES - {
    _TASK_COMPLETED_EVENT,
}


class TodoService(TodoServiceProtocol):
    """Validate A-owned Todo actions while B supplies runtime events."""

    @inject
    def __init__(
        self,
        repository: TodoRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
        bot_repository: BotRepository,
        collaboration: TodoCollaborationPort,
        execution: TodoExecutionServiceProtocol,
    ) -> None:
        self._repository = repository
        self._space_access = space_access
        self._bot_repository = bot_repository
        self._collaboration = collaboration
        self._execution = execution

    def list_todos(
        self,
        *,
        space_id: int,
        actor_id: str,
        keyword: str | None,
        status: TodoStatus | str | None,
        page: int,
        page_size: int,
        bot_id: str | None = None,
        template_id: str | None = None,
        env: str | None = None,
    ) -> TodoPage:
        normalized_space_id = self._space_id(space_id)
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        normalized_status = self._status(status)
        self._pagination(page, page_size)
        self._space_access.require_space_member(
            space_id=normalized_space_id,
            user_id=normalized_actor_id,
            env=env,
        )
        result = self._repository.list_todos(
            space_id=normalized_space_id,
            keyword=self._search_text(keyword),
            status=normalized_status,
            bot_id=self._optional_text(bot_id, "bot_id", MAX_BOT_ID_LENGTH),
            template_id=self._optional_text(
                template_id, "template_id", MAX_BOT_ID_LENGTH
            ),
            page=page,
            page_size=page_size,
        )
        todo_ids = tuple(item.todo_id for item in result.items)
        sources = self._repository.get_source_bindings(todo_ids=todo_ids)
        completed_todo_ids = tuple(
            item.todo_id for item in result.items if item.status is TodoStatus.COMPLETED
        )
        completed_at = self._repository.get_completed_at_by_todo_ids(
            todo_ids=completed_todo_ids
        )
        return replace(
            result,
            items=tuple(
                replace(
                    item,
                    source_type="dima" if item.todo_id in sources else "manual",
                    completed_at=completed_at.get(item.todo_id),
                    source_container_id=(
                        sources[item.todo_id].container_id
                        if item.todo_id in sources
                        else None
                    ),
                    source_status=(
                        sources[item.todo_id].source_status
                        if item.todo_id in sources
                        else None
                    ),
                    source_owner_id=(
                        sources[item.todo_id].source_owner_id or ""
                        if item.todo_id in sources
                        else ""
                    ),
                    source_owner_name=(
                        sources[item.todo_id].source_owner_name or ""
                        if item.todo_id in sources
                        else ""
                    ),
                    priority=(
                        sources[item.todo_id].priority
                        if item.todo_id in sources
                        else None
                    ),
                    import_trigger_type=(
                        sources[item.todo_id].last_trigger_type
                        if item.todo_id in sources
                        else None
                    ),
                    imported_by=(
                        sources[item.todo_id].last_imported_by or ""
                        if item.todo_id in sources
                        else ""
                    ),
                )
                for item in result.items
            ),
        )

    def get_todo(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> TodoRecord:
        todo, _normalized_actor_id = self._load_todo(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        return self._project_todo(todo)

    def list_import_audits(
        self,
        *,
        actor_id: str,
        space_id: int | None = None,
        todo_id: str | None = None,
        source_item_id: str | None = None,
        trigger_type: TodoImportTriggerType | str | None = None,
        imported_by: str | None = None,
        trace_id: str | None = None,
        limit: int = 100,
        env: str | None = None,
    ) -> tuple[TodoImportAuditRecord, ...]:
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        normalized_todo_id = self._optional_text(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        if normalized_todo_id is not None:
            todo, _actor, space = self._load_todo_with_space(
                todo_id=normalized_todo_id,
                actor_id=normalized_actor_id,
                env=env,
            )
            if space_id is not None and self._space_id(space_id) != todo.space_id:
                raise ValidationError("todo_id does not belong to the requested space")
            normalized_space_id: int | None = todo.space_id
        else:
            if space_id is None:
                raise ValidationError(
                    "space_id or todo_id is required to list import audits"
                )
            normalized_space_id = self._space_id(space_id)
            self._space_access.require_space_member(
                space_id=normalized_space_id,
                user_id=normalized_actor_id,
                env=env,
            )
        normalized_trigger = None
        if trigger_type is not None:
            try:
                normalized_trigger = TodoImportTriggerType(trigger_type)
            except ValueError as exc:
                raise ValidationError("trigger_type is invalid") from exc
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= 500
        ):
            raise ValidationError("limit must be between 1 and 500")
        return self._repository.list_import_audits(
            space_id=normalized_space_id,
            todo_id=normalized_todo_id,
            source_item_id=self._optional_text(
                source_item_id, "source_item_id", MAX_TODO_SOURCE_ITEM_ID_LENGTH
            ),
            trigger_type=normalized_trigger,
            imported_by=self._optional_text(
                imported_by, "imported_by", MAX_ACTOR_ID_LENGTH
            ),
            trace_id=self._optional_text(trace_id, "trace_id", 128),
            limit=limit,
        )

    def create_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        title: str,
        description: str,
        bot_id: str,
        owner: TodoOwnerInput | None = None,
        source: TodoSourceInput | None = None,
        import_audit: TodoImportAuditInput | None = None,
        env: str | None = None,
    ) -> TodoRecord:
        normalized_space_id = self._space_id(space_id)
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        normalized_title = self._required_text(title, "title", MAX_TITLE_LENGTH)
        normalized_description = self._text_allow_empty(
            description, "description", MAX_DESCRIPTION_LENGTH
        )
        normalized_bot_id = self._required_text(bot_id, "bot_id", MAX_BOT_ID_LENGTH)
        normalized_owner = self._owner(owner)
        normalized_source = self._source(source)
        space, _member = self._space_access.require_space_member(
            space_id=normalized_space_id,
            user_id=normalized_actor_id,
            env=env,
        )
        bot = resolve_todo_bot(
            bot_repository=self._bot_repository,
            space=space,
            actor_id=normalized_actor_id,
            bot_id=normalized_bot_id,
        )
        require_todo_bot_owner_id(bot)
        create_args: dict[str, Any] = {
            "space_id": normalized_space_id,
            "title": normalized_title,
            "description": normalized_description,
            "bot_id": normalized_bot_id,
            "bot_name": todo_bot_name(bot, normalized_bot_id),
            "created_by": normalized_actor_id,
        }
        if normalized_owner is not None:
            create_args["participant_bindings"] = (
                TodoParticipantBinding(
                    key="todo_owner",
                    label="待办负责人",
                    subject_type="human",
                    subject_id=normalized_owner.user_id,
                    subject_name=normalized_owner.user_name,
                ),
            )
        if normalized_source is not None:
            create_args["source"] = normalized_source
        if import_audit is not None:
            create_args["import_audit"] = import_audit
        return self._project_todo(self._repository.create_todo(**create_args))

    def _project_todo(self, todo: TodoRecord) -> TodoRecord:
        """Add display facts from the owning source and stage records."""

        source = self._repository.get_source_binding(todo_id=todo.todo_id)
        source_type: TodoSourceType = "dima" if source is not None else "manual"
        completed_at = None
        if todo.status is TodoStatus.COMPLETED:
            stage_times = tuple(
                stage.completed_at
                for stage in self._repository.list_stages(todo_id=todo.todo_id)
                if stage.completed_at is not None
            )
            if stage_times:
                completed_at = max(stage_times)
        return replace(
            todo,
            source_type=source_type,
            completed_at=completed_at,
            source_container_id=(source.container_id if source is not None else None),
            source_status=(source.source_status if source is not None else None),
            source_owner_id=(
                (source.source_owner_id or "") if source is not None else ""
            ),
            source_owner_name=(
                (source.source_owner_name or "") if source is not None else ""
            ),
            priority=(source.priority if source is not None else None),
            import_trigger_type=(
                source.last_trigger_type if source is not None else None
            ),
            imported_by=(source.last_imported_by or "" if source is not None else ""),
        )

    async def start_todo(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> TodoRecord:
        todo, _normalized_actor_id = self._load_todo(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        if todo.status is not TodoStatus.PENDING:
            raise TodoStateConflictError("Only pending Todos can run")
        return await self._execution.dispatch_pending(
            todo_id=todo.todo_id,
            env=env,
        )

    def list_stages(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> tuple[TodoStageRecord, ...]:
        todo, _normalized_actor_id = self._load_todo(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        return self._repository.list_stages(todo_id=todo.todo_id)

    def list_events(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> tuple[TodoEventRecord, ...]:
        todo, normalized_actor_id = self._load_todo(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        if not todo.collab_context_id:
            return ()
        context = self._collaboration.get_context(
            collab_context_id=todo.collab_context_id,
            actor_id=normalized_actor_id,
        )
        return self._to_event_records(context.events)

    def list_interactions(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> tuple[TodoEventRecord, ...]:
        todo, normalized_actor_id = self._load_todo(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        if not todo.collab_context_id:
            return ()
        context = self._collaboration.get_context(
            collab_context_id=todo.collab_context_id,
            actor_id=normalized_actor_id,
        )
        return tuple(
            event
            for event in self._to_event_records(context.events)
            if event.event_type in _INTERACTION_EVENT_TYPES
        )

    async def create_interaction(
        self,
        *,
        todo_id: str,
        actor_id: str,
        author_name: str | None,
        message: str,
        reply_to_event_id: str | None = None,
        mentions: tuple[TodoInteractionMention, ...] = (),
        env: str | None = None,
    ) -> TodoEventRecord:
        todo, normalized_actor_id, space = self._load_todo_with_space(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        normalized_author_name = self._optional_text(
            author_name, "author_name", MAX_ACTOR_NAME_LENGTH
        )
        normalized_message = self._required_text(message, "message", MAX_MESSAGE_LENGTH)
        normalized_reply_to_event_id = self._optional_text(
            reply_to_event_id, "reply_to_event_id", MAX_EVENT_ID_LENGTH
        )
        normalized_mentions = self._interaction_mentions(mentions)
        if todo.status is not TodoStatus.PENDING_ACCEPTANCE:
            raise TodoStateConflictError("Interactions require pending acceptance")
        context_id = self._require_context(todo)
        context = self._collaboration.get_context(
            collab_context_id=context_id,
            actor_id=normalized_actor_id,
        )
        self._validate_interaction_reply(
            context.events,
            reply_to_event_id=normalized_reply_to_event_id,
        )
        for mention in normalized_mentions:
            resolve_todo_bot(
                bot_repository=self._bot_repository,
                space=space,
                actor_id=normalized_actor_id,
                bot_id=mention.actor_id,
            )

        # Claim the interaction synchronously before delivering it to B. This
        # closes the product-state window where a persisted Human event can
        # still be followed by another create-interaction request.
        self._repository.transition_status(
            todo_id=todo.todo_id,
            expected_status=TodoStatus.PENDING_ACCEPTANCE,
            new_status=TodoStatus.IN_PROGRESS,
        )
        payload: dict[str, Any] = {"content": normalized_message}
        if normalized_author_name is not None:
            payload["author_name"] = normalized_author_name
        if normalized_reply_to_event_id is not None:
            payload["reply_to_event_id"] = normalized_reply_to_event_id
        if normalized_mentions:
            payload["mentions"] = [
                {
                    "actor_type": mention.actor_type.value,
                    "actor_id": mention.actor_id,
                }
                for mention in normalized_mentions
            ]
        event = self._collaboration.append_event(
            collab_context_id=context_id,
            request=TodoCollaborationEventRequest(
                expected_version=context.context_version,
                event_kind=_HUMAN_INTERACTION_EVENT,
                primitive_type="Message",
                actor_id=normalized_actor_id,
                actor_type="human",
                parent_event=context.current_event_id,
                visibility="workspace",
                payload=payload,
            ),
        )
        # A claimed interaction is durable work for the scheduler. Returning
        # before executor delivery is intentional and is required by contract.
        return self._to_event_record(event)

    def submit_acceptance(
        self,
        *,
        todo_id: str,
        actor_id: str,
        verdict: AcceptanceVerdict | str,
        decision_id: str,
        message: str | None,
        targets: tuple[TodoAcceptanceTarget, ...] = (),
        env: str | None = None,
    ) -> TodoRecord:
        todo, normalized_actor_id = self._load_todo(
            todo_id=todo_id, actor_id=actor_id, env=env
        )
        normalized_verdict = self._verdict(verdict)
        normalized_decision_id = self._required_text(
            decision_id,
            "decision_id",
            MAX_ACCEPTANCE_ID_LENGTH,
        )
        normalized_message = self._acceptance_message(
            verdict=normalized_verdict,
            message=message,
        )
        normalized_targets = self._acceptance_targets(
            verdict=normalized_verdict,
            targets=targets,
        )
        context_id = self._require_context(todo)
        context = self._collaboration.get_context(
            collab_context_id=context_id,
            actor_id=normalized_actor_id,
        )
        decision_events = context.events
        decision_event = self._find_decision_event(
            decision_events,
            decision_id=normalized_decision_id,
        )
        if decision_event is None:
            if todo.status is not TodoStatus.PENDING_ACCEPTANCE:
                raise TodoStateConflictError("Todo is not pending acceptance")
            if self._find_current_acceptance_decision(decision_events) is not None:
                raise TodoStateConflictError(
                    "acceptance round already has a different decision"
                )
            event_type = (
                _TASK_ACCEPTED_EVENT
                if normalized_verdict is AcceptanceVerdict.APPROVED
                else _TASK_REJECTED_EVENT
            )
            payload: dict[str, Any] = {
                "decision_id": normalized_decision_id,
                "todo_id": todo.todo_id,
                "verdict": normalized_verdict.value,
                "content": normalized_message,
                "author_id": normalized_actor_id,
                "targets": self._target_payloads(normalized_targets),
            }
            try:
                decision_event = self._collaboration.append_event(
                    collab_context_id=context_id,
                    request=TodoCollaborationEventRequest(
                        expected_version=context.context_version,
                        event_kind=event_type,
                        primitive_type="Task",
                        actor_id=normalized_actor_id,
                        actor_type="human",
                        parent_event=context.current_event_id,
                        visibility="workspace",
                        payload=payload,
                    ),
                )
                decision_events = (*decision_events, decision_event)
            except TodoCollaborationError:
                context = self._collaboration.get_context(
                    collab_context_id=context_id,
                    actor_id=normalized_actor_id,
                )
                decision_events = context.events
                decision_event = self._find_decision_event(
                    decision_events,
                    decision_id=normalized_decision_id,
                )
                if decision_event is None:
                    if (
                        self._find_current_acceptance_decision(decision_events)
                        is not None
                    ):
                        raise TodoStateConflictError(
                            "acceptance round already has a different decision"
                        )
                    raise

        self._validate_decision_event(
            decision_event,
            todo_id=todo.todo_id,
            actor_id=normalized_actor_id,
            verdict=normalized_verdict,
            message=normalized_message,
            targets=normalized_targets,
        )
        if (
            todo.status is TodoStatus.PENDING_ACCEPTANCE
            and not self._is_current_acceptance_decision(
                decision_events,
                decision_event=decision_event,
            )
        ):
            raise TodoStateConflictError(
                "decision_id belongs to an earlier acceptance round"
            )
        return self._repository.record_acceptance(
            todo_id=todo.todo_id,
            acceptance_id=normalized_decision_id,
            verdict=normalized_verdict,
            message=normalized_message,
            author_id=normalized_actor_id,
        )

    def _load_todo(
        self, *, todo_id: str, actor_id: str, env: str | None
    ) -> tuple[TodoRecord, str]:
        todo, normalized_actor_id, _space = self._load_todo_with_space(
            todo_id=todo_id,
            actor_id=actor_id,
            env=env,
        )
        return todo, normalized_actor_id

    def _load_todo_with_space(
        self, *, todo_id: str, actor_id: str, env: str | None
    ) -> tuple[TodoRecord, str, SpaceRecord]:
        normalized_todo_id = self._required_text(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        todo = self._repository.get_todo(todo_id=normalized_todo_id)
        space = self._require_todo_space_member(todo, normalized_actor_id, env)
        return todo, normalized_actor_id, space

    def _require_context(self, todo: TodoRecord) -> str:
        if not todo.collab_context_id:
            raise TodoNotFoundError("Todo collaboration Context is missing")
        return todo.collab_context_id

    def _to_event_records(
        self, events: Iterable[TodoCollaborationEvent]
    ) -> tuple[TodoEventRecord, ...]:
        return tuple(self._to_event_record(event) for event in events)

    @staticmethod
    def _to_event_record(event: TodoCollaborationEvent) -> TodoEventRecord:
        return TodoEventRecord(
            event_id=event.event_id,
            event_seq=event.event_seq,
            event_type=event.event_type,
            actor_id=event.actor_id,
            actor_type=event.actor_type,
            content=event.content,
            execution_id=event.execution_id,
            context_version=event.context_version,
            status=event.status,
            artifacts=tuple(
                TodoEventArtifactRecord(
                    artifact_id=artifact.artifact_id or None,
                    name=artifact.name,
                    url=artifact.url,
                )
                for artifact in event.artifacts
            ),
            created_at=event.created_at,
            payload=dict(event.payload),
        )

    @classmethod
    def _interaction_mentions(
        cls,
        mentions: tuple[TodoInteractionMention, ...],
    ) -> tuple[TodoInteractionMention, ...]:
        if not isinstance(mentions, tuple):
            raise ValidationError("mentions must be a tuple")
        if len(mentions) > MAX_INTERACTION_MENTIONS:
            raise ValidationError("mentions exceeds the maximum count")

        normalized: list[TodoInteractionMention] = []
        seen: set[tuple[TodoInteractionMentionActorType, str]] = set()
        for mention in mentions:
            if not isinstance(mention, TodoInteractionMention):
                raise ValidationError("mentions contains an invalid mention")
            try:
                actor_type = TodoInteractionMentionActorType(mention.actor_type)
            except (TypeError, ValueError) as exc:
                raise ValidationError("mention actor_type is invalid") from exc
            actor_id = cls._required_text(
                mention.actor_id,
                "mention actor_id",
                MAX_BOT_ID_LENGTH,
            )
            key = (actor_type, actor_id)
            if key in seen:
                raise ValidationError("mentions must be unique")
            seen.add(key)
            normalized.append(
                TodoInteractionMention(actor_type=actor_type, actor_id=actor_id)
            )
        return tuple(normalized)

    @staticmethod
    def _validate_interaction_reply(
        events: Iterable[TodoCollaborationEvent],
        *,
        reply_to_event_id: str | None,
    ) -> None:
        if reply_to_event_id is None:
            return
        if not any(
            event.event_id == reply_to_event_id
            and event.event_type in _REPLYABLE_INTERACTION_EVENT_TYPES
            for event in events
        ):
            raise ValidationError(
                "reply_to_event_id is not a visible interaction event"
            )

    @classmethod
    def _acceptance_message(
        cls,
        *,
        verdict: AcceptanceVerdict,
        message: str | None,
    ) -> str:
        if verdict is AcceptanceVerdict.REJECTED:
            return cls._required_text(message, "message", MAX_MESSAGE_LENGTH)
        if message is None:
            return ""
        return cls._text_allow_empty(message, "message", MAX_MESSAGE_LENGTH)

    @classmethod
    def _acceptance_targets(
        cls,
        *,
        verdict: AcceptanceVerdict,
        targets: tuple[TodoAcceptanceTarget, ...],
    ) -> tuple[TodoAcceptanceTarget, ...]:
        if not isinstance(targets, tuple):
            raise ValidationError("targets must be a tuple")
        if len(targets) > MAX_ACCEPTANCE_TARGETS:
            raise ValidationError("targets exceeds the maximum count")
        if verdict is AcceptanceVerdict.APPROVED and targets:
            raise ValidationError("approved acceptance must not contain targets")
        if verdict is AcceptanceVerdict.REJECTED and not targets:
            raise ValidationError("rejected acceptance requires at least one target")

        normalized: list[TodoAcceptanceTarget] = []
        seen: set[tuple[TodoAcceptanceTargetKind, str]] = set()
        for target in targets:
            if not isinstance(target, TodoAcceptanceTarget):
                raise ValidationError("targets contains an invalid target")
            try:
                kind = TodoAcceptanceTargetKind(target.kind)
            except ValueError as exc:
                raise ValidationError("target kind is invalid") from exc
            max_length = (
                MAX_EVENT_ID_LENGTH
                if kind is TodoAcceptanceTargetKind.EVENT
                else MAX_ARTIFACT_ID_LENGTH
            )
            target_id = cls._required_text(target.target_id, "target id", max_length)
            if (
                isinstance(target.floor, bool)
                or not isinstance(target.floor, int)
                or target.floor < 1
            ):
                raise ValidationError("target floor must be a positive integer")
            key = (kind, target_id)
            if key in seen:
                raise ValidationError("targets must be unique")
            seen.add(key)
            normalized.append(
                TodoAcceptanceTarget(
                    kind=kind,
                    target_id=target_id,
                    floor=target.floor,
                )
            )
        return tuple(normalized)

    @staticmethod
    def _target_payloads(
        targets: tuple[TodoAcceptanceTarget, ...],
    ) -> list[dict[str, object]]:
        return [
            {
                "kind": target.kind.value,
                "id": target.target_id,
                "floor": target.floor,
            }
            for target in targets
        ]

    @staticmethod
    def _find_decision_event(
        events: Iterable[TodoCollaborationEvent],
        *,
        decision_id: str,
    ) -> TodoCollaborationEvent | None:
        for event in reversed(tuple(events)):
            if event.payload.get("decision_id") == decision_id:
                return event
        return None

    @staticmethod
    def _find_current_acceptance_decision(
        events: Iterable[TodoCollaborationEvent],
    ) -> TodoCollaborationEvent | None:
        for event in reversed(tuple(events)):
            if event.event_type == _TASK_COMPLETED_EVENT:
                return None
            if event.event_type in {_TASK_ACCEPTED_EVENT, _TASK_REJECTED_EVENT}:
                return event
        return None

    @classmethod
    def _is_current_acceptance_decision(
        cls,
        events: Iterable[TodoCollaborationEvent],
        *,
        decision_event: TodoCollaborationEvent,
    ) -> bool:
        current = cls._find_current_acceptance_decision(events)
        return current is not None and current.event_id == decision_event.event_id

    @classmethod
    def _validate_decision_event(
        cls,
        event: TodoCollaborationEvent,
        *,
        todo_id: str,
        actor_id: str,
        verdict: AcceptanceVerdict,
        message: str,
        targets: tuple[TodoAcceptanceTarget, ...],
    ) -> None:
        expected_type = (
            _TASK_ACCEPTED_EVENT
            if verdict is AcceptanceVerdict.APPROVED
            else _TASK_REJECTED_EVENT
        )
        payload = event.payload
        if (
            event.event_type != expected_type
            or event.actor_id != actor_id
            or event.actor_type != "human"
            or payload.get("todo_id") != todo_id
            or payload.get("verdict") != verdict.value
            or payload.get("content") != message
            or payload.get("author_id") != actor_id
            or payload.get("targets") != cls._target_payloads(targets)
        ):
            raise TodoStateConflictError(
                "decision_id already belongs to a different acceptance decision"
            )

    def _require_todo_space_member(
        self, todo: TodoRecord, actor_id: str, env: str | None
    ) -> SpaceRecord:
        space, _member = self._space_access.require_space_member(
            space_id=todo.space_id,
            user_id=actor_id,
            env=env,
        )
        return space

    @staticmethod
    def _space_id(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValidationError("space_id must be a positive integer")
        return value

    @staticmethod
    def _pagination(page: int, page_size: int) -> None:
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationError("page must be at least 1")
        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or page_size < 1
            or page_size > 100
        ):
            raise ValidationError("page_size must be between 1 and 100")

    @classmethod
    def _status(cls, value: TodoStatus | str | None) -> TodoStatus | None:
        if value is None:
            return None
        if isinstance(value, TodoStatus):
            return value
        if not isinstance(value, str):
            raise ValidationError("status must be a string")
        normalized = value.strip()
        legacy = {
            "pending": TodoStatus.NOT_STARTED,
            "pending_acceptance": TodoStatus.PENDING_ACTION,
        }
        if normalized in legacy:
            return legacy[normalized]
        try:
            return TodoStatus(normalized)
        except ValueError as exc:
            raise ValidationError("status is invalid") from exc

    @classmethod
    def _verdict(cls, value: AcceptanceVerdict | str) -> AcceptanceVerdict:
        if isinstance(value, AcceptanceVerdict):
            return value
        if not isinstance(value, str):
            raise ValidationError("verdict must be a string")
        try:
            return AcceptanceVerdict(value.strip())
        except ValueError as exc:
            raise ValidationError("verdict is invalid") from exc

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

    @classmethod
    def _optional_text(cls, value: object, field: str, max_length: int) -> str | None:
        if value is None:
            return None
        return cls._required_text(value, field, max_length)

    @staticmethod
    def _text_allow_empty(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized

    @classmethod
    def _owner(cls, value: TodoOwnerInput | None) -> TodoOwnerInput | None:
        if value is None:
            return None
        if not isinstance(value, TodoOwnerInput):
            raise ValidationError("owner must be a TodoOwnerInput")
        return TodoOwnerInput(
            user_id=cls._required_text(
                value.user_id,
                "owner user_id",
                MAX_ACTOR_ID_LENGTH,
            ),
            user_name=cls._required_text(
                value.user_name,
                "owner user_name",
                MAX_ACTOR_NAME_LENGTH,
            ),
        )

    @staticmethod
    def _search_text(value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValidationError("keyword must be a string")
        keyword = value.strip()
        return keyword or None

    @classmethod
    def _source(cls, value: TodoSourceInput | None) -> TodoSourceInput | None:
        if value is None:
            return None
        if not isinstance(value, TodoSourceInput):
            raise ValidationError("source must be a TodoSourceInput")
        if value.source_type != "dima":
            raise ValidationError("source type is invalid")
        url = cls._optional_text(value.url, "source url", MAX_TODO_SOURCE_URL_LENGTH)
        if url is not None:
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValidationError("source url is invalid")
        updated_at = cls._optional_text(
            value.updated_at,
            "source updated_at",
            MAX_TODO_SOURCE_UPDATED_AT_LENGTH,
        )
        if updated_at is not None:
            try:
                datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValidationError("source updated_at is invalid") from exc
        source_owner_id = cls._optional_text(
            value.source_owner_id,
            "source owner id",
            MAX_TODO_SOURCE_OWNER_ID_LENGTH,
        )
        source_owner_name = cls._optional_text(
            value.source_owner_name,
            "source owner name",
            MAX_TODO_SOURCE_OWNER_NAME_LENGTH,
        )
        source_status = cls._optional_text(
            value.source_status,
            "source status",
            MAX_TODO_SOURCE_STATUS_LENGTH,
        )
        priority = cls._optional_text(
            value.priority,
            "source priority",
            MAX_TODO_SOURCE_PRIORITY_LENGTH,
        )
        created_at = cls._optional_text(
            value.created_at,
            "source created_at",
            MAX_TODO_SOURCE_TIMESTAMP_LENGTH,
        )
        completed_at = cls._optional_text(
            value.completed_at,
            "source completed_at",
            MAX_TODO_SOURCE_TIMESTAMP_LENGTH,
        )
        for field_name, timestamp in (
            ("source created_at", created_at),
            ("source completed_at", completed_at),
        ):
            if timestamp is not None:
                try:
                    datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValidationError(f"{field_name} is invalid") from exc
        try:
            metadata = normalize_todo_source_metadata(value.metadata)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return TodoSourceInput(
            source_type="dima",
            container_id=cls._required_text(
                value.container_id,
                "source container_id",
                MAX_TODO_SOURCE_CONTAINER_ID_LENGTH,
            ),
            item_id=cls._required_text(
                value.item_id,
                "source item_id",
                MAX_TODO_SOURCE_ITEM_ID_LENGTH,
            ),
            url=url,
            updated_at=updated_at,
            source_owner_id=source_owner_id,
            source_owner_name=source_owner_name,
            source_status=source_status,
            priority=priority,
            created_at=created_at,
            completed_at=completed_at,
            metadata=metadata,
        )

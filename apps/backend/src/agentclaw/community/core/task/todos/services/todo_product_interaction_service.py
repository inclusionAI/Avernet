"""Send and recover Todo-owned Product Runtime interactions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todo_product_interactions import (
    TodoProductInteractionRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
    TodoProgressProjectionRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import (
    TodoNotFoundError,
    TodoProductInvalidRuntimeBindingError,
    TodoProductRuntimeNotReadyError,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_ACTOR_NAME_LENGTH,
    MAX_TODO_ID_LENGTH,
    TodoRecord,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoRuntimeKind,
    resolve_todo_runtime_kind,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    MAX_PRODUCT_INTERACTION_CLIENT_REQUEST_ID_LENGTH,
    MAX_PRODUCT_INTERACTION_ID_LENGTH,
    MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionPage,
    TodoProductInteractionSession,
    TodoProductInteractionSessionSpeaker,
    TodoProductInteractionTimeline,
    TodoProductInteractionTimelineEvent,
    TodoProductInteractionTimelineEventType,
    build_gate_failure_interaction_id,
    build_product_interaction_id,
    build_stop_request_id,
)
from agentclaw.community.core.task.todos.product_interaction_protocol import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    visible_projection_steps,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    parse_product_rollouts,
)
from agentclaw.community.core.task.todos.services.todo_automatic_replan_timeline import (
    AutomaticAdjustment,
    automatic_adjustment_events,
    automatic_adjustments,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)
from agentclaw.community.core.task.todos.stage_outcome_protocol import (
    TodoStageServiceProtocol,
)

_PRODUCT_SOURCE = "todo_product"
_STOP_MESSAGE = "请停止当前待办执行。"
_MAX_TIMELINE_TEXT_LENGTH = 200
_EXECUTION_INTERACTION_TYPES = frozenset(
    {AdjustTypeEnum.OPTIMIZE.value, AdjustTypeEnum.RE_DO.value}
)
_DELIVERY_LEASE_SECONDS = 120
_DELIVERY_ATTEMPT_TIMEOUT_SECONDS = 60
_DELIVERY_DEADLINE_SECONDS = 5 * 60
_MAX_DELIVERY_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 10
_EVENT_SORT_ORDER = {
    TodoProductInteractionTimelineEventType.TODO_STARTED: 0,
    TodoProductInteractionTimelineEventType.AUTOMATIC_ADJUSTMENT: 0,
    TodoProductInteractionTimelineEventType.STAGE_STARTED: 1,
    TodoProductInteractionTimelineEventType.PROGRESS: 2,
    TodoProductInteractionTimelineEventType.ARTIFACT: 3,
}


class TodoProductInteractionService(TodoProductInteractionServiceProtocol):
    """Keep local interaction facts authoritative at the product boundary."""

    @inject
    def __init__(
        self,
        todos: TodoServiceProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
        repository: TodoProductInteractionRepositoryProtocol,
        stages: TodoStageServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
    ) -> None:
        self._todos = todos
        self._bot_teams = bot_teams
        self._product_profiles = product_profiles
        self._repository = repository
        self._stages = stages
        self._projection = projection

    async def list_interactions(
        self,
        *,
        todo_id: str,
        actor_id: str,
        page: int = 1,
        page_size: int = 20,
    ) -> TodoProductInteractionPage:
        normalized_todo = self._required(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor = self._required(actor_id, "actor_id", MAX_ACTOR_ID_LENGTH)
        self._validate_page(page, page_size)
        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
        self._require_product_runtime(todo, normalized_actor)
        todo_stages = await asyncio.to_thread(
            self._todos.list_stages,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
        history = await asyncio.to_thread(
            self._repository.list_all_interactions,
            todo_id=normalized_todo,
        )
        items = await asyncio.to_thread(
            self._repository.list_interactions,
            todo_id=normalized_todo,
            page=page,
            page_size=page_size,
        )
        blocking = await asyncio.to_thread(
            self._repository.get_blocking_interaction,
            todo_id=normalized_todo,
        )
        timeline = await self._timeline(todo, todo_stages, normalized_actor, history)
        return TodoProductInteractionPage(
            items=items,
            can_send=blocking is None,
            blocking_interaction_id=blocking.interaction_id if blocking else None,
            timeline=timeline,
        )

    async def send_interaction(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        client_request_id: str,
        message: str,
        reply_to_interaction_id: str | None = None,
    ) -> TodoProductInteraction:
        normalized_todo = self._required(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor = self._required(actor_id, "actor_id", MAX_ACTOR_ID_LENGTH)
        normalized_actor_name = self._required(
            actor_name, "actor_name", MAX_ACTOR_NAME_LENGTH
        )
        normalized_client_request_id = self._required(
            client_request_id,
            "client_request_id",
            MAX_PRODUCT_INTERACTION_CLIENT_REQUEST_ID_LENGTH,
        )
        normalized_message = self._required(
            message,
            "message",
            MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
        )
        normalized_reply = self._optional(
            reply_to_interaction_id,
            "reply_to_interaction_id",
            MAX_PRODUCT_INTERACTION_ID_LENGTH,
        )
        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
        self._require_product_runtime(todo, normalized_actor)
        interaction_id = build_product_interaction_id()
        interaction = await asyncio.to_thread(
            self._repository.create_interaction_single_flight,
            todo_id=normalized_todo,
            interaction_id=interaction_id,
            client_request_id=normalized_client_request_id,
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id=normalized_actor,
            actor_name=normalized_actor_name,
            message=normalized_message,
            product_collet_id=self._collet_id(todo),
            reply_to_interaction_id=normalized_reply,
        )
        return interaction

    async def handle_gate_failure(
        self,
        *,
        todo_id: str,
        actor_id: str,
        stage_rollout_id: int,
        feedback: str,
    ) -> bool:
        normalized_todo = self._required(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor = self._required(actor_id, "actor_id", MAX_ACTOR_ID_LENGTH)
        normalized_feedback = self._required(
            feedback,
            "feedback",
            MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
        )
        if type(stage_rollout_id) is not int or stage_rollout_id <= 0:
            raise ValidationError("stage_rollout_id must be a positive integer")
        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
        self._require_product_runtime(todo, normalized_actor)
        interaction = await asyncio.to_thread(
            self._repository.get_or_create_system_interaction,
            todo_id=normalized_todo,
            interaction_id=build_gate_failure_interaction_id(
                normalized_todo, stage_rollout_id
            ),
            kind=TodoProductInteractionKind.GATE_FAILURE,
            actor_id="todo_assistant",
            actor_name="待办助手",
            message=normalized_feedback,
            product_collet_id=self._collet_id(todo),
        )
        if interaction.delivery_state is TodoProductInteractionDeliveryState.SUCCEEDED:
            return True
        if interaction.delivery_state is TodoProductInteractionDeliveryState.FAILED:
            return False
        completed = await self._deliver_gate_failure(
            interaction,
            normalized_actor,
            stage_rollout_id=stage_rollout_id,
        )
        return completed.delivery_state is TodoProductInteractionDeliveryState.SUCCEEDED

    async def cancel_interaction(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        interaction_id: str,
    ) -> TodoProductInteraction:
        normalized_todo = self._required(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor = self._required(actor_id, "actor_id", MAX_ACTOR_ID_LENGTH)
        normalized_actor_name = self._required(
            actor_name, "actor_name", MAX_ACTOR_NAME_LENGTH
        )
        normalized_interaction = self._required(
            interaction_id, "interaction_id", MAX_PRODUCT_INTERACTION_ID_LENGTH
        )
        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
        self._require_product_runtime(todo, normalized_actor)
        stop_id = build_stop_request_id(normalized_interaction)
        interaction = await asyncio.to_thread(
            self._repository.request_cancel_and_create_stop,
            todo_id=normalized_todo,
            interaction_id=normalized_interaction,
            stop_interaction_id=stop_id,
            actor_id=normalized_actor,
            actor_name=normalized_actor_name,
            message=_STOP_MESSAGE,
            product_collet_id=self._collet_id(todo),
        )
        return interaction

    async def _deliver(
        self,
        interaction: TodoProductInteraction,
        actor_id: str,
        *,
        stop_target: bool = False,
        now: datetime | None = None,
    ) -> TodoProductInteraction:
        now = _require_utc_now(now)
        interaction = await asyncio.to_thread(
            self._repository.begin_delivery_attempt,
            interaction_id=interaction.interaction_id,
            now=now,
            delivery_deadline_at=now
            + timedelta(seconds=_DELIVERY_DEADLINE_SECONDS),
            lease_until=now + timedelta(seconds=_DELIVERY_LEASE_SECONDS),
        )
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source=_PRODUCT_SOURCE,
        )
        try:
            with actor_context_scope(context):
                raw_rollouts = await self._product_profiles.query_collet_rollout(
                    interaction.product_collet_id,
                    True,
                )
            runtime = parse_product_rollouts(raw_rollouts)
        except Exception:
            return await self._retry(
                interaction,
                "product_runtime_unavailable",
                now=now,
            )

        interaction = await asyncio.to_thread(
            self._repository.save_rollout_fence,
            interaction_id=interaction.interaction_id,
            collet_rollout_id=runtime.current_rollout_id,
            expected_revision=runtime.revision,
        )

        try:
            with actor_context_scope(context):
                result = await self._product_profiles.interactive(
                    runtime.current_rollout_id,
                    interaction.interaction_id,
                    interaction.request_message,
                )
        except ContextCollabVersionConflict:
            return await self._fail(interaction, "stale_rollout_revision")
        except (ConnectionError, TimeoutError, asyncio.TimeoutError):
            return await self._retry(
                interaction,
                "interaction_delivery_unknown",
                now=now,
            )
        except Exception:
            return await self._retry(
                interaction,
                "product_interaction_unavailable",
                now=now,
            )

        try:
            adjust = AdjustTypeEnum(result.type)
        except (TypeError, ValueError):
            return await self._fail(interaction, "product_interaction_invalid")

        completed = await asyncio.to_thread(
            self._repository.complete_interaction,
            interaction_id=interaction.interaction_id,
            response_type=adjust.value,
            response_message=self._safe_response(result.message),
        )
        if adjust is AdjustTypeEnum.SHUTDOWN:
            if stop_target:
                await asyncio.to_thread(
                    self._repository.mark_cancelled,
                    todo_id=interaction.todo_id,
                    interaction_id=self._stop_target_id(interaction.interaction_id),
                )
            await self._cancel_todo(interaction, actor_id)
        return completed

    async def _deliver_gate_failure(
        self,
        interaction: TodoProductInteraction,
        actor_id: str,
        *,
        stage_rollout_id: int,
    ) -> TodoProductInteraction:
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_gate_failure_automation",
        )
        try:
            with actor_context_scope(context):
                raw_rollouts = await self._product_profiles.query_collet_rollout(
                    interaction.product_collet_id,
                    True,
                )
            runtime = parse_product_rollouts(raw_rollouts)
        except Exception:
            return await self._fail(interaction, "product_runtime_unavailable")

        failed_stage = next(
            (
                stage
                for stage in runtime.current.stages
                if stage.stage_rollout_id == stage_rollout_id
                and stage.status is StatusEnum.ACCEPTANCE_FAILED
            ),
            None,
        )
        if failed_stage is None:
            return await self._fail(interaction, "gate_failure_stale")

        interaction = await asyncio.to_thread(
            self._repository.save_rollout_fence,
            interaction_id=interaction.interaction_id,
            collet_rollout_id=runtime.current_rollout_id,
            expected_revision=runtime.revision,
        )
        try:
            with actor_context_scope(context):
                result = await self._product_profiles.interactive(
                    runtime.current_rollout_id,
                    interaction.interaction_id,
                    interaction.request_message,
                )
        except ContextCollabVersionConflict:
            return await self._fail(interaction, "stale_rollout_revision")
        except (ConnectionError, TimeoutError, asyncio.TimeoutError):
            return await self._retry(
                interaction,
                "interaction_delivery_unknown",
                now=datetime.now(timezone.utc),
            )
        except Exception:
            return await self._fail(interaction, "product_interaction_unavailable")

        try:
            adjust = AdjustTypeEnum(result.type)
        except (TypeError, ValueError):
            return await self._fail(interaction, "product_interaction_invalid")
        if adjust not in {AdjustTypeEnum.OPTIMIZE, AdjustTypeEnum.RE_DO}:
            return await self._fail(interaction, "gate_failure_not_replanned")

        try:
            with actor_context_scope(context):
                updated_raw = await self._product_profiles.query_collet_rollout(
                    interaction.product_collet_id,
                    True,
                )
            updated = parse_product_rollouts(updated_raw)
        except Exception:
            return await self._fail(interaction, "product_runtime_unavailable")
        if updated.current_rollout_id == runtime.current_rollout_id:
            return await self._fail(interaction, "gate_failure_rollout_not_created")

        return await asyncio.to_thread(
            self._repository.complete_interaction,
            interaction_id=interaction.interaction_id,
            response_type=adjust.value,
            response_message=self._safe_response(result.message),
        )

    async def recover_due_interactions(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | tuple[str, ...]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        due = await asyncio.to_thread(
            self._repository.list_due_interactions,
            now=now,
            limit=batch_size,
        )
        succeeded = 0
        retry_scheduled = 0
        failed = 0
        for interaction in due:
            if self._delivery_expired(interaction, now):
                result = await self._fail(
                    interaction,
                    "product_interaction_timeout",
                )
            else:
                try:
                    result = await asyncio.wait_for(
                        self._deliver(
                            interaction,
                            interaction.actor_id,
                            stop_target=(
                                interaction.kind
                                is TodoProductInteractionKind.STOP_REQUEST
                            ),
                            now=now,
                        ),
                        timeout=_DELIVERY_ATTEMPT_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    current = await asyncio.to_thread(
                        self._repository.get_interaction,
                        todo_id=interaction.todo_id,
                        interaction_id=interaction.interaction_id,
                    )
                    result = await self._retry(
                        current,
                        "interaction_delivery_unknown",
                        now=now,
                    )
            if result.delivery_state is (
                TodoProductInteractionDeliveryState.SUCCEEDED
            ):
                succeeded += 1
            elif result.delivery_state is (
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN
            ):
                retry_scheduled += 1
            elif result.delivery_state is (
                TodoProductInteractionDeliveryState.FAILED
            ):
                failed += 1
        return {
            "due": len(due),
            "succeeded": succeeded,
            "retry_scheduled": retry_scheduled,
            "failed": failed,
            "failed_interactions": (),
        }

    async def _timeline(
        self,
        todo: TodoRecord,
        todo_stages: tuple[TodoStageRecord, ...],
        actor_id: str,
        history: tuple[TodoProductInteraction, ...],
    ) -> TodoProductInteractionTimeline:
        events = list(_local_events(todo, todo_stages))
        stage_by_code = _visible_stage_by_code(todo_stages)
        error_code: str | None = None
        runtime = None
        adjustments: tuple[AutomaticAdjustment, ...] = ()
        try:
            context = ActorContext(
                actor=PrincipalRef("human", actor_id),
                source=_PRODUCT_SOURCE,
            )
            with actor_context_scope(context):
                raw_rollouts = await self._product_profiles.query_collet_rollout(
                    self._collet_id(todo),
                    True,
                )
            runtime = parse_product_rollouts(raw_rollouts)
            events = [events[0]]
            events.extend(await self._runtime_events(todo, todo_stages, runtime))
            adjustments = automatic_adjustments(history, tuple(runtime.rollouts))
            events.extend(
                automatic_adjustment_events(
                    todo.todo_id,
                    adjustments,
                    tuple(runtime.rollouts),
                    stage_by_code,
                )
            )
        except Exception:
            error_code = "product_timeline_unavailable"

        events = list(
            _with_trigger_interaction_ids(
                tuple(events),
                tuple(runtime.rollouts) if runtime is not None else (),
                history,
                frozenset(adjustment.target_rollout_id for adjustment in adjustments),
            )
        )
        events.sort(key=lambda event: _timeline_sort_key(event, stage_by_code))
        sessions = _timeline_sessions(
            todo=todo,
            interactions=history,
            events=tuple(events),
            rollouts=tuple(runtime.rollouts) if runtime is not None else (),
            automatic=adjustments,
        )
        return TodoProductInteractionTimeline(
            events=tuple(events),
            sessions=sessions,
            error_code=error_code,
        )

    async def _runtime_events(
        self,
        todo: TodoRecord,
        todo_stages: tuple[TodoStageRecord, ...],
        runtime: object,
    ) -> list[TodoProductInteractionTimelineEvent]:
        stage_by_code = _visible_stage_by_code(todo_stages)
        events: list[TodoProductInteractionTimelineEvent] = []
        for rollout in tuple(runtime.rollouts):
            for runtime_stage in rollout.stages:
                visible_stage = stage_by_code.get(runtime_stage.name)
                if visible_stage is None:
                    continue
                rows = await asyncio.to_thread(
                    self._projection.list_steps,
                    todo_id=todo.todo_id,
                    stage_rollout_id=runtime_stage.stage_rollout_id,
                )
                progress_rows = tuple(
                    row
                    for row in visible_projection_steps(rows)
                    if row.stage_code == runtime_stage.name
                )
                stage_time = _stage_occurred_at(visible_stage)
                if runtime_stage.status is not StatusEnum.CREATE:
                    events.append(
                        _stage_event(
                            todo.todo_id,
                            visible_stage,
                            rollout.rollout_id,
                            runtime_stage,
                            stage_time,
                        )
                    )
                events.extend(
                    _progress_event(
                        todo.todo_id,
                        visible_stage,
                        rollout.rollout_id,
                        row,
                    )
                    for row in progress_rows
                )
                artifact_time = _stage_completion_occurred_at(visible_stage) or (
                    progress_rows[-1].occurred_at if progress_rows else stage_time
                )
                for index, artifact in enumerate(runtime_stage.artifacts, start=1):
                    event = _artifact_event(
                        todo.todo_id,
                        runtime_stage,
                        visible_stage,
                        artifact,
                        index,
                        artifact_time,
                        rollout.rollout_id,
                    )
                    if event is not None:
                        events.append(event)
        return events

    async def _fail(
        self, interaction: TodoProductInteraction, failure_code: str
    ) -> TodoProductInteraction:
        return await asyncio.to_thread(
            self._repository.fail_interaction,
            interaction_id=interaction.interaction_id,
            failure_code=failure_code,
        )

    async def _retry(
        self,
        interaction: TodoProductInteraction,
        failure_code: str,
        *,
        now: datetime,
    ) -> TodoProductInteraction:
        if self._delivery_expired(interaction, now):
            return await self._fail(interaction, "product_interaction_timeout")
        delay = max(
            _RETRY_BACKOFF_SECONDS,
            _RETRY_BACKOFF_SECONDS << min(interaction.attempt_count, 5),
        )
        next_retry_at = now + timedelta(seconds=delay)
        deadline = _parse_interaction_datetime(
            interaction.delivery_deadline_at
        ) or (now + timedelta(seconds=_DELIVERY_DEADLINE_SECONDS))
        if next_retry_at > deadline:
            return await self._fail(interaction, "product_interaction_timeout")
        return await asyncio.to_thread(
            self._repository.schedule_retry,
            interaction_id=interaction.interaction_id,
            failure_code=failure_code,
            next_retry_at=next_retry_at,
        )

    @staticmethod
    def _delivery_expired(
        interaction: TodoProductInteraction,
        now: datetime,
    ) -> bool:
        if interaction.attempt_count >= _MAX_DELIVERY_ATTEMPTS:
            return True
        deadline = _parse_interaction_datetime(interaction.delivery_deadline_at)
        return deadline is not None and now >= deadline

    async def _cancel_todo(
        self, interaction: TodoProductInteraction, actor_id: str
    ) -> None:
        await asyncio.to_thread(
            self._stages.cancel,
            todo_id=interaction.todo_id,
            actor_id=actor_id,
            reason="Product runtime confirmed shutdown",
        )

    def _require_product_runtime(self, todo: TodoRecord, actor_id: str) -> None:
        if not todo.template_id or not todo.template_version_id:
            runtime = resolve_todo_runtime_kind(todo, product_profile_id=None)
        else:
            detail = self._bot_teams.get_bot_team(
                bot_team_id=todo.template_id,
                actor_id=actor_id,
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
                raise TodoProductInvalidRuntimeBindingError()
            runtime = resolve_todo_runtime_kind(
                todo, product_profile_id=revision.product_profile_id
            )
        if runtime is TodoRuntimeKind.PRODUCT_RUNTIME_PENDING:
            raise TodoProductRuntimeNotReadyError()
        if runtime is TodoRuntimeKind.LEGACY_CONTEXT:
            raise TodoProductInvalidRuntimeBindingError()
        if runtime is TodoRuntimeKind.INVALID_BINDING:
            raise TodoProductInvalidRuntimeBindingError()
        if todo.product_collet_id is None:
            raise TodoProductRuntimeNotReadyError()

    @staticmethod
    def _collet_id(todo: TodoRecord) -> int:
        if todo.product_collet_id is None:
            raise TodoProductRuntimeNotReadyError()
        return int(todo.product_collet_id)

    @staticmethod
    def _stop_target_id(stop_interaction_id: str) -> str:
        suffix = ":shutdown:v1"
        if stop_interaction_id.endswith(suffix):
            return stop_interaction_id[: -len(suffix)]
        raise TodoNotFoundError("invalid Product stop identity")

    @staticmethod
    def _safe_response(value: object) -> str:
        if not isinstance(value, str):
            return ""
        return value.strip()[:MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH]

    @staticmethod
    def _validate_page(page: int, page_size: int) -> None:
        if type(page) is not int or page <= 0:
            raise ValidationError("page must be a positive integer")
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValidationError("page_size must be an integer in 1..100")

    @staticmethod
    def _required(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            raise ValidationError(f"{field} must not be empty")
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized

    @staticmethod
    def _optional(value: object, field: str, max_length: int) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized


def _visible_stage_by_code(
    stages: tuple[TodoStageRecord, ...],
) -> dict[str, TodoStageRecord]:
    return {
        stage.stage_key: stage
        for stage in stages
        if not stage.stage_key.endswith("__approval")
    }


def _local_events(
    todo: TodoRecord,
    stages: tuple[TodoStageRecord, ...],
) -> tuple[TodoProductInteractionTimelineEvent, ...]:
    events = [
        TodoProductInteractionTimelineEvent(
            event_id=f"timeline_todo_{todo.todo_id}",
            todo_id=todo.todo_id,
            event_type=TodoProductInteractionTimelineEventType.TODO_STARTED,
            occurred_at=todo.created_at.isoformat(),
            title="待办开始",
            description=todo.title,
        )
    ]
    for stage in _visible_stage_by_code(stages).values():
        if stage.status is TodoStageStatus.NOT_STARTED:
            continue
        events.append(
            TodoProductInteractionTimelineEvent(
                event_id=f"timeline_stage_{stage.stage_instance_id}",
                todo_id=todo.todo_id,
                event_type=TodoProductInteractionTimelineEventType.STAGE_STARTED,
                occurred_at=_stage_occurred_at(stage),
                title="阶段开始",
                stage_code=stage.stage_key,
                stage_name=stage.stage_name,
                description=stage.purpose or None,
            )
        )
    return tuple(events)


def _progress_event(
    todo_id: str,
    stage: TodoStageRecord,
    rollout_id: int,
    row: object,
) -> TodoProductInteractionTimelineEvent:
    return TodoProductInteractionTimelineEvent(
        event_id=f"timeline_progress_{row.progress_step_id}",
        todo_id=todo_id,
        event_type=TodoProductInteractionTimelineEventType.PROGRESS,
        occurred_at=row.occurred_at,
        title=row.title,
        stage_code=row.stage_code,
        stage_name=stage.stage_name,
        description=row.detail or None,
        rollout_id=rollout_id,
    )


def _stage_event(
    todo_id: str,
    stage: TodoStageRecord,
    rollout_id: int,
    runtime_stage: object,
    occurred_at: str,
) -> TodoProductInteractionTimelineEvent:
    return TodoProductInteractionTimelineEvent(
        event_id=f"timeline_stage_{rollout_id}_{runtime_stage.stage_rollout_id}",
        todo_id=todo_id,
        event_type=TodoProductInteractionTimelineEventType.STAGE_STARTED,
        occurred_at=occurred_at,
        title="阶段开始",
        stage_code=runtime_stage.name,
        stage_name=stage.stage_name,
        description=stage.purpose or None,
        rollout_id=rollout_id,
    )


def _artifact_event(
    todo_id: str,
    runtime_stage: object,
    stage: TodoStageRecord,
    artifact: object,
    index: int,
    occurred_at: str,
    rollout_id: int,
) -> TodoProductInteractionTimelineEvent | None:
    name = _safe_text(getattr(artifact, "name", ""))
    if not name:
        return None
    kind = _safe_text(getattr(artifact, "type", "产物"))
    return TodoProductInteractionTimelineEvent(
        event_id=(
            f"timeline_artifact_{rollout_id}_{runtime_stage.stage_rollout_id}_{index}"
        ),
        todo_id=todo_id,
        event_type=TodoProductInteractionTimelineEventType.ARTIFACT,
        occurred_at=occurred_at,
        title=name,
        stage_code=runtime_stage.name,
        stage_name=stage.stage_name,
        description=kind or None,
        artifact_id=(f"todoartifact_product_{runtime_stage.stage_rollout_id}_{index}"),
        rollout_id=rollout_id,
    )


@dataclass
class _InteractionSessionDraft:
    """Internal draft while assigning product dialog interactions to cards."""

    session_id: str
    started_at: str
    actor_id: str | None
    actor_name: str | None
    interactions: list[TodoProductInteraction]
    target_rollout_id: int | None


def _interaction_sessions(
    interactions: tuple[TodoProductInteraction, ...],
) -> tuple[_InteractionSessionDraft, ...]:
    by_id = {interaction.interaction_id: interaction for interaction in interactions}
    session_by_root: dict[str, _InteractionSessionDraft] = {}

    def _root(interaction: TodoProductInteraction) -> str:
        visited: set[str] = set()
        current = interaction
        while current.target_interaction_id:
            if current.interaction_id in visited:
                return current.interaction_id
            visited.add(current.interaction_id)
            target = by_id.get(current.target_interaction_id)
            if target is None:
                return current.interaction_id
            current = target
        return current.interaction_id

    for interaction in interactions:
        if interaction.kind is TodoProductInteractionKind.GATE_FAILURE:
            continue
        root_id = _root(interaction)
        session = session_by_root.get(root_id)
        if session is None:
            session = _InteractionSessionDraft(
                session_id=f"timeline_session_{root_id}",
                started_at=interaction.created_at,
                actor_id=interaction.actor_id,
                actor_name=interaction.actor_name,
                interactions=[],
                target_rollout_id=interaction.collet_rollout_id
                if interaction.kind is TodoProductInteractionKind.HUMAN_MESSAGE
                else None,
            )
            session_by_root[root_id] = session
        session.interactions.append(interaction)

    return tuple(session_by_root.values())


def _session_event_ids(
    events: tuple[TodoProductInteractionTimelineEvent, ...],
    rollouts: tuple[object, ...],
    interaction_sessions: tuple[_InteractionSessionDraft, ...],
    automatic: tuple[AutomaticAdjustment, ...],
) -> tuple[tuple[tuple[str, ...], ...], tuple[tuple[str, ...], ...]]:
    rollout_positions = {
        rollout.rollout_id: position for position, rollout in enumerate(rollouts)
    }
    session_positions: list[int | None] = []
    for session in interaction_sessions:
        session_positions.append(
            rollout_positions.get(session.target_rollout_id)
            if session.target_rollout_id is not None
            else None
        )
    session_event_ids: list[list[str]] = [
        [] for _ in range(len(interaction_sessions) + 1)
    ]
    automatic_event_ids: list[list[str]] = [[] for _ in automatic]
    automatic_index_by_rollout = {
        adjustment.target_rollout_id: index
        for index, adjustment in enumerate(automatic)
    }
    session_index_by_interaction_id = {
        interaction.interaction_id: session_index + 1
        for session_index, session in enumerate(interaction_sessions)
        for interaction in session.interactions
    }
    for event in events:
        automatic_index = automatic_index_by_rollout.get(event.rollout_id)
        if automatic_index is not None:
            automatic_event_ids[automatic_index].append(event.event_id)
            continue
        trigger_session_index = session_index_by_interaction_id.get(
            event.trigger_interaction_id or ""
        )
        if trigger_session_index is not None:
            session_event_ids[trigger_session_index].append(event.event_id)
            continue
        position = (
            rollout_positions.get(event.rollout_id)
            if event.rollout_id is not None
            else -1
        )
        index = 0
        if position is not None:
            for session_index, boundary in enumerate(session_positions):
                if boundary is None or position <= boundary:
                    continue
                index = session_index + 1
        session_event_ids[index].append(event.event_id)
    return (
        tuple(tuple(event_ids) for event_ids in session_event_ids),
        tuple(tuple(event_ids) for event_ids in automatic_event_ids),
    )


def _with_trigger_interaction_ids(
    events: tuple[TodoProductInteractionTimelineEvent, ...],
    rollouts: tuple[object, ...],
    interactions: tuple[TodoProductInteraction, ...],
    automatic_target_rollout_ids: frozenset[int] = frozenset(),
) -> tuple[TodoProductInteractionTimelineEvent, ...]:
    rollout_positions = {
        rollout.rollout_id: position for position, rollout in enumerate(rollouts)
    }
    execution_interactions: list[tuple[int, TodoProductInteraction]] = []
    for interaction in interactions:
        if (
            interaction.kind is TodoProductInteractionKind.GATE_FAILURE
            or interaction.response is None
            or interaction.response.type not in _EXECUTION_INTERACTION_TYPES
            or interaction.collet_rollout_id is None
        ):
            continue
        rollout_position = rollout_positions.get(interaction.collet_rollout_id)
        if rollout_position is not None:
            execution_interactions.append((rollout_position, interaction))

    attributed: list[TodoProductInteractionTimelineEvent] = []
    for event in events:
        event_position = (
            rollout_positions.get(event.rollout_id)
            if event.rollout_id is not None
            else None
        )
        trigger_interaction_id: str | None = None
        if (
            event_position is not None
            and event.rollout_id not in automatic_target_rollout_ids
        ):
            for boundary_position, interaction in execution_interactions:
                if event_position > boundary_position:
                    trigger_interaction_id = interaction.interaction_id
        attributed.append(
            replace(event, trigger_interaction_id=trigger_interaction_id)
            if trigger_interaction_id is not None
            else event
        )
    return tuple(attributed)


def _timeline_sessions(
    *,
    todo: TodoRecord,
    interactions: tuple[TodoProductInteraction, ...],
    events: tuple[TodoProductInteractionTimelineEvent, ...],
    rollouts: tuple[object, ...],
    automatic: tuple[AutomaticAdjustment, ...] = (),
) -> tuple[TodoProductInteractionSession, ...]:
    interaction_sessions = _interaction_sessions(interactions)
    event_id_groups, automatic_event_id_groups = _session_event_ids(
        events, rollouts, interaction_sessions, automatic
    )
    sessions = [
        TodoProductInteractionSession(
            session_id=f"timeline_session_{todo.todo_id}_todo_assistant",
            speaker=TodoProductInteractionSessionSpeaker.TODO_ASSISTANT,
            started_at=todo.created_at.isoformat(),
            event_ids=event_id_groups[0],
        )
    ]
    history_sessions = [
        TodoProductInteractionSession(
            session_id=session.session_id,
            speaker=TodoProductInteractionSessionSpeaker.HUMAN,
            started_at=session.started_at,
            actor_id=session.actor_id,
            actor_name=session.actor_name,
            interaction_ids=tuple(
                interaction.interaction_id for interaction in session.interactions
            ),
            event_ids=event_id_groups[index + 1],
        )
        for index, session in enumerate(interaction_sessions)
    ]
    history_sessions.extend(
        TodoProductInteractionSession(
            session_id=(f"timeline_session_automatic_{adjustment.adjustment_id}"),
            speaker=TodoProductInteractionSessionSpeaker.TODO_ASSISTANT,
            started_at=adjustment.occurred_at,
            interaction_ids=(adjustment.adjustment_id,),
            event_ids=automatic_event_id_groups[index],
        )
        for index, adjustment in enumerate(automatic)
    )
    history_sessions.sort(key=lambda session: (session.started_at, session.session_id))
    sessions.extend(history_sessions)
    return tuple(sessions)


def _require_utc_now(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return value


def _parse_interaction_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timeline_sort_key(
    event: TodoProductInteractionTimelineEvent,
    stages_by_code: dict[str, TodoStageRecord],
) -> tuple[str, int, int, str]:
    stage = stages_by_code.get(event.stage_code or "")
    return (
        event.occurred_at,
        stage.stage_order if stage is not None else 0,
        _EVENT_SORT_ORDER[event.event_type],
        event.event_id,
    )


def _stage_occurred_at(stage: TodoStageRecord) -> str:
    value = stage.started_at or stage.updated_at or stage.created_at
    return value.isoformat()


def _stage_completion_occurred_at(stage: TodoStageRecord) -> str | None:
    if stage.completed_at is None:
        return None
    return stage.completed_at.isoformat()


def _safe_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:_MAX_TIMELINE_TEXT_LENGTH]

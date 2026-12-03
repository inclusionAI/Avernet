"""Send and recover Todo-owned Product Runtime interactions."""

from __future__ import annotations

import asyncio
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
    TodoProductInteractionTimeline,
    TodoProductInteractionTimelineEvent,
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
from agentclaw.community.core.task.todos.services.todo_product_interaction_timeline import (
    _artifact_event,
    _local_events,
    _progress_event,
    _stage_completion_occurred_at,
    _stage_event,
    _stage_occurred_at,
    _timeline_sessions,
    _timeline_sort_key,
    _visible_stage_by_code,
    _with_trigger_interaction_ids,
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
)
from agentclaw.community.core.task.todos.stage_outcome_protocol import (
    TodoStageServiceProtocol,
)

_PRODUCT_SOURCE = "todo_product"
_STOP_MESSAGE = "请停止当前待办执行。"
_DELIVERY_LEASE_SECONDS = 120
_DELIVERY_ATTEMPT_TIMEOUT_SECONDS = 60
_DELIVERY_DEADLINE_SECONDS = 5 * 60
_MAX_DELIVERY_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 10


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
            delivery_deadline_at=now + timedelta(seconds=_DELIVERY_DEADLINE_SECONDS),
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
            if result.delivery_state is (TodoProductInteractionDeliveryState.SUCCEEDED):
                succeeded += 1
            elif result.delivery_state is (
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN
            ):
                retry_scheduled += 1
            elif result.delivery_state is (TodoProductInteractionDeliveryState.FAILED):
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
        deadline = _parse_interaction_datetime(interaction.delivery_deadline_at) or (
            now + timedelta(seconds=_DELIVERY_DEADLINE_SECONDS)
        )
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

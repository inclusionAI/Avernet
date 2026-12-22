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
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.artifact_query_protocol import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import (
    TodoNotFoundError,
    TodoProductInteractionTransitionError,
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
    BLOCKING_PRODUCT_INTERACTION_STATES,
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
    TodoProgressProjectionStepRecord,
    visible_projection_steps,
)
from agentclaw.community.core.task.todos.services.todo_product_interaction_timeline import (
    _artifact_event,
    _clarification_events,
    _local_events,
    _progress_event,
    _gate_failure_event,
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
from agentclaw.community.log import get_logger

_PRODUCT_SOURCE = "todo_product"
# Delivered verbatim as interactive feedback by ``_deliver``, so this message
# carries the explicit-stop consent grammar (see feedback_shutdown); the
# product runtime evaluates it exactly like a human stop request.
_STOP_MESSAGE = EXPLICIT_STOP_COMMAND
_INTERACTION_TIMEOUT_SECONDS = 5 * 60
_INTERACTION_WATCHDOG_SECONDS = 6 * 60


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
        artifact_queries: TodoArtifactQueryServiceProtocol,
    ) -> None:
        self._todos = todos
        self._bot_teams = bot_teams
        self._product_profiles = product_profiles
        self._repository = repository
        self._stages = stages
        self._projection = projection
        self._artifact_queries = artifact_queries
        self._logger = get_logger()
        self._delivery_tasks: set[asyncio.Task[None]] = set()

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
        self._require_product_runtime(todo)
        todo_stages = await asyncio.to_thread(
            self._todos.list_stages,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
        history = await asyncio.to_thread(
            self._repository.list_all_interactions,
            todo_id=normalized_todo,
        )
        offset = (page - 1) * page_size
        items = history[offset : offset + page_size]
        blocking = next(
            (
                interaction
                for interaction in history
                if interaction.kind is TodoProductInteractionKind.HUMAN_MESSAGE
                and interaction.delivery_state in BLOCKING_PRODUCT_INTERACTION_STATES
            ),
            None,
        )
        timeline = await self._timeline(todo, todo_stages, normalized_actor, history)
        all_artifacts = await self._artifact_queries.list_artifacts(
            todo_id=normalized_todo,
            actor_id=normalized_actor,
            include_history=True,
        )
        return TodoProductInteractionPage(
            items=items,
            can_send=blocking is None,
            blocking_interaction_id=blocking.interaction_id if blocking else None,
            timeline=timeline,
            artifacts=all_artifacts,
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
        self._require_product_runtime(todo)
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
        self._start_delivery(interaction)
        return interaction

    async def submit_gate_failure(
        self,
        *,
        todo_id: str,
        actor_id: str,
        stage_rollout_id: int,
        feedback: str,
    ) -> TodoProductInteractionDeliveryState:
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
            self._todos.get_todo_for_runtime,
            todo_id=normalized_todo,
        )
        self._require_product_runtime(todo)
        interaction = await asyncio.to_thread(
            self._repository.get_or_create_system_interaction,
            todo_id=normalized_todo,
            interaction_id=build_gate_failure_interaction_id(
                normalized_todo, stage_rollout_id
            ),
            kind=TodoProductInteractionKind.GATE_FAILURE,
            actor_id=normalized_actor,
            actor_name="待办助手",
            message=normalized_feedback,
            product_collet_id=self._collet_id(todo),
        )
        self._logger.info(
            "[todo][gate-failure] gated state detected todo_id=%s "
            "stage_rollout_id=%s interaction_id=%s state=%s",
            normalized_todo,
            stage_rollout_id,
            interaction.interaction_id,
            interaction.delivery_state.value,
        )
        return interaction.delivery_state

    async def process_gate_failures(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | tuple[str, ...]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size <= 0:
            raise ValidationError("batch_size must be positive")
        backlog = await asyncio.to_thread(
            self._repository.list_gate_failure_interactions,
            limit=batch_size,
        )
        if not backlog:
            return {"inspected": 0, "claimed": 0, "succeeded": 0, "failed": 0}
        deliveries = [
            asyncio.create_task(self._claim_and_deliver_gate_failure(row, now=now))
            for row in backlog
        ]
        results = await asyncio.gather(*deliveries)
        succeeded = sum(
            result[1] is TodoProductInteractionDeliveryState.SUCCEEDED
            for result in results
        )
        failed_rows = tuple(
            row
            for row, result in zip(backlog, results)
            if result[0]
            and result[1] is not TodoProductInteractionDeliveryState.SUCCEEDED
        )
        return {
            "inspected": len(backlog),
            "claimed": sum(result[0] for result in results),
            "succeeded": succeeded,
            "failed": len(failed_rows),
            "failed_interactions": tuple(row.interaction_id for row in failed_rows),
        }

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
        self._require_product_runtime(todo)
        await asyncio.to_thread(
            self._stages.require_cancel_permission,
            todo_id=normalized_todo,
            actor_id=normalized_actor,
        )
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
        self._start_delivery(interaction)
        return interaction

    def _start_delivery(self, interaction: TodoProductInteraction) -> None:
        task = asyncio.create_task(
            self._execute_interaction(interaction),
            name=f"todo-product-interaction:{interaction.interaction_id}",
        )
        self._delivery_tasks.add(task)
        task.add_done_callback(self._delivery_tasks.discard)

    async def _execute_interaction(self, interaction: TodoProductInteraction) -> None:
        now = datetime.now(timezone.utc)
        try:
            claimed = await asyncio.to_thread(
                self._repository.claim_interaction_execution,
                interaction_id=interaction.interaction_id,
                now=now,
                delivery_deadline_at=now
                + timedelta(seconds=_INTERACTION_WATCHDOG_SECONDS),
            )
            if claimed is None:
                return
            try:
                await asyncio.wait_for(
                    self._deliver(
                        claimed,
                        claimed.actor_id,
                        stop_target=(
                            claimed.kind is TodoProductInteractionKind.STOP_REQUEST
                        ),
                    ),
                    timeout=_INTERACTION_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                await self._fail_active(claimed, "product_interaction_timeout")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - background boundary must terminate
            self._logger.error(
                "[todo][product-interaction] execution failed "
                "interaction_id=%s error=%s",
                interaction.interaction_id,
                exc,
            )
            await self._fail_active(interaction, "product_interaction_unavailable")

    async def _deliver(
        self,
        interaction: TodoProductInteraction,
        actor_id: str,
        *,
        stop_target: bool = False,
    ) -> TodoProductInteraction:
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
            return await self._fail(interaction, "product_runtime_unavailable")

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
            return await self._fail(interaction, "interaction_delivery_unknown")
        except Exception:
            return await self._fail(interaction, "product_interaction_unavailable")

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

    async def _claim_and_deliver_gate_failure(
        self,
        interaction: TodoProductInteraction,
        *,
        now: datetime,
    ) -> tuple[bool, TodoProductInteractionDeliveryState]:
        claimed = await asyncio.to_thread(
            self._repository.claim_interaction_execution,
            interaction_id=interaction.interaction_id,
            now=now,
            delivery_deadline_at=now + timedelta(seconds=_INTERACTION_WATCHDOG_SECONDS),
        )
        if claimed is None:
            self._logger.info(
                "[todo][gate-failure] delivery already claimed or terminal "
                "interaction_id=%s",
                interaction.interaction_id,
            )
            return False, interaction.delivery_state
        stage_rollout_id = _stage_rollout_id(claimed.interaction_id)
        self._logger.info(
            "[todo][gate-failure] delivery claimed todo_id=%s "
            "stage_rollout_id=%s interaction_id=%s",
            claimed.todo_id,
            stage_rollout_id,
            claimed.interaction_id,
        )
        try:
            completed = await asyncio.wait_for(
                self._deliver_gate_failure(
                    claimed,
                    claimed.actor_id,
                    stage_rollout_id=stage_rollout_id,
                ),
                timeout=_INTERACTION_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            await self._fail_active(claimed, "product_interaction_timeout")
            self._logger.warning(
                "[todo][gate-failure] delivery timed out "
                "interaction_id=%s timeout_seconds=%s",
                claimed.interaction_id,
                _INTERACTION_TIMEOUT_SECONDS,
            )
            return True, TodoProductInteractionDeliveryState.FAILED
        except Exception as exc:  # noqa: BLE001 - scheduler isolation
            await self._fail_active(claimed, "gate_failure_delivery_failed")
            self._logger.error(
                "[todo][gate-failure] delivery failed "
                "interaction_id=%s todo_id=%s error=%s",
                claimed.interaction_id,
                claimed.todo_id,
                exc,
            )
            return True, TodoProductInteractionDeliveryState.FAILED
        self._logger.info(
            "[todo][gate-failure] delivery completed "
            "interaction_id=%s todo_id=%s state=%s response_type=%s",
            claimed.interaction_id,
            claimed.todo_id,
            completed.delivery_state.value,
            completed.response.type if completed.response is not None else "-",
        )
        return True, completed.delivery_state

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
            return await self._fail(interaction, "interaction_delivery_unknown")
        except Exception:
            return await self._fail(interaction, "product_interaction_unavailable")

        try:
            adjust = AdjustTypeEnum(result.type)
        except (TypeError, ValueError):
            return await self._fail(interaction, "product_interaction_invalid")
        if adjust not in {AdjustTypeEnum.OPTIMIZE, AdjustTypeEnum.RE_DO}:
            return await self._fail(
                interaction,
                "gate_failure_not_replanned",
                response_type=adjust.value,
                response_message=self._safe_response(result.message),
            )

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

    async def expire_stale_interactions(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | tuple[str, ...]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        stale = await asyncio.to_thread(
            self._repository.list_stale_interactions,
            now=now,
            unclaimed_before=now - timedelta(seconds=_INTERACTION_WATCHDOG_SECONDS),
            limit=batch_size,
        )
        failed_ids: list[str] = []
        for interaction in stale:
            try:
                await self._fail(interaction, "product_interaction_timeout")
            except TodoProductInteractionTransitionError:
                continue
            failed_ids.append(interaction.interaction_id)
        return {
            "stale": len(stale),
            "failed": len(failed_ids),
            "failed_interactions": tuple(failed_ids),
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
            self._logger.exception(
                "Todo product interaction timeline unavailable todo_id=%s",
                todo.todo_id,
            )
            error_code = "product_timeline_unavailable"

        events = list(
            _with_trigger_interaction_ids(
                tuple(events),
                tuple(runtime.rollouts) if runtime is not None else (),
                history,
                frozenset(
                    adjustment.target_rollout_id
                    for adjustment in adjustments
                    if adjustment.target_rollout_id is not None
                ),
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
        visible_stage_rollout_ids = tuple(
            dict.fromkeys(
                runtime_stage.stage_rollout_id
                for rollout in tuple(runtime.rollouts)
                for runtime_stage in rollout.stages
                if runtime_stage.name in stage_by_code
            )
        )
        projection_rows = (
            await asyncio.to_thread(
                self._projection.list_steps_for_stage_rollouts,
                todo_id=todo.todo_id,
                stage_rollout_ids=visible_stage_rollout_ids,
            )
            if visible_stage_rollout_ids
            else ()
        )
        rows_by_stage_rollout: dict[int, list[TodoProgressProjectionStepRecord]] = {}
        for row in projection_rows:
            rows_by_stage_rollout.setdefault(row.stage_rollout_id, []).append(row)

        query_clarifications = getattr(
            self._product_profiles, "query_clarifications", None
        )
        clarifications = (
            await query_clarifications(visible_stage_rollout_ids)
            if query_clarifications is not None
            else ()
        )
        stage_context: dict[int, tuple[str, str, int]] = {}

        events: list[TodoProductInteractionTimelineEvent] = []
        for rollout in tuple(runtime.rollouts):
            rollout_last_occurred_at: str | None = None
            has_started_stage = False
            for runtime_stage in rollout.stages:
                visible_stage = stage_by_code.get(runtime_stage.name)
                if visible_stage is None:
                    continue
                stage_context[runtime_stage.stage_rollout_id] = (
                    runtime_stage.name,
                    visible_stage.stage_name,
                    rollout.rollout_id,
                )
                rows = tuple(
                    rows_by_stage_rollout.get(runtime_stage.stage_rollout_id, ())
                )
                progress_rows = tuple(
                    row
                    for row in visible_projection_steps(rows)
                    if row.stage_code == runtime_stage.name
                )
                # Every StageRollout is created when the rollout starts, so only
                # the first started stage can use created_at as its start fact.
                if not has_started_stage:
                    stage_time = runtime_stage.created_at or _stage_occurred_at(
                        visible_stage
                    )
                elif visible_stage.started_at is not None:
                    stage_time = visible_stage.started_at.isoformat()
                elif progress_rows:
                    stage_time = progress_rows[0].occurred_at
                else:
                    stage_time = (
                        runtime_stage.updated_at
                        or rollout_last_occurred_at
                        or runtime_stage.created_at
                        or _stage_occurred_at(visible_stage)
                    )
                if (
                    rollout_last_occurred_at is not None
                    and stage_time < rollout_last_occurred_at
                ):
                    stage_time = rollout_last_occurred_at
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
                    if runtime_stage.status is StatusEnum.ACCEPTANCE_FAILED:
                        events.append(
                            _gate_failure_event(
                                todo.todo_id,
                                visible_stage,
                                rollout.rollout_id,
                                runtime_stage,
                                runtime_stage.updated_at or stage_time,
                            )
                        )
                    has_started_stage = True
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
                    progress_rows[-1].occurred_at
                    if progress_rows
                    else runtime_stage.updated_at or stage_time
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
                if runtime_stage.status is not StatusEnum.CREATE:
                    occurred_at = [stage_time]
                    occurred_at.extend(row.occurred_at for row in progress_rows)
                    if runtime_stage.artifacts:
                        occurred_at.append(artifact_time)
                    rollout_last_occurred_at = max(occurred_at)
        events.extend(
            _clarification_events(todo.todo_id, clarifications, stage_context)
        )
        return events

    async def _fail(
        self,
        interaction: TodoProductInteraction,
        failure_code: str,
        *,
        response_type: str | None = None,
        response_message: str | None = None,
    ) -> TodoProductInteraction:
        return await asyncio.to_thread(
            self._repository.fail_interaction,
            interaction_id=interaction.interaction_id,
            failure_code=failure_code,
            response_type=response_type,
            response_message=response_message,
        )

    async def _fail_active(
        self, interaction: TodoProductInteraction, failure_code: str
    ) -> None:
        try:
            await self._fail(interaction, failure_code)
        except TodoProductInteractionTransitionError:
            return
        except Exception as exc:  # noqa: BLE001 - preserve task cleanup
            self._logger.error(
                "[todo][product-interaction] terminal state write failed "
                "interaction_id=%s error=%s",
                interaction.interaction_id,
                exc,
            )

    async def _cancel_todo(
        self, interaction: TodoProductInteraction, actor_id: str
    ) -> None:
        await asyncio.to_thread(
            self._stages.cancel,
            todo_id=interaction.todo_id,
            actor_id=actor_id,
            reason="Product runtime confirmed shutdown",
        )

    def _require_product_runtime(self, todo: TodoRecord) -> None:
        if not todo.template_id or not todo.template_version_id:
            runtime = resolve_todo_runtime_kind(todo, product_profile_id=None)
        else:
            revision = self._bot_teams.get_pinned_bot_team_revision(
                bot_team_id=todo.template_id,
                bot_team_revision_id=todo.template_version_id,
            )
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


def _stage_rollout_id(interaction_id: str) -> int:
    value = interaction_id.rsplit(":", 1)[-1]
    try:
        return int(value)
    except ValueError:
        return 0

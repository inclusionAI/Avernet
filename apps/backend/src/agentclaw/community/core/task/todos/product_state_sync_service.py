"""Synchronize Product runtime terminal facts into persisted Todo state."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamGateFailureAction,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import TodoStateConflictError
from agentclaw.community.core.task.todos.completion_models import TodoCompletion
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.notification_models import (
    TodoNotificationEvent,
    TodoNotificationPublishResult,
    TodoNotificationPublishStatus,
    TodoNotificationType,
    build_todo_notification_delivery_key,
)
from agentclaw.community.core.task.todos.notification_publisher_protocol import (
    TodoNotificationPublisherProtocol,
)
from agentclaw.community.core.task.todos.product_interaction_protocol import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteractionDeliveryState,
)
from agentclaw.community.core.task.todos.product_state_sync_models import (
    TodoProductStateSyncResult,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    parse_product_rollouts,
)

_LOG = logging.getLogger(__name__)
_SYNC_STATUSES = (
    TodoStatus.IN_PROGRESS,
    TodoStatus.PENDING_ACTION,
    TodoStatus.INTERRUPTED,
)


class TodoProductStateSyncService:
    """Persist runtime product state before publishing its notification."""

    def __init__(
        self,
        *,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        notifications: TodoNotificationPublisherProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        interactions: TodoProductInteractionServiceProtocol,
    ) -> None:
        self._todos = todos
        self._product_profiles = product_profiles
        self._notifications = notifications
        self._bot_teams = bot_teams
        self._interactions = interactions

    async def execute_once(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> tuple[dict[str, int], tuple[str, ...]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        inspected = 0
        transitioned = 0
        delivery_attempts = 0
        delivery_succeeded = 0
        delivery_skipped = 0
        failures: list[str] = []
        inspected_todo_ids: list[str] = []
        while True:
            todos = await asyncio.to_thread(
                self._todos.list_product_todos_by_statuses,
                statuses=_SYNC_STATUSES,
                limit=batch_size,
                excluded_todo_ids=tuple(inspected_todo_ids),
            )
            if not todos:
                break
            for todo in todos:
                inspected_todo_ids.append(todo.todo_id)
                inspected += 1
                try:
                    transitioned_delta, delivery_status = await self._sync_todo(
                        todo, now=now
                    )
                    transitioned += transitioned_delta
                    if delivery_status is not None:
                        delivery_attempts += 1
                        if delivery_status is TodoNotificationPublishStatus.SKIPPED:
                            delivery_skipped += 1
                        else:
                            delivery_succeeded += 1
                        if delivery_status is TodoNotificationPublishStatus.FAILED:
                            raise RuntimeError("todo notification unavailable")
                except Exception as exc:  # noqa: BLE001 - isolate one Todo
                    failures.append(todo.todo_id)
                    _LOG.warning(
                        "Todo Product state sync failed for %s: %s",
                        todo.todo_id,
                        type(exc).__name__,
                    )
        return (
            {
                "inspected": inspected,
                "transitioned": transitioned,
                "delivery_attempts": delivery_attempts,
                "delivery_succeeded": delivery_succeeded,
                "delivery_skipped": delivery_skipped,
                "failed": len(failures),
            },
            tuple(failures),
        )

    async def sync_todo(
        self,
        *,
        todo: TodoRecord,
        now: datetime,
    ) -> TodoProductStateSyncResult:
        """Synchronously reconcile and notify one active Product Todo."""
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if todo.status not in _SYNC_STATUSES or todo.product_collet_id is None:
            return TodoProductStateSyncResult(
                todo_id=todo.todo_id,
                synced=False,
                transitioned=False,
                notification_status=None,
            )
        transitioned, delivery_status = await self._sync_todo(todo, now=now)
        return TodoProductStateSyncResult(
            todo_id=todo.todo_id,
            synced=delivery_status is not None,
            transitioned=transitioned == 1,
            notification_status=delivery_status,
        )

    async def _sync_todo(
        self, todo: TodoRecord, *, now: datetime
    ) -> tuple[int, TodoNotificationPublishStatus | None]:
        if todo.product_collet_id is None:
            return 0, None
        if todo.status is TodoStatus.COMPLETED:
            # AC8: a confirmed completion is immutable. Product runtime drift
            # (for example a newer rollout) must not reopen or rewrite it; only
            # an explicit Human reopen may clear the completion fact.
            return 0, None
        runtime = await self._query_runtime(todo)
        runtime_stage, target_status = _runtime_fact(runtime.current.stages)
        if runtime_stage is None or target_status is None:
            return 0, None

        if runtime_stage.status is StatusEnum.ACCEPTANCE_FAILED:
            action = await self._gate_failure_action(todo, runtime_stage.name)
            if action is BotTeamGateFailureAction.AUTOMATED_REPLAN:
                feedback = _gate_failure_feedback(runtime_stage)
                if feedback:
                    try:
                        submission_state = await self._interactions.submit_gate_failure(
                            todo_id=todo.todo_id,
                            actor_id=todo.owner_id or todo.created_by,
                            stage_rollout_id=runtime_stage.stage_rollout_id,
                            feedback=feedback,
                        )
                    except Exception as exc:  # noqa: BLE001 - fall back to Human
                        _LOG.warning(
                            "[todo][state-sync] automatic gate submission failed "
                            "todo_id=%s stage_rollout_id=%s error=%s",
                            todo.todo_id,
                            runtime_stage.stage_rollout_id,
                            type(exc).__name__,
                        )
                    else:
                        if submission_state is (
                            TodoProductInteractionDeliveryState.SENDING
                        ):
                            return 0, None
                        if submission_state is (
                            TodoProductInteractionDeliveryState.SUCCEEDED
                        ):
                            return await self._persist_running_after_automation(todo)
                target_status = TodoStatus.PENDING_ACTION

        transitioned = 0
        if target_status is TodoStatus.COMPLETED:
            if todo.status is TodoStatus.COMPLETED:
                # AC8: a completed Todo never accepts an older or duplicate
                # completion event, so the confirmed business time is immutable.
                return 0, None
            completion = _completion_fact(todo=todo, stage=runtime_stage, now=now)
            try:
                await asyncio.to_thread(
                    self._todos.complete_todo,
                    todo_id=todo.todo_id,
                    expected_status=todo.status,
                    completion=completion,
                )
                transitioned = 1
            except TodoStateConflictError:
                current = await asyncio.to_thread(
                    self._todos.get_todo,
                    todo_id=todo.todo_id,
                )
                if current.status is TodoStatus.COMPLETED:
                    return 0, None
                raise
        elif target_status is not todo.status:
            try:
                await asyncio.to_thread(
                    self._todos.transition_status,
                    todo_id=todo.todo_id,
                    expected_status=todo.status,
                    new_status=target_status,
                )
                transitioned = 1
            except TodoStateConflictError:
                current = await asyncio.to_thread(
                    self._todos.get_todo,
                    todo_id=todo.todo_id,
                )
                if current.status is not target_status:
                    return 0, None

        if target_status is TodoStatus.IN_PROGRESS:
            # Running stages are progress, not a Human-facing state fact. They
            # must not manufacture a ``todo_completed`` notification on every
            # scheduler tick.
            return transitioned, None
        delivered = await self._publish(
            todo=todo,
            runtime=runtime,
            runtime_stage=runtime_stage,
            notification_type=_notification_type(runtime_stage),
            now=now,
        )
        return transitioned, delivered

    async def _gate_failure_action(
        self, todo: TodoRecord, stage_code: str
    ) -> BotTeamGateFailureAction:
        if not todo.template_id or not todo.template_version_id:
            return BotTeamGateFailureAction.HUMAN_INTERVENTION
        actor_id = todo.owner_id or todo.created_by
        try:
            detail = await asyncio.to_thread(
                self._bot_teams.get_bot_team,
                bot_team_id=todo.template_id,
                actor_id=actor_id,
            )
        except Exception:  # noqa: BLE001 - missing policy must fail closed
            return BotTeamGateFailureAction.HUMAN_INTERVENTION
        revision = next(
            (
                item
                for item in detail.revisions
                if item.bot_team_revision_id == todo.template_version_id
            ),
            None,
        )
        if revision is None:
            return BotTeamGateFailureAction.HUMAN_INTERVENTION
        node = next((item for item in revision.nodes if item.code == stage_code), None)
        return (
            node.gate_failure_action
            if node is not None
            else BotTeamGateFailureAction.HUMAN_INTERVENTION
        )

    async def _persist_running_after_automation(
        self, todo: TodoRecord
    ) -> tuple[int, None]:
        if todo.status is TodoStatus.IN_PROGRESS:
            return 0, None
        try:
            await asyncio.to_thread(
                self._todos.transition_status,
                todo_id=todo.todo_id,
                expected_status=todo.status,
                new_status=TodoStatus.IN_PROGRESS,
            )
            return 1, None
        except TodoStateConflictError:
            current = await asyncio.to_thread(
                self._todos.get_todo,
                todo_id=todo.todo_id,
            )
            if current.status is TodoStatus.IN_PROGRESS:
                return 0, None
            raise

    async def _query_runtime(self, todo: TodoRecord):
        actor_id = todo.owner_id or todo.created_by
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_product_state_sync",
        )
        with actor_context_scope(context):
            rollouts = await self._product_profiles.query_collet_rollout(
                int(todo.product_collet_id),
                True,
            )
        return parse_product_rollouts(rollouts)

    async def _publish(
        self,
        *,
        todo: TodoRecord,
        runtime: Any,
        runtime_stage: StageRollout,
        notification_type: TodoNotificationType,
        now: datetime,
    ) -> TodoNotificationPublishStatus:
        attempt_count = _attempt_count(runtime, runtime_stage.name)
        action_version = (
            f"{runtime_stage.name}:{runtime_stage.status.value}:{attempt_count}"
        )
        event = TodoNotificationEvent(
            delivery_key=build_todo_notification_delivery_key(
                todo_id=todo.todo_id,
                notification_type=notification_type,
                rollout_revision=runtime.revision,
                stage_rollout_id=runtime_stage.stage_rollout_id,
                action_version=action_version,
            ),
            notification_type=notification_type,
            todo_id=todo.todo_id,
            space_id=str(todo.space_id),
            recipient_id=todo.owner_id or todo.created_by or None,
            title=todo.title,
            summary=(
                _safe_text(runtime_stage.error_msg)
                or f"阶段状态：{runtime_stage.status.value}"
            ),
            stage_code=runtime_stage.name,
            stage_rollout_id=runtime_stage.stage_rollout_id,
            rollout_revision=runtime.revision,
            action_version=action_version,
            occurred_at=now,
        )
        try:
            result = await asyncio.to_thread(self._notifications.publish, event)
        except Exception:
            result = TodoNotificationPublishResult(
                TodoNotificationPublishStatus.FAILED,
                "work_order_notification_unavailable",
            )
        _LOG.info(
            "[todo][state-sync] notify todo_id=%s recipient_id=%s "
            "notification_type=%s status=%s reason=%s",
            todo.todo_id,
            event.recipient_id or "missing",
            notification_type.value,
            result.status.value,
            result.reason,
        )
        return result.status


def _gate_failure_feedback(stage: StageRollout) -> str:
    details: list[str] = []
    for acceptance in stage.acceptances:
        if acceptance.passed:
            continue
        detail = _safe_text(acceptance.reason) or _safe_text(acceptance.condition)
        if detail and detail not in details:
            details.append(detail)
    if not details:
        return ""
    return (
        f"{stage.name}门禁未通过，我收到了以下反馈：\n"
        + "\n".join(f"- {detail}" for detail in details)
        + "\n请根据反馈调整执行方案并重新执行。"
    )


def _runtime_fact(
    stages: tuple[StageRollout, ...] | list[StageRollout],
) -> tuple[StageRollout | None, TodoStatus | None]:
    values = tuple(stages)
    if not values:
        return None, None

    failed = next(
        (stage for stage in values if stage.status is StatusEnum.RUN_FAILED),
        None,
    )
    if failed is not None:
        return failed, TodoStatus.INTERRUPTED

    pending = next(
        (
            stage
            for stage in values
            if stage.status
            in {
                StatusEnum.RUN_FINISHED,
                StatusEnum.REVIEWING,
                StatusEnum.ACCEPTANCE_FAILED,
            }
        ),
        None,
    )
    if pending is not None:
        return pending, TodoStatus.PENDING_ACTION

    if all(stage.status is StatusEnum.ACCEPTANCE_SUCCEED for stage in values):
        # The last accepted stage is the event that completed the Todo.
        latest = max(
            values,
            key=lambda stage: (stage.completed_at or "", stage.stage_rollout_id),
        )
        return latest, TodoStatus.COMPLETED

    running = next(
        (
            stage
            for stage in values
            if stage.status in {StatusEnum.CREATE, StatusEnum.RUNNING}
        ),
        None,
    )
    if running is not None:
        return running, TodoStatus.IN_PROGRESS
    return values[0], None


def _completion_fact(
    *, todo: TodoRecord, stage: StageRollout, now: datetime
) -> TodoCompletion:
    """Use the low-code event time; fall back to the platform receive time."""

    raw = stage.completed_at
    if raw:
        completed_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if completed_at.tzinfo is None:
            raise ValueError("stage completion time must include a timezone")
        source = "product_event"
    else:
        completed_at = now
        source = "platform_received"
    return TodoCompletion(
        completed_at=completed_at.astimezone(timezone.utc),
        completion_synced_at=now.astimezone(timezone.utc),
        completion_source=source,
        completion_event_id=(
            f"product-runtime:{stage.stage_rollout_id}:{stage.status.value}"
        ),
        occurred_at=completed_at.astimezone(timezone.utc),
        trigger_source="product_state_sync",
    )


def _notification_type(stage: StageRollout) -> TodoNotificationType:
    if stage.status is StatusEnum.RUN_FAILED:
        return TodoNotificationType.EXECUTION_INTERRUPTED
    if stage.status is StatusEnum.ACCEPTANCE_FAILED:
        return TodoNotificationType.VERIFICATION_REQUIRED
    if stage.status in {StatusEnum.RUN_FINISHED, StatusEnum.REVIEWING}:
        return TodoNotificationType.HUMAN_ACTION_REQUIRED
    return TodoNotificationType.TODO_COMPLETED


def _attempt_count(runtime: Any, stage_code: str) -> int:
    count = 0
    for rollout in runtime.rollouts:
        for stage in rollout.stages:
            if stage.name == stage_code:
                count += 1
    return count


def _safe_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:500]


__all__ = ["TodoProductStateSyncService"]

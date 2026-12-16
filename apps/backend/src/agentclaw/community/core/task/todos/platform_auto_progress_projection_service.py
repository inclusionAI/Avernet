"""Materialize DSL Todo stage facts for Product interaction consumers."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime
from typing import Any

from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
    TodoProgressProjectionRepositoryProtocol,
)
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
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.runtime_logging import (
    runtime_error_site,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.models import TodoMode, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.progress_projection_models import (
    current_projection_phase,
    phase_model_version,
    visible_projection_steps,
)
from agentclaw.community.core.task.todos.progress_projection_support import (
    last_sync_message_id,
    message_occurred_at,
    phase_progress_step_id,
)
from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressLLMProtocol,
    TodoProgressLLMUnavailableError,
    message_digest,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    map_product_stage_status,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoPendingActionKind,
    TodoStageRecord,
    TodoStageStatus,
)
from agentclaw.community.log import get_logger

logger = get_logger()

_MATERIALIZATION_STATUSES = tuple(TodoStatus)
_TERMINAL_RUNTIME_STATUSES = {
    StatusEnum.ACCEPTANCE_FAILED,
    StatusEnum.ACCEPTANCE_SUCCEED,
    StatusEnum.RUN_FAILED,
}


class TodoPlatformAutoProgressProjectionService:
    """Persist degraded stage identity and progress facts from DSL rollouts."""

    def __init__(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
        llm: TodoProgressLLMProtocol,
    ) -> None:
        self._todos = todos
        self._product_profiles = product_profiles
        self._projection = projection
        self._llm = llm

    async def execute_once(
        self,
        *,
        now: datetime,
        batch_size: int,
        message_limit: int,
    ) -> tuple[dict[str, int], tuple[str, ...]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size < 1 or message_limit < 1:
            raise ValueError("run dimensions must be positive")
        inspected = 0
        updated = 0
        failures: list[str] = []
        inspected_todo_ids: list[str] = []
        while True:
            todos = await _list_platform_auto_todos(
                self._todos,
                statuses=_MATERIALIZATION_STATUSES,
                limit=batch_size,
                excluded_todo_ids=tuple(inspected_todo_ids),
            )
            if not todos:
                break
            for todo in todos:
                inspected_todo_ids.append(todo.todo_id)
                inspected += 1
                try:
                    changed = await self._project_todo(
                        todo,
                        now=now,
                        message_limit=message_limit,
                    )
                    if changed:
                        updated += 1
                except Exception as exc:  # noqa: BLE001 - isolate one Todo
                    failures.append(todo.todo_id)
                    _log_projection_failure(todo.todo_id, exc)
        return (
            {"inspected": inspected, "updated": updated, "failed": len(failures)},
            tuple(failures),
        )

    async def _project_todo(
        self,
        todo: TodoRecord,
        *,
        now: datetime,
        message_limit: int,
    ) -> bool:
        if todo.mode is not TodoMode.PLATFORM_AUTO or todo.product_collet_id is None:
            return False
        actor_id = todo.owner_id or todo.created_by
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_product",
        )
        with actor_context_scope(context):
            rollouts = await _query_rollouts(
                self._product_profiles,
                todo.product_collet_id,
            )
        if not rollouts:
            return False
        self._todos.upsert_platform_auto_stages(
            todo_id=todo.todo_id,
            stages=_stage_records(todo=todo, rollouts=rollouts, now=now),
        )
        changed = False
        for rollout in rollouts:
            for stage in rollout.stages:
                changed = (
                    await self._project_stage_steps(
                        todo,
                        stage,
                        now=now,
                        message_limit=message_limit,
                    )
                    or changed
                )
        return changed

    async def _project_stage_steps(
        self,
        todo: TodoRecord,
        stage: Any,
        *,
        now: datetime,
        message_limit: int,
    ) -> bool:
        if not stage.session_id:
            return False
        cursor = self._projection.get_cursor(
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
        )
        if cursor is not None and stage.status in _TERMINAL_RUNTIME_STATUSES:
            return False
        context = ActorContext(
            actor=PrincipalRef("human", todo.owner_id or todo.created_by),
            source="todo_product",
        )
        with actor_context_scope(context):
            details = await self._product_profiles.query_stage_rollout_details(
                stage.stage_rollout_id,
                limit=message_limit,
            )
        digest = message_digest(details.messages)
        if cursor is not None and cursor.last_message_digest == digest:
            self._projection.touch_cursor(
                todo_id=todo.todo_id,
                stage_rollout_id=stage.stage_rollout_id,
                stage_code=stage.name,
                last_message_id=cursor.last_message_id,
                last_message_digest=digest,
                previous_summary=cursor.previous_summary,
                previous_ongoing=cursor.previous_ongoing,
                last_seen_at=now,
            )
            return False

        rows = self._projection.list_steps(
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
        )
        visible_rows = visible_projection_steps(rows)
        previous_phase = current_projection_phase(rows)
        milestones = tuple(row.title for row in visible_rows)
        try:
            progress_status = map_product_stage_status(stage.status)
        except ValueError:
            progress_status_failure = True
        else:
            progress_status_failure = False
        try:
            increment = await self._llm.summarize_progress(
                stage_name=stage.name,
                stage_status=stage.status.value,
                previous_phase=previous_phase,
                previous_summary=cursor.previous_summary if cursor else "",
                previous_ongoing=cursor.previous_ongoing if cursor else "",
                milestones=milestones,
                messages=details.messages,
                now=now,
            )
        except TodoProgressLLMUnavailableError:
            # The shared sentinel marks a deployment that has not opted into
            # the BBS LLM endpoint. Skip this DSL stage for the tick instead of
            # counting a failure that would pollute error-rate alerts; no
            # cursor or step state is written so a later tick resumes
            # automatically once the endpoint is configured.
            logger.warning(
                "[todo][platform-auto-projection] skip summarize todo_id=%s "
                "stage_rollout_id=%s reason=llm_disabled",
                todo.todo_id,
                stage.stage_rollout_id,
            )
            return False
        last_message_id = last_sync_message_id(details.messages)
        if not increment.summary:
            self._projection.touch_cursor(
                todo_id=todo.todo_id,
                stage_rollout_id=stage.stage_rollout_id,
                stage_code=stage.name,
                last_message_id=last_message_id,
                last_message_digest=digest,
                previous_summary=cursor.previous_summary if cursor else "",
                previous_ongoing=increment.ongoing,
                last_seen_at=now,
            )
            return True
        if progress_status_failure:
            raise ValueError(f"unknown Product runtime stage status: {stage.status!r}")
        record = self._projection.upsert_step(
            progress_step_id=phase_progress_step_id(
                todo_id=todo.todo_id,
                stage_rollout_id=stage.stage_rollout_id,
                phase=increment.phase,
            ),
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
            stage_code=stage.name,
            status=progress_status,
            title=increment.summary,
            detail="",
            occurred_at=message_occurred_at(details.messages, now),
            model_version=phase_model_version(increment.model_version, increment.phase),
            last_message_id=last_message_id,
            last_message_digest=digest,
            previous_summary=increment.summary,
            previous_ongoing=increment.ongoing,
            last_seen_at=now,
        )
        logger.info(
            "[todo][platform-auto-projection] appended summary step "
            "todo_id=%s stage_rollout_id=%s step_id=%s status=%s",
            todo.todo_id,
            stage.stage_rollout_id,
            record.progress_step_id,
            record.status.value,
        )
        return True


def _stage_records(
    *,
    todo: TodoRecord,
    rollouts: tuple[ColletRollout, ...],
    now: datetime,
) -> tuple[TodoStageRecord, ...]:
    records: dict[str, TodoStageRecord] = {}
    order = 0
    for rollout in rollouts:
        for runtime_stage in rollout.stages:
            if runtime_stage.name in records:
                records[runtime_stage.name] = replace(
                    records[runtime_stage.name],
                    purpose=runtime_stage.input,
                    stage_kind=runtime_stage.assignee_type,
                    executor_subject_type=runtime_stage.assignee_type,
                    executor_subject_id=runtime_stage.assignee_uuid,
                    executor_subject_name=runtime_stage.assignee_uuid,
                    status=_stage_status(runtime_stage.status),
                    updated_at=now,
                )
                continue
            records[runtime_stage.name] = TodoStageRecord(
                stage_instance_id=_stage_instance_id(
                    todo_id=todo.todo_id,
                    stage_name=runtime_stage.name,
                ),
                todo_id=todo.todo_id,
                template_version_id="platform_auto",
                stage_key=runtime_stage.name,
                stage_order=order,
                stage_name=runtime_stage.name,
                purpose=runtime_stage.input,
                stage_kind=runtime_stage.assignee_type,
                executor_binding_key=None,
                executor_subject_type=runtime_stage.assignee_type,
                executor_subject_id=runtime_stage.assignee_uuid,
                executor_subject_name=runtime_stage.assignee_uuid,
                owner_binding_key=None,
                owner_user_id=todo.owner_id,
                owner_user_name=todo.owner_name,
                completion_gate_json="{}",
                status=_stage_status(runtime_stage.status),
                collab_context_id=None,
                pending_action_kind=_pending_action_kind(runtime_stage.status),
                state_reason=runtime_stage.error_msg,
                requested_action=None,
                started_at=None,
                completed_at=None,
                created_at=now,
                updated_at=now,
            )
            order += 1
    return tuple(records.values())


def _stage_status(status: StatusEnum) -> TodoStageStatus:
    if status is StatusEnum.ACCEPTANCE_SUCCEED:
        return TodoStageStatus.COMPLETED
    if status in {
        StatusEnum.CREATE,
        StatusEnum.RUNNING,
        StatusEnum.RUN_FINISHED,
        StatusEnum.REVIEWING,
    }:
        return TodoStageStatus.IN_PROGRESS
    return TodoStageStatus.BLOCKED


def _pending_action_kind(
    status: StatusEnum,
) -> TodoPendingActionKind | None:
    if status is StatusEnum.REVIEWING:
        return TodoPendingActionKind.REQUIREMENT_CONFIRMATION
    if status is StatusEnum.RUN_BLOCKED:
        return TodoPendingActionKind.BLOCKED
    if status is StatusEnum.RUN_FINISHED or status is StatusEnum.ACCEPTANCE_FAILED:
        return TodoPendingActionKind.PLANNED_HUMAN_STAGE
    if status is StatusEnum.RUN_FAILED:
        return TodoPendingActionKind.BLOCKED
    return None


def _stage_instance_id(*, todo_id: str, stage_name: str) -> str:
    digest = hashlib.sha256(f"{todo_id}:{stage_name}".encode()).hexdigest()
    return f"dsl_{digest[:60]}"


def _log_projection_failure(todo_id: str, exc: BaseException) -> None:
    logger.error(
        "[todo][platform-auto-projection] projection failed "
        "todo_id=%s error_type=%s error_site=%s",
        todo_id,
        type(exc).__name__,
        runtime_error_site(exc),
    )


async def _list_platform_auto_todos(
    todos: TodoRepositoryProtocol,
    *,
    statuses: tuple[TodoStatus, ...],
    limit: int,
    excluded_todo_ids: tuple[str, ...],
) -> tuple[TodoRecord, ...]:
    return todos.list_platform_auto_product_todos_by_statuses(
        statuses=statuses,
        limit=limit,
        excluded_todo_ids=excluded_todo_ids,
    )


async def _query_rollouts(
    products: ProductProfileServiceProtocol,
    product_collet_id: int,
) -> tuple[ColletRollout, ...]:
    value = await products.query_collet_rollout(product_collet_id, True)
    if not isinstance(value, list):
        raise ValueError("DSL rollout facts are unavailable")
    return tuple(value)


__all__ = ["TodoPlatformAutoProgressProjectionService"]

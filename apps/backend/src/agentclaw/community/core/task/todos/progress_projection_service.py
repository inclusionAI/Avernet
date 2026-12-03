"""Persist incremental progress summaries for active Product Todo stages."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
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
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    TodoProgressPhase,
    current_projection_phase,
    phase_model_version,
    visible_projection_steps,
)
from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressLLMProtocol,
    message_digest,
)
from agentclaw.community.core.task.context_collab.l5_methods.runtime_logging import (
    runtime_error_site,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    map_product_stage_status,
    parse_product_rollouts,
)
from agentclaw.community.log import get_logger

logger = get_logger()

_ACTIVE_PRODUCT_STATUSES = (TodoStatus.IN_PROGRESS,)
_LIVE_RUNTIME_PRIORITY = (
    StatusEnum.RUNNING,
    StatusEnum.REVIEWING,
    StatusEnum.CREATE,
)
_FINALIZABLE_RUNTIME_STATUSES = {
    StatusEnum.RUN_FINISHED,
    StatusEnum.RUN_FAILED,
    StatusEnum.ACCEPTANCE_FAILED,
}


class TodoProgressProjectionService:
    """Project only the current stage, using raw messages as evidence."""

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
        offset: int = 0,
    ) -> tuple[dict[str, int], tuple[str, ...]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size < 1 or message_limit < 1:
            raise ValueError("run dimensions must be positive")
        if offset < 0:
            raise ValueError("scan offset must be non-negative")
        todos = self._todos.list_product_todos_by_statuses(
            statuses=_ACTIVE_PRODUCT_STATUSES,
            limit=batch_size,
            offset=offset,
        )
        inspected = 0
        updated = 0
        failures: list[str] = []
        for todo in todos:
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
        # A full page means there may be more eligible Todos. Advance the
        # scan offset so the next tick inspects the next page instead of
        # repeatedly rescanning the same oldest rows. A short page marks the
        # end of this pass; the following tick restarts from the beginning.
        next_offset = offset + len(todos) if len(todos) == batch_size else 0
        return (
            {
                "inspected": inspected,
                "updated": updated,
                "failed": len(failures),
                "next_offset": next_offset,
            },
            tuple(failures),
        )

    async def _project_todo(
        self,
        todo: TodoRecord,
        *,
        now: datetime,
        message_limit: int,
    ) -> bool:
        if todo.product_collet_id is None:
            return False
        actor_id = todo.owner_id or todo.created_by
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_product",
        )
        with actor_context_scope(context):
            rollouts = await self._product_profiles.query_collet_rollout(
                int(todo.product_collet_id),
                True,
            )
        runtime = parse_product_rollouts(rollouts)
        stage = _select_projection_stage(runtime.current.stages)
        if stage is None or not stage.session_id:
            return False
        initial_summary = "阶段开始执行" if stage.status is StatusEnum.CREATE else ""
        rows = self._projection.list_steps(
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
        )
        visible_rows = visible_projection_steps(rows)
        previous_phase = current_projection_phase(rows)
        milestones = tuple(row.title for row in visible_rows)
        if visible_rows:
            initial_summary = visible_rows[-1].title
        initial_ongoing = "正在执行当前阶段"
        cursor = self._projection.get_cursor(
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
        )
        logger.info(
            "[todo][progress-projection] querying stage details "
            "todo_id=%s stage_code=%s stage_rollout_id=%s "
            "session_id=%s message_limit=%s",
            todo.todo_id,
            stage.name,
            stage.stage_rollout_id,
            stage.session_id,
            message_limit,
        )
        with actor_context_scope(context):
            details = await self._product_profiles.query_stage_rollout_details(
                stage.stage_rollout_id,
                limit=message_limit,
            )
        page_last_message_id = _last_message_id(details.messages)
        new_messages = _messages_after_cursor(
            details.messages,
            cursor.last_message_id if cursor is not None else None,
        )
        if not new_messages:
            if cursor is not None:
                self._projection.touch_cursor(
                    todo_id=todo.todo_id,
                    stage_rollout_id=stage.stage_rollout_id,
                    stage_code=stage.name,
                    last_message_id=page_last_message_id or cursor.last_message_id,
                    last_message_digest=cursor.last_message_digest,
                    previous_summary=cursor.previous_summary,
                    previous_ongoing=cursor.previous_ongoing,
                    last_seen_at=now,
                )
            return False

        digest = message_digest(new_messages)
        if cursor is not None and cursor.last_message_digest == digest:
            self._projection.touch_cursor(
                todo_id=todo.todo_id,
                stage_rollout_id=stage.stage_rollout_id,
                stage_code=stage.name,
                last_message_id=page_last_message_id or cursor.last_message_id,
                last_message_digest=digest,
                previous_summary=cursor.previous_summary,
                previous_ongoing=cursor.previous_ongoing,
                last_seen_at=now,
            )
            return False

        try:
            status = map_product_stage_status(stage.status)
        except ValueError:
            status = TodoProgressStageStatus.IN_PROGRESS
        previous_summary = (
            cursor.previous_summary if cursor is not None else initial_summary
        )
        previous_ongoing = (
            cursor.previous_ongoing if cursor is not None else initial_ongoing
        )
        increment = await self._llm.summarize_progress(
            stage_name=stage.name,
            stage_status=stage.status.value,
            previous_phase=previous_phase,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            milestones=milestones,
            messages=new_messages,
            now=now,
        )
        last_message_id = page_last_message_id
        if not increment.summary:
            self._projection.touch_cursor(
                todo_id=todo.todo_id,
                stage_rollout_id=stage.stage_rollout_id,
                stage_code=stage.name,
                last_message_id=last_message_id,
                last_message_digest=digest,
                previous_summary=previous_summary,
                previous_ongoing=increment.ongoing,
                last_seen_at=now,
            )
            return True

        occurred_at = _occurred_at(new_messages, now)
        record = self._projection.upsert_step(
            progress_step_id=_phase_progress_step_id(
                todo_id=todo.todo_id,
                stage_rollout_id=stage.stage_rollout_id,
                phase=increment.phase,
            ),
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
            stage_code=stage.name,
            status=status,
            title=increment.summary,
            detail="",
            occurred_at=occurred_at,
            model_version=phase_model_version(increment.model_version, increment.phase),
            last_message_id=last_message_id,
            last_message_digest=digest,
            previous_summary=increment.summary,
            previous_ongoing=increment.ongoing,
            last_seen_at=now,
        )
        logger.info(
            "[todo][progress-projection] appended summary step "
            "todo_id=%s stage_rollout_id=%s step_id=%s stage_code=%s "
            "status=%s occurred_at=%s",
            todo.todo_id,
            stage.stage_rollout_id,
            record.progress_step_id,
            record.stage_code,
            record.status.value,
            record.occurred_at,
        )
        return True


def _log_projection_failure(todo_id: str, exc: BaseException) -> None:
    """Log broad failure facts without serializing provider or message payloads."""
    logger.error(
        "[todo][progress-projection] projection failed todo_id=%s error_type=%s error_site=%s",
        todo_id,
        type(exc).__name__,
        runtime_error_site(exc),
    )


def _select_projection_stage(stages: list[Any]) -> Any | None:
    # A rollout can carry every configured node, including future nodes that
    # already have a placeholder status. Prefer the actually running stage,
    # then a stage waiting for review, and only then an unstarted node. Within
    # one status the later node in workflow order is the current one.
    for status in _LIVE_RUNTIME_PRIORITY:
        for item in reversed(stages):
            if item.status is status and bool(item.session_id):
                return item
    return next(
        (
            item
            for item in reversed(stages)
            if item.status in _FINALIZABLE_RUNTIME_STATUSES and bool(item.session_id)
        ),
        None,
    )


def _phase_progress_step_id(
    *,
    todo_id: str,
    stage_rollout_id: int,
    phase: TodoProgressPhase,
) -> str:
    digest = hashlib.sha256(
        f"{todo_id}:{stage_rollout_id}:{phase.value}".encode()
    ).hexdigest()[:32]
    return f"tps_{phase.value}_{digest}"


def _messages_after_cursor(
    messages: list[Any], last_message_id: str | None
) -> list[Any]:
    """Return only messages newer than the persisted stage cursor.

    The provider returns a bounded latest window. When the cursor message is
    still inside that window, drop it and everything before it. When the
    cursor has fallen out of the window we cannot prove which messages were
    already processed, so the bounded window is treated as new; the persisted
    digest still prevents an unchanged window from being summarized again.
    """

    if not last_message_id or last_message_id == "empty":
        return list(messages)
    for index in range(len(messages) - 1, -1, -1):
        if _message_identity(messages[index]) == last_message_id:
            return list(messages[index + 1 :])
    return list(messages)


def _message_identity(message: Any) -> str | None:
    if not isinstance(message, dict):
        return None
    for key in ("message_id", "id"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _last_message_id(messages: list[Any]) -> str:
    if not messages:
        return "empty"
    tail = messages[-1]
    return _message_identity(tail) or f"message-{len(messages)}"


def _occurred_at(messages: list[Any], now: datetime) -> str:
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        for key in ("created_at", "timestamp"):
            value = message.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


__all__ = ["TodoProgressProjectionService"]

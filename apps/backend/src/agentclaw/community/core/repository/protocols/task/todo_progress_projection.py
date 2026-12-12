"""Persistence contract for incremental Todo Product progress projections."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.progress_models import (
        TodoProgressStageStatus,
    )
    from agentclaw.community.core.task.todos.progress_projection_models import (
        TodoProgressCursorRecord,
        TodoProgressProjectionStepRecord,
    )


@runtime_checkable
class TodoProgressProjectionRepositoryProtocol(Protocol):
    @abstractmethod
    def get_cursor(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> TodoProgressCursorRecord | None: ...

    @abstractmethod
    def list_steps(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> tuple[TodoProgressProjectionStepRecord, ...]: ...

    @abstractmethod
    def list_steps_for_stage_rollouts(
        self, *, todo_id: str, stage_rollout_ids: tuple[int, ...]
    ) -> tuple[TodoProgressProjectionStepRecord, ...]: ...

    @abstractmethod
    def upsert_step(
        self,
        *,
        progress_step_id: str,
        todo_id: str,
        stage_rollout_id: int,
        stage_code: str,
        status: TodoProgressStageStatus,
        title: str,
        detail: str,
        occurred_at: str,
        model_version: str,
        last_message_id: str,
        last_message_digest: str,
        previous_summary: str,
        previous_ongoing: str,
        last_seen_at: datetime,
    ) -> TodoProgressProjectionStepRecord: ...

    @abstractmethod
    def touch_cursor(
        self,
        *,
        todo_id: str,
        stage_rollout_id: int,
        stage_code: str,
        last_message_id: str,
        last_message_digest: str,
        previous_summary: str,
        previous_ongoing: str,
        last_seen_at: datetime,
    ) -> TodoProgressCursorRecord: ...

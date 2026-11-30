"""Projection records for incremental Todo Product progress summaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)

MAX_TODO_PROGRESS_STEP_ID_LENGTH = 128
MAX_TODO_PROGRESS_TITLE_LENGTH = 200
MAX_TODO_PROGRESS_DETAIL_LENGTH = 2_000
MAX_TODO_PROGRESS_ONGOING_LENGTH = 2_000
MAX_TODO_PROGRESS_MESSAGE_DIGEST_LENGTH = 64
MAX_TODO_PROGRESS_STAGE_CODE_LENGTH = 64
MAX_TODO_PROGRESS_MODEL_VERSION_LENGTH = 64


@dataclass(frozen=True)
class TodoProgressCursorRecord:
    """Last processed session scans and previous model context for one stage."""

    todo_id: str
    stage_rollout_id: int
    stage_code: str
    last_message_id: str
    last_message_digest: str
    previous_summary: str
    previous_ongoing: str
    last_seen_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TodoProgressProjectionStepRecord:
    """One persisted incremental child step on the product timeline."""

    progress_step_id: str
    todo_id: str
    stage_rollout_id: int
    stage_code: str
    status: TodoProgressStageStatus
    title: str
    detail: str
    occurred_at: str
    model_version: str
    created_at: datetime
    updated_at: datetime

    def to_progress_step(self) -> "TodoProgressStepProjection":
        return TodoProgressStepProjection(
            step_id=self.progress_step_id,
            name=self.title,
            status=self.status,
            detail=self.detail,
            occurred_at=self.occurred_at,
        )


@dataclass(frozen=True)
class TodoProgressStepProjection:
    """Temporary product value object matching the public progress-step shape."""

    step_id: str
    name: str
    status: TodoProgressStageStatus
    detail: str
    occurred_at: str | None = None


__all__ = [
    "TodoProgressCursorRecord",
    "TodoProgressProjectionStepRecord",
    "TodoProgressStepProjection",
]

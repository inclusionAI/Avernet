"""Projection records for incremental Todo Product progress summaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)

MAX_TODO_PROGRESS_STEP_ID_LENGTH = 128
MAX_TODO_PROGRESS_TITLE_LENGTH = 200
MAX_TODO_PROGRESS_DETAIL_LENGTH = 2_000
MAX_TODO_PROGRESS_ONGOING_LENGTH = 2_000
MAX_TODO_PROGRESS_MESSAGE_DIGEST_LENGTH = 64
MAX_TODO_PROGRESS_STAGE_CODE_LENGTH = 256
MAX_TODO_PROGRESS_MODEL_VERSION_LENGTH = 64
TODO_PROGRESS_PHASE_MODEL_VERSION = "todo-progress-phase-v1"


class TodoProgressPhase(StrEnum):
    """Stable work phases used to merge noisy runtime updates."""

    ANALYSIS = "analysis"
    PLANNING = "planning"
    EXECUTION = "execution"
    VERIFICATION = "verification"
    DELIVERY = "delivery"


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


def phase_model_version(model_version: str, phase: TodoProgressPhase) -> str:
    """Encode the stable phase in the existing model-version column."""

    return f"{model_version}:{phase.value}"


def phase_from_model_version(value: str) -> TodoProgressPhase | None:
    """Read a phase from a phase-v1 projection row, ignoring legacy rows."""

    prefix = f"{TODO_PROGRESS_PHASE_MODEL_VERSION}:"
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    try:
        return TodoProgressPhase(value[len(prefix) :])
    except ValueError:
        return None


def current_projection_phase(
    rows: tuple[TodoProgressProjectionStepRecord, ...],
) -> TodoProgressPhase | None:
    """Return the active phase, or the last completed phase when inactive."""

    phase_rows = tuple(
        (row, phase_from_model_version(row.model_version)) for row in rows
    )
    visible = tuple((row, phase) for row, phase in phase_rows if phase is not None)
    for row, phase in reversed(visible):
        if row.status is not TodoProgressStageStatus.COMPLETED:
            return phase
    return visible[-1][1] if visible else None


def visible_projection_steps(
    rows: tuple[TodoProgressProjectionStepRecord, ...],
) -> tuple[TodoProgressProjectionStepRecord, ...]:
    """Prefer merged phase rows once a rollout has started producing them."""

    phase_rows = tuple(
        row for row in rows if phase_from_model_version(row.model_version) is not None
    )
    return phase_rows or rows


__all__ = [
    "TODO_PROGRESS_PHASE_MODEL_VERSION",
    "TodoProgressCursorRecord",
    "TodoProgressProjectionStepRecord",
    "TodoProgressStepProjection",
    "TodoProgressPhase",
    "current_projection_phase",
    "phase_from_model_version",
    "phase_model_version",
    "visible_projection_steps",
]

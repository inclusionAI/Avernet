"""Completion facts and status-history values for the Todo workbench."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from agentclaw.community.core.task.todos.models import TodoStatus

TodoCompletionSource = Literal["product_event", "platform_received", "manual"]


def todo_completion_source(value: str | None) -> TodoCompletionSource | None:
    """Keep persisted source values inside the closed completion contract."""

    if value in {"product_event", "platform_received", "manual"}:
        return value  # type: ignore[return-value]
    return None


@dataclass(frozen=True)
class TodoCompletion:
    """The completion fact written together with the completed status."""

    completed_at: datetime
    completion_synced_at: datetime
    completion_source: TodoCompletionSource
    completion_event_id: str
    occurred_at: datetime | None = None
    trigger_source: str = "product_state_sync"
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.completed_at.tzinfo is None or self.completion_synced_at.tzinfo is None:
            raise ValueError("completion timestamps must be timezone-aware")
        if not self.completion_event_id.strip():
            raise ValueError("completion_event_id is required")
        if self.occurred_at is not None and self.occurred_at.tzinfo is None:
            raise ValueError("completion occurred_at must be timezone-aware")


@dataclass(frozen=True)
class TodoStatusTransition:
    """One persisted Todo status change with its completion facts."""

    trigger_source: str
    synced_at: datetime
    occurred_at: datetime | None = None
    completion: TodoCompletion | None = None
    reason: str | None = None
    actor_id: str | None = None


@dataclass(frozen=True)
class TodoStatusHistoryRecord:
    """Read model for the append-only Todo status history."""

    history_id: str
    todo_id: str
    from_status: TodoStatus | None
    to_status: TodoStatus
    trigger_source: str
    occurred_at: datetime | None
    synced_at: datetime
    completed_at: datetime | None
    completion_source: str | None
    completion_event_id: str | None
    reason: str | None
    actor_id: str | None
    created_at: datetime


__all__ = [
    "TodoCompletion",
    "TodoCompletionSource",
    "TodoStatusHistoryRecord",
    "TodoStatusTransition",
    "todo_completion_source",
]

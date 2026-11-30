"""Result models for Product Todo state synchronization."""

from __future__ import annotations

from dataclasses import dataclass

from agentclaw.community.core.task.todos.notification_models import (
    TodoNotificationPublishStatus,
)


@dataclass(frozen=True, slots=True)
class TodoProductStateSyncResult:
    """One Todo-level synchronous reconciliation response."""

    todo_id: str
    synced: bool
    transitioned: bool
    notification_status: TodoNotificationPublishStatus | None


__all__ = ["TodoProductStateSyncResult"]

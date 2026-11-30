"""Service API contract for persisting and notifying one Product Todo state."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.models import TodoRecord
    from agentclaw.community.core.task.todos.product_state_sync_models import (
        TodoProductStateSyncResult,
    )


@runtime_checkable
class TodoProductStateSyncServiceProtocol(Protocol):
    """Reconcile one Product Todo and notify its Human boundary."""

    @abstractmethod
    async def sync_todo(
        self,
        *,
        todo: TodoRecord,
        now: datetime,
    ) -> TodoProductStateSyncResult: ...


__all__ = ["TodoProductStateSyncServiceProtocol"]

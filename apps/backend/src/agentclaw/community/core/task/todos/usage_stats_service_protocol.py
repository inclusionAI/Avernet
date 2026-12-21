"""Service contract for user-initiated Todo usage PV/UV statistics."""

from __future__ import annotations

from abc import abstractmethod
from datetime import date, datetime
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.usage_stats_models import (
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventRecord,
    TodoUsageQueryResult,
)


@runtime_checkable
class TodoUsageStatsServiceProtocol(Protocol):
    """Record explicit user actions and answer dimensional PV/UV queries."""

    @abstractmethod
    def record_event(
        self,
        *,
        action: TodoUsageAction,
        space_id: int,
        user_id: str,
        todo_id: str | None = None,
        client_event_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> TodoUsageEventRecord:
        """Record one user-initiated action; the caller must be a Space member."""
        ...

    @abstractmethod
    def query(
        self,
        *,
        actor_id: str,
        date_from: date | None = None,
        date_to: date | None = None,
        dimensions: tuple[TodoUsageDimension, ...] = (),
        action: TodoUsageAction | None = None,
        space_id: int | None = None,
        todo_id: str | None = None,
    ) -> TodoUsageQueryResult:
        """Return module totals and the requested dimensional buckets."""
        ...


__all__ = ["TodoUsageStatsServiceProtocol"]

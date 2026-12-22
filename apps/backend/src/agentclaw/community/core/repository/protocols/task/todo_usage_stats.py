"""Persistence contract for user-initiated Todo usage PV/UV statistics."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.usage_stats_models import (
        TodoUsageEventRecord,
        TodoUsageEventWrite,
        TodoUsageQuery,
        TodoUsageQueryResult,
    )


@runtime_checkable
class TodoUsageStatsRepositoryProtocol(Protocol):
    """Persist usage events and aggregate them for the query surface."""

    @abstractmethod
    def add_event(self, *, event: TodoUsageEventWrite) -> TodoUsageEventRecord:
        """Insert one usage event, returning the existing row for an idempotent retry."""
        ...

    @abstractmethod
    def aggregate(self, *, query: TodoUsageQuery) -> TodoUsageQueryResult:
        """Aggregate PV/UV under the query filters and dimensions."""
        ...


__all__ = ["TodoUsageStatsRepositoryProtocol"]

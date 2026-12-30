"""Persistence contract for tenant-scoped Todo follower relations."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.follower_models import (
        TodoFollowerOrigin,
        TodoFollowerRecord,
        TodoFollowerUpsertResult,
    )


@runtime_checkable
class TodoFollowerRepositoryProtocol(Protocol):
    """Read and write follower relations, always scoped by tenant and env."""

    @abstractmethod
    def follow(
        self,
        *,
        todo_id: str,
        user_id: str,
        user_name_snapshot: str,
        origin: TodoFollowerOrigin,
        created_by: str,
    ) -> TodoFollowerUpsertResult:
        """Create or restore the caller's active follow relation (idempotent)."""
        ...

    @abstractmethod
    def seed_follower(
        self,
        *,
        todo_id: str,
        user_id: str,
        user_name_snapshot: str,
        origin: TodoFollowerOrigin,
        created_by: str,
    ) -> TodoFollowerUpsertResult | None:
        """Insert a one-time seed relation; never revive an existing one."""
        ...

    @abstractmethod
    def unfollow(self, *, todo_id: str, user_id: str) -> TodoFollowerRecord | None:
        """Mark the caller's relation canceled; None when no row exists."""
        ...

    @abstractmethod
    def get_follower(self, *, todo_id: str, user_id: str) -> TodoFollowerRecord | None:
        """Return the persisted relation regardless of status."""
        ...

    @abstractmethod
    def is_following(self, *, todo_id: str, user_id: str) -> bool:
        """Return True only for an active relation."""
        ...

    @abstractmethod
    def list_active_followers(self, *, todo_id: str) -> tuple[TodoFollowerRecord, ...]:
        """Return active followers ordered by relation identity."""
        ...

    @abstractmethod
    def count_active_followers(self, *, todo_id: str) -> int:
        """Count active followers for one Todo."""
        ...


__all__ = ["TodoFollowerRepositoryProtocol"]

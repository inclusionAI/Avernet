"""Persistence contract for Todo user-action metrics events."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.user_action_event_models import (
        TodoUserActionEventAppendResult,
        TodoUserActionEventRecord,
    )


@runtime_checkable
class TodoUserActionEventRepositoryProtocol(Protocol):
    @abstractmethod
    def append_event(
        self, event: TodoUserActionEventRecord
    ) -> TodoUserActionEventAppendResult:
        """Append one immutable event and return its idempotency outcome."""

        ...


__all__ = ["TodoUserActionEventRepositoryProtocol"]

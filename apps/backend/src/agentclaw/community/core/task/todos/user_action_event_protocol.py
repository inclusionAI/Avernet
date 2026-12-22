"""Service API contract for Todo user-action metrics events."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventAppendResult,
    TodoUserActionEventName,
)


@runtime_checkable
class TodoUserActionEventServiceProtocol(Protocol):
    """Record one Human product-action without exposing persistence DTOs."""

    @abstractmethod
    async def record_event(
        self,
        *,
        event_id: str,
        event_name: TodoUserActionEventName | str,
        actor_id: str,
        space_id: int | None = None,
        todo_id: str | None = None,
    ) -> TodoUserActionEventAppendResult: ...


__all__ = ["TodoUserActionEventServiceProtocol"]

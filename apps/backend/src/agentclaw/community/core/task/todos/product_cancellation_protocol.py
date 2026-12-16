"""Service API for durable Product Todo shutdown requests."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
)


@runtime_checkable
class TodoProductCancellationServiceProtocol(Protocol):
    """Persist whole-Todo stop requests without waiting for the runtime."""

    @abstractmethod
    async def submit_stop_request(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        product_collet_id: int,
    ) -> TodoProductInteraction: ...

    @abstractmethod
    async def process_due_stop_requests(
        self,
        *,
        now: datetime,
        batch_size: int,
        retry_after: timedelta,
    ) -> dict[str, int]: ...


__all__ = ["TodoProductCancellationServiceProtocol"]

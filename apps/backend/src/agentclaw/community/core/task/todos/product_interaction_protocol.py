"""Service API contract for Todo Product Runtime interactions."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionPage,
)


@runtime_checkable
class TodoProductInteractionServiceProtocol(Protocol):
    """Persist and send Human interactions without exposing protocol DTOs."""

    @abstractmethod
    async def list_interactions(
        self,
        *,
        todo_id: str,
        actor_id: str,
        page: int = 1,
        page_size: int = 20,
    ) -> TodoProductInteractionPage: ...

    @abstractmethod
    async def send_interaction(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        client_request_id: str,
        message: str,
        reply_to_interaction_id: str | None = None,
    ) -> TodoProductInteraction: ...

    @abstractmethod
    async def submit_gate_failure(
        self,
        *,
        todo_id: str,
        actor_id: str,
        stage_rollout_id: int,
        feedback: str,
    ) -> TodoProductInteractionDeliveryState: ...

    @abstractmethod
    async def process_gate_failures(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | tuple[str, ...]]: ...

    @abstractmethod
    async def cancel_interaction(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        interaction_id: str,
    ) -> TodoProductInteraction: ...

    @abstractmethod
    async def expire_stale_interactions(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | tuple[str, ...]]: ...


__all__ = [
    "TodoProductInteractionDeliveryState",
    "TodoProductInteractionKind",
    "TodoProductInteractionServiceProtocol",
]

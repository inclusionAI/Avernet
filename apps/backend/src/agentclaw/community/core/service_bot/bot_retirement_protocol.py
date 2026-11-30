"""Administrator-only, durable Bot retirement Service API."""
from abc import abstractmethod
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class BotRetirementProtocol(Protocol):
    @abstractmethod
    def submit(
        self, *, actor_id: str, bot_id: str, owner_id: str, reason: str,
    ) -> dict[str, Any]:
        """Authorize a super-admin and enqueue one exact Bot; never imply completion."""
        ...

    @abstractmethod
    def status(self, *, actor_id: str, operation_id: int) -> dict[str, Any]:
        """Read a retirement in this deployment/tenant, after admin authorization."""
        ...

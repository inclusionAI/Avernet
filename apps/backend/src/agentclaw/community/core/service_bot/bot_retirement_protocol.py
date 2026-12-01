"""Administrator-only, durable Bot retirement Service API."""
from abc import abstractmethod
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class BotRetirementProtocol(Protocol):
    @abstractmethod
    def submit(
        self, *, actor_id: str, bot_id: str, owner_id: str, reason: str,
        delete_after_offline: bool = False,
    ) -> dict[str, Any]:
        """Service Bots default to offline only; explicit True also deletes.

        Personal Bots always retain existing logical deletion behavior.
        Acceptance is not completion; an active job's mode cannot change.
        """
        ...

    @abstractmethod
    def status(self, *, actor_id: str, operation_id: int) -> dict[str, Any]:
        """Read a retirement in this deployment/tenant, after admin authorization."""
        ...

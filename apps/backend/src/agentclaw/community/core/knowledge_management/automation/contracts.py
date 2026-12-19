"""Authenticated per-library automation policy Service API."""

from abc import abstractmethod
from typing import Protocol, runtime_checkable


@runtime_checkable
class KnowledgeAutoAuthorizationServiceProtocol(Protocol):
    @abstractmethod
    def get_policy(self, *, space_id: int, kb_id: str, actor_id: str) -> dict: ...

    @abstractmethod
    def set_policy(
        self,
        *,
        space_id: int,
        kb_id: str,
        actor_id: str,
        enabled: bool,
        expected_revision: int,
        operation_id: str,
    ) -> dict: ...

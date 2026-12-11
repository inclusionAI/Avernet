"""Policy persistence and source reads, not an authorization execution ledger."""

from abc import abstractmethod
from typing import Protocol


class KnowledgeAutomationRepository(Protocol):
    @abstractmethod
    def policy(self, space_id: int, kb_id: str) -> dict: ...

    @abstractmethod
    def set_policy(self, space_id: int, kb_id: str, **values) -> dict: ...

    @abstractmethod
    def policies(self, space_id: int, *, cursor: str, limit: int) -> dict: ...

    @abstractmethod
    def execution_status(self, task_id: int) -> str: ...

    @abstractmethod
    def current_bot(self, bot_pk: int) -> dict: ...

    @abstractmethod
    def resolve_personal_space(self, owner_id: str) -> int: ...

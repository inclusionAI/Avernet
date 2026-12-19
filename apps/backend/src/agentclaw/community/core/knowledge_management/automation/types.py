"""Small contracts for platform-owned authorization orchestration."""

from dataclasses import dataclass
from typing import Protocol

POLICY_TASK = "bot_knowledge_policy_fill"
PAGE_SIZE = 20


@dataclass(frozen=True)
class AutomationConfig:
    enabled: bool = False


class AutomationGrantAccess(Protocol):
    """Native grants delegated to the current library Owner, not the Bot Owner."""

    def catalog(self, *, space_id: int, cursor: str, limit: int) -> dict: ...

    def owner(self, *, space_id: int, kb_id: str) -> str: ...

    def states(
        self, *, kb_id: str, actor_id: str, identities: list[tuple[str, str]]
    ) -> list[dict]: ...

    def set_grant(
        self,
        *,
        kb_id: str,
        actor_id: str,
        bot_id: str,
        owner_id: str,
        granted: bool,
        expected_revision: int,
    ) -> dict: ...

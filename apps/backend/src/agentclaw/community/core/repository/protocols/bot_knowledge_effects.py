"""Repository-internal same-transaction capture, never a network/plugin API."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, ContextManager, Protocol, runtime_checkable

from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
        BotKnowledgeSubject,
    )
from agentclaw.community.plugin_api.database import DatabasePlugin


@runtime_checkable
class BotKnowledgePersistenceEffects(Protocol):
    @abstractmethod
    def transaction(self, database: DatabasePlugin) -> ContextManager[Session]: ...

    @abstractmethod
    def record(
        self,
        session: Session,
        *,
        bot_pk: int,
        environment: str,
        avernet_tenant: str,
        before: BotKnowledgeSubject | None,
        after: BotKnowledgeSubject | None,
    ) -> None: ...

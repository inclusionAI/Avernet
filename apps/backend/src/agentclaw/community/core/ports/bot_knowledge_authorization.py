"""At-least-once lifecycle task execution; ordering is not a queue guarantee."""

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.ports.bot_knowledge_lifecycle import BotKnowledgeTransition


class BotKnowledgeAuthorizationNotReady(RuntimeError):
    """The external authorization integration is unavailable; retry the task."""


@runtime_checkable
class BotKnowledgeTransitionExecutor(Protocol):
    @abstractmethod
    def apply(self, change: BotKnowledgeTransition) -> None:
        """Execute the transition or raise for existing Worker retry.

        No per-Bot FIFO, manual-priority ledger, saved progress or uncertain
        command reservation is provided. Retries start again, reading current
        source and grant states. Actual Provider permissions remain authoritative.
        """

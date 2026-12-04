"""Default unavailable integration: no pretend grants or external startup I/O."""

from agentclaw.community.core.ports.bot_knowledge_authorization import (
    BotKnowledgeAuthorizationNotReady,
    BotKnowledgeTransitionExecutor,
)
from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
    BotKnowledgeTransition,
)


class UnavailableBotKnowledgeTransitionExecutor(BotKnowledgeTransitionExecutor):
    def apply(self, change: BotKnowledgeTransition) -> None:
        raise BotKnowledgeAuthorizationNotReady("bot knowledge authorization not ready")

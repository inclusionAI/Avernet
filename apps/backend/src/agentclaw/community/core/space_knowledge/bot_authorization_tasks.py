"""One handler for persisted Bot scope changes; no lifecycle-side grant calls."""

from agentclaw.community.core.ports.bot_knowledge_authorization import (
    BotKnowledgeAuthorizationNotReady,
    BotKnowledgeTransitionExecutor,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.types import Complete, Fail, Retry
from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
    TASK_TYPE,
    BotKnowledgeTransition,
)
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope


class BotKnowledgeLifecycleTaskHandler:
    task_type = TASK_TYPE

    def __init__(
        self, executor: BotKnowledgeTransitionExecutor, *, environment: str, app: str
    ) -> None:
        self._executor, self._environment, self._app = executor, environment, app

    def handle(self, payload):
        try:
            change = BotKnowledgeTransition.from_payload(payload)
        except (ValueError, TypeError):
            return Fail(error="invalid bot knowledge lifecycle payload")
        if change.environment != self._environment or change.app != self._app:
            return Fail(error="bot knowledge lifecycle scope mismatch")
        try:
            # The shared queue does not implicitly restore the source tenant.
            with avernet_tenant_scope(change.avernet_tenant):
                self._executor.apply(change)
        except BotKnowledgeAuthorizationNotReady:
            return Retry(error="bot knowledge authorization not ready")
        except Exception:
            # Do not persist raw SQL/RPC errors or source identity payloads.
            return Retry(error="bot knowledge authorization execution pending")
        return Complete()


class BotKnowledgeLifecycleRegistration(LifecycleBase):
    def __init__(
        self, registry: HandlerRegistry, handler: BotKnowledgeLifecycleTaskHandler
    ) -> None:
        self._registry, self._handler = registry, handler

    async def bootstrap(self) -> None:
        # Registration happens even with capture disabled, so retained messages
        # do not become unknown task types during a delivery pause.
        self._registry.register(self._handler)

"""Neutral assembly for Todo assistants and durable deferred mode recovery."""

from injector import Injector, Module, provider, singleton

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    PendingModeRecovery,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    BotRepositoryRolloutIdentity,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.mode_prediction import (
    TodoModePredictor,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)


class TodoPlatformAutoModule(Module):
    @singleton
    @provider
    def predictor(
        self, configs: TaskConfigRepositoryProtocol, injector: Injector
    ) -> TodoModePredictor:
        # Only absence is optional; failure of an explicitly installed provider propagates.
        delivery = (
            injector.get(OpenApiBotDeliveryPort)
            if injector.binder.has_explicit_binding_for(OpenApiBotDeliveryPort)
            else None
        )
        bots = (
            injector.get(BotRepository)
            if injector.binder.has_explicit_binding_for(BotRepository)
            else None
        )
        return TodoModePredictor(
            configs, delivery, BotRepositoryRolloutIdentity(bots) if bots else None
        )

    @singleton
    @provider
    def service(
        self, runtime: DslProductRuntime, predictor: TodoModePredictor
    ) -> PlatformAutoService:
        return PlatformAutoService(runtime, predictor)

    @singleton
    @provider
    def recovery(self, service: PlatformAutoService) -> PendingModeRecovery:
        return service

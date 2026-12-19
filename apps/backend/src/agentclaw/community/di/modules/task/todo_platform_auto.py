"""Neutral assembly for Todo assistants and durable deferred mode recovery."""

from injector import Injector, Module, provider, singleton

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.candidate_scope import (
    TodoCandidateScopeHook,
    TODO_CANDIDATE_HOOK,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
)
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
from agentclaw.community.utils.env_utils import get_current_env


class TodoPlatformAutoModule(Module):
    @singleton
    @provider
    def candidate_scopes(self, injector: Injector) -> CandidateScopePolicy:
        # Product-only installations can use public discovery without the Todo
        # infrastructure. A Todo binding still fails closed if its hook is absent.
        todo_dependencies = (
            TodoRepositoryProtocol,
            BotRepository,
            SpaceAccessServiceProtocol,
        )
        # Installed provider failures are errors, not an absent hook/public fallback.
        hooks = {}
        if injector.binder.has_explicit_binding_for(BotRepository):
            from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
                INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
                TASK_BUSINESS_CANDIDATE_HOOK,
                InitiatorBotSpaceCandidateScopeHook,
                TaskCandidateScopeHook,
            )

            bots = injector.get(BotRepository)
            hooks[INITIATOR_BOT_SPACE_CANDIDATE_HOOK] = InitiatorBotSpaceCandidateScopeHook(bots)
            # Keep the resolver installed for previously admitted instances.
            hooks[TASK_BUSINESS_CANDIDATE_HOOK] = TaskCandidateScopeHook(bots, get_current_env())
        if all(
            injector.binder.has_explicit_binding_for(protocol)
            for protocol in todo_dependencies
        ):
            hooks[TODO_CANDIDATE_HOOK] = TodoCandidateScopeHook(
                injector.get(TodoRepositoryProtocol),
                injector.get(BotRepository),
                injector.get(SpaceAccessServiceProtocol),
            )
        return CandidateScopePolicy(hooks)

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

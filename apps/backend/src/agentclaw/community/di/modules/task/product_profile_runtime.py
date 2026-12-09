"""Composition root for the product runtime and hosted capability ports.

Every profile uses the same product runtime assembly. The shared Avernet
composition root installs OpenAPI delivery from the neutral config/secret ports;
infrastructure supplies BotRepository and the notification sender. Missing
capabilities fail closed; installed provider failures are diagnosed separately.
"""

from injector import Module, inject, provider, singleton
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)
from injector import Injector
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)

from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.log import get_logger
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.task_runner.client.bcs_bot_token_provider import (
    BcsBotTokenProvider,
)
from agentclaw.community.core.task.task_runner.client.ports import BcsClientPort
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
    OwnerProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_publication import (
    AuthenticatedProfilePublication,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_use import (
    AuthenticatedProductProfileUse,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
    ClarificationSessionDeliveryPort,
    RolloutExecutionPort,
    RolloutInteractionPort,
    StageSessionMessagesPort,
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l5_methods.clarification_delivery import (
    OpenApiClarificationSessionDelivery,
    UnavailableClarificationSessionDelivery,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_progress_protocol import (
    RolloutProgressServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
    RolloutEngine,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_worker import (
    RolloutIntentWorker,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    AdaptiveProductFeedbackInteraction,
    AdaptiveStageImprovementStrategy,
    BotRepositoryRolloutIdentity,
    ChannelFeedbackNotifications,
    FeedbackShutdownInteraction,
    OpenApiCandidateIsolation,
    BotProductRuntimeAuthorization,
    OpenApiProgressEvidence,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    MultiRolloutStrategyPort,
    MultiRolloutIsolationPort,
    MultiRolloutNotificationPort,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_capabilities import (
    UnavailableMultiRolloutStrategy,
    UnavailableMultiRolloutIsolation,
    UnavailableMultiRolloutNotifications,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_controller import (
    MultiRolloutController,
)
from agentclaw.community.core.task.context_collab.l5_methods.openapi_rollout_execution import (
    OpenApiRolloutExecution,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.session_messages import (
    BcsStageSessionMessages,
    OpenApiStageSessionMessages,
    RoutedStageSessionMessages,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.replanning_conversations import (
    SqlReplanningConversations,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_business_repository_adapter import (
    ProductBusinessRepositoryAdapter,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_profile_config_repository import (
    SqlProductProfileConfigRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.config_admin import (
    ProductProfileConfigAdmin,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_repository import (
    SqlProductBusinessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
    ProductProfileRepository,
    ProductProfileConfigRepository,
    ProductInteractionActivity,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_skills import (
    ProductProfileCandidateSkills,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
    ProductProfileConfigAdminProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.capabilities import (
    UnavailableRolloutExecution,
)


logger = get_logger()


class ProductProfileRuntimeModule(Module):
    """Install the same product logic and resolve only installed host ports."""

    def configure(self, binder):
        from .collet_harness import ColletHarnessModule

        binder.install(ColletHarnessModule())
        from .collaboration_dsl import CollaborationDslModule

        binder.install(CollaborationDslModule())
        from .todo_platform_auto import TodoPlatformAutoModule

        binder.install(TodoPlatformAutoModule())

    @staticmethod
    def _optional(injector: Injector, interface):
        try:
            return injector.get(interface)
        except Exception as exc:
            installed = injector.binder.has_explicit_binding_for(interface)
            logger.info(
                "CONTEXT_COLLAB， runtime.dependency.%s dependency=%s error_type=%s",
                "failed" if installed else "unavailable",
                interface.__name__,
                type(exc).__name__,
            )
            if installed:
                # An installed provider failing is not an absent capability.
                # Preserve a redacted domain error, never its private payload.
                from agentclaw.community.core.task.context_collab.errors import (
                    ContextCollabValidationError,
                )

                raise ContextCollabValidationError(
                    f"product runtime dependency {interface.__name__} initialization failed"
                ) from None
            return None

    @singleton
    @provider
    @inject
    def authorization(self, injector: Injector) -> ProductRuntimeAuthorization:
        bots = self._optional(injector, BotRepository)
        if bots is None:
            return OwnerProductRuntimeAuthorization()
        return BotProductRuntimeAuthorization(BotRepositoryRolloutIdentity(bots))

    @singleton
    @provider
    @inject
    def execution(self, injector: Injector) -> RolloutExecutionPort:
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        bots = self._optional(injector, BotRepository)
        if bot is None or bots is None:
            logger.info(
                "CONTEXT_COLLAB， runtime.execution.unavailable delivery_available=%s bot_repository_available=%s",
                bot is not None,
                bots is not None,
            )
            return UnavailableRolloutExecution()
        logger.info("CONTEXT_COLLAB， runtime.execution.configured")
        return OpenApiRolloutExecution(
            bot,
            BotRepositoryRolloutIdentity(bots),
            OpenApiProgressEvidence(),
        )

    @singleton
    @provider
    @inject
    def strategy(self, injector: Injector) -> MultiRolloutStrategyPort:
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        bots = self._optional(injector, BotRepository)
        if bot is None or bots is None:
            return UnavailableMultiRolloutStrategy()
        configs = self._optional(injector, TaskConfigRepositoryProtocol)
        if configs is None:
            return UnavailableMultiRolloutStrategy()
        if self._optional(injector, DatabasePlugin) is None:
            return UnavailableMultiRolloutStrategy()
        identities = BotRepositoryRolloutIdentity(bots)
        conversations = SqlReplanningConversations(
            injector.get(SqlProductBusinessRepository)
        )
        return AdaptiveStageImprovementStrategy(
            bot, identities, configs, get_current_env(), conversations
        )

    @singleton
    @provider
    @inject
    def isolation(self, injector: Injector) -> MultiRolloutIsolationPort:
        bots = self._optional(injector, BotRepository)
        if bots is None:
            return UnavailableMultiRolloutIsolation()
        return OpenApiCandidateIsolation(BotRepositoryRolloutIdentity(bots))

    @singleton
    @provider
    @inject
    def notifications(self, injector: Injector) -> MultiRolloutNotificationPort:
        sender = self._optional(injector, NotifyMessagesProvider)
        if sender is None:
            return UnavailableMultiRolloutNotifications()
        return ChannelFeedbackNotifications(sender)

    @singleton
    @provider
    @inject
    def interaction(self, strategy: MultiRolloutStrategyPort) -> RolloutInteractionPort:
        if type(strategy) is AdaptiveStageImprovementStrategy:
            return AdaptiveProductFeedbackInteraction(strategy)
        return FeedbackShutdownInteraction()

    @singleton
    @provider
    @inject
    def messages(self, injector: Injector) -> StageSessionMessagesPort:
        """Route persisted session reads to installed host providers.

        OpenAPI and BCS availability may differ by deployment. When neither
        provider is installed, retain an intentionally empty routing table so
        callers fail closed instead of receiving a fabricated blank session.
        """
        providers: dict[str, object] = {}
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        if bot is not None:
            providers["openapi_bot"] = OpenApiStageSessionMessages(bot)
        bcs = self._optional(injector, BcsClientPort)
        if bcs is not None:
            tokens = self._optional(injector, BcsBotTokenProvider)
            if tokens is not None:
                providers["bcs"] = BcsStageSessionMessages(bcs, tokens)
        return RoutedStageSessionMessages(providers)

    @singleton
    @provider
    @inject
    def clarification_delivery(
        self, injector: Injector
    ) -> ClarificationSessionDeliveryPort:
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        if bot is None:
            return UnavailableClarificationSessionDelivery()
        return OpenApiClarificationSessionDelivery(bot)

    @singleton
    @provider
    def business_repository(self, db: DatabasePlugin) -> SqlProductBusinessRepository:
        return SqlProductBusinessRepository(
            db,
            AuthenticatedProfilePublication(),
            AuthenticatedProductProfileUse(),
            OwnerProductRuntimeAuthorization(),
        )

    @singleton
    @provider
    def profile_config_repository(
        self, db: DatabasePlugin
    ) -> ProductProfileConfigRepository:
        return SqlProductProfileConfigRepository(db)

    @singleton
    @provider
    def profile_config_admin(
        self, repository: ProductProfileConfigRepository
    ) -> ProductProfileConfigAdminProtocol:
        return ProductProfileConfigAdmin(repository)

    @singleton
    @provider
    def profile_repository(
        self, repository: SqlProductBusinessRepository
    ) -> ProductProfileRepository:
        return ProductBusinessRepositoryAdapter(repository)

    @singleton
    @provider
    def rollout_repository(
        self, repository: SqlProductBusinessRepository
    ) -> RolloutRepository:
        return ProductBusinessRepositoryAdapter(repository)

    @singleton
    @provider
    def multi_controller(
        self,
        repository: RolloutRepository,
        strategy: MultiRolloutStrategyPort,
        isolation: MultiRolloutIsolationPort,
        notifications: MultiRolloutNotificationPort,
        authorization: ProductRuntimeAuthorization,
        interaction: RolloutInteractionPort,
    ) -> MultiRolloutController:
        return MultiRolloutController(
            repository, strategy, isolation, notifications, authorization, interaction
        )

    @singleton
    @provider
    @inject
    def candidate_skills(
        self, injector: Injector, configs: TaskConfigRepositoryProtocol
    ) -> ProductProfileCandidateSkills:
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        bots = self._optional(injector, BotRepository)
        return ProductProfileCandidateSkills(
            configs,
            get_current_env(),
            bot,
            BotRepositoryRolloutIdentity(bots) if bots is not None else None,
        )

    @singleton
    @provider
    def service(
        self,
        repository: ProductProfileRepository,
        authorization: ProductRuntimeAuthorization,
        execution: RolloutExecutionPort,
        interaction: RolloutInteractionPort,
        messages: StageSessionMessagesPort,
        multi_rollout: MultiRolloutController,
        candidate_skills: ProductProfileCandidateSkills,
        activity: ProductInteractionActivity,
        collaboration_runtime: DslProductRuntime,
        platform_auto: PlatformAutoService,
    ) -> ProductProfileServiceProtocol:
        return ProductProfileService(
            repository,
            authorization,
            execution,
            interaction,
            messages,
            multi_rollout,
            candidate_skills=candidate_skills,
            activity=activity,
            collaboration_runtime=collaboration_runtime,
            platform_auto=platform_auto,
        )

    @singleton
    @provider
    def engine(
        self,
        repository: RolloutRepository,
        execution: RolloutExecutionPort,
        authorization: ProductRuntimeAuthorization,
        isolation: MultiRolloutIsolationPort,
        clarification_delivery: ClarificationSessionDeliveryPort,
    ) -> RolloutEngine:
        return RolloutEngine(
            repository,
            execution,
            authorization,
            isolation,
            clarification_delivery,
        )

    @singleton
    @provider
    def worker(
        self,
        repository: RolloutRepository,
        engine: RolloutEngine,
        execution: RolloutExecutionPort,
        multi_rollout: MultiRolloutController,
    ) -> RolloutIntentWorker:
        return RolloutIntentWorker(repository, engine, execution, multi_rollout)

    @singleton
    @provider
    def progress(self, engine: RolloutEngine) -> RolloutProgressServiceProtocol:
        return engine

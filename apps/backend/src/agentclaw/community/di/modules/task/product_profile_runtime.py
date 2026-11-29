"""Composition root for the product runtime and hosted capability ports.

Every profile uses the same product runtime assembly. Infrastructure modules
decide whether ``OpenApiBotDeliveryPort``/``BotRepository``/the notification sender are
installed; when one required port is absent this module keeps the corresponding
fail-closed default rather than simulating runtime operation.
"""

from injector import Module, inject, provider, singleton
from injector import Injector

from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.task_runner.client.bcs_bot_token_provider import (
    BcsBotTokenProvider,
)
from agentclaw.community.core.task.task_runner.client.ports import BcsClientPort
from agentclaw.community.di.config import OpenApiBotConfig
from agentclaw.community.utils.env_utils import get_current_env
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
    RolloutExecutionPort,
    RolloutInteractionPort,
    StageSessionMessagesPort,
    RolloutRepository,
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
    OwnedBotProductRuntimeAuthorization,
    SignedOpenApiEvidence,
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
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_business_repository_adapter import (
    ProductBusinessRepositoryAdapter,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_repository import (
    SqlProductBusinessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
    ProductProfileRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.capabilities import (
    UnavailableRolloutExecution,
)


class ProductProfileRuntimeModule(Module):
    """Install the same product logic and resolve only installed host ports."""

    @staticmethod
    def _optional(injector: Injector, interface):
        try:
            return injector.get(interface)
        except Exception:  # noqa: BLE001 standalone injector has no work-row binding
            return None

    @singleton
    @provider
    @inject
    def openapi_bot_delivery(self, injector: Injector) -> OpenApiBotDeliveryPort:
        """Construct the Product Runtime's L1 BaaS Open-API delivery implementation."""

        cfg = self._optional(injector, OpenApiBotConfig)
        if cfg is None:
            return None  # type: ignore[return-value]
        api_key = (
            cfg.api_key_secret_prod
            if get_current_env() == "prod"
            else cfg.api_key_secret
        )
        base_url = cfg.base_url_pre if get_current_env() == "pre" else cfg.base_url
        if not base_url or not api_key:
            return None  # type: ignore[return-value]
        return L1OpenApiBotDelivery(base_url=base_url, api_key=api_key)

    @singleton
    @provider
    @inject
    def authorization(self, injector: Injector) -> ProductRuntimeAuthorization:
        bots = self._optional(injector, BotRepository)
        if bots is None:
            return OwnerProductRuntimeAuthorization()
        return OwnedBotProductRuntimeAuthorization(BotRepositoryRolloutIdentity(bots))

    @singleton
    @provider
    @inject
    def execution(self, injector: Injector) -> RolloutExecutionPort:
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        bots = self._optional(injector, BotRepository)
        if bot is None or bots is None:
            return UnavailableRolloutExecution()
        return OpenApiRolloutExecution(
            bot,
            BotRepositoryRolloutIdentity(bots),
            SignedOpenApiEvidence(),
        )

    @singleton
    @provider
    @inject
    def strategy(self, injector: Injector) -> MultiRolloutStrategyPort:
        bot = self._optional(injector, OpenApiBotDeliveryPort)
        bots = self._optional(injector, BotRepository)
        if bot is None or bots is None:
            return UnavailableMultiRolloutStrategy()
        identities = BotRepositoryRolloutIdentity(bots)
        return AdaptiveStageImprovementStrategy(bot, identities)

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
    def business_repository(self, db: DatabasePlugin) -> SqlProductBusinessRepository:
        return SqlProductBusinessRepository(
            db,
            AuthenticatedProfilePublication(),
            AuthenticatedProductProfileUse(),
            OwnerProductRuntimeAuthorization(),
        )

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
    def service(
        self,
        repository: ProductProfileRepository,
        authorization: ProductRuntimeAuthorization,
        execution: RolloutExecutionPort,
        interaction: RolloutInteractionPort,
        messages: StageSessionMessagesPort,
        multi_rollout: MultiRolloutController,
    ) -> ProductProfileServiceProtocol:
        return ProductProfileService(
            repository,
            authorization,
            execution,
            interaction,
            messages,
            multi_rollout,
        )

    @singleton
    @provider
    def engine(
        self,
        repository: RolloutRepository,
        execution: RolloutExecutionPort,
        authorization: ProductRuntimeAuthorization,
        isolation: MultiRolloutIsolationPort,
    ) -> RolloutEngine:
        return RolloutEngine(repository, execution, authorization, isolation)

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

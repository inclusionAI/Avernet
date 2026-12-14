"""Default closed knowledge boundary; deployments may replace the provider/sync."""

from injector import Binder, Module, inject, provider, singleton

from agentclaw.community.di.space_knowledge_capture_config import (
    SpaceKnowledgeCaptureConfig,
)
from agentclaw.community.di.modules.config_module import read_user_config
from agentclaw.community.core.repository.protocols.space_persistence_effects import (
    SpacePersistenceEffects,
)
from agentclaw.community.core.repository.implementations.spaces.persistence_effects import (
    NoKnowledgeSpacePersistenceEffects,
)
from agentclaw.community.core.repository.implementations.spaces.knowledge_effects import (
    KnowledgeSpacePersistenceEffects,
)
from agentclaw.community.core.space_knowledge.capture_guard import (
    SpaceKnowledgeCaptureGuard,
)
from agentclaw.community.core.space_knowledge.capture_lifecycle import (
    SpaceKnowledgeCaptureLifecycle,
)
from agentclaw.community.plugin_api.database import DatabasePlugin

from agentclaw.community.core.repository.protocols.platform import (
    TaskQueueRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.spaces import (
    SpaceKnowledgeSyncRepositoryProtocol,
)
from agentclaw.community.core.repository.implementations.spaces.knowledge_sync import (
    SpaceKnowledgeSyncRepository,
)
from agentclaw.community.core.space_knowledge.membership_sync import (
    SpaceMembershipSynchronizer,
)
from agentclaw.community.core.space_knowledge.membership_tasks import (
    SpaceMembershipSyncLifecycle,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.di.config import TaskQueueConfig
from agentclaw.community.plugin_api.space_membership import SpaceMembershipSink
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

from agentclaw.community.api.space_knowledge_service import (
    SpaceKnowledgeServiceProtocol,
)
from agentclaw.community.core.space_knowledge.service import SpaceKnowledgeService
from agentclaw.community.plugin_api.space_knowledge import (
    SpaceKnowledgeProvider,
    SpaceKnowledgeSync,
)
from agentclaw.community.plugins.unavailable.space_knowledge import (
    DisabledSpaceKnowledgeProvider,
    DisabledSpaceKnowledgeSync,
    DisabledSpaceMembershipSink,
)

from agentclaw.community.di.bot_knowledge_lifecycle_config import (
    BotKnowledgeLifecycleConfig,
)
from agentclaw.community.core.repository.protocols.bot_knowledge_effects import (
    BotKnowledgePersistenceEffects,
)
from agentclaw.community.core.repository.implementations.bot.knowledge_effects import (
    NoBotKnowledgePersistenceEffects,
    QueuedBotKnowledgePersistenceEffects,
)
from agentclaw.community.core.ports.bot_knowledge_authorization import (
    BotKnowledgeTransitionExecutor,
)
from agentclaw.community.adapters.knowledge_platform.automation import (
    OwnerAutomationGrantAccess,
)
from agentclaw.community.adapters.knowledge_platform.catalog import EcbKnowledgeClient
from agentclaw.community.adapters.knowledge_platform.bot_authorization_lifecycle import (
    UnavailableBotKnowledgeTransitionExecutor,
)
from agentclaw.community.core.space_knowledge.bot_authorization_tasks import (
    BotKnowledgeLifecycleTaskHandler,
    BotKnowledgeLifecycleRegistration,
)

from agentclaw.community.core.knowledge_management.automation.types import (
    AutomationConfig,
    AutomationGrantAccess,
)
from agentclaw.community.core.knowledge_management.automation.executor import (
    KnowledgeAutomationExecutor,
)
from agentclaw.community.core.knowledge_management.automation.policy import (
    KnowledgeAutoAuthorizationService,
)
from agentclaw.community.core.knowledge_management.automation.tasks import (
    KnowledgePolicyFillHandler,
    KnowledgePolicyFillRegistration,
)
from agentclaw.community.core.repository.protocols.knowledge_automation import (
    KnowledgeAutomationRepository,
)
from agentclaw.community.core.repository.implementations.config.knowledge_automation import (
    SqlKnowledgeAutomationRepository,
)
from agentclaw.community.core.knowledge_management.repository.source import (
    KnowledgeSourceRepository,
)
from agentclaw.community.core.knowledge_management.ports import (
    KnowledgeIdentityResolver,
)
from agentclaw.community.api.knowledge_management_service import (
    KnowledgeManagementServiceProtocol,
)
from agentclaw.community.api.knowledge_automation_service import (
    KnowledgeAutoAuthorizationServiceProtocol,
)

logger = get_logger()


class SpaceKnowledgeModule(Module):
    def configure(self, binder: Binder) -> None:
        binder.bind(
            SpaceMembershipSink, to=DisabledSpaceMembershipSink, scope=singleton
        )
        binder.bind(
            SpaceKnowledgeSyncRepositoryProtocol,
            to=SpaceKnowledgeSyncRepository,
            scope=singleton,
        )
        binder.bind(
            SpaceKnowledgeProvider, to=DisabledSpaceKnowledgeProvider, scope=singleton
        )
        binder.bind(SpaceKnowledgeSync, to=DisabledSpaceKnowledgeSync, scope=singleton)
        binder.bind(
            SpaceKnowledgeServiceProtocol, to=SpaceKnowledgeService, scope=singleton
        )

    @singleton
    @provider
    def capture_config(self) -> SpaceKnowledgeCaptureConfig:
        raw = read_user_config().get("space_knowledge_capture", {})
        if isinstance(raw, dict) and set(raw) <= {"enabled"}:
            enabled = raw.get("enabled", False)
            if type(enabled) is bool:
                return SpaceKnowledgeCaptureConfig(enabled=enabled)
        # A malformed block must not abort boot. Fail closed to disabled capture
        # instead of guessing an enabled value from an invalid shape.
        logger.warning("invalid space_knowledge_capture block; capture disabled")
        return SpaceKnowledgeCaptureConfig(enabled=False)

    @singleton
    @provider
    @inject
    def capture_lifecycle(
        self,
        database: DatabasePlugin,
        config: SpaceKnowledgeCaptureConfig,
        sink: SpaceMembershipSink,
    ) -> SpaceKnowledgeCaptureLifecycle:
        effects = (
            KnowledgeSpacePersistenceEffects()
            if config.enabled
            else NoKnowledgeSpacePersistenceEffects()
        )
        return SpaceKnowledgeCaptureLifecycle(
            database,
            effects,
            sink,
            enabled=config.enabled,
            environment=get_current_env(),
        )

    @singleton
    @provider
    @inject
    def persistence_effects(
        self, capture: SpaceKnowledgeCaptureLifecycle
    ) -> SpacePersistenceEffects:
        return capture

    @singleton
    @provider
    @inject
    def capture_guard(
        self, capture: SpaceKnowledgeCaptureLifecycle
    ) -> SpaceKnowledgeCaptureGuard:
        return capture

    @singleton
    @provider
    @inject
    def membership_synchronizer(
        self,
        repository: SpaceKnowledgeSyncRepositoryProtocol,
        sink: SpaceMembershipSink,
        config: TaskQueueConfig,
        queue: TaskQueueRepositoryProtocol,
    ) -> SpaceMembershipSynchronizer:
        return SpaceMembershipSynchronizer(repository, sink, config.app, queue)

    @singleton
    @provider
    @inject
    def membership_lifecycle(
        self, registry: HandlerRegistry, sync: SpaceMembershipSynchronizer
    ) -> SpaceMembershipSyncLifecycle:
        return SpaceMembershipSyncLifecycle(registry, sync, get_current_env())

    @singleton
    @provider
    def bot_knowledge_config(self) -> BotKnowledgeLifecycleConfig:
        raw = read_user_config().get("bot_knowledge_lifecycle", {})
        if isinstance(raw, dict) and set(raw) <= {"capture_enabled"}:
            enabled = raw.get("capture_enabled", False)
            if type(enabled) is bool:
                return BotKnowledgeLifecycleConfig(capture_enabled=enabled)
        raise ValueError(
            "bot_knowledge_lifecycle must contain only boolean capture_enabled"
        )

    @singleton
    @provider
    @inject
    def bot_knowledge_effects(
        self,
        config: BotKnowledgeLifecycleConfig,
        queue: TaskQueueConfig,
    ) -> BotKnowledgePersistenceEffects:
        if config.capture_enabled:
            return QueuedBotKnowledgePersistenceEffects(app=queue.app)
        return NoBotKnowledgePersistenceEffects()

    @singleton
    @provider
    @inject
    def bot_knowledge_handler(
        self,
        executor: BotKnowledgeTransitionExecutor,
        queue: TaskQueueConfig,
    ) -> BotKnowledgeLifecycleTaskHandler:
        return BotKnowledgeLifecycleTaskHandler(
            executor,
            environment=get_current_env(),
            app=queue.app,
        )

    @singleton
    @provider
    @inject
    def bot_knowledge_registration(
        self,
        registry: HandlerRegistry,
        handler: BotKnowledgeLifecycleTaskHandler,
    ) -> BotKnowledgeLifecycleRegistration:
        return BotKnowledgeLifecycleRegistration(registry, handler)

    @singleton
    @provider
    def automation_config(
        self, lifecycle: BotKnowledgeLifecycleConfig
    ) -> AutomationConfig:
        return AutomationConfig(enabled=lifecycle.capture_enabled)

    @singleton
    @provider
    def automation_repository(
        self, db: DatabasePlugin, queue: TaskQueueConfig
    ) -> KnowledgeAutomationRepository:
        return SqlKnowledgeAutomationRepository(
            db, env=get_current_env(), app=queue.app
        )

    @singleton
    @provider
    def automation_access(
        self,
        remote: EcbKnowledgeClient,
        identities: KnowledgeIdentityResolver,
        source: KnowledgeSourceRepository,
    ) -> AutomationGrantAccess:
        return OwnerAutomationGrantAccess(remote, identities, source)

    @singleton
    @provider
    def automation_executor(
        self,
        repository: KnowledgeAutomationRepository,
        access: AutomationGrantAccess,
        source: KnowledgeSourceRepository,
    ) -> KnowledgeAutomationExecutor:
        return KnowledgeAutomationExecutor(repository, access, source)

    @singleton
    @provider
    def transition_executor(
        self, config: AutomationConfig, executor: KnowledgeAutomationExecutor
    ) -> BotKnowledgeTransitionExecutor:
        return (
            executor if config.enabled else UnavailableBotKnowledgeTransitionExecutor()
        )

    @singleton
    @provider
    def automation_service(
        self,
        repository: KnowledgeAutomationRepository,
        management: KnowledgeManagementServiceProtocol,
        spaces: SpaceKnowledgeServiceProtocol,
        identities: KnowledgeIdentityResolver,
        config: AutomationConfig,
    ) -> KnowledgeAutoAuthorizationServiceProtocol:
        return KnowledgeAutoAuthorizationService(
            repository, management, spaces, identities, config=config
        )

    @singleton
    @provider
    def fill_handler(
        self,
        executor: KnowledgeAutomationExecutor,
        queue: TaskQueueConfig,
        config: AutomationConfig,
    ) -> KnowledgePolicyFillHandler:
        return KnowledgePolicyFillHandler(
            executor,
            environment=get_current_env(),
            app=queue.app,
            enabled=config.enabled,
        )

    @singleton
    @provider
    def fill_registration(
        self, registry: HandlerRegistry, handler: KnowledgePolicyFillHandler
    ) -> KnowledgePolicyFillRegistration:
        return KnowledgePolicyFillRegistration(registry, handler)

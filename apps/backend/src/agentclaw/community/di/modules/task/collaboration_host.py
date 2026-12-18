"""Production DSL Host assembly. No generic Bot repository behavior changes."""

from injector import Injector, Module, provider, singleton
from agentclaw.community.api.bot_discover_service import BotDiscoverServiceProtocol
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolverProtocol,
)
from agentclaw.community.core.repository.protocols.skills_pool import (
    SkillsPoolLayoutRepositoryProtocol,
)
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.skills_pool.ports import SkillsPoolRuntimeProtocol
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationHost,
    CollaborationTaskBridge,
    CollaborationSchedulerReadiness,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.storage import (
    CollaborationStorage,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
    UnavailableCollaborationHost,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.journal import (
    HostJournal,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.candidates import (
    HostCandidates,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.groups import (
    HostGroups,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.service import (
    ProductionCollaborationHost,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.task_bridge import (
    TaskBridge,
)
from agentclaw.community.api.bot_public_service import BotPublicServiceProtocol
from agentclaw.community.core.task.task_runner.client.ports import BcsClientPort
from agentclaw.community.core.task.task_runner.client.bcs_bot_token_provider import (
    BcsBotTokenProvider,
)
from .collaboration_dsl import DslPlatformConfiguration


class CollaborationHostModule(Module):
    @singleton
    @provider
    def readiness(self) -> CollaborationSchedulerReadiness:
        return CollaborationSchedulerReadiness()

    @singleton
    @provider
    def journal(
        self, db: DatabasePlugin, authorization: ProductRuntimeAuthorization
    ) -> HostJournal:
        return HostJournal(CollaborationStorage(db, authorization))

    @singleton
    @provider
    def candidates(
        self,
        injector: Injector,
        addresses: BotAddressResolverProtocol,
        bot_public: BotPublicServiceProtocol,
        skills: BotCapabilityStateReaderProtocol,
        runtime: SkillsPoolRuntimeProtocol,
        pool_layouts: SkillsPoolLayoutRepositoryProtocol,
    ) -> HostCandidates:
        # Reuse the Task module's catalog candidate adapter rather than a second,
        # over-filtered public discovery policy.
        from agentclaw.community.core.task.task_runner.client.catalog_keyword_discover import (
            CatalogKeywordBotDiscover,
        )

        return HostCandidates(
            addresses, CatalogKeywordBotDiscover(bot_public), skills, runtime, pool_layouts,
            semantic=(
                injector.get(BotDiscoverServiceProtocol)
                if injector.binder.has_explicit_binding_for(BotDiscoverServiceProtocol)
                else None
            ),
        )

    @singleton
    @provider
    def host(
        self,
        injector: Injector,
        configuration: DslPlatformConfiguration,
        readiness: CollaborationSchedulerReadiness,
    ) -> CollaborationHost:
        # Light/legacy profiles remain bootable. An installed provider failing
        # must propagate, not silently downgrade an explicitly configured Host.
        dependencies = (
            OpenApiBotDeliveryPort,
            BotAddressResolverProtocol,
            BotPublicServiceProtocol,
            BotCapabilityStateReaderProtocol,
            SkillsPoolRuntimeProtocol,
            SkillsPoolLayoutRepositoryProtocol,
            DatabasePlugin,
        )
        missing = tuple(
            port.__name__
            for port in dependencies
            if not injector.binder.has_explicit_binding_for(port)
        )
        if missing:
            return UnavailableCollaborationHost(
                "DSL host missing capabilities: " + ", ".join(missing)
            )
        delivery = injector.get(OpenApiBotDeliveryPort)
        if delivery is None:
            return UnavailableCollaborationHost(
                "DSL host OpenAPI Bot delivery is not configured"
            )
        candidates = injector.get(HostCandidates)
        journal = injector.get(HostJournal)
        groups = None
        if all(
            injector.binder.has_explicit_binding_for(port)
            for port in (BcsClientPort, BcsBotTokenProvider)
        ):
            groups = HostGroups(
                injector.get(BcsClientPort),
                injector.get(BcsBotTokenProvider),
                candidates,
                journal,
            )
        return ProductionCollaborationHost(
            delivery,
            candidates,
            journal,
            groups,
            readiness,
            lambda: configuration.read().get("host"),
        )

    @singleton
    @provider
    def bridge(
        self,
        runtime: DslProductRuntime,
        journal: HostJournal,
    ) -> CollaborationTaskBridge:
        return TaskBridge(runtime, journal)

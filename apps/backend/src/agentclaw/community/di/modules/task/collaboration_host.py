"""Production DSL Host assembly. No generic Bot repository behavior changes."""

from injector import Injector, Module, provider, singleton
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolverProtocol,
)
from agentclaw.community.core.bot_public.bot_discover_service_protocol import (
    BotDiscoverServiceProtocol,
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
from agentclaw.community.core.task.task_runner.client.ports import BcsClientPort
from agentclaw.community.core.task.task_runner.client.bcs_bot_token_provider import (
    BcsBotTokenProvider,
)
from agentclaw.community.utils.gateway_principal_config import (
    get_principal_verifier_config,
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
        addresses: BotAddressResolverProtocol,
        discovery: BotDiscoverServiceProtocol,
        skills: BotCapabilityStateReaderProtocol,
        runtime: SkillsPoolRuntimeProtocol,
    ) -> HostCandidates:
        return HostCandidates(addresses, discovery, skills, runtime)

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
            BotDiscoverServiceProtocol,
            BotCapabilityStateReaderProtocol,
            SkillsPoolRuntimeProtocol,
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
            lambda: bool(get_principal_verifier_config().signing_key),
        )

    @singleton
    @provider
    def bridge(
        self,
        runtime: DslProductRuntime,
        candidates: HostCandidates,
        journal: HostJournal,
    ) -> CollaborationTaskBridge:
        return TaskBridge(runtime, candidates, journal)

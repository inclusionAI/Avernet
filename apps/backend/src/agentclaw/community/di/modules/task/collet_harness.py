"""Shared Product-runtime sidecar composition; no private APIs or identity spoofing."""

from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationSchedulerReadiness,
)

from injector import Injector, Module, provider, singleton

from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    ColletHarnessRepository,
    ColletRecoveryRepository,
    PendingModeRecovery,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery_analysis import (
    LLMRecoveryHealthAnalyzer,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery_service import (
    LongRunningRecoverySupervisor,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.scheduler import (
    ColletHarnessScheduler,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_harness import (
    SqlColletHarnessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_recovery import (
    SqlColletRecoveryRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.interaction_activity import (
    SqlProductInteractionActivity,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_repository import (
    SqlProductBusinessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
    ProductInteractionActivity,
)
from agentclaw.community.core.task.forum.shared.protocols import BbsLLMProtocol


class ColletHarnessModule(Module):
    @singleton
    @provider
    def activity(
        self, repository: SqlProductBusinessRepository
    ) -> ProductInteractionActivity:
        return SqlProductInteractionActivity(repository)

    @singleton
    @provider
    def repository(
        self, repository: SqlProductBusinessRepository
    ) -> ColletHarnessRepository:
        return SqlColletHarnessRepository(repository)

    @singleton
    @provider
    def recovery_repository(
        self, repository: SqlProductBusinessRepository
    ) -> ColletRecoveryRepository:
        return SqlColletRecoveryRepository(repository)

    @singleton
    @provider
    def harness(
        self,
        repository: ColletHarnessRepository,
        recovery_repository: ColletRecoveryRepository,
        products: ProductProfileServiceProtocol,
        injector: Injector,
    ) -> ColletHarness:
        # Only absence is optional. A configured provider failure must propagate.
        delivery = (
            injector.get(OpenApiBotDeliveryPort)
            if injector.binder.has_explicit_binding_for(OpenApiBotDeliveryPort)
            else None
        )
        recovery = None
        if delivery is not None and injector.binder.has_explicit_binding_for(
            BbsLLMProtocol
        ):
            analyzer = LLMRecoveryHealthAnalyzer(delivery, injector.get(BbsLLMProtocol))
            recovery = LongRunningRecoverySupervisor(
                recovery_repository, products, analyzer
            )
        return ColletHarness(
            repository,
            products,
            delivery,
            mode_recovery=injector.get(PendingModeRecovery),
            recovery=recovery,
        )

    @singleton
    @provider
    def scheduler(
        self, harness: ColletHarness, readiness: CollaborationSchedulerReadiness
    ) -> ColletHarnessScheduler:
        return ColletHarnessScheduler(harness, readiness)

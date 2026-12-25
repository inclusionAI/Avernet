"""Shared Product-runtime sidecar composition; no private APIs or identity spoofing."""

from agentclaw.community.core.task.task_config.scheduler_owner import (
    CollaborationSchedulerOwner,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationSchedulerReadiness,
)

from injector import Injector, Module, provider, singleton

from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    ColletHarnessRepository,
    PendingModeRecovery,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.metrics import (
    HarnessMetrics,
    LoggingHarnessMetrics,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.scheduler import (
    ColletHarnessScheduler,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.settings import (
    HarnessSettings,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_harness import (
    SqlColletHarnessRepository,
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
from agentclaw.community.core.task.task_discovery.frontend_url import ConfigFrontendUrlProvider
from agentclaw.community.core.task.task_center.collab_sync import CollaborationSync
from agentclaw.community.core.task.task_center.task_service import TaskService
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import DslProductRuntime
from agentclaw.community.plugin_api.database import DatabasePlugin


def _injected_pool_limit(database: DatabasePlugin) -> int | None:
    """Read the real engine pool ceiling; None when the pool cannot be inspected."""

    engine = getattr(database, "engine", None) or getattr(database, "_engine", None)
    pool = getattr(engine, "pool", None)
    size = getattr(pool, "size", None)
    overflow = getattr(pool, "max_overflow", None)
    try:
        size = size() if callable(size) else size
    except Exception:  # noqa: BLE001 - an opaque pool simply has no ceiling hint
        return None
    if not isinstance(size, int) or not isinstance(overflow, int):
        return None
    return size + max(0, overflow)


class ColletHarnessModule(Module):
    @singleton
    @provider
    def task_projection(
        self, runtime: DslProductRuntime, tasks: TaskService,
        products: ProductProfileServiceProtocol, bot: OpenApiBotPort,
        frontend: ConfigFrontendUrlProvider,
    ) -> CollaborationSync:
        return CollaborationSync(
            runtime.storage, tasks, products, bot, frontend, runtime.artifact_reader
        )

    @singleton
    @provider
    def activity(
        self, repository: SqlProductBusinessRepository
    ) -> ProductInteractionActivity:
        return SqlProductInteractionActivity(repository)

    @singleton
    @provider
    def repository(
        self, repository: SqlProductBusinessRepository, owner: CollaborationSchedulerOwner
    ) -> ColletHarnessRepository:
        adapter = SqlColletHarnessRepository(repository)
        adapter.can_claim = owner.allowed
        return adapter

    @singleton
    @provider
    def harness_settings(self, database: DatabasePlugin) -> HarnessSettings:
        # Deployment overrides are explicit and validated at startup; callers
        # can also rebind this provider in tests. The pool ceiling comes from
        # the actual DatabasePlugin engine, never from a harness constant.
        return HarnessSettings.from_env(
            db_pool_limit=_injected_pool_limit(database)
        )

    @singleton
    @provider
    def harness_metrics(self) -> HarnessMetrics:
        return LoggingHarnessMetrics()

    @singleton
    @provider
    def harness(
        self,
        repository: ColletHarnessRepository,
        products: ProductProfileServiceProtocol,
        settings: HarnessSettings,
        metrics: HarnessMetrics,
        injector: Injector,
    ) -> ColletHarness:
        # Only absence is optional. A configured provider failure must propagate.
        delivery = (
            injector.get(OpenApiBotDeliveryPort)
            if injector.binder.has_explicit_binding_for(OpenApiBotDeliveryPort)
            else None
        )
        harness = ColletHarness(
            repository,
            products,
            delivery,
            mode_recovery=injector.get(PendingModeRecovery),
            settings=settings,
            metrics=metrics,
        )
        harness.can_schedule = injector.get(CollaborationSchedulerOwner).allowed
        return harness

    @singleton
    @provider
    def scheduler(
        self, harness: ColletHarness, readiness: CollaborationSchedulerReadiness
    ) -> ColletHarnessScheduler:
        return ColletHarnessScheduler(harness, readiness)

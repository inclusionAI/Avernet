from injector import Binder, Module, singleton

from agentclaw.community.api.evolution_binding_service import (
    EvolutionBindingServiceProtocol,
)
from agentclaw.community.api.evolution_catalog_service import (
    EvolutionCatalogServiceProtocol,
)
from agentclaw.community.api.rsi_control_service import RsiControl
from agentclaw.community.core.evolution_bindings.service import EvolutionBindingService
from agentclaw.community.core.evolution_catalog.service import EvolutionCatalogService
from agentclaw.community.core.evolution_runs.baseline_protocol import (
    EvolutionBaselineRepositoryProtocol,
)
from agentclaw.community.core.evolution_runs.control.service import DisabledControl
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    MountRunCoordinator,
)
from agentclaw.community.core.evolution_runs.protocols import (
    EvolutionRunServiceProtocol,
    RunJournal,
)
from agentclaw.community.core.evolution_runs.service import OfflineRuns
from agentclaw.community.core.evolution_runs.task_index_protocol import (
    EvolutionTaskIndexRepositoryProtocol,
)
from agentclaw.community.core.repository.implementations.evolution import (
    EvolutionBindingRepository,
    EvolutionReleaseRepository,
)
from agentclaw.community.core.repository.implementations.evolution_baseline import (
    SqlEvolutionBaselineRepository,
)
from agentclaw.community.core.repository.implementations.evolution_runs import (
    SqlRunJournal,
)
from agentclaw.community.core.repository.implementations.evolution_task_index import (
    SqlEvolutionTaskIndexRepository,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
    EvolutionReleaseRepositoryProtocol,
)
from agentclaw.community.di.evolution_dispatch import EvolutionDispatcher


class EvolutionCatalogModule(Module):
    def configure(self, binder: Binder) -> None:
        binder.bind(RsiControl, to=DisabledControl, scope=singleton)
        binder.bind(EvolutionDispatcher, scope=singleton)
        binder.bind(EvolutionRunServiceProtocol, to=OfflineRuns, scope=singleton)
        binder.bind(RunJournal, to=SqlRunJournal, scope=singleton)
        binder.bind(
            EvolutionTaskIndexRepositoryProtocol,
            to=SqlEvolutionTaskIndexRepository,
            scope=singleton,
        )
        binder.bind(
            EvolutionBaselineRepositoryProtocol,
            to=SqlEvolutionBaselineRepository,
            scope=singleton,
        )
        binder.bind(MountRunCoordinator, scope=singleton)
        binder.bind(
            EvolutionBindingRepositoryProtocol,
            to=EvolutionBindingRepository,
            scope=singleton,
        )
        binder.bind(
            EvolutionBindingServiceProtocol, to=EvolutionBindingService, scope=singleton
        )
        binder.bind(
            EvolutionReleaseRepositoryProtocol,
            to=EvolutionReleaseRepository,
            scope=singleton,
        )
        binder.bind(
            EvolutionCatalogServiceProtocol, to=EvolutionCatalogService, scope=singleton
        )

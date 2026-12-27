"""Actual production Host binding, shared scheduler readiness and missing ports."""

from types import SimpleNamespace
from injector import Injector, InstanceProvider
import pytest
from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolverProtocol,
)
from agentclaw.community.api.bot_public_service import BotPublicServiceProtocol
from agentclaw.community.api.bot_discover_service import BotDiscoverServiceProtocol
from agentclaw.community.core.repository.protocols.skills_pool import (
    SkillsPoolLayoutRepositoryProtocol,
)
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.skills_pool.ports import SkillsPoolRuntimeProtocol
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationHost,
    CollaborationSchedulerReadiness,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.service import (
    ProductionCollaborationHost,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.candidates import (
    HostCandidates,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.journal import (
    HostJournal,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    UnavailableCollaborationHost,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.scheduler import (
    ColletHarnessScheduler,
)
from agentclaw.community.di.modules.task.collaboration_dsl import (
    CollaborationDslModule,
    DslPlatformConfiguration,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


def test_missing_dependencies_keep_legacy_bootable_and_dsl_fail_closed():
    injector = Injector([CollaborationDslModule()], auto_bind=False)
    assert isinstance(injector.get(CollaborationHost), UnavailableCollaborationHost)


@pytest.mark.parametrize("semantic", [True, False])
def test_di_installs_real_host_not_recording_fallback(semantic):
    discovery = SimpleNamespace() if semantic else None

    def dependencies(binder):
        if semantic:
            binder.bind(BotDiscoverServiceProtocol, to=InstanceProvider(discovery))
        for port in (
            OpenApiBotDeliveryPort,
            BotAddressResolverProtocol,
            BotPublicServiceProtocol,
            BotCapabilityStateReaderProtocol,
            SkillsPoolRuntimeProtocol,
            SkillsPoolLayoutRepositoryProtocol,
            DatabasePlugin,
            HostJournal,
        ):
            binder.bind(port, to=InstanceProvider(SimpleNamespace()))
        binder.bind(DslPlatformConfiguration, to=SimpleNamespace(read=lambda: {}))

    injector = Injector([CollaborationDslModule(), dependencies], auto_bind=False)
    host = injector.get(CollaborationHost)
    assert isinstance(host, ProductionCollaborationHost)
    assert isinstance(host.candidates, HostCandidates)
    assert host.candidates.semantic is discovery
    assert host.candidates.pool_layouts is injector.get(SkillsPoolLayoutRepositoryProtocol)
    assert host.readiness is injector.get(CollaborationSchedulerReadiness)
    assert not host.readiness.running


@pytest.mark.asyncio
async def test_scheduler_lifecycle_is_actual_readiness_not_just_a_binding():
    class FakeHarness:
        running = True

        def __init__(self):
            self.closed = False

        async def start(self, *, persistent=False):
            return True

        def stop_accepting(self):
            return None

        async def drain(self, timeout=None):
            return True

        async def aclose(self):
            self.closed = True

        async def scan_once(self, *, limit=50):
            return {"scanned": 0}

    readiness = CollaborationSchedulerReadiness()
    harness = FakeHarness()
    scheduler = ColletHarnessScheduler(harness, readiness)
    assert not readiness.running
    await scheduler.startup()
    assert readiness.running
    await scheduler.shutdown()
    assert not readiness.running
    assert harness.closed is True


def test_bound_but_unconfigured_delivery_still_fails_closed():
    def dependencies(binder):
        for port in (
            BotAddressResolverProtocol,
            BotPublicServiceProtocol,
            BotCapabilityStateReaderProtocol,
            SkillsPoolRuntimeProtocol,
            SkillsPoolLayoutRepositoryProtocol,
            DatabasePlugin,
        ):
            binder.bind(port, to=InstanceProvider(SimpleNamespace()))
        binder.bind(OpenApiBotDeliveryPort, to=InstanceProvider(None))

    injector = Injector([CollaborationDslModule(), dependencies], auto_bind=False)
    host = injector.get(CollaborationHost)
    assert isinstance(host, UnavailableCollaborationHost)
    assert "not configured" in host.reason

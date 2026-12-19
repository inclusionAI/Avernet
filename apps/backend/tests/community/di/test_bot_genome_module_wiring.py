"""The genome graph resolves on the test profile, and the state reader stays a thunk until first use."""

from __future__ import annotations

from typing import Callable

from agentclaw.community.api.bot_genome_promotion_service import GenomePromotionServiceProtocol
from agentclaw.community.api.bot_genome_registry_service import GenomeRegistryProtocol
from agentclaw.community.core.bot_genome.capture import BotStateReader
from agentclaw.community.core.bot_genome.promotion import GenomePromotionService, RevisionApplier
from agentclaw.community.core.bot_genome.promotion.direct_applier import DirectApplier
from agentclaw.community.core.bot_genome.registry import GenomeRegistryService
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.di.container import build_injector
from agentclaw.community.di.profile import DeployProfile


def test_both_services_resolve_and_share_one_registry() -> None:
    injector = build_injector(profile=DeployProfile.TEST)
    registry = injector.get(GenomeRegistryProtocol)
    promotion = injector.get(GenomePromotionServiceProtocol)
    assert isinstance(registry, GenomeRegistryService)
    assert isinstance(promotion, GenomePromotionService)
    assert promotion._registry is registry
    assert registry._bots is promotion._bots is injector.get(BotRepository)
    applier = injector.get(RevisionApplier)
    assert isinstance(applier, DirectApplier) and promotion._applier is applier


def test_the_state_reader_is_a_thunk_that_builds_the_platform_reader() -> None:
    injector = build_injector(profile=DeployProfile.TEST)
    thunk = injector.get(Callable[[], BotStateReader])
    assert callable(thunk)
    reader = thunk()
    assert reader._bots is injector.get(BotRepository)
    assert reader.refusal.__self__.__class__.__name__ == "PlatformBotStateReader"


def test_the_genome_compiler_is_the_compiler_maps_genome_row() -> None:
    """The run service looks its compiler up by reference type; the genome row
    is contributed here, over the same registry and promotion repository the
    promotion service uses."""
    from agentclaw.community.core.apply_engine.compiler import StateCompilers
    from agentclaw.community.core.bot_config_manifest.bot_config_manifest_service_protocol import MANIFEST_STATE
    from agentclaw.community.core.bot_genome.compile import GENOME_STATE_KIND
    from agentclaw.community.core.bot_genome.compile import GenomeCompiler
    from agentclaw.community.core.repository.protocols.bot.genome import GenomePromotionRepositoryProtocol

    injector = build_injector(profile=DeployProfile.TEST)
    compilers = injector.get(StateCompilers)
    compiler = compilers[GENOME_STATE_KIND]
    assert isinstance(compiler, GenomeCompiler) and compiler is injector.get(GenomeCompiler)
    assert compiler._registry is injector.get(GenomeRegistryProtocol)
    assert compiler._promotions is injector.get(GenomePromotionRepositoryProtocol)
    assert MANIFEST_STATE.kind in compilers, "both rows land in one map"


def test_the_promotion_settler_is_the_completion_maps_genome_row() -> None:
    """A delivery apply's end reaches the promotion through the run service's completion map."""
    from agentclaw.community.api.apply_run_service import ApplyRunServiceProtocol
    from agentclaw.community.core.apply_engine.completion import StateCompletionHandlers
    from agentclaw.community.core.bot_genome.compile import GENOME_STATE_KIND
    from agentclaw.community.core.bot_genome.promotion.settle import GenomeCompletionHandler

    injector = build_injector(profile=DeployProfile.TEST)
    handlers = injector.get(StateCompletionHandlers)
    assert isinstance(handlers[GENOME_STATE_KIND], GenomeCompletionHandler)
    assert injector.get(ApplyRunServiceProtocol)._completion._handlers[GENOME_STATE_KIND] is handlers[GENOME_STATE_KIND]

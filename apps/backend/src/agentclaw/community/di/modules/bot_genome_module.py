"""Composition of the Bot Genome Registry (RSI-03): repositories, the two services, the delivery seam.

Everything the registry reads a bot through is resolved lazily, through the
thunks the Manifest modules already bind (``Callable[[], X]``): the state
reader reaches the device dispatcher graph, and resolving it at boot would
close the same import cycle ``apply_engine_module`` documents. The
registry is handed a thunk and builds the reader on first use.

The seam: ``revision_applier`` binds :class:`DirectApplier`, which starts the
apply run that delivers a promotion's revision (RSI-04). The genome also
contributes two rows to the apply run service's maps: its compiler under the
``genome`` kind, and its completion subscriber (the promotion settler), which
moves ``active`` when that apply ends.
"""

from __future__ import annotations

from typing import Callable

from injector import Binder, Injector, Module, inject, multiprovider, provider, singleton

from agentclaw.community.api.apply_run_service import ApplyRunServiceProtocol
from agentclaw.community.api.bot_genome_promotion_service import GenomePromotionServiceProtocol
from agentclaw.community.api.bot_genome_registry_service import GenomeRegistryProtocol
from agentclaw.community.core.apply_engine.compiler import StateCompilers
from agentclaw.community.core.apply_engine.completion import StateCompletionHandlers
from agentclaw.community.core.content_store import ContentStoreProtocol
from agentclaw.community.core.apply_engine.delivery_mode import TeclawDeliveryMode
from agentclaw.community.core.bot_genome.capture import BotStateReader
from agentclaw.community.core.bot_genome.capture.bot_state import PlatformBotStateReader
from agentclaw.community.core.bot_genome.promotion import (
    GenomePromotionService,
    RevisionApplier,
)
from agentclaw.community.core.bot_genome.compile import GENOME_STATE_KIND, GenomeCompiler
from agentclaw.community.core.bot_genome.promotion.direct_applier import DirectApplier
from agentclaw.community.core.bot_genome.promotion.service import PROMOTABLE
from agentclaw.community.core.bot_genome.promotion.settle import GenomeCompletionHandler, PromotionSettler
from agentclaw.community.core.bot_genome.registry import GenomeRegistryService
from agentclaw.community.core.bot_genome.spec_checks import SpecChecks
from agentclaw.community.core.bot_startup_script.bot_startup_script_service_protocol import (
    BotStartupScriptServiceProtocol,
)
from agentclaw.community.core.bot_startup_script.protocols import TeclawEngineTestProtocol
from agentclaw.community.core.mcp.mcp_auth_service_protocol import MCPAuthServiceProtocol
from agentclaw.community.core.mcp.mcp_config_service_protocol import MCPConfigServiceProtocol
from agentclaw.community.core.ports.identity_file_port import IdentityFilePort
from agentclaw.community.core.repository.implementations.bot.genome import (
    GenomePatchRepository,
    GenomePromotionRepository,
    GenomeRefRepository,
    GenomeRevisionRepository,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.bot.genome import (
    GenomePatchRepositoryProtocol,
    GenomePromotionRepositoryProtocol,
    GenomeRefRepositoryProtocol,
    GenomeRevisionRepositoryProtocol,
)
from agentclaw.community.core.resources.resource_service_protocol import ResourceServiceFactoryProtocol
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.skill_center.direct_activation_service_protocol import (
    DirectActivationServiceProtocol,
)
from agentclaw.community.core.skill_center.skill_package import SkillPackageValidator
from agentclaw.community.core.skill_center.skill_service_factory_protocol import (
    SkillServiceFactoryProtocol,
)
from agentclaw.community.di import config as cfg


class BotGenomeModule(Module):
    def configure(self, binder: Binder) -> None:
        binder.bind(GenomeRevisionRepositoryProtocol, to=GenomeRevisionRepository, scope=singleton)
        binder.bind(GenomeRefRepositoryProtocol, to=GenomeRefRepository, scope=singleton)
        binder.bind(GenomePatchRepositoryProtocol, to=GenomePatchRepository, scope=singleton)
        binder.bind(GenomePromotionRepositoryProtocol, to=GenomePromotionRepository, scope=singleton)

    @singleton
    @provider
    @inject
    def genome_state_reader_factory(
        self,
        bots: BotRepository,
        injector: Injector,
        identity: Callable[[], IdentityFilePort],
        capabilities: Callable[[], BotCapabilityStateReaderProtocol],
        activation: Callable[[], DirectActivationServiceProtocol],
        mcp_config: Callable[[], MCPConfigServiceProtocol],
        scripts: Callable[[], BotStartupScriptServiceProtocol],
        engine_test: Callable[[], TeclawEngineTestProtocol],
        manifest_config: cfg.BotConfigManifestConfig,
    ) -> Callable[[], BotStateReader]:
        """The device-delivered bot's state reader, built on first use (the graph reaches the device dispatcher)."""

        def build() -> BotStateReader:
            from agentclaw.community.core.services.resource_file_service import ResourceFileService

            return PlatformBotStateReader(
                bots=bots,
                identity=identity(),
                capabilities=capabilities(),
                skill_factory=injector.get(SkillServiceFactoryProtocol),
                resource_services=injector.get(ResourceServiceFactoryProtocol),
                resource_files=injector.get(ResourceFileService),
                activation=activation(),
                mcp_config=mcp_config(),
                scripts=scripts(),
                is_teclaw=engine_test().is_teclaw,
                teclaw_platform_managed=manifest_config.teclaw_delivery_mode is TeclawDeliveryMode.PLATFORM,
            )

        return build

    @singleton
    @provider
    @inject
    def genome_registry(
        self,
        bots: BotRepository,
        revisions: GenomeRevisionRepositoryProtocol,
        refs: GenomeRefRepositoryProtocol,
        patches: GenomePatchRepositoryProtocol,
        promotions: GenomePromotionRepositoryProtocol,
        content: ContentStoreProtocol,
        state_reader: Callable[[], BotStateReader],
        validator: Callable[[], SkillPackageValidator],
        mcp_auth: Callable[[], MCPAuthServiceProtocol],
        mcp_config: Callable[[], MCPConfigServiceProtocol],
    ) -> GenomeRegistryProtocol:
        package_validator = validator()
        return GenomeRegistryService(
            bots=bots,
            revisions=revisions,
            refs=refs,
            patches=patches,
            promotions=promotions,
            content=content,
            state_reader=state_reader,
            checks=SpecChecks(validator=package_validator, mcp_auth=_Lazy(mcp_auth), mcp_config=_Lazy(mcp_config)),
            validator=package_validator,
        )

    @singleton
    @provider
    @inject
    def genome_compiler(
        self,
        registry: GenomeRegistryProtocol,
        promotions: GenomePromotionRepositoryProtocol,
    ) -> GenomeCompiler:
        """The genome's ``DesiredStateCompiler``: a promotion's id → its revision's desired state."""
        return GenomeCompiler(registry=registry, promotions=promotions)

    @singleton
    @multiprovider
    @inject
    def genome_state_compiler(self, compiler: GenomeCompiler) -> StateCompilers:
        """The genome row of the run service's compiler map."""
        return {GENOME_STATE_KIND: compiler}

    @singleton
    @multiprovider
    @inject
    def genome_completion_handler(self, promotions: GenomePromotionRepositoryProtocol) -> StateCompletionHandlers:
        """The genome row of the run service's completion map: a delivery apply's end settles its promotion."""
        promotable = tuple(sorted(s.value for s in PROMOTABLE))
        settler = PromotionSettler(promotions=promotions, promotable=promotable)
        return {GENOME_STATE_KIND: GenomeCompletionHandler(settler)}

    @singleton
    @provider
    @inject
    def revision_applier(self, applies: ApplyRunServiceProtocol, bots: BotRepository) -> RevisionApplier:
        """The delivery seam: a promotion's revision delivered as an apply run (RSI-04)."""
        return DirectApplier(applies=applies, bots=bots)

    @singleton
    @provider
    @inject
    def genome_promotion(
        self,
        bots: BotRepository,
        registry: GenomeRegistryProtocol,
        refs: GenomeRefRepositoryProtocol,
        promotions: GenomePromotionRepositoryProtocol,
        applier: RevisionApplier,
    ) -> GenomePromotionServiceProtocol:
        return GenomePromotionService(
            bots=bots, registry=registry, refs=refs, promotions=promotions, applier=applier
        )


class _Lazy:
    """A service resolved on first call: the MCP services sit behind thunks for the same cycle reason as above."""

    def __init__(self, thunk: Callable[[], object]) -> None:
        self._thunk = thunk
        self._service: object | None = None

    def __getattr__(self, name: str):
        if self._service is None:
            self._service = self._thunk()
        return getattr(self._service, name)

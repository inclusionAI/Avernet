"""ServiceBotModule — production singletons for the service_bot module.

Bindings:

- ``BotPublishRepositoryProtocol`` — database-mode-keyed; SQLite vs
  ZDAS is decided by the injected ``DatabasePlugin`` (unified ORM,
  single source). Tests swap SQLite via ``TestingDatabaseModule``;
  this module needs no dedicated testing override.
- ``BaasService`` — constructed eagerly via ``@inject``. The provider
  unpacks ``BaasConfig`` once and forwards string fields to the
  constructor (whose existing signature predates the typed config).
- ``BotPublishService`` — plain class, providers wire it up. Tests
  construct it directly with mocks.
- ``BotBuildService`` — same. ``DeviceService`` is still pulled
  inline through the legacy ``get_device_service_instance()``
  factory; that goes away when ``devices/`` migrates onto DI in
  Task 15.
- ``PublishFlowService`` — provider also fixes up the
  ``BotPublishService._publish_flow_service`` back-reference, since
  the two services have a circular relationship that is broken by
  setter injection on ``BotPublishService``. ``BotService`` is
  injected the same way for the ``offline_publish`` code path.

Tests construct services directly with mocks (no fake services); the
bindings exist so production routes can use ``Injected(...)``.
"""
from __future__ import annotations

from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.bot_management.engines.artifact_transfer import ArtifactTransferRegistry
from agentclaw.community.core.bot_management.engines.aicoding.artifact_transfer import AicodingArtifactTransferStrategy
from agentclaw.community.core.bot_management.engines.aicoding.artifact_config import parse_fastdisk_publish_config
from agentclaw.community.di.modules.config_module import read_user_config

from agentclaw.community.core.digital_employee.contracts import DigitalEmployeePublicationProtocol

from typing import Annotated, Callable
from agentclaw.community.api.publish_ignore_service import PublishIgnoreServiceProtocol
from agentclaw.community.api.file_count_service import FileCountServiceProtocol
from agentclaw.community.plugin_api.eval_env import EvalBindingResolverProtocol
from agentclaw.community.plugin_api.file_count_runtime import FileCountRuntime
from agentclaw.community.api.build_ignore_service import BuildIgnoreServiceProtocol
from agentclaw.community.core.repository.protocols.build_ignore import BuildIgnoreRepositoryProtocol
from agentclaw.community.core.repository.protocols.identity import UserListRepositoryProtocol
from agentclaw.community.plugin_api.publish_ignore_runtime import PublishIgnoreRuntime

from injector import Binder, Injector, Module, inject, provider, singleton

from agentclaw.community.api.baas_service import BaasServiceProtocol
from agentclaw.community.api.bot_build_service import BotBuildServiceProtocol
from agentclaw.community.api.bot_startup_script_service import (
    BotStartupScriptServiceProtocol,
)
from agentclaw.community.api.bot_publish_service import BotPublishServiceProtocol
from agentclaw.community.api.channel_service import ChannelServiceProtocol
from agentclaw.community.api.device_service import DeviceServiceProtocol
from agentclaw.community.api.publish_flow_service import PublishFlowServiceProtocol
from agentclaw.community.api.publish_approval import PublishApprovalServiceProtocol
from agentclaw.community.api.service_publication_facade import (
    ServicePublicationFacadeProtocol,
)
from agentclaw.community.api.service_bot_eval import (
    ServiceBotEvalServiceProtocol,
)
from agentclaw.community.api.service_edit_lock_service import (
    ServiceEditLockServiceProtocol,
)
from agentclaw.community.api.service_artifact_lineage import (
    ServiceArtifactLineageReaderProtocol,
)
from agentclaw.community.api.collaborator_lock_service import (
    CollaboratorLockServiceProtocol,
)
from agentclaw.community.api.collaborator_service import CollaboratorServiceProtocol
from agentclaw.community.api.quality_service import QualityTaskServiceProtocol
from agentclaw.community.api.task_processor_service import TaskProcessorProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_management.services.bcn_service import BcnService
from agentclaw.community.core.bot_management.services.bot_service import BotService
from agentclaw.community.core.bot_management.services.template_service import TemplateService
from agentclaw.community.core.channel.services.engine_overrides_reader import (
    ChannelEngineOverridesReader,
)
from agentclaw.community.api.bot_knowledge_service import BotKnowledgePublicationSelectionProtocol
from agentclaw.community.core.common_config import CommonConfigService, CommonWhiteListService
from agentclaw.community.core.config_compose.protocols import (
    ComposeManagedFilesReader,
)
from agentclaw.community.core.config_compose.services.collector import (
    ConfigComposerInputCollector,
)
from agentclaw.community.core.config_compose.services.config_composer import ConfigComposer
from agentclaw.community.core.config_compose.services.mcporter_composer import McporterComposer
from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository
from agentclaw.community.core.devices.services.baas_template_resolver import (
    SystemConfigBaasTemplateResolver,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.devices.services.device_service import DeviceService
from agentclaw.community.core.acli_clis.repository.delivery import CliDeliveryRepository
from agentclaw.community.core.service_bot.services.deploy.teclaw_file_promotion import (
    TeclawFilePromotion,
)
from agentclaw.community.di.modules.skill_center_module import DeviceFilesystemDispatcher
from agentclaw.community.plugin_api.object_storage import ObjectStoragePlugin
from agentclaw.community.plugin_api.http_client import HttpClient, QUALIFIER_MASA_AGENT_EVAL
from agentclaw.community.plugin_api.service_bot_eval import ServiceBotEvalPlugin
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.repository.protocols.publishing import PublishOperationRepository
from agentclaw.community.api.bot_capability_state_reader import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.api.bot_runtime_projector import (
    BotRuntimeProjectorProtocol as ApiBotRuntimeProjectorProtocol,
)
from agentclaw.community.api.runtime_layout_probe_service import (
    RuntimeLayoutProbeServiceProtocol,
)
from agentclaw.community.core.service_bot.services.baas_service import BaasService
from agentclaw.community.core.service_bot.services.bot_build_service import BotBuildService
from agentclaw.community.core.service_bot.services.bot_process import (
    BotProcessRegistry,
    EmptyBotProcess,
    PersonalBotProcess,
    ServiceBotProcess,
)
from agentclaw.community.plugin_api.service_bot_release_audit import ServiceBotReleaseAuditPlugin
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugins.community.service_bot_release_audit import DatabaseServiceBotReleaseAudit
from agentclaw.community.core.service_bot.services.bot_publish_service import BotPublishService
from agentclaw.community.core.service_bot.services.service_artifact_lineage_reader import (
    ServiceArtifactLineageReader,
)
from agentclaw.community.core.service_bot.services.deploy.arca_snapshot_producer import (
    ArcaSnapshotProducer,
)
from agentclaw.community.core.service_bot.services.deploy.service_skills_manifest import (
    ServiceSkillsManifestBuilder,
)
from agentclaw.community.core.repository.protocols.skills_pool import SkillsPoolLayoutRepositoryProtocol
from agentclaw.community.core.service_bot.services.deploy.external_compose_producer import (
    ExternalComposeProducer,
)
from agentclaw.community.core.service_bot.services.deploy.ack_composer import (
    AckDeployConfigComposer,
)
from agentclaw.community.core.service_bot.services.deploy.deploy_config_composer import (
    DeployConfigComposer,
)
from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from agentclaw.community.kernel.deploy_runtime import DeployRuntime
from agentclaw.community.core.service_bot.services.deploy.producer import (
    DeployArtifactProducerRouter,
)
from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowService
from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
    PublishTaskLifecycle,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.task_queue_service import (
    TaskQueueService,
)
from agentclaw.community.core.service_bot.services.publish_approval_service import PublishApprovalService
from agentclaw.community.core.service_bot.services.service_publication_facade import (
    ServicePublicationFacade,
)
from agentclaw.community.core.service_bot.services.service_bot_eval_service import (
    ServiceBotEvalService,
)
from agentclaw.community.core.service_bot.services.service_edit_lock_service import (
    ServiceEditLockService,
)
from agentclaw.community.core.common_config.bot_config_protocol import BotStoragePolicyProtocol
from agentclaw.community.core.system_config import SystemConfigService
from agentclaw.community.core.workspace.engine_sandbox import EngineSandboxRegistry
from agentclaw.community.core.workspace.engines import create_engine_sandbox_registry
from agentclaw.community.core.workspace.path_factory import (
    WorkspacePathFactory,
)
from agentclaw.community.core.apply_engine.cli_tools.store import CliToolStore
from agentclaw.community.core.repository.protocols.bot.cli_tool import (
    BotCliToolRepositoryProtocol,
)
from agentclaw.community.core.storage.path import (
    get_skills_repo_path,
    get_teclaw_bolt_data_prefix,
)
from agentclaw.community.core.skill_center.canonical_center_store import (
    CanonicalCenterStoreConfig,
    CanonicalCenterVersionStore,
)
from agentclaw.community.di import config as cfg
from agentclaw.community.kernel.bot_config import StoreRef
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.http_client import QUALIFIER_BAAS, QUALIFIER_GENERAL
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.plugin_api.secret_resolver import SecretResolver
from agentclaw.community.plugin_api.outbound_rules import OutboundRuleProvider
from agentclaw.community.plugin_api.approval_workflow import ApprovalWorkflowPlugin
from agentclaw.community.core.service_bot.repository.config_artifact_offload import (
    ConfigArtifactOffloader,
)
from agentclaw.community.core.repository.implementations.publishing.bot_publish import BotPublishRepository as UnifiedBotPublishRepository
from agentclaw.community.core.repository.implementations.publishing.publish_operation import OrmPublishOperationRepository
from agentclaw.community.utils import env_utils

logger = get_logger()


class ServiceBotModule(Module):
    """Production bindings for service_bot."""

    @singleton
    @provider
    def build_ignore_repository(self, injector: Injector) -> BuildIgnoreRepositoryProtocol:
        from agentclaw.community.core.repository.implementations.build_ignore import BuildIgnoreRepository
        from agentclaw.community.plugin_api.database import DatabasePlugin

        return BuildIgnoreRepository(injector.get(DatabasePlugin))

    @singleton
    @provider
    def build_ignore_service(self, injector: Injector) -> BuildIgnoreServiceProtocol:
        from agentclaw.community.core.service_bot.services.build_ignore_service import BuildIgnoreService
        from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import CollaboratorServiceProtocol

        return BuildIgnoreService(injector.get(BotRepository), injector.get(CollaboratorServiceProtocol),
                                  injector.get(BuildIgnoreRepositoryProtocol), injector.get(EngineSandboxRegistry),
                                  env_utils.get_current_env())

    @singleton
    @provider
    def publish_ignore_runtime(self, injector: Injector) -> PublishIgnoreRuntime:
        from agentclaw.community.plugins.community.publish_ignore_runtime import HttpPublishIgnoreRuntime
        from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport

        return HttpPublishIgnoreRuntime(
            injector.get(BaasService), injector.get(DeviceContextResolver),
            injector.get(DeviceAdapterTransport), injector.get(Annotated[HttpClient, QUALIFIER_GENERAL]),
        )

    @singleton
    @provider
    def publish_ignore_service(self, injector: Injector) -> PublishIgnoreServiceProtocol:
        from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import CollaboratorServiceProtocol
        from agentclaw.community.core.service_bot.services.publish_ignore_service import PublishIgnoreService
        from agentclaw.community.core.runtime_binding.service import RuntimeBindingResolutionService

        return PublishIgnoreService(
            injector.get(BotRepository), injector.get(RuntimeBindingResolutionService),
            injector.get(DeviceBindingRepository), injector.get(CollaboratorServiceProtocol),
            injector.get(PublishIgnoreRuntime), env_utils.get_current_env(),
            injector.get(BotPublishRepositoryProtocol), injector.get(UserListRepositoryProtocol),
        )

    @singleton
    @provider
    def file_count_runtime(self, injector: Injector) -> FileCountRuntime:
        from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
        from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport

        return HttpFileCountRuntime(
            injector.get(BaasService), injector.get(DeviceContextResolver),
            injector.get(DeviceAdapterTransport), injector.get(Annotated[HttpClient, QUALIFIER_GENERAL]),
        )

    @singleton
    @provider
    def file_count_service(self, injector: Injector) -> FileCountServiceProtocol:
        from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import CollaboratorServiceProtocol
        from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
        from agentclaw.community.core.runtime_binding.service import RuntimeBindingResolutionService

        return FileCountService(
            injector.get(BotRepository), injector.get(RuntimeBindingResolutionService),
            injector.get(DeviceBindingRepository), injector.get(CollaboratorServiceProtocol),
            injector.get(FileCountRuntime), env_utils.get_current_env(),
            injector.get(BuildIgnoreRepositoryProtocol), injector.get(EngineSandboxRegistry),
        )

    def configure(self, binder: Binder) -> None:
        # Audit writes share the publication repository transaction in every profile.
        binder.bind(ServiceBotReleaseAuditPlugin, to=DatabaseServiceBotReleaseAudit, scope=singleton)
        binder.bind(WorkspacePathFactory, to=WorkspacePathFactory, scope=singleton)
        # Offloads an oversized config_artifact out of the ac_bot_publish.ext
        # TEXT column into object storage; injected into the repo below.
        binder.bind(
            ConfigArtifactOffloader,
            to=ConfigArtifactOffloader,
            scope=singleton,
        )
        binder.bind(
            ServiceArtifactLineageReaderProtocol,
            to=ServiceArtifactLineageReader,
            scope=singleton,
        )
        # Publish operation ledger repository — same unified-ORM pattern; the
        # crash-safe operation ledger (ac_publish_operation).
        binder.bind(
            PublishOperationRepository,
            to=OrmPublishOperationRepository,
            scope=singleton,
        )

    @singleton
    @provider
    @inject
    def publication_repository(
        self, db: DatabasePlugin, offload: ConfigArtifactOffloader,
        audit: ServiceBotReleaseAuditPlugin,
    ) -> BotPublishRepositoryProtocol:
        # Configured publication writes always get the selected audit Plugin.
        return UnifiedBotPublishRepository(db, offload, audit)

    @singleton
    @provider
    @inject
    def engine_sandbox_registry(
        self, workspace: cfg.WorkspaceConfig,
    ) -> EngineSandboxRegistry:
        """Construct shared EngineSandboxRegistry.

        Providers are mode-blind; the per-engine root paths flow in via
        ``WorkspaceConfig`` (from application.yaml). See Rule 14 — no
        downstream component branches on runtime mode.
        """
        return create_engine_sandbox_registry(workspace=workspace)

    @singleton
    @provider
    @inject
    def deploy_config_composer(
        self,
        deploy_runtime: cfg.DeployRuntimeConfig,
        bot_repo: BotRepository,
        sandbox_registry: EngineSandboxRegistry,
        storage_policy: BotStoragePolicyProtocol,
    ) -> DeployConfigComposer:
        """Select the composer for the container this deployment runs.

        Rule 14: the choice is config, made once here, never branched on
        downstream. The value is already validated against
        :class:`DeployRuntime` by ``ConfigModule.deploy_runtime``, so this is a
        total mapping over the enum — a member added there without a composer
        here is a ``ValueError`` at wiring time rather than a silent default.
        """
        from agentclaw.community.core.storage import path as storage_path

        composer: DeployConfigComposer
        match deploy_runtime.runtime:
            case DeployRuntime.MANAGED:
                composer = ManagedDeployConfigComposer(
                    storage_path=storage_path,
                    sandbox_registry=sandbox_registry,
                    bot_repo=bot_repo,
                    storage_policy=storage_policy,
                )
            case DeployRuntime.ACK:
                composer = AckDeployConfigComposer()
            case unhandled:
                raise ValueError(
                    f"no DeployConfigComposer wired for deploy runtime "
                    f"{unhandled!r}"
                )

        logger.info(
            "[NEW-ARCH] DeployConfigComposer selected: %s", composer.name
        )
        return composer

    @singleton
    @provider
    @inject
    def baas_service(
        self,
        baas: cfg.BaasConfig,
        deploy_composer: DeployConfigComposer,
        bot_repo: BotRepository,
        bot_publish_repo: BotPublishRepositoryProtocol,
        system_config_service: SystemConfigService,
        device_binding_repo: DeviceBindingRepository,
        sandbox_registry: EngineSandboxRegistry,
        baas_http: Annotated[HttpClient, QUALIFIER_BAAS],
        general_http: Annotated[HttpClient, QUALIFIER_GENERAL],
        secret_resolver: SecretResolver,
        secret_names: cfg.SecretNamesConfig,
        common_whitelist_service: CommonWhiteListService,
        outbound_rule_provider: OutboundRuleProvider,
        startup_script_service: BotStartupScriptServiceProtocol,
    ) -> BaasService:
        """Construct ``BaasService`` from typed bindings.

        ``BaasConfig.api_base_url`` is the host this deployment's overlay
        supplies. ``storage_path`` is still imported as a module — it is a
        plain Python module, not a service.
        """
        from agentclaw.community.core.storage import path as storage_path

        service = BaasService(
            baas_api_base=baas.api_base_url,
            tenant=baas.tenant,
            template_uuid=baas.template_uuid,
            deploy_composer=deploy_composer,
            bot_repo=bot_repo,
            bot_publish_repo=bot_publish_repo,
            system_config_service=system_config_service,
            storage_path=storage_path,
            device_binding_repo=device_binding_repo,
            default_ttl_minutes=baas.default_ttl_minutes,
            sandbox_registry=sandbox_registry,
            http_client=baas_http,
            general_http_client=general_http,
            secret_resolver=secret_resolver,
            personal_bot_template_uuid=baas.personal_bot_template_uuid,
            runtime_identity_metadata=baas.runtime_identity_metadata,
            common_whitelist_service=common_whitelist_service,
            outbound_rule_provider=outbound_rule_provider,
            theta_master_key_secret=secret_names.aicoding_theta_master_key,
            startup_script_reader=startup_script_service,
        )
        logger.info(
            "[NEW-ARCH] BaasService initialized: api_base=%s, tenant=%s, template_uuid=%s, "
            "personal_bot_template_uuid=%s, deploy_runtime=%s",
            baas.api_base_url,
            baas.tenant,
            baas.template_uuid,
            baas.personal_bot_template_uuid,
            deploy_composer.name,
        )
        return service

    @singleton
    @provider
    @inject
    def artifact_transfer_registry(
        self,
        device_service: DeviceService,
        device_binding_repo: DeviceBindingRepository,
        object_storage: cfg.ObjectStorageConfig,
        mount_config: cfg.OssToNasConfig,
    ) -> ArtifactTransferRegistry:
        """Register coding hooks; every other engine gets the default no-op."""
        coding = AicodingArtifactTransferStrategy(
            device_service, parse_fastdisk_publish_config(read_user_config().get("fastdisk_publish")),
            bucket=object_storage.bucket_name,
            endpoint=object_storage.endpoint, oss_mount_root=mount_config.oss_root,
            bindings=device_binding_repo,
        )
        return ArtifactTransferRegistry({"aicoding": coding, "claude_code": coding})

    @singleton
    @provider
    @inject
    def bot_build_service(
        self,
        build_ignore_repository: BuildIgnoreRepositoryProtocol,
        user_list_repository: UserListRepositoryProtocol,
        device_service: DeviceService,
        baas_service: BaasService,
        path_factory: WorkspacePathFactory,
        passport_plugin: PassportPlugin,
        device_binding_repo: DeviceBindingRepository,
        sandbox_registry: EngineSandboxRegistry,
        bot_repo: BotRepository,
        channel_service: ChannelServiceProtocol,
        baas: cfg.BaasConfig,
        common_whitelist_service: CommonWhiteListService,
        system_config_service: SystemConfigService,
        artifact_transfers: ArtifactTransferRegistry,
    ) -> BotBuildService:
        """Construct ``BotBuildService`` with sandbox registry support."""
        return BotBuildService(
            artifact_transfers=artifact_transfers,
            build_ignore_repository=build_ignore_repository,
            user_list_repository=user_list_repository,
            env=env_utils.get_current_env(),
            device_service=device_service,
            baas_service=baas_service,
            path_factory=path_factory,
            passport_plugin=passport_plugin,
            device_binding_repo=device_binding_repo,
            sandbox_registry=sandbox_registry,
            channel_service=channel_service,
            bot_repository=bot_repo,
            teclaw_template_uuid=baas.teclaw_template_uuid,
            common_whitelist_service=common_whitelist_service,
            baas_template_resolver=SystemConfigBaasTemplateResolver(system_config_service),
        )

    @singleton
    @provider
    @inject
    def bot_process_registry(
        self, template_service: TemplateService
    ) -> BotProcessRegistry:
        """Construct bot-type-specific binding response processors."""
        return BotProcessRegistry(
            personal_bot_process=PersonalBotProcess(template_service),
            service_bot_process=ServiceBotProcess(template_service),
            default_bot_process=EmptyBotProcess(),
        )

    @singleton
    @provider
    @inject
    def bot_publish_service(
        self,
        injector: Injector,
        bot_publish_repo: BotPublishRepositoryProtocol,
        bot_repo: BotRepository,
        bot_service: BotService,
        device_binding_repo: DeviceBindingRepository,
        bcn_service: BcnService,
        quality_task_service: QualityTaskServiceProtocol,
        publish_operation_repo: PublishOperationRepository,
        task_queue_service: TaskQueueService,
        bot_process_registry: BotProcessRegistry,
        common_config_service: CommonConfigService,
        passport_plugin: PassportPlugin,
    ) -> BotPublishService:
        """Construct ``BotPublishService``.

        ``BotPublishService`` and ``PublishFlowService`` reference each
        other. The cycle is broken with a lazy ``Callable[[], PublishFlowService]``
        provider — ``BotPublishService`` only resolves it on first use,
        by which time the injector has cached the ``PublishFlowService``
        singleton.
        """
        return BotPublishService(
            bot_publish_repo=bot_publish_repo,
            bot_repo=bot_repo,
            bot_service=bot_service,
            device_binding_repo=device_binding_repo,
            bcn_service=bcn_service,
            quality_task_service=quality_task_service,
            publish_operation_repo=publish_operation_repo,
            task_queue_service=task_queue_service,
            bot_process_registry=bot_process_registry,
            common_config_service=common_config_service,
            passport_plugin=passport_plugin,
            publish_flow_service_provider=lambda: injector.get(PublishFlowService),
            # Profiles without a lifecycle registry only support the legacy tag lookup.
            eval_resolver_provider=(
                (lambda: injector.get(EvalBindingResolverProtocol))
                if injector.binder.has_explicit_binding_for(EvalBindingResolverProtocol)
                else None
            ),
        )

    @provider
    @singleton
    def arca_snapshot_producer(
        self,
        bot_build_service: BotBuildService,
        layout_repository: SkillsPoolLayoutRepositoryProtocol,
        capability_reader: BotCapabilityStateReaderProtocol,
        center_store: CanonicalCenterStoreConfig,
        canonical_center_versions: CanonicalCenterVersionStore,
    ) -> ArcaSnapshotProducer:
        """ARCA snapshot plus the service draft's frozen Skills layout."""
        from agentclaw.community.core.storage import path as storage_path

        return ArcaSnapshotProducer(
            bot_build_service,
            ServiceSkillsManifestBuilder(
                layout_repository,
                capability_reader,
                center_store.base_prefix,
                canonical_center_versions,
                storage_path.get_skills_repo_path(),
            ),
        )

    @singleton
    @provider
    def mcporter_composer(self) -> McporterComposer:
        return McporterComposer()

    @singleton
    @provider
    @inject
    def config_composer_input_collector(
        self, injector: Injector
    ) -> ConfigComposerInputCollector:
        """Concrete collector (Task 15a) — constructed explicitly so the
        identity↔harness import cycle stays deferred (collector types
        ``IdentityService`` under ``TYPE_CHECKING``)."""
        from agentclaw.community.core.services.identity import IdentityService
        from agentclaw.community.core.skill_center.factories import SkillSetServiceFactory
        from agentclaw.community.core.mcp.services.config_service import MCPConfigService
        from agentclaw.community.core.repository.protocols.platform import ResourceRepositoryProtocol

        return ConfigComposerInputCollector(
            skill_set_service_factory=injector.get(SkillSetServiceFactory),
            mcp_config_service=injector.get(MCPConfigService),
            resource_repository=injector.get(ResourceRepositoryProtocol),
            bot_repo=injector.get(BotRepository),
            path_factory=injector.get(WorkspacePathFactory),
            identity_service=injector.get(IdentityService),
            overrides_reader=injector.get(ChannelEngineOverridesReader),
            center_store=injector.get(CanonicalCenterVersionStore),
            # W8: the platform's copy of a teclaw bot's manifest-delivered
            # files, and which categories it asserts. Asked for by the Protocol
            # pair, because which reader answers is the deployment's delivery
            # mode (manifest_fetch_module selects it).
            managed_files_reader=injector.get(ComposeManagedFilesReader),
            # W9: ``ac_bot_cli_tool``. Without it every production compose
            # yields no tool refs at all — the row and the bytes exist and the
            # artifact never mentions them.
            cli_tool_repository=injector.get(BotCliToolRepositoryProtocol),
        )

    @singleton
    @provider
    @inject
    def config_composer(
        self,
        mcporter_composer: McporterComposer,
        collector: ConfigComposerInputCollector,
        bot_oss: cfg.ObjectStorageConfig,
        center_store: CanonicalCenterStoreConfig,
    ) -> ConfigComposer:
        """Single backend config composer (Task 8 + collector DI Task 15a).

        ``stores`` carries the physical coordinates (location only, no
        credentials) for each ``store_id`` a source may reference. The composer
        embeds only the stores a bot actually references. The artifact is teclaw's
        (ARCA uses the rsync snapshot, never composes), and teclaw fetches from
        **OSS**, so both stores are ``type="oss"`` in the OSS bucket
        (``ObjectStorageConfig.bucket_name``):

        - ``skill-repo`` — the global shared skills market
          (``get_skills_repo_path()`` = ``aidesktop/{env_dir}/bolt_shared/skills-repo``,
          the canonical OSS key, same one ARCA mounts); shared across bots, engine
          pulls the whole package from OSS.
        - ``bot-data`` — all per-bot files (resources, identity files, AND user
          skills-local skills), under the teclaw namespace
          ``get_teclaw_bolt_data_prefix()`` = ``teclaw/{env}/bolt_data``. The per-bot
          ``{entity}/{bot}/...`` lives in the ref path, so one base serves every bot.
          The teclaw fs plugin materializes bytes to ``{base}/{path}`` (via
          ``ConfigComposer.oss_location``), so write-key == this artifact ref."""
        return ConfigComposer(
            mcporter_composer=mcporter_composer,
            collector=collector,
            stores={
                "skill-repo": StoreRef(
                    type="oss",
                    bucket=bot_oss.bucket_name,
                    base=get_skills_repo_path(),
                ),
                "bot-data": StoreRef(
                    type="oss",
                    bucket=bot_oss.bucket_name,
                    base=get_teclaw_bolt_data_prefix(),
                ),
                "skill-center": StoreRef(
                    type="oss",
                    bucket=bot_oss.bucket_name,
                    base=center_store.base_prefix,
                ),
            },
        )

    @singleton
    @provider
    @inject
    def external_compose_producer(
        self, composer: ConfigComposer
    ) -> ExternalComposeProducer:
        """External (compose-from-DB+NAS) build producer. Base impl —
        ``engine_ext`` defaults to ``{}``; the teclaw subclass that fetches a
        real ``engine_ext`` is 🔒 Task 15 (engine handshake). The composed
        artifact is refs-only and pinned straight onto ``ext.config_artifact``
        (no separate materialization store)."""
        return ExternalComposeProducer(composer)

    @singleton
    @provider
    @inject
    def deploy_artifact_producer_router(
        self,
        arca_producer: ArcaSnapshotProducer,
        external_producer: ExternalComposeProducer,
    ) -> DeployArtifactProducerRouter:
        """Provider-keyed build-artifact producer selector (Task 12 + 15a).

        arca/baas → existing ``build()`` (behavior-unchanged); teclaw →
        the compose-from-DB+NAS producer (now that the ``ConfigComposer``
        collector DI has landed). No teclaw bots exist yet, so this changes
        nothing for current bots; the prod teclaw ``engine_ext`` fetch is Task 15.
        """
        return DeployArtifactProducerRouter(
            providers={
                "arca": arca_producer,
                "baas": arca_producer,
                "teclaw": external_producer,
            },
            default_provider_key="baas",
        )

    @singleton
    @provider
    @inject
    def publish_flow_service(
        self,
        injector: Injector,
        bot_publish_service: BotPublishService,
        bot_build_service: BotBuildService,
        baas_service: BaasService,
        bot_service: BotService,
        producer_router: DeployArtifactProducerRouter,
        common_config_service: CommonConfigService,
        device_binding_repo: DeviceBindingRepository,
        resolver: DeviceContextResolver,
        device_fs_dispatcher: DeviceFilesystemDispatcher,
        oss_storage: ObjectStoragePlugin,
        channel_overrides_reader: ChannelEngineOverridesReader,
        task_queue_service: TaskQueueService,
        publish_operation_repo: PublishOperationRepository,
        runtime_projector: ApiBotRuntimeProjectorProtocol,
        runtime_layout_probe: RuntimeLayoutProbeServiceProtocol,
        cli_deliveries: CliDeliveryRepository,
    ) -> PublishFlowService:
        """Construct ``PublishFlowService``.

        The cycle with ``BotPublishService`` is broken on the other
        side via a lazy ``Callable[[], PublishFlowService]`` provider —
        no back-reference setup needed here. The build-artifact producer
        router is injected (see ``deploy_artifact_producer_router``). The
        resolver + device-fs dispatcher + a ``TeclawFilePromotion`` (over the
        OSS client) power the teclaw build-time file snapshot.
        """
        return PublishFlowService(
            cli_delivery_in_flight=cli_deliveries.has_in_flight,
            employee_publication_provider=lambda: injector.get(DigitalEmployeePublicationProtocol),
            bot_publish_service=bot_publish_service,
            bot_build_service=bot_build_service,
            baas_service=baas_service,
            bot_service=bot_service,
            producer_router=producer_router,
            common_config_service=common_config_service,
            device_binding_repo=device_binding_repo,
            resolver=resolver,
            device_fs_dispatcher=device_fs_dispatcher,
            teclaw_file_promotion=TeclawFilePromotion(
                oss_storage=oss_storage,
                # W9: a promotion copies the bot's tool objects into the new
                # stage's prefix from the platform's own record, rather than
                # reading them back out of the engine.
                cli_tool_repository=injector.get(BotCliToolRepositoryProtocol),
                cli_tool_store=CliToolStore(
                    object_storage=oss_storage,
                    store_base=get_teclaw_bolt_data_prefix,
                ),
            ),
            channel_overrides_reader=channel_overrides_reader,
            task_queue_service=task_queue_service,
            publish_operation_repo=publish_operation_repo,
            runtime_projector=runtime_projector,
            runtime_layout_probe=runtime_layout_probe,
        )

    @singleton
    @provider
    @inject
    def publish_task_lifecycle(
        self,
        injector: Injector,
        registry: HandlerRegistry,
        flow: PublishFlowService,
        task_queue_service: TaskQueueService,
        publishes: BotPublishRepositoryProtocol,
        bindings: DeviceBindingRepository,
    ) -> PublishTaskLifecycle:
        """Register the durable publish task handlers into the shared
        ``HandlerRegistry``. A singleton ``Lifecycle`` so discovery runs its
        ``bootstrap()`` before ``TaskWorker.startup()`` claims (mirrors
        ``baas_publish_task_lifecycle`` in ``DevicesModule``).

        The approval trigger handler resolves ``PublishApprovalService`` lazily to
        break its DI cycle with ``PublishFlowService``.
        """
        return PublishTaskLifecycle(
            registry=registry,
            flow=flow,
            task_queue_service=task_queue_service,
            approval_service_provider=lambda: injector.get(PublishApprovalService),
            selection_provider=lambda: injector.get(BotKnowledgePublicationSelectionProtocol),
        )

    @singleton
    @provider
    @inject
    def baas_service_factory(
        self, injector: Injector
    ) -> Callable[[], BaasService]:
        """Lazy provider so callers can break injector cycles by deferring
        ``BaasService`` resolution to call time (mirrors
        ``bot_service_factory`` in ``bot_management_module``).
        """
        return lambda: injector.get(BaasService)

    @singleton
    @provider
    @inject
    def _baas_service_protocol(self, svc: BaasService) -> BaasServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _bot_build_service_protocol(self, svc: BotBuildService) -> BotBuildServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _bot_publish_service_protocol(self, svc: BotPublishService) -> BotPublishServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _publish_flow_service_protocol(self, svc: PublishFlowService) -> PublishFlowServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def publish_approval_service(
        self,
        injector: Injector,
        publish_service: BotPublishService,
        process_service: ApprovalWorkflowPlugin,
        bot_service: BotService,
        task_queue_service: TaskQueueService,
    ) -> PublishApprovalService:
        """Construct ``PublishApprovalService`` with lazy publish flow service provider.

        The cycle with ``PublishFlowService`` is broken via a lazy ``Callable[[], PublishFlowService]``
        provider — the approval service only resolves it on first use (in the callback handler),
        by which time the injector has cached the singleton.
        """
        return PublishApprovalService(
            publish_service=publish_service,
            publish_flow_service_provider=lambda: injector.get(PublishFlowService),
            process_service=process_service,
            bot_service=bot_service,
            task_queue_service=task_queue_service,
        )

    @singleton
    @provider
    @inject
    def _publish_approval_service_protocol(
        self, svc: PublishApprovalService
    ) -> PublishApprovalServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def service_bot_eval_service(
        self,
        bot_repo: BotRepository,
        publish_repo: BotPublishRepositoryProtocol,
        collaborator_service: CollaboratorServiceProtocol,
        eval_gate: ServiceBotEvalPlugin,
        quality_tasks: QualityTaskServiceProtocol,
        task_processor: TaskProcessorProtocol,
        masa_eval_http: Annotated[HttpClient, QUALIFIER_MASA_AGENT_EVAL],
    ) -> ServiceBotEvalService:
        """Bind evaluation release context and permissions to the selected plugin."""
        return ServiceBotEvalService(
            bot_repo=bot_repo,
            publish_repo=publish_repo,
            collaborator_service=collaborator_service,
            plugin=eval_gate,
            quality_tasks=quality_tasks,
            task_processor=task_processor,
            masa_eval_http=masa_eval_http,
        )

    @singleton
    @provider
    @inject
    def service_publication_facade(
        self,
        bot_repo: BotRepository,
        publish_repo: BotPublishRepositoryProtocol,
        publish_service: BotPublishServiceProtocol,
        flow_service: PublishFlowServiceProtocol,
        approval_service: PublishApprovalServiceProtocol,
        collaborator_service: CollaboratorServiceProtocol,
        lock_service: CollaboratorLockServiceProtocol,
        bot_service: BotService,
        device_service: DeviceServiceProtocol,
        eval_gate: ServiceBotEvalPlugin,
        user_list_repository: UserListRepositoryProtocol,
    ) -> ServicePublicationFacade:
        """Construct the public publication facade from existing domain services."""
        return ServicePublicationFacade(
            bot_repo=bot_repo,
            publish_repo=publish_repo,
            publish_service=publish_service,
            flow_service=flow_service,
            approval_service=approval_service,
            collaborator_service=collaborator_service,
            lock_service=lock_service,
            bot_service=bot_service,
            device_service=device_service,
            eval_gate=eval_gate,
            user_list_repo=user_list_repository,
        )

    @singleton
    @provider
    @inject
    def _service_bot_eval_service_protocol(
        self, service: ServiceBotEvalService
    ) -> ServiceBotEvalServiceProtocol:
        return service

    @singleton
    @provider
    @inject
    def _service_publication_facade_protocol(
        self, facade: ServicePublicationFacade
    ) -> ServicePublicationFacadeProtocol:
        return facade

    @singleton
    @provider
    @inject
    def service_edit_lock_service(
        self,
        bot_repo: BotRepository,
        collaborator_service: CollaboratorServiceProtocol,
        lock_service: CollaboratorLockServiceProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> ServiceEditLockService:
        """Construct edit locks without resolving the publication pipeline."""
        return ServiceEditLockService(
            bot_repo=bot_repo,
            collaborator_service=collaborator_service,
            lock_service=lock_service,
            space_access=space_access,
        )

    @singleton
    @provider
    @inject
    def _service_edit_lock_service_protocol(
        self,
        service: ServiceEditLockService,
    ) -> ServiceEditLockServiceProtocol:
        return service

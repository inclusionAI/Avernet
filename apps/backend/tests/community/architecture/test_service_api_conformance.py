"""Service API gate: every registered Protocol matches its concrete service.

``api/README.md`` has promised this file in two places since the Service API
layer was introduced — it was never written, so nothing checked that a concrete
service still satisfies the Protocol adapters inject. The README states the
contract:

    Conformance is checked **structurally**, and a concrete service *may* also
    inherit its Protocol. Either way ``test_service_api_conformance.py``
    parametrizes over every ``(Protocol, ConcreteService)`` pair and asserts
    ``issubclass`` against the ``@runtime_checkable`` Protocol — so a missing
    or renamed method on the concrete class fails CI rather than only showing
    up as a router-time ``AttributeError``.

An inheriting service whose Protocol members are all ``@abstractmethod`` already
fails at construction, so for those pairs this file is a backstop; it stays the
only gate for the structural-only services, and its signature check below
catches drift that inheritance does not.

Three checks per pair, because ``issubclass`` on a ``runtime_checkable`` Protocol
verifies method **names only**:

1. ``issubclass`` — catches a removed or renamed method (the README's contract).
2. Full signature equality — parameter names, **kinds** and defaults, plus
   coroutine status. Comparing names alone still passes when a method turns
   from ``async def`` into ``def`` (the adapter then awaits a non-awaitable) or
   when a keyword-only parameter becomes positional-only (the adapter then
   calls it by keyword). Both fail every affected request while the gate stays
   green, so the comparison has to cover the whole shape.

3. No leftover ``__abstractmethods__``. Checks 1 and 2 are *blind* for a
   service that inherits its Protocol: drop a method and the Protocol's own
   ``...`` stub is inherited in its place, so the name still resolves and the
   signature is compared against itself. Both pass on a class that cannot even
   be constructed, moving the failure from CI to DI startup.

``_PAIRS`` starts with the contract added in this PR. It is a registry, not a
discovery walk: most Protocols in ``api/`` still declare
``*args: Any, **kwargs: Any``, against which a signature check is vacuous, so
listing them here would assert nothing while implying coverage. Add a pair when
its Protocol is given real signatures.
"""

from __future__ import annotations

import inspect

from agentclaw.community.api.cli_market_service import CliMarketServiceProtocol
from agentclaw.community.core.acli_clis.market_service import CliMarketService
from agentclaw.community.api.bot_knowledge_service import (
    BotKnowledgePublicationSelectionProtocol,
    BotKnowledgeServiceProtocol,
)
from agentclaw.community.core.bot_knowledge.publication_selection import (
    BotKnowledgePublicationSelection,
)
from agentclaw.community.core.bot_knowledge.service import BotKnowledgeService

from agentclaw.community.api.space_management_service import (
    SpaceManagementServiceProtocol,
)
from agentclaw.community.core.spaces.services.space_management_service import (
    SpaceManagementService,
)

from agentclaw.community.api.cron_admin_service import CronAdminServiceProtocol
from agentclaw.community.core.cron.services.cron_admin import CronAdminService

import pytest
from agentclaw.community.api.file_count_service import FileCountServiceProtocol
from agentclaw.community.api.engine_session_files import EngineSessionFilesProtocol
from agentclaw.community.core.session_resources.engine_files import (
    EngineSessionFilesService,
)
from agentclaw.community.api.work_items_service import (
    AICodingWorkItemsServiceProtocol,
)
from agentclaw.community.core.aicoding.services.work_items_service import (
    AICodingWorkItemsService,
)
from agentclaw.community.api.mcp_scoped_config_service import (
    MCPScopedConfigServiceProtocol,
)
from agentclaw.community.core.mcp.scoped_config_flow import MCPScopedConfigService
from agentclaw.community.core.service_bot.services.file_count_service import (
    FileCountService,
)
from agentclaw.community.api.build_ignore_service import BuildIgnoreServiceProtocol
from agentclaw.community.core.service_bot.services.build_ignore_service import (
    BuildIgnoreService,
)

from agentclaw.community.api.bot_dormant_service import (
    BotDormantActivateServiceProtocol,
    BotDormantAuditServiceProtocol,
    BotDormantRecycleServiceProtocol,
    BotDormantRecycleOperationProtocol,
)
from agentclaw.community.api.bot_runtime_projector import (
    BotRuntimeProjectorProtocol,
)
from agentclaw.community.api.collaborator_service import CollaboratorServiceProtocol
from agentclaw.community.api.installation_backfill_service import (
    InstallationBackfillServiceProtocol,
)
from agentclaw.community.api.bot_common_config_service import (
    BotCommonConfigServiceProtocol,
)
from agentclaw.community.api.bot_inventory_service import BotInventoryServiceProtocol
from agentclaw.community.api.bot_startup_script_service import (
    BotStartupScriptServiceProtocol,
)
from agentclaw.community.api.bot_cli_tool_service import (
    BotCliToolServiceProtocol,
)
from agentclaw.community.core.apply_engine.cli_tools.bot_service import (
    BotCliToolService,
)
from agentclaw.community.core.common_config.bot_config_service import (
    BotCommonConfigService,
)
from agentclaw.community.api.apply_run_service import (
    ApplyRunServiceProtocol,
)
from agentclaw.community.api.bot_config_manifest_service import (
    BotConfigManifestServiceProtocol,
)
from agentclaw.community.api.bot_genome_promotion_service import (
    GenomePromotionServiceProtocol,
)
from agentclaw.community.api.bot_genome_registry_service import (
    GenomeRegistryProtocol,
)
from agentclaw.community.api.source_credential_service import (
    SourceCredentialServiceProtocol,
)
from agentclaw.community.api.bot_space_service import BotSpaceServiceProtocol
from agentclaw.community.api.engine_version_service import EngineVersionServiceProtocol
from agentclaw.community.core.bot_management.engine_version.service import (
    EngineVersionService,
)
from agentclaw.community.api.engine_config_service import EngineConfigServiceProtocol
from agentclaw.community.api.engine_connection_service import (
    EngineConnectionServiceProtocol,
)
from agentclaw.community.api.user_app_grant_service import (
    UserAppGrantServiceProtocol,
)
from agentclaw.community.api.bot_app_grant_service import (
    BotAppGrantServiceProtocol,
)
from agentclaw.community.api.engine_runtime_service import EngineRuntimeRelayProtocol
from agentclaw.community.api.session_source_listing import SessionSourceListingProtocol
from agentclaw.community.core.engine_runtime.session_listing import (
    SessionSourceListingService,
)
from agentclaw.community.api.health_diagnosis_service import (
    HealthDiagnosisServiceProtocol,
)
from agentclaw.community.api.expert_chat_instance_service import (
    ExpertChatInstanceServiceProtocol,
)
from agentclaw.community.core.expert_chat.expert_chat_instance_service_protocol import (
    ExpertChatInstanceServiceProtocol as CoreExpertChatInstanceServiceProtocol,
)
from agentclaw.community.core.expert_chat.services.expert_chat_instance_service import (
    ExpertChatInstanceService,
)
from agentclaw.community.api.local_bot_workflow_service import (
    LocalBotWorkflowServiceProtocol,
)
from agentclaw.community.api.skill_query_service import (
    SkillQueryServiceProtocol,
)
from agentclaw.community.api.skill_metadata_parser import (
    SkillMetadataParserProtocol,
)
from agentclaw.community.api.skill_center_gateway_service import (
    SkillCenterGatewayServiceProtocol,
)
from agentclaw.community.api.local_skill_upload_service import (
    LocalSkillUploadServiceProtocol,
)
from agentclaw.community.api.direct_activation_service import (
    DirectActivationServiceProtocol,
)
from agentclaw.community.api.local_skill_delete_service import (
    LocalSkillDeleteServiceProtocol,
)
from agentclaw.community.api.skill_set_management_service import (
    SkillSetManagementServiceProtocol,
)
from agentclaw.community.api.skill_version_materializer import (
    SkillVersionMaterializerProtocol,
)
from agentclaw.community.api.skill_center_reference_service import (
    SkillCenterReferenceServiceProtocol,
)
from agentclaw.community.api.skill_center_sync_service import (
    SkillCenterSyncServiceProtocol,
)
from agentclaw.community.api.track_latest import TrackLatestServiceProtocol
from agentclaw.community.api.tc_resource_ready_observer import (
    TcResourceReadyObserverProtocol,
)
from agentclaw.community.api.market_favorite_service import (
    MarketFavoriteServiceProtocol,
)
from agentclaw.community.api.bot_message_feedback_service import (
    BotMessageFeedbackServiceProtocol,
)
from agentclaw.community.api.repository_catalog_service import (
    RepositoryCatalogServiceProtocol,
)
from agentclaw.community.api.service_publication_facade import (
    ServicePublicationFacadeProtocol,
)
from agentclaw.community.api.service_edit_lock_service import (
    ServiceEditLockServiceProtocol,
)
from agentclaw.community.api.service_artifact_lineage import (
    ServiceArtifactLineageReaderProtocol,
)
from agentclaw.community.api.space_skill_offline_service import (
    SpaceSkillOfflineServiceProtocol,
)
from agentclaw.community.api.space_service import (
    SpaceAccessServiceProtocol,
    SpaceMemberServiceProtocol,
    SpaceServiceProtocol,
)
from agentclaw.community.api.space_skill_grant_service import (
    SpaceSkillGrantServiceProtocol,
)
from agentclaw.community.api.space_skill_application_service import (
    SpaceSkillApplicationServiceProtocol,
)
from agentclaw.community.api.space_skill_version_query_service import (
    SpaceSkillVersionQueryServiceProtocol,
)
from agentclaw.community.api.space_skill_editor_request_service import (
    SpaceSkillEditorRequestServiceProtocol,
)
from agentclaw.community.api.draft_edit_lease_service import (
    DraftEditLeaseServiceProtocol,
)
from agentclaw.community.core.bot_dormant.activate_service import ActivateBotService
from agentclaw.community.api.task.forum_interaction_service import (
    ForumAuthorStatsServiceProtocol,
    ForumInteractionServiceProtocol,
)
from agentclaw.community.api.task.forum_personal_center_activity_service import (
    ForumPersonalCenterActivityServiceProtocol,
)
from agentclaw.community.core.task.forum.interaction.forum_author_stats_service import (
    ForumAuthorStatsService,
)
from agentclaw.community.core.task.forum.interaction.forum_interaction_service import (
    ForumInteractionService,
)
from agentclaw.community.core.task.forum.interaction.personal_center_activity_service import (
    ForumPersonalCenterActivityService,
)
from agentclaw.community.core.bot_dormant.audit_service import DormantAuditService
from agentclaw.community.core.bot_dormant.recycle_service import RecycleBotService
from agentclaw.community.core.bot_collaborator.services.collaborator_service import (
    CollaboratorService,
)
from agentclaw.community.core.bot_inventory.protocols import (
    BotInventoryBotPort,
    DesktopBotInventoryPort,
)
from agentclaw.community.core.bot_inventory.services.bot_inventory_service import (
    BotInventoryService,
)
from agentclaw.community.core.bot_inventory.services.local_bot_workflow import (
    LocalBotWorkflowService,
)
from agentclaw.community.core.bot_management.services.bot_service import BotService
from agentclaw.community.core.bot_management.services.bot_space_service import (
    BotSpaceService,
)
from agentclaw.community.core.bot_startup_script.services.startup_script_service import (
    BotStartupScriptService,
)
from agentclaw.community.core.apply_engine.run.service import (
    ApplyRunService,
)
from agentclaw.community.core.bot_config_manifest.services.config_manifest_service import (
    BotConfigManifestService,
)
from agentclaw.community.core.bot_genome.promotion.service import GenomePromotionService
from agentclaw.community.core.bot_genome.registry import GenomeRegistryService
from agentclaw.community.core.bot_config_manifest.credentials.service import (
    SourceCredentialService,
)
from agentclaw.community.core.desktop_bot.services.desktop_bot_service import (
    DesktopBotService,
)
from agentclaw.community.core.engine_runtime.connection import EngineConnectionService
from agentclaw.community.core.engine_runtime.relay import EngineRuntimeRelay
from agentclaw.community.core.harness.services.health_diagnosis_service import (
    HealthDiagnosisService,
)
from agentclaw.community.core.services.engine_config import EngineConfigService
from agentclaw.community.core.skill_center.services.skill_query_service import (
    SkillQueryService,
)
from agentclaw.community.core.skill_center.services.skill_parser import SkillParser
from agentclaw.community.core.skill_center.services.skill_center_gateway_service import (
    SkillCenterGatewayService,
)
from agentclaw.community.core.skill_center.services.bot_runtime_projector import (
    BotRuntimeProjector,
)
from agentclaw.community.core.skill_center.services.installation_backfill_service import (
    InstallationBackfillService,
)
from agentclaw.community.core.skill_center.services.local_skill_upload_service import (
    LocalSkillUploadService,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_file_service import (
    TaskArtifactObjectFileService,
    TaskArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.skill_center.services.direct_activation_service import (
    DirectActivationService,
)
from agentclaw.community.core.bot_app_grant.services import (
    BotAppGrantService,
    UserAppGrantService,
)
from agentclaw.community.core.skill_center.services.local_skill_delete_service import (
    LocalSkillDeleteService,
)
from agentclaw.community.core.skill_center.services.repository_catalog_service import (
    RepositoryCatalogService,
)
from agentclaw.community.core.skill_center.services.skill_set_management_service import (
    SkillSetManagementService,
)
from agentclaw.community.core.skill_center.services.skill_version_materializer import (
    SkillVersionMaterializer,
)
from agentclaw.community.core.skill_center.services.skill_center_reference_service import (
    SkillCenterReferenceService,
)
from agentclaw.community.core.skill_center.services.skill_center_sync_service import (
    SkillCenterSyncService,
)
from agentclaw.community.core.skill_center.services.track_latest import (
    TrackLatestService,
)
from agentclaw.community.core.skill_center.services.space_skill_grant_service import (
    SpaceSkillGrantService,
)
from agentclaw.community.core.skill_center.services.space_skill_application_service import (
    SpaceSkillApplicationService,
)
from agentclaw.community.core.skill_center.services.space_skill_version_query_service import (
    SpaceSkillVersionQueryService,
)
from agentclaw.community.core.skill_center.services.space_skill_editor_request_service import (
    SpaceSkillEditorRequestService,
)
from agentclaw.community.core.skill_center.services.draft_edit_lease_service import (
    DraftEditLeaseService,
)
from agentclaw.community.core.market_favorites.services import MarketFavoriteService
from agentclaw.community.core.bot_message_feedback.service import (
    BotMessageFeedbackService,
)
from agentclaw.community.core.tc_file_upload_integrations.coordinator import (
    TcResourceReadyCoordinator,
)
from agentclaw.community.core.service_bot.services.service_publication_facade import (
    ServicePublicationFacade,
)
from agentclaw.community.api.agentswarm_service import (
    AgentSwarmServiceProtocol,
)
from agentclaw.community.core.agentswarm.service import AgentSwarmService
from agentclaw.community.core.service_bot.services.service_edit_lock_service import (
    ServiceEditLockService,
)
from agentclaw.community.core.service_bot.services.service_artifact_lineage_reader import (
    ServiceArtifactLineageReader,
)
from agentclaw.community.core.skill_center.services.space_skill_offline_service import (
    SpaceSkillOfflineService,
)
from agentclaw.community.core.spaces.services import (
    SpaceAccessService,
    SpaceMemberService,
    SpaceService,
)

from agentclaw.community.api.acli_cli_service import AcliCliServiceProtocol
from agentclaw.community.core.acli_clis.service import AcliCliService


# (Protocol, ConcreteService) pairs whose Protocol declares real signatures.
from agentclaw.community.api.user_list_service import UserListServiceProtocol
from agentclaw.community.core.user_list.service import UserListService


from agentclaw.community.api.expert_catalog_service import ExpertCatalogServiceProtocol
from agentclaw.community.core.expert_market.service import ExpertCatalogService
from agentclaw.community.api.expert_creation_service import (
    ExpertCreationServiceProtocol,
)
from agentclaw.community.core.expert_market.creation import ExpertCreationService

from agentclaw.community.api.conversation_knowledge_service import (
    ConversationKnowledgeServiceProtocol,
)
from agentclaw.community.core.knowledge_management.services.conversation import (
    ConversationKnowledgeService,
)

from agentclaw.community.api.bot_overview_service import BotOverviewServiceProtocol
from agentclaw.community.core.bot_overview.service import BotOverviewService
from agentclaw.community.api.task.todo_template_service import (
    TodoTemplateManagementServiceProtocol,
)
from agentclaw.community.api.task.todo_bot_team_service import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_template_lifecycle_protocol import (
    TodoBotTeamTemplateLifecycleProtocol,
)
from agentclaw.community.api.task.todo_product_creation_service import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.api.task.todo_product_state_sync_service import (
    TodoProductStateSyncServiceProtocol,
)
from agentclaw.community.api.task.todo_artifact_query_service import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.services.todo_bot_team_service import (
    TodoBotTeamService,
)
from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
    TodoProductCreationService,
)
from agentclaw.community.core.task.todos.product_state_sync_service import (
    TodoProductStateSyncService,
)
from agentclaw.community.core.task.todos.services.todo_artifact_query_service import (
    TodoArtifactQueryService,
)
from agentclaw.community.core.task.todos.services.todo_template_service import (
    TodoTemplateService,
)

from agentclaw.community.api.task.task_commission_service import TaskCommissionServiceProtocol
from agentclaw.community.core.task.context_collab.products.task_commission.service import TaskCommissionService

from agentclaw.community.api.task.product_profile_config_admin import ProductProfileConfigAdminProtocol
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.config_admin import ProductProfileConfigAdmin
from agentclaw.community.api.task.product_profile_service import ProductProfileServiceProtocol
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import ProductProfileService

from agentclaw.community.api.task.rollout_progress_service import RolloutProgressServiceProtocol
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import RolloutEngine

from agentclaw.community.api.task.context_collab_artifact_object_file_service import (
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectFileService,
)


from agentclaw.community.api.bot_retirement import BotRetirementProtocol
from agentclaw.community.core.service_bot.services.bot_retirement import BotRetirementService
from agentclaw.community.api.evolution_binding_service import EvolutionBindingServiceProtocol
from agentclaw.community.core.evolution_bindings.service import EvolutionBindingService
from agentclaw.community.api.evolution_catalog_service import EvolutionCatalogServiceProtocol
from agentclaw.community.core.evolution_catalog.service import EvolutionCatalogService


from agentclaw.community.api.evolution_run_service import EvolutionRunServiceProtocol
from agentclaw.community.core.evolution_runs.service import OfflineRuns
from agentclaw.community.api.bcn_channel_service import BcnChannelServiceProtocol
from agentclaw.community.core.channel.services.bcn_channel_service import BcnChannelService

from agentclaw.community.api.knowledge_automation_service import (
    KnowledgeAutoAuthorizationServiceProtocol,
)
from agentclaw.community.core.knowledge_management.automation.policy import (
    KnowledgeAutoAuthorizationService,
)


_PAIRS = [
    (BcnChannelServiceProtocol, BcnChannelService),
    (KnowledgeAutoAuthorizationServiceProtocol, KnowledgeAutoAuthorizationService),
    (BotRetirementProtocol, BotRetirementService),
    (EvolutionRunServiceProtocol, OfflineRuns),
    (EvolutionBindingServiceProtocol, EvolutionBindingService),
    (EvolutionCatalogServiceProtocol, EvolutionCatalogService),
    (ContextCollabArtifactObjectFileServiceProtocol, ContextCollabArtifactObjectFileService),
    (RolloutProgressServiceProtocol, RolloutEngine),
    (TodoArtifactQueryServiceProtocol, TodoArtifactQueryService),
    (ProductProfileServiceProtocol, ProductProfileService),
    (ProductProfileConfigAdminProtocol, ProductProfileConfigAdmin),
    (TodoProductCreationServiceProtocol, TodoProductCreationService),
    (TodoProductStateSyncServiceProtocol, TodoProductStateSyncService),
    (TodoBotTeamServiceProtocol, TodoBotTeamService),
    (TodoBotTeamTemplateLifecycleProtocol, TodoTemplateService),
    (CliMarketServiceProtocol, CliMarketService),
    (TodoTemplateManagementServiceProtocol, TodoTemplateService),
    (TaskCommissionServiceProtocol, TaskCommissionService),
    (EngineSessionFilesProtocol, EngineSessionFilesService),
    (AICodingWorkItemsServiceProtocol, AICodingWorkItemsService),
    (BotOverviewServiceProtocol, BotOverviewService),
    (ConversationKnowledgeServiceProtocol, ConversationKnowledgeService),
    (BotKnowledgeServiceProtocol, BotKnowledgeService),
    (BotKnowledgePublicationSelectionProtocol, BotKnowledgePublicationSelection),
    (UserListServiceProtocol, UserListService),
    (SpaceManagementServiceProtocol, SpaceManagementService),
    (CronAdminServiceProtocol, CronAdminService),
    (AgentSwarmServiceProtocol, AgentSwarmService),
    (MCPScopedConfigServiceProtocol, MCPScopedConfigService),
    (FileCountServiceProtocol, FileCountService),
    (BuildIgnoreServiceProtocol, BuildIgnoreService),
    (BotCommonConfigServiceProtocol, BotCommonConfigService),
    (ExpertChatInstanceServiceProtocol, ExpertChatInstanceService),
    (BotAppGrantServiceProtocol, BotAppGrantService),
    (UserAppGrantServiceProtocol, UserAppGrantService),
    (CollaboratorServiceProtocol, CollaboratorService),
    (BotInventoryServiceProtocol, BotInventoryService),
    (BotStartupScriptServiceProtocol, BotStartupScriptService),
    (BotConfigManifestServiceProtocol, BotConfigManifestService),
    (SourceCredentialServiceProtocol, SourceCredentialService),
    (ApplyRunServiceProtocol, ApplyRunService),
    (GenomeRegistryProtocol, GenomeRegistryService),
    (GenomePromotionServiceProtocol, GenomePromotionService),
    (BotCliToolServiceProtocol, BotCliToolService),
    (BotSpaceServiceProtocol, BotSpaceService),
    (LocalBotWorkflowServiceProtocol, LocalBotWorkflowService),
    (BotDormantActivateServiceProtocol, ActivateBotService),
    (BotDormantRecycleServiceProtocol, RecycleBotService),
    (BotDormantRecycleOperationProtocol, RecycleBotService),
    (BotDormantAuditServiceProtocol, DormantAuditService),
    (BotInventoryBotPort, BotService),
    (DesktopBotInventoryPort, DesktopBotService),
    (EngineConfigServiceProtocol, EngineConfigService),
    (EngineVersionServiceProtocol, EngineVersionService),
    (EngineRuntimeRelayProtocol, EngineRuntimeRelay),
    (SessionSourceListingProtocol, SessionSourceListingService),
    (EngineConnectionServiceProtocol, EngineConnectionService),
    (HealthDiagnosisServiceProtocol, HealthDiagnosisService),
    (BotRuntimeProjectorProtocol, BotRuntimeProjector),
    (InstallationBackfillServiceProtocol, InstallationBackfillService),
    (SkillQueryServiceProtocol, SkillQueryService),
    (SkillMetadataParserProtocol, SkillParser),
    (SpaceSkillGrantServiceProtocol, SpaceSkillGrantService),
    (SpaceSkillApplicationServiceProtocol, SpaceSkillApplicationService),
    (SpaceSkillVersionQueryServiceProtocol, SpaceSkillVersionQueryService),
    (SpaceSkillEditorRequestServiceProtocol, SpaceSkillEditorRequestService),
    (DraftEditLeaseServiceProtocol, DraftEditLeaseService),
    (SkillCenterGatewayServiceProtocol, SkillCenterGatewayService),
    (LocalSkillUploadServiceProtocol, LocalSkillUploadService),
    (DirectActivationServiceProtocol, DirectActivationService),
    (LocalSkillDeleteServiceProtocol, LocalSkillDeleteService),
    (RepositoryCatalogServiceProtocol, RepositoryCatalogService),
    (SkillSetManagementServiceProtocol, SkillSetManagementService),
    (SkillVersionMaterializerProtocol, SkillVersionMaterializer),
    (SkillCenterReferenceServiceProtocol, SkillCenterReferenceService),
    (SkillCenterSyncServiceProtocol, SkillCenterSyncService),
    (TrackLatestServiceProtocol, TrackLatestService),
    (TcResourceReadyObserverProtocol, TcResourceReadyCoordinator),
    (SpaceServiceProtocol, SpaceService),
    (SpaceAccessServiceProtocol, SpaceAccessService),
    (SpaceMemberServiceProtocol, SpaceMemberService),
    (MarketFavoriteServiceProtocol, MarketFavoriteService),
    (BotMessageFeedbackServiceProtocol, BotMessageFeedbackService),
    (ForumInteractionServiceProtocol, ForumInteractionService),
    (ForumAuthorStatsServiceProtocol, ForumAuthorStatsService),
    (
        ForumPersonalCenterActivityServiceProtocol,
        ForumPersonalCenterActivityService,
    ),
    (ServicePublicationFacadeProtocol, ServicePublicationFacade),
    (ServiceEditLockServiceProtocol, ServiceEditLockService),
    (ServiceArtifactLineageReaderProtocol, ServiceArtifactLineageReader),
    (SpaceSkillOfflineServiceProtocol, SpaceSkillOfflineService),
    (AcliCliServiceProtocol, AcliCliService),
    (TaskArtifactObjectFileServiceProtocol, TaskArtifactObjectFileService),
    (ExpertCatalogServiceProtocol, ExpertCatalogService),
    (ExpertCreationServiceProtocol, ExpertCreationService),
]

_IDS = [f"{p.__name__}->{c.__name__}" for p, c in _PAIRS]


def _protocol_methods(protocol: type) -> list[str]:
    """Method names the Protocol declares (excluding typing/object machinery)."""
    return sorted(
        name
        for name, value in vars(protocol).items()
        if callable(value) and not name.startswith("_")
    )


@pytest.mark.unit
@pytest.mark.parametrize(("protocol", "concrete"), _PAIRS, ids=_IDS)
def test_concrete_service_satisfies_protocol(protocol, concrete) -> None:
    """The README's structural gate: a missing/renamed method fails CI."""
    assert issubclass(concrete, protocol), (
        f"{concrete.__name__} no longer satisfies {protocol.__name__}. "
        f"Protocol declares: {_protocol_methods(protocol)}; "
        f"missing on the concrete class: "
        f"{[m for m in _protocol_methods(protocol) if not hasattr(concrete, m)]}"
    )


@pytest.mark.unit
@pytest.mark.parametrize(("protocol", "concrete"), _PAIRS, ids=_IDS)
def test_protocol_signatures_match_the_implementation(protocol, concrete) -> None:
    """Parameter names/kinds must match — ``issubclass`` only checks names.

    A renamed keyword argument keeps the method present, so the check above
    stays green while every call through the Protocol raises ``TypeError``.
    """
    mismatches: list[str] = []
    for name in _protocol_methods(protocol):
        impl = getattr(concrete, name, None)
        if impl is None:
            continue  # reported by the issubclass test
        declared_fn = getattr(protocol, name)
        declared = inspect.signature(declared_fn)
        actual = inspect.signature(impl)

        # Awaitability: adapters `await` these, so async→sync breaks every call.
        if inspect.iscoroutinefunction(declared_fn) != inspect.iscoroutinefunction(
            impl
        ):
            mismatches.append(
                f"{name}: protocol "
                f"{'async' if inspect.iscoroutinefunction(declared_fn) else 'sync'} "
                f"!= impl {'async' if inspect.iscoroutinefunction(impl) else 'sync'}"
            )

        # Names, kinds AND defaults — a keyword-only parameter turning
        # positional-only keeps the name but breaks every keyword call site.
        def _shape(sig: inspect.Signature) -> list[tuple[str, int, object]]:
            return [(p.name, p.kind.value, p.default) for p in sig.parameters.values()]

        if _shape(declared) != _shape(actual):
            mismatches.append(
                f"{name}: protocol {_shape(declared)} != impl {_shape(actual)}"
            )
    assert not mismatches, (
        f"{concrete.__name__} drifted from {protocol.__name__}:\n  "
        + "\n  ".join(mismatches)
    )


@pytest.mark.unit
def test_expert_chat_instance_api_reexports_owning_core_protocol() -> None:
    """The adapter and concrete service must share one Protocol authority."""
    assert ExpertChatInstanceServiceProtocol is CoreExpertChatInstanceServiceProtocol


@pytest.mark.unit
def test_registry_is_not_empty() -> None:
    """Guard the guard — an emptied registry would pass everything silently."""
    assert _PAIRS, "no (Protocol, ConcreteService) pairs registered"


@pytest.mark.unit
@pytest.mark.parametrize(("protocol", "concrete"), _PAIRS, ids=_IDS)
def test_concrete_service_is_not_left_abstract(protocol, concrete) -> None:
    """A service that inherits its Protocol must implement every member.

    ``api/README.md`` permits a concrete service to inherit its Protocol. That
    creates a blind spot in the two checks above — a dropped method is silently
    replaced by the Protocol's inherited ``...`` stub, which satisfies both — so
    check the ABC side too: anything left abstract cannot be constructed and
    would fail at DI startup instead of here.

    Structural services are unaffected; they inherit nothing and have no
    ``__abstractmethods__``.
    """
    left_abstract = sorted(getattr(concrete, "__abstractmethods__", frozenset()))
    assert not left_abstract, (
        f"{concrete.__name__} inherits {protocol.__name__} but leaves "
        f"{left_abstract} unimplemented — the class is abstract and DI would "
        "fail at startup."
    )

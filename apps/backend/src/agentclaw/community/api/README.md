# `agentclaw.community.api`

**The Service API surface.** A flat collection of modules, one per
public service, that re-export the `@runtime_checkable Protocol` any
consumer (HTTP, CLI, in-process embedder) calls against. FastAPI routers
live next door under `adapters/http/`; they
Inject a Protocol from this layer rather than the concrete service class
in `core/`.

## Where a Protocol is defined

**In its owning core module**, and re-exported here:

```
core/skill_center/skill_query_service_protocol.py   # the Protocol
core/skill_center/services/skill_query_service.py   # class SkillQueryService(SkillQueryServiceProtocol)
api/skill_query_service.py                          # re-export only
adapters/http/skill_center/router.py                # Injected(SkillQueryServiceProtocol)
```

The concrete service inherits its Protocol, and because both live in
`core/` that inheritance is a `core -> core` import — no cross-layer
waiver. Adapters are unaffected: they still import the name from `api/`.

This is what the layer chain (`api/ -> core/ -> plugin_api/ -> plugins/`)
already allows and what `arch.rules.md` Rule 3 actually asks for — a
Service API defined separately from the *delivery* layer, which `core/`
is. Defining Protocols *in* `api/` instead forced every implementing
service to import across the boundary, and each one needed a hand-written
exception in `test_architecture_compliance.py`. That list grew per
service; it no longer does.

## Why inherit rather than duck-type

Conformance is checked structurally, so a service *can* satisfy its
Protocol without naming it. Prefer inheritance anyway:

- it makes the contract navigable in an IDE — jump from Protocol to
  implementation and back — instead of forcing a reader to find the DI
  binding first;
- when every Protocol member is `@abstractmethod`, a missing member is a
  construction-time `TypeError` naming it, rather than a silently
  inherited `...` body that returns `None`.

A Protocol whose members are still `*args: Any, **kwargs: Any` asserts
nothing either way. Give it real signatures when you touch it.

## Layout

```
api/
├── README.md
├── __init__.py
└── <service>_service.py   # re-export of the owning core module's Protocol
```

## Enforcement

Current conventions and authority: [Backend development guide](../../../../README.md).

Five gates under `tests/community/architecture/`:

- `test_protocol_base_ordering.py` — a Protocol base never precedes a
  non-Protocol base that defines the same members, so a service's `...`
  stubs cannot silently shadow a real mixin implementation.
- `test_api_layer_is_protocols_only.py` — every file under `api/` either
  defines a Protocol or re-exports one from a core contract module via
  `__all__`; no subdirectories, no router code.
- `test_http_adapter_layer_is_http_only.py` — every router under
  `adapters/http/` Injects an `<X>Protocol` from `api/`, never a concrete
  service class from `core/<m>/services/`.
- `test_architecture_compliance.py` — the layer chain, including
  `core/` not importing `api/`.
- `test_service_api_conformance.py` — parametrizes over every registered
  `(Protocol, ConcreteService)` pair and asserts `issubclass` plus full
  signature equality, catching drift (a renamed keyword, `async` -> `def`)
  that inheritance alone does not.

DI wires Protocol -> concrete via a per-module `@singleton @provider
@inject` alias in `di/modules/<m>_module.py`, so both
`Injected(Protocol)` and `Injected(Concrete)` resolve to the same
singleton.

## Exceptions

Two Protocols stay defined in `api/` because their only implementations
live under `plugins/` (`NoopCodePlatformService`,
`NoopWorkflowCatalogService`), so no core module owns them:
`code_platform_service.py` and `workflow_catalog_service.py`.

Six more stay defined in `api/` because `core/service_bot/__init__.py`
pulls a heavy import chain that reaches `core -> di -> api`; moving their
Protocols into that package closes the loop into a circular import. The
underlying problem is the `core -> di` imports (see
`core/task_queue/services/task_queue_service.py`,
`core/channel/services/channel_service.py`), not this layer — they need
untangling first: `baas_service.py`, `bot_build_service.py`,
`bot_publish_service.py`, `publish_approval.py`,
`publish_flow_service.py`, `service_publication_facade.py`.

## Context Boundary

```yaml
purpose: "Service API Protocols — transport-agnostic contracts between adapters and core services."
provides:
  - EvolutionBindingServiceProtocol
  - EvolutionCatalogServiceProtocol
  - KnowledgeAutoAuthorizationServiceProtocol
  - ProductProfileServiceProtocol
  - ProductProfileConfigAdminProtocol  # Internal login-only, cross-scope config replacement
  - CollaborationTemplateAdminProtocol  # Internal permission-free template create/update maintenance
  - ContextCollabArtifactObjectFileServiceProtocol
  - RolloutProgressServiceProtocol
  - TaskCommissionServiceProtocol  # Product use cases and binding-scoped Swarm controls
  - BotOwnershipSyncProtocol
  - CollaborationRepairServiceProtocol   # defined in its owning core module, re-exported by collaboration_repair_service.py
  - BuildIgnoreServiceProtocol
  - "One Protocol per public service / factory"
  - "Structural conformance gate via tests/community/architecture/test_service_api_conformance.py"
  - BotRuntimeProjectorProtocol
  - SkillVersionMaterializerProtocol
  - SpaceSkillPublicationServiceProtocol
  - SpaceManagementServiceProtocol
  - AICodingWorkItemsServiceProtocol
  - SkillCenterPublicationGatewayProtocol
  - SkillCenterReferenceServiceProtocol
  - SkillCenterSyncServiceProtocol
  - TrackLatestServiceProtocol
  - SkillMetadataParserProtocol
  - ServiceArtifactLineageReaderProtocol
  - ServiceBotEvalServiceProtocol
  - ServiceEditLockServiceProtocol
  - ForumServiceProtocol
  - ForumInteractionServiceProtocol
  - ForumAuthorStatsServiceProtocol
  - ForumPersonalCenterActivityServiceProtocol
  - FeedbackServiceProtocol
  - ForumDigestReportServiceProtocol
  - BotQuotaServiceProtocol
  - SpaceSkillOfflineServiceProtocol
  - TcResourceReadyObserverProtocol
  - AcliCliServiceProtocol
  - AgentSwarmServiceProtocol
  - EngineSessionFilesProtocol
  - SessionSourceListingProtocol
  - TodoServiceProtocol
  - TodoFollowerServiceProtocol
  - TodoArtifactServiceProtocol
  - TodoArtifactQueryServiceProtocol
  - TodoAutoImportServiceProtocol
  - TodoBotTeamServiceProtocol
  - TodoProductCreationServiceProtocol
  - TodoProductProgressServiceProtocol
  - TodoProductStateSyncServiceProtocol
  - TodoProductInteractionServiceProtocol
  - TodoUserActionEventServiceProtocol
  - BotGrantReconciliationServiceProtocol
  - TodoTemplateCapabilityServiceProtocol
  - TodoTemplateManagementServiceProtocol
consumes:
  - "No service impls at import time — Protocols only declare shape, they don't depend on concrete services"
  - "A small number of core dataclass / schema types used to type Protocol method signatures (see internal_dependencies)"
internal_dependencies:
  - agentclaw.community.core.knowledge_management.automation.contracts
  - agentclaw.community.core.service_bot.bot_retirement_protocol
  - agentclaw.community.core.evolution_bindings.protocols
  - agentclaw.community.core.evolution_runs.control.protocols
  - agentclaw.community.core.evolution_runs.protocols
  - agentclaw.community.core.evolution_catalog.protocols
  - agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service
  - agentclaw.community.core.task.todos.auto_import_service_protocol  # External-Agent Dima auto-import configuration and checkpoint Service API re-export
  - agentclaw.community.core.task.context_collab.l5_methods.rollout_progress_protocol
  - agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts
  - agentclaw.community.core.task.context_collab.l6_products.collaboration_mode # collaboration-mode values typed by ProductProfile Service
  - agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin # CollaborationTemplateAdminProtocol plus create request, patch and result values
  - agentclaw.community.core.task.todos.source_service_protocol  # Todo source-import Service API contract re-export
  - agentclaw.community.core.bot_management.managed_bots_protocol
  - agentclaw.community.core.bot_pins.models  # BotPinRecord typed by the user-level pin Service API
  - agentclaw.community.core.task.bot_grant_reconciliation_service_protocol  # Owned-Bot secbaas grant compensation Service API re-export
  - agentclaw.community.core.task.todos.service_protocol  # Todo workbench Service API contract re-export
  - agentclaw.community.core.task.todos.follower_service_protocol  # Todo follower Service API contract re-export
  - agentclaw.community.core.task.todos.artifact_service_protocol  # Todo artifact Service API contract re-export
  - agentclaw.community.core.task.todos.artifact_query_protocol  # Runtime-aware Todo artifact query Service API contract re-export
  - agentclaw.community.core.task.todos.bot_team_service_protocol  # BotTeam product facade Service API contract re-export
  - agentclaw.community.core.task.todos.product_creation_protocol  # Bot/BotTeam Todo creation Service API contract re-export
  - agentclaw.community.core.task.todos.product_progress_protocol  # Todo Product Progress projection Service API contract re-export
  - agentclaw.community.core.task.todos.product_state_sync_protocol  # Todo Product state synchronization Service API contract re-export
  - agentclaw.community.core.task.todos.product_interaction_protocol  # Todo Product interaction Service API contract re-export
  - agentclaw.community.core.task.todos.user_action_event_protocol  # Todo product-action metrics Service API contract re-export
  - agentclaw.community.core.task.todos.template_capability_protocol  # Todo template capability Service API contract re-export
  - agentclaw.community.core.task.todos.template_management_protocol  # Versioned Todo template management Service API contract re-export
  - agentclaw.community.core.task.todos.stage_outcome_protocol  # Todo Human-stage lifecycle Service API contract re-export
  - agentclaw.community.core.task.todos.template_creation_protocol  # Template-driven Todo creation Service API contract re-export
  - agentclaw.community.core.caller_identity.scheduled_refresh  # Scheduled Caller refresh Service API v1
  - agentclaw.community.core.runtime_binding.models # Trusted target for Engine session-file operations
  - agentclaw.community.plugin_api.device_adapter_transport # Streaming response contract
  - agentclaw.community.core.bot_public_risk.service_protocol
  - agentclaw.community.kernel.knowledge_content
  - agentclaw.community.kernel.knowledge  # BotKnowledgeScope used by the conversation knowledge contract
  - agentclaw.community.core.expert_market
  - agentclaw.community.core.bot_knowledge
  - agentclaw.community.core.space_knowledge
  - agentclaw.community.core.bot_management.owner_handoff.contracts
  - agentclaw.community.core.bot_management.engine_version.protocol
  - agentclaw.community.core.bot_inventory.local_progress
  - agentclaw.community.core.resources.link_workflow
  - agentclaw.community.core.service_bot.file_count_service_protocol
  - agentclaw.community.kernel.build_ignore
  - agentclaw.community.kernel.file_count
  - agentclaw.community.kernel.publish_ignore
  - agentclaw.community.kernel.bot_manager_sync  # submit-only DTOs (SyncReason / SubmissionResult / SpaceChange) — typed in bot_manager_sync.py
  - agentclaw.community.core.digital_employee.contracts
  - agentclaw.community.core.devices.repository.record  # DeviceBindingRecord input for provider-aware token target resolution
  - agentclaw.community.core.bot_collaborator.models # Collaborator records, roles and permission levels — typed in collaborator_service.py
  - agentclaw.community.core.access.models            # UserInfoRecord — typed in user_service.py
  - agentclaw.community.core.bot_app_grant.models    # BotAppGrantRecord — typed in bot_app_grant_service.py (real signatures, so the conformance gate can compare them)
  - agentclaw.community.core.bot_chat.schemas        # ConversationDetail, HealthCheckData — typed in bot_chat_service.py
  - agentclaw.community.core.bot_inventory.types   # Bot inventory/local workflow DTOs — typed in bot_inventory_service.py and local_bot_workflow_service.py
  - agentclaw.community.core.bot_management.bot_space  # Bot Space assignment result typed in bot_space_service.py
  - agentclaw.community.core.bot_management.bot_quota_service_protocol  # Space-scoped Bot quota service contract
  - agentclaw.community.core.bot_startup_script.repository.models  # BotStartupScriptRecord — typed in bot_startup_script_service.py (real signatures, so the conformance gate can compare them)
  - agentclaw.community.core.bot_config_manifest.credentials.models  # SourceCredentialRecord — typed in source_credential_service.py (W3 #1471)
  - agentclaw.community.core.bot_config_manifest.credentials.service_protocol  # SourceCredentialServiceProtocol — defined in its owning core module, re-exported here (W3 #1471)
  - agentclaw.community.core.bot_config_manifest.credentials.errors  # error family raised by the re-exported Protocol's implementations
  - agentclaw.community.core.caller_identity.contracts  # Caller identity API DTOs and stable errors
  - agentclaw.community.core.acli_clis.protocols  # CLI runtime and catalog contracts, DTOs and errors
  - agentclaw.community.core.caller_identity.credential  # CallerToken — typed in caller_credential.py
  - agentclaw.community.core.execution_identity.protocols  # execution identity service contract
  - agentclaw.community.core.caller_identity.protocols  # Caller collaborators — typed in caller_identity_service.py
  - agentclaw.community.core.channel.models          # ChannelRecord — typed in channel_service.py
  - agentclaw.community.core.economy.governance.domain.enums     # GovernanceStatus — typed in governance_service.py LifecycleServiceProtocol
  - agentclaw.community.core.economy.governance.domain.record    # GovernanceRecord — typed in governance_service.py Protocol
  - agentclaw.community.core.economy.governance.domain.ticket    # GovernanceTicket — typed in governance_service.py Protocol
  - agentclaw.community.core.economy.governance.services.admin_service  # TicketActionOutcome — typed in governance_service.py Protocol
  - agentclaw.community.core.economy.governance.services.service_protocols  # Admin/Whitelist/Lifecycle Protocol — 定义在 core,api re-export 供 router 注入
  - agentclaw.community.core.engine_runtime.models    # EngineResult / BotFacts / ConnectionResult — typed in engine_runtime_service.py (real signatures, so the conformance gate can compare them)
  - agentclaw.community.core.quality.models          # QualityTaskRecord — typed in quality_service.py and task_processor_service.py
  - agentclaw.community.core.service_bot.repository.models  # BotPublishRecord — typed in engine_config_service.py
  - agentclaw.community.plugin_api.service_bot_eval  # ServiceBotEvalFile accepts already-read upload material in the transport-independent Protocol
  - agentclaw.community.core.service_bot.service_artifact_lineage_reader_protocol
  - agentclaw.community.core.service_bot.service_edit_lock_service_protocol
  - agentclaw.community.core.resources.models        # Resource / ResourceType — typed in resource_service.py (Protocol signatures mirror slim ResourceService verbatim; round-2 review #4)
  - agentclaw.community.core.spaces.models           # Space/member records and enums — typed in space_service.py
  - agentclaw.community.core.repository.protocols.skill_center_types # Space Skill query projection
  - agentclaw.community.core.market_favorites.models # Favorite records and target enum — typed in market_favorite_service.py
  - agentclaw.community.core.work_orders.models       # Work-order, notification, query, status, and event contracts
  - agentclaw.community.core.task.task_runner.client.ports # OpenApiBotPort — typed in task_grant_service.py
  - agentclaw.community.core.work_orders.callbacks    # Work-order callback credential typed in work_order_service.py
  - agentclaw.community.core.service_bot.services.baas_service  # BotWsConnectionInfoResponse / HttpConnectionInfo — typed in baas_service.py (BaasService is a plain core service)
  - agentclaw.community.core.service_bot.baas_service_errors  # Stable BaaS Service error hierarchy re-exported by the Protocol module
  - agentclaw.community.core.service_bot.schemas.publish_failure  # Safe publication failure DTO re-exported by publish_flow_service.py
  - agentclaw.community.core.service_bot.types       # PublishStage enum — typed in baas_service.py
  - agentclaw.community.core.skills_pool             # Skills Pool rollout/query/recovery domain DTOs used by operator Service API Protocols
  - agentclaw.community.core.skill_center            # Local Skill desired-state query service DTOs
  - agentclaw.community.core.mcp.scoped_config_contract  # MCP Header-group Service API re-export
  - agentclaw.community.core.skill_center            # Local Skill upload lifecycle contract
  - agentclaw.community.core.skill_center            # Local Skill desired-state lifecycle contract
  - agentclaw.community.core.skill_center            # Local Skill recoverable deletion lifecycle contract
  - agentclaw.community.core.task.domain.models      # TaskInfo, TaskExecutionGraph, TaskOpResult, TaskCallbackData — typed in task_service.py and task_loop_callback.py
  - agentclaw.community.core.task.domain.requests    # TaskInfoRequest — typed in task_service.py Protocol execute signature
  - agentclaw.community.core.task.task_service_protocol # TaskServiceProtocol authority re-exported by api/task/task_service.py
  - agentclaw.community.core.task.task_config.task_config_service_protocol  # TaskConfigServiceProtocol — re-exported by api/task/task_config_service.py
  - agentclaw.community.core.task.repository.types   # TaskInfoRecord — typed in task_service.py Protocol list_tasks signature
  - agentclaw.community.core.task.task_context  # TaskContextServiceProtocol re-exported by api/task/task_context_service.py + TaskTrajectory type referenced by its get_trajectory signature
  - agentclaw.community.core.task.forum.interaction  # BBS interaction, author-stats, and personal-center Service API Protocols re-exported by api/task modules
  - agentclaw.community.kernel.device_dto            # OutBoundOperationRule — typed in baas_service.py Protocol (B6)
  - agentclaw.community.plugin_api.auth              # AuthRequestContext — typed in caller_iam_token_service.py
  - agentclaw.community.plugin_api.passport          # PassportPlugin — typed in caller_identity_service.py
  - agentclaw.community.plugin_api.skill_center_gateway # Public catalogue request/result DTOs typed in skill_center_gateway_service.py
  - agentclaw.community.core.task.task_runner.integration.ports  # OpenApiBotPort — typed in task_grant_service.py (stateless secbaas grant/revoke relay)
  - agentclaw.community.core.tc_file_upload_integrations.service_protocol  # READY observation Service API re-exported for HTTP adapters
  - agentclaw.community.log                          # get_logger used by task_grant_service.py grant/revoke relay logging
  - agentclaw.community.core.task.context_collab.products.service_api  # BBS product Protocol re-export, no implementation imports
  - agentclaw.community.core.task.context_collab.products.task_commission.service_api  # Commission product Protocol re-export
  - agentclaw.community.core.task.context_collab.service_api  # ContextCollabServiceProtocol — re-exported by api/task/context_collab_service.py
  - agentclaw.community.core.access.policy_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.agentswarm.service.protocols  # AgentSwarm Service API Protocol + SubmitRunRequest DTO + typed submit errors, re-exported here
  - agentclaw.community.core.access.user_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.aicoding.architect_rebind_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.aicoding.data_proxy_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.aicoding.workitem_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.aicoding.work_items_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.aicoding.workspace_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_app_grant.bot_app_grant_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_message_feedback.service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_chat.bot_chat_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_chat.human_bot_friendship_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_collaborator.collaborator_lock_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_collaborator.collaborator_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_collaborator.member_management_capability_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_dormant.bot_dormant_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_inventory.bot_inventory_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_inventory.local_bot_workflow_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_management.bot_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_management.collaboration_repair.service_protocol  # Protocol defined in its owning core module, re-exported here (collaboration repair v1)
  - agentclaw.community.core.bot_management.bot_space_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_management.create_bot_for_others_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_management.data_init_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_management.default_bot_passport_repair_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_management.render_screen_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_overview.bot_overview_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_public.bot_discover_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_public.bot_public_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_config_manifest.bot_config_manifest_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_config_manifest.inline_backfill_protocol  # ManifestInlineBackfillProtocol (transitional) — defined in its owning core module, re-exported here
  - agentclaw.community.core.apply_engine.compiler  # StateRef — the (kind, reference) pair apply_run_service's start_apply takes, re-exported beside the Protocol; each producer declares its own (MANIFEST_STATE via bot_config_manifest_service, genome_state in core.bot_genome.compile)
  - agentclaw.community.core.apply_engine.run.service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_genome.genome_registry_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.bot_genome.promotion.promotion_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.apply_engine.cli_tools.service_protocol  # BotCliToolServiceProtocol and the types in its signatures, re-exported here (W9 #1477)
  - agentclaw.community.core.bot_startup_script.bot_startup_script_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.caller_identity.caller_credential_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.caller_identity.caller_iam_token_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.caller_identity.caller_identity_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.channel.channel_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.channel.bcn_channel_service_protocol # User-authenticated historical BCN bindings
  - agentclaw.community.core.common_config.beta_quota_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.common_config.common_config_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.common_config.bot_config_protocol  # Protocol + BotCommonConfigEntry defined in their owning core module, re-exported here
  - agentclaw.community.core.cron.cron_admin_service_protocol
  - agentclaw.community.core.cron.cron_relay_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.desktop_bot.desktop_bot_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.devices.device_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.devices.oss_to_nas_migration_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.devices.oss_to_nas_switch_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.devices.sandbox_instance_probe_protocol
  - agentclaw.community.core.economy.governance_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.engine_runtime.engine_connection_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.engine_runtime.engine_runtime_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.engine_runtime.session_listing_protocol  # Caller-relative bounded session scan contract
  - agentclaw.community.core.expert_chat.expert_chat_instance_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.expert_chat.expert_chat_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.task.forum.service_protocol  # ForumServiceProtocol — defined in its owning core module, re-exported here
  - agentclaw.community.core.task.forum.digest.report_service_protocol  # ForumDigestReportServiceProtocol — defined in its owning core module, re-exported here
  - agentclaw.community.core.task.feedback.service_protocol  # FeedbackServiceProtocol — defined in its owning core module, re-exported here
  - agentclaw.community.core.harness.content_scanner_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.harness.health_diagnosis_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.harness.patch_engine_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.harness.patch_library_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.harness.patch_planner_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.market_favorites.market_favorite_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.mcp.mcp_auth_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.mcp.mcp_config_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.mcp.mcp_market_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.mcp.mcp_sync_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.quality.quality_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.quality.task_processor_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.resources.resource_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.services.engine_config_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.session_resources.session_resource_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.bot_capability_state_reader_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.bot_runtime_projector_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.direct_activation_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.git_sync_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.installation_backfill_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.local_skill_delete_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.local_skill_upload_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.repository_catalog_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.runtime_layout_probe_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_auth_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_batch_sync_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_center_gateway_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_center_sync_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_market_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_member_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_metadata_parser_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_parameter_service_factory_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_propagation_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_publish_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_query_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_scan_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_service_factory_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_set_management_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.skill_set_service_factory_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skill_center.space_skill_query_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skills_pool.skills_pool_operational_query_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skills_pool.skills_pool_operator_commands_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skills_pool.skills_pool_recovery_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skills_pool.skills_pool_rollback_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.skills_pool.skills_pool_rollout_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.spaces.space_management_service_protocol
  - agentclaw.community.core.spaces.space_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.system_config.device_config_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.system_config.system_config_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.task.task_grant_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.task.task_loop_callback_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.task.task_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.task.task_panel.manifest_contract  # Task panel discovery contract
  - agentclaw.community.core.user_list.user_list_service_protocol  # Protocol defined in its owning core module, re-exported here
  - agentclaw.community.core.work_orders.work_order_service_protocol  # Protocol defined in its owning core module, re-exported here
```

### Change impact

Adding a Protocol method is a contract change. Every concrete service
that backs that Protocol must implement it; the conformance test will
fail otherwise. Removing or renaming a method is a breaking change for
every consumer (adapter / CLI / RPC) — coordinate with downstream.
Field shape in adapter-owned types (e.g. `AuthenticatedUser`) lives
under `adapters/http/`, not here.

`SkillMetadataParserProtocol` is additive. Its current concrete implementation
is `SkillParser`; `LocalSkillUploadService` consumes the core-owned form of the
same contract, while folder import, Git import and Draft/publication validation
can adopt it without changing the parser wire. It adds no deployment config.
The 100-character name and 65,535-byte description limits match the current
`ac_skill` persistence columns. Legacy no-frontmatter upload remains a
compatibility fallback outside the canonical Protocol; removing that fallback
would require a separate migration and compatibility review.


## User-list Service API V2

UserListServiceProtocol retains exact legacy is_in_user_list reads (user/all).
correct_membership adds subject_type=user|department (default user) and
bot_type=service|personal|all (default all), and changes only the specified complete
scope. matches_user requires a trusted actual Bot type (service or personal),
checks that type or all, then combines user membership OR department ancestry.
It resolves departments through StaffDeptPlugin only when applicable rules exist;
missing data or directory failure grants nothing. Path segments are case-sensitive,
subject to explicit legacy unique-collation write conflicts (409). No public rule
listing is exposed. The real DI provider supplies repository plus staff directory.
The signature gate and real SQLite/HTTP behavior tests cover this contract.

## Ownership sync Service API v1

`api.bot_ownership_sync.BotOwnershipSyncProtocol` is an additive, transport-free
notification contract, separate from the unchanged managers-only v1 API:

```python
request_ownership_sync(*, bot_pk: int, env: str, avernet_tenant: str,
                       reason: SyncReason) -> SubmissionResult
```

It performs only memory admission (`QUEUED`, `COALESCED`, `DISABLED`, `REJECTED`),
not database reads, HTTP delivery, or confirmation. Owner handoff and the
ownership notification/repair helpers consume it. The composition root binds
both sync APIs to the same `BotManagerSyncDispatcher` when enabled. The current
contract is defined here rather than re-exported from Core; its specific Core
consumer edges must be declared, not generalized into permission to import
HTTP adapters. `reason` is diagnostic only, never a work-kind selector.

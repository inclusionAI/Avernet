# `agentclaw.community.plugins.local`

Local-mode plugin implementations — in-memory / fixture-backed / noop variants for offline dev and tests.

## Context Boundary

```yaml
purpose: "Local-mode plugin implementations — in-memory / fixture-backed / noop variants for offline dev and tests."
provides:
  - RecordingBcsOwnershipPlugin
  - RecordingBcsCollaborationMetadataPlugin
  - "Local* and Noop* implementations, including LocalSkillCenterGateway"
  - "Shared SQLite ORM models for local persistence"
consumes:
  - "Every plugin Protocol (agentclaw.community.plugin_api.*)"
  - "Some core domain repository protocols (injected for sandbox-resolution etc.)"
internal_dependencies:
  - agentclaw.community.plugins.community.service_bot_release_audit
  - agentclaw.community.plugin_api.bcs_collaboration_metadata   # recording fake for the one-shot collaboration repair
  - agentclaw.community.plugin_api.bcs_ownership
  - agentclaw.community.plugins.community.knowledge_catalog
  - agentclaw.community.core.economy.governance.orm    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.devices    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.skill_center    # repository contracts consumed by this module
  - agentclaw.community.core.access
  - agentclaw.community.core.auth
  - agentclaw.community.core.base
  - agentclaw.community.core.schema   # shared schema bootstrap (model registration + create_all)
  - agentclaw.community.core.bot_chat
  - agentclaw.community.core.bot_app_grant.models  # SQLite ORM side-effect import for bot→app authorization tables
  - agentclaw.community.core.bot_dormant   # SQLite ORM side-effect import for local table creation
  - agentclaw.community.core.caller_identity.models  # SQLite ORM side-effect import for caller identity tables
  - agentclaw.community.core.user_list.models  # SQLite ORM side-effect import for user-list tables
  - agentclaw.community.core.spaces.repository.models  # SQLite ORM side-effect import for Space tables
  - agentclaw.community.core.market_favorites.repository.models  # SQLite ORM side-effect import for favorites table
  - agentclaw.community.core.work_orders.repository.models  # SQLite ORM side-effect import for work-order tables
  - agentclaw.community.core.economy.governance.contracts.models  # SQLite ORM side-effect import for local table creation
  - agentclaw.community.core.economy.governance.repositories.orm  # SQLite ORM side-effect import for local table creation
  - agentclaw.community.core.system_config.orm  # SQLite ORM side-effect import for ac_config_* table creation
  - agentclaw.community.core.skill_center.orm   # SQLite ORM side-effect import for ac_default_skillset_* table creation
  - agentclaw.community.core.devices.repository.models  # SQLite ORM side-effect import for ac_entity_device_binding
  - agentclaw.community.core.bot_startup_script.repository.models  # SQLite ORM side-effect import for ac_bot_startup_script
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.bot_public
  - agentclaw.community.core.bot_chat
  - agentclaw.community.core.config.yaml_provider  # LocalSecretResolver reuses the provider's deep-merge so both read one effective config
  - agentclaw.community.core.devices
  - agentclaw.community.core.errors
  - agentclaw.community.core.expert_chat
  - agentclaw.community.core.harness
  - agentclaw.community.core.models
  - agentclaw.community.core.operator_context
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.session_resources  # SQLite ORM side-effect import for local table creation
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool  # SQLite ORM side-effect import for local table creation
  - agentclaw.community.core.task_queue   # SQLite ORM side-effect import for local table creation
  - agentclaw.community.core.task.repository.models  # SQLite ORM side-effect import for task_* table creation
  - agentclaw.community.core.task.task_discovery.discovered_task_models  # SQLite ORM side-effect import for ac_discovered_tasks table creation
  - agentclaw.community.core.workspace
  - agentclaw.community.core.agentswarm.config.settings  # factory derives its setup-timeout default from the swarm config
  - agentclaw.community.core.agentswarm.domain.models  # swarm domain vocabulary typed in the local subagent/artifact impls
  - agentclaw.community.core.agentswarm.repository  # per-attempt ledger (agent_attempt) sink injected into the factory's terminal destroy sweep
  - agentclaw.community.core.agentswarm.runtime.observability  # D39 metrics facade consumed by local swarm plugins
  - agentclaw.community.core.agentswarm.runtime.security  # security gate helpers used by local swarm plugins
  - agentclaw.community.core.agentswarm.service.protocols  # swarm service protocol types referenced by local impls
  - agentclaw.community.kernel
  - agentclaw.community.log
  - agentclaw.community.plugin_api.approval_workflow
  - agentclaw.community.plugin_api.agentswarm.artifact
  - agentclaw.community.plugin_api.agentswarm.bot
  - agentclaw.community.plugin_api.agentswarm.llm
  - agentclaw.community.plugin_api.agentswarm.subagent
  - agentclaw.community.plugin_api.auth
  - agentclaw.community.plugin_api.auth_relationship
  - agentclaw.community.plugin_api.base
  - agentclaw.community.plugin_api.bcs_managers
  - agentclaw.community.plugin_api.bot_publish_approval
  - agentclaw.community.plugin_api.cache
  - agentclaw.community.plugin_api.database
  - agentclaw.community.plugin_api.device_adapter_transport
  - agentclaw.community.plugin_api.device_connection_manager
  - agentclaw.community.core.devices.services.device_filesystem
  - agentclaw.community.plugin_api.device_mcp_sync
  - agentclaw.community.plugin_api.device_sync_dispatcher
  - agentclaw.community.plugin_api.devices
  - agentclaw.community.plugin_api.drm
  - agentclaw.community.plugin_api.engine_ext_client
  - agentclaw.community.plugin_api.eval_env
  - agentclaw.community.plugin_api.health_probe
  - agentclaw.community.plugin_api.http_client
  - agentclaw.community.plugin_api.impl_registry
  - agentclaw.community.plugin_api.knowledge_catalog
  - agentclaw.community.plugin_api.local_skill_security_provider
  - agentclaw.community.plugin_api.mcp_auth
  - agentclaw.community.plugin_api.mcp_center
  - agentclaw.community.plugin_api.cli_center
  - agentclaw.community.plugin_api.notify_sender
  - agentclaw.community.plugin_api.task_discovery_notify
  - agentclaw.community.plugin_api.model_api
  - agentclaw.community.plugin_api.models
  - agentclaw.community.plugin_api.object_storage
  - agentclaw.community.plugin_api.outbound_rules
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.plugin_api.sandbox_runtime
  - agentclaw.community.plugin_api.service_bot_eval  # local no-op unified evaluation gate implementation
  - agentclaw.community.plugin_api.secret_resolver
  - agentclaw.community.plugin_api.skill_center_client
  - agentclaw.community.plugin_api.skill_center_gateway
  - agentclaw.community.plugin_api.skill_repo_sync
  - agentclaw.community.plugin_api.skill_scanner
  - agentclaw.community.plugin_api.space_skill_source
  - agentclaw.community.plugin_api.staff_dept
  - agentclaw.community.plugin_api.storage
  - agentclaw.community.plugin_api.tc_resource_ready
  - agentclaw.community.plugin_api.token_exchange
  - agentclaw.community.plugin_api.tracer
  - agentclaw.community.plugins.prod.baas_service    # LocalBaasService inherits ProdBaasService to reuse httpx logic, override URL only
  - agentclaw.community.plugins.community.agentswarm.bot_subagent  # the local DefaultSubagentFactory builds bot-kind subagents through the community impl
  - agentclaw.community.plugins.community.agentswarm.host  # bot_id_for: the deterministic swarm-persona bot identity the local factory shares with the platform adapter
  - agentclaw.community.utils.env_utils
  - agentclaw.community.utils.avernet_tenant  # Tenant address for in-memory Passport CLI scope
  - agentclaw.community.utils.avernet_tenant_guard  # Shared tenant isolation for local SQLite ORM models
```

### Change impact

Local-mode breakage shows up only when running ./scripts/local_setup.sh --local. `LocalSkillCenterGateway` is a stateful offline Fake and records every call through `MockSeam`; it never selects a default Team or retries publish submission. Its public catalogue and tag tree are derived from public Fake submissions. Team catalogue reads stay Team-scoped, while publish status and public Reference version/download reads resolve the globally unique skill code without a Team. Each Fake submission creates a readable deterministic ZIP in an owned temporary directory, and exact download returns the SHA-256 of those actual bytes. Adding a new plugin Protocol requires a paired local impl here per Rule 20. Removing the local impl breaks offline dev for the entire feature.

## Recording ownership delivery

`RecordingBcsOwnershipPlugin` implements `BcsOwnershipPlugin` v1 for
TEST/CORP_TEST. It records snapshots, isolates simulated Owner state by complete
`SyncKey`, and supports scripted results/errors. An unscripted initial call
idempotently confirms an already-initialized fixture; it does not register Bots
or Humans, initialize version-0 ownership, or prove BCS authorization. Script
those failure outcomes explicitly. Consumer conformance lives in
`tests/community/contracts/test_bcs_ownership.py`; singlebox selects real HTTP
delivery instead. Neither these recordings nor handoff boundary doubles prove
real AAC authorization, credential retirement, or device updates.

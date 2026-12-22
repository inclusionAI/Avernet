# Apply engine

Converges one bot to a **typed desired state**: identity files, resources,
skills, MCP servers, CLI tools, the startup script, engine config. The engine
owns what happens *after* a desired state exists — the materialisers that
write each construct through narrow ports, the orchestrator that walks them
in order and reports, the delivery strategies that bind the engine family's
ports and phases, and the apply run (lock, task, persisted report).

It owns none of what *produces* a desired state. Two compilers emit it
through `DesiredStateCompiler`:

- the **Bot Config Manifest** (`core/bot_config_manifest/compiler/`) compiles
  the bot's stored document or the YAML submitted for synchronous preview:
  grammar, source resolution, fetch, filing bytes in the content store;
- the **Genome Registry** (`core/bot_genome/compile.py`) compiles a revision.

The compiler loads stored documents and validates submitted ones. The engine
passes submitted YAML to the compiler through `SubmittedDocumentCompiler`. A compiled file names content
already in the content store by digest; a first public Center reference may
need read-only preview during capability resolution. The private
`fetch_budget` leaf owns one 500 MiB / 300 second allowance per execution.
`ApplyRunService` opens it across compile, orchestration and delivery finish
(and across compile and plan for dry-run). `CompileSession` reuses it; a
standalone compile creates its own bounded ledger. Public preview consumers
check `current_fetch_budget()` before acquisition, charge actual downloaded
bytes and check exhaustion again. Ready references require no download and
consume no bytes. Nested executions get a fresh allowance, then restore
their caller; sibling asyncio executions stay isolated and `to_thread`
shares the active ledger. No budget travels in DesiredState, ApplyContext
or persisted reports. Manifest's old budget and total-limit imports remain
compatibility re-exports. A revision still needs no Manifest document
(RSI-04), and grammar remains outside the materialisers.

A producer can also subscribe to how its applies end (`completion.py`): a
second map keyed by state kind, beside the compilers. Every terminal path of
an apply publishes its `ApplyOutcome` to the kind's subscriber — a finished
run, a refused compile, an engine exception, a task that could not be
rebuilt, and the task queue giving up on the apply task (its give-up hook) —
and the apply lock is released only once the terminal report is stored and
that publish has landed, so the bot's next apply cannot start before the
subscriber has settled, nor beside a re-run of an apply whose report is still
`RUNNING`. A re-run of
an apply whose report is already terminal applies nothing and only publishes
again (then unlocks), so a failed publish is retried by the queue with the
bot still locked. The one exception is the give-up hook: the queue has
already retired the task, so it unlocks regardless, and a subscriber that
raises there is logged and not retried. The genome subscribes; the Manifest does not.

`CapabilitiesMaterialiser` converges Direct Skills, ordinary SkillSets/Default
and Direct MCP as one category. It resolves a single aggregate declaration
into one private intent and plan, including empty participating subtargets;
`None` subtargets preserve current ownership. Local packages, shared Repo
paths, existing Center UUIDs, public codes and legacy Genome Center names use
one source resolver. Public exact previews are read-only; every necessary
shared preparation precedes Bot Local uploads, then one Set/Default UoW,
Direct Skills, actual dependency reads, MCP configuration and safe Local
cleanup. Set Local uploads never establish temporary Direct claims.

Ownership, current Direct names and final runtime names are checked in
capability resolve. Any capability compile/resolve failure aborts that group;
other constructs continue through the ordinary orchestrator loop. The former
outer Set conflict hook is removed. Repository commands retain transactional
scope and ownership guards. A control-plane failure stops later capability
steps. Confirmed Bot writes use the existing partial-error contract; shared
publication alone is not a confirmed Bot write. Device and Platform
`SkillSetApplyPort` delegates choose `project=True` / `False` outside the
materialiser. Reads use the SkillCenter Apply snapshot without reconciliation.
The snapshot's asset catalog stays keyed by actual asset ID. Historical Center
membership aliases are resolved within each Set by UUID; Default exclusions
still use that Set's raw membership key. Aliases never shadow Direct assets.
Default preflight and materialization use available members: missing historical
assets, offline assets and Center references without a published supply are
skipped, while dependency and service failures remain errors. The complete raw
membership remains the exclusion target and is never deleted by Apply.
An unchanged Direct Skill installation still reaches the claim flow so Device
delivery can retry runtime projection. The report keeps `unchanged` and exposes
any pending/degraded projection; Platform delegates retain their no-projection
behavior. Dry run stops after planning and can still fetch and cache sources.
Platform-managed TeClaw file ownership follows compiled participation at closing
delivery and the stored declaration at provision. Omitted file categories remain
engine-owned; explicit empty targets are platform-owned. An apply with no
category results does not redeliver. File collection uses the same category
answer as the artifact ownership map.
For a live platform-managed TeClaw Apply, the closing redelivery records the
MCP codes in the artifact actually accepted by the runtime. The Passport-only
projection returns the codes actually written to its scope; permission notes
use only the intersection with successful declared entries. Unbound, failed,
legacy or otherwise unconfirmed deliveries have no MCP receipt.
Explicit active ordinary Sets and applicable Default references also retry the
existing projection flow on unchanged desired state. Inactive unchanged Set
declarations remain no-ops. Set replacement tracks resolved prior supply and
recorded Set-owned installations separately from historical raw membership keys,
so cleanup cannot retire an unrelated Direct or unknown-source installation.

Deferred manifests resolve current Direct Skill names from a fresh Skill-only
snapshot, revoke them under one Bot/binding fence, and append the combined
Skill/MCP release scope after commit. Collaborator audit rows share one insert
and each actual revocation emits its source transition. Workspace clear uses
one addressed device filesystem for its fresh listing and the deletes; known
files go directly to the file-delete operation. Protected roots are excluded
before any descendant is listed.

An MCP entry carries a configuration action separately from its supply:
Manifest treats an absent `config` and an explicit `{}` as clearing the
saved Bot override. A nonempty object replaces it. Resolve validates the
resulting configuration, including inherited configuration after a clear.
Genome compiles absent configuration to the same clear intent.
Removing a Direct or override-only MCP entry still clears its configuration;
currently Set-supplied entries remain outside this removal scope.

Extracted from `core/bot_config_manifest/apply/` by
`apps/backend/specs/2026-10-23-apply-engine-desired-state/`, which also
records the resources-root rule (the workspace root minus
`core/workspace/protected_entries`, cleared then written on every
apply that declares resources) and the typed state reference an apply run
starts from.

`ApplyContext.owner_id` keeps the supplied storage coordinate for identity
files, workspace resources and cleanup across Bot transfers. At execution,
`mcp_owner_id` uses the current Bot owner for MCP permission checks and
personal configuration. Delivery still reads Bot overrides by stable
`entity_id`. The actor remains the caller for Bot authorization and audit.
Personal Manifest report notes retain their separately verified subject.

NAS file sync reads both Bots’ layout states before writing. Only steady
layouts and a Pool-native initializing destination are eligible. Mounts and
migration state belong to the receiving runtime. Across layouts the workspace
pass leaves both Skills trees alone and a separate pass mirrors only local
packages into the destination store. Activation owns the links.

## Context Boundary

```yaml
purpose: Converge one bot to a typed desired state — the DesiredState model, the materialiser contract and the five registered materialisers, the orchestrator, the delivery strategies and their narrow ports, and the apply run (lock, task, persisted report) — fed by compilers (Manifest, Genome), with an execution-scoped content-fetch allowance and no document parsing.
provides:
  - CapabilityDeclaration  # one aggregate target, prefixed child report identities
  - DesiredCapabilities
  - CapabilitiesMaterialiser
  - SkillSetApplyPort
  - DeviceSkillSetApply
  - PlatformSkillSetApply
  - DesiredSkillSet
  - DefaultSkillSetRef
  - CenterSkill  # explicit Center UUID or public code reference
  - CenterSkillRef
  - CenterSkillByCode
  - CURRENT_CATEGORIES  # active vocabulary; historical Skills/MCP are decode-only
  - ApplyFetchBudget  # fetch_budget leaf: execution-scoped content allowance
  - current_fetch_budget
  - DesiredState  # the typed input; one Declaration per construct, None when not declared
  - Declaration
  - EntryFailure
  - ContentRef
  - DesiredScript
  - DesiredIdentityFile
  - DesiredSkill  # LocalSkillPackage | RepoSkillPath | CenterSkillRef | CenterSkillByCode | legacy CenterSkillByName
  - DesiredResourceFile
  - DesiredResourceTree
  - DesiredMcpServer  # McpOverride, McpHeader, McpTransport, McpEndpointEnv
  - DesiredCliTool
  - DesiredEngineConfig
  - DesiredStateCompiler  # the compiler contract both producers implement
  - SubmittedDocumentCompiler  # preview-only input via the producer compiler
  - StateRef  # (kind, reference) — what an apply run converges to; each compiler registers its kind
  - ApplyCompletionHandler  # completion.py: a producer's subscriber, told when an apply of its kind ends
  - ApplyOutcome
  - StateCompletionHandlers  # kind → subscriber, the second map beside the compilers
  - CompletionPublisher  # completion.py: hands an ended apply's outcome to its kind's subscriber (run service, unstartable path)
  - Compiled
  - ContentReader  # imported from core/content_store; ContentStoreProtocol inherits it
  - Category  # the construct vocabulary (constructs.py)
  - Section
  - Construct
  - ApplyConstruct
  - kind_of
  - parse_category
  - Materialiser  # resolve → plan → write, per construct (registry.py)
  - Intent
  - ResolveResult
  - CategoryPlan
  - CategoryWriteResult  # every writer returns entry outcomes and confirmed removals
  - build_materialisers
  - ApplyOrchestrator
  - ApplyContext
  - ApplyReport  # and CategoryResult, EntryResult, EntryOutcome, ApplyStatus, SourceResolution
  - ApplyPhase
  - APPLY_ORDER
  - DeliveryStrategy  # ArcaDelivery, TeclawPlatformDelivery, TeclawDeviceDelivery, DeliveryStrategyFactory
  - MaterialiserPorts
  - TeclawDeliveryMode
  - ApplyRunService
  - ApplyRunServiceProtocol  # run/service_protocol.py; api/apply_run_service.py re-exports it
  - ApplyAccepted
  - ApplyTaskHandler
  - ApplyTaskLifecycle
  - APPLY_TASK_TYPE
  - build_apply_task_payload
  - BotConfigManifestApplyRecord  # the persisted apply row (table keeps its historical name)
  - Capabilities  # which constructs a bot can be told to have (capabilities.py); resolve_capabilities, capabilities_for_bot, CapabilityResolver
  - SourceKind  # and source_matrix: which (construct, source kind) pairs are open (support_matrix.py)
  - legal_identity_types  # RESERVED_IDENTITY_FILES (identity_types.py)
  - unpack_archive  # UnpackedTree, UnpackError, ARCHIVE_MEMBER_LIMIT, ARCHIVE_UNPACKED_LIMIT — the guarded archive unpack
  - CREATE_PRE_CONTAINER_TRIGGER  # and CREATE_ON_CONTAINER_TRIGGER, ALL_TRIGGERS (triggers.py)
  - CliToolService  # and the cli_tools package it moved with: CliToolDecl, CliToolStore, CliToolContext, the delivery ports, BotCliToolService, BotCliToolServiceProtocol
  - ManagedFilesStore  # and ManagedFilesComposeReader, EngineOwnedComposeReader, PlatformIdentity / PlatformResource / PlatformSkillPackageUpload (managed_files/)
consumes:
  - "ContentStoreProtocol (core.content_store) — the bytes every desired entry names, read by digest"
  - "IdentityFilePort, ResourceFilePort, SkillPackageUploadPort, ActivationPort, SharedSkillPort (core.ports) — the narrow ports the materialisers call"
  - "SkillReferenceServiceProtocol, SkillSetManagementServiceProtocol, SkillPackageValidator, DirectActivationServiceProtocol (core.skill_center) — shared references, read-only Apply facts, bulk Set commands and existing package/Direct gates"
  - "MCPAuthServiceProtocol, MCPConfigServiceProtocol (core.mcp) — the MCP permission and override checks"
  - "BotStartupScriptServiceProtocol (core.bot_startup_script) — the script row"
  - "ResourceFileService, ResourceService (core.services, core.resources) — the resources root and its rows"
  - "DeviceFilesystem (core.devices) — the device road the resource and identity delegates write through"
  - "BotConfigManifestApplyRepositoryProtocol and the lock repository (core.repository) — the persisted apply run"
  - "TaskQueue (core.task_queue) — the apply task"
consumed_by:
  - "core.bot_config_manifest — compiles a stored document into a DesiredState and starts apply runs with MANIFEST_STATE, kind 'manifest'; the creation flow applies its two phases through ApplyRunService"
  - "core.bot_genome — compiles a revision into a DesiredState, starts apply runs with genome_state(promotion_id), kind 'genome', and subscribes to their completion to settle the promotion"
  - "adapters/http/openapi_v1/bots — the apply, last-apply and create-with-manifest routes"
  - "di/modules/apply_engine_module, bot_management_module — binds ports, strategies, compilers and the run service"
  - "plugins/community/agentswarm — reads a bot's last apply"
internal_dependencies:
  - agentclaw.community.core.acli_clis.service
  - agentclaw.community.core.base
  - agentclaw.community.core.bot_management.engines.registry  # the runtime-engine routing policy the resources materialiser addresses workspaces through
  - agentclaw.community.core.bot_management.render_screen_service_protocol  # the render-screen service the bot_config render_screen handler converges a copy's screens through
  - agentclaw.community.core.bot_management.bot_workflow_permissions_clone_port  # the clawweb clone Port the bot_config task_nav handler POSTs the workflow-permission copy through
  - agentclaw.community.core.bot_startup_script
  - agentclaw.community.core.config_compose.models  # the collector-shaped refs the managed-files reader yields to the teclaw composer
  - agentclaw.community.core.config_compose.protocols  # ManagedFilesReader + PlatformOwnershipReader, the compose seams the managed-files reader inherits
  - agentclaw.community.core.content_store
  - agentclaw.community.core.devices.services.device_context
  - agentclaw.community.core.devices.services.device_filesystem
  - agentclaw.community.core.mcp
  - agentclaw.community.core.ports
  - agentclaw.community.core.repository
  - agentclaw.community.core.resources
  - agentclaw.community.core.services
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool.types
  - agentclaw.community.core.task_queue
  - agentclaw.community.core.workspace
  - agentclaw.community.kernel  # OwnershipCategory (bot_config) for the managed-files reader; lifecycle for the apply task handler
  - agentclaw.community.log
  - agentclaw.community.plugin_api.device_adapter_transport  # the one engine channel core can reach; the ARCA cli_tools port POSTs an install through it
  - agentclaw.community.plugin_api.object_storage  # the bot-data object store the managed-files store and the cli_tools store write into
  - agentclaw.community.utils
```

### Change impact

- A new construct: add the enum member in `constructs.py`, its position in
  `order.py`, a materialiser under `materialisers/`, its entry type in
  `desired_state.py`, and teach both compilers to emit it. A construct with
  no materialiser is an expected state: the orchestrator fails its entries
  with a readable reason and touches nothing.
- A new engine family: a delivery strategy in `delivery.py` with its phase
  table and port bundle, bound in `di/modules/apply_engine_module.py`.
- A new compiler: implement `DesiredStateCompiler` for a new `StateRef`
  type and register it in the compilers map; nothing in the engine changes.

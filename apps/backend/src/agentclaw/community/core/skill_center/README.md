# `agentclaw.community.core.skill_center`

Skill Center domain — Bot capability desired state (Skills, MCPs and CLIs),
market sync, repository sync, skill auth, propagation logging.

## MCP installation preflight

Market detail checks use the authenticated caller. Installation checks resolve
the Bot by stable entity and Bot ID (unique Bot ID only if entity is omitted),
require management access, and return the current owner. Membership writes
repeat authorization and permission checks because ownership can change.

## Managed market CLI membership

An ordinary SkillSet reserves its CLI member codes while inactive. Enabling
the Set stages installs, and disabling it stages uninstalls while retaining
membership. The Default Set draws from the YAML manifest and static engine
defaults. Per-Bot exclusions suppress that source and let an ordinary Set
claim an excluded code. Restoring Default requires releasing the ordinary
claim first. The Caller aggregate uses the current engine's managed supply
and Default codes, with per-CLI identity overrides preserved.

A managed CLI member write or Set activation change involving CLI members
first checks Engine support and Draft runtime reachability. The Bot mutation
fence protects ownership checks against a transaction-scoped snapshot keyed
by Bot, Owner, tenant and environment. Membership and per-package delivery
intents commit together. The legacy Default exclusion entry still records
exclusions for platform defaults and only stages CLI delivery on supported
Engines.

An **Effective Capability** is a Skill, MCP or CLI the Bot is intended to use.
CLI delivery can proceed when Skill/MCP projection is pending. The Engine
reports actual installation, and failed deliveries can be retried individually.
A **Legacy Runtime CLI** is an installed dynamic CLI without a managed or
Default source. Runtime reads expose it without changing desired state. Users
can explicitly adopt or uninstall it.
[Managed delivery](../acli_clis/README.md) ·
[OpenAPI membership and delivery contract](../../../../../docs/openapi-v1/README.md#cli-catalog-skillset-membership-and-runtime-delivery)

## Context Boundary

```yaml
purpose: "Skill Center domain — Bot capability desired state (Skills, MCPs and CLIs), market sync, repository sync, skill auth, propagation logging."
provides:
  - "SkillSetService"
  - "BotCliCollector"
  - "MarketSyncService"
  - "RepositoryCatalogService"
  - "GitSyncService"
  - "SkillAuthService"
  - "CurrentRuntimeLayoutProbeService"
  - "SkillQueryService"
  - "SkillReferenceService"
  - "SkillReferenceServiceProtocol"
  - "SkillAccessScope"
  - "ReadySharedSkill"
  - "ReadyRepoSkill"
  - "PublicSkillPreview"
  - "ValidatedExactSkillPackage"
  - "LocalSkillUploadService"
  - "LocalSkillSecurityScanTaskHandler"
  - "LocalSkillSecuritySyncTaskHandler"
  - "LocalSkillSecurityTaskReconciler"
  - "LocalSkillSecurityUploadObserver"
  - "LocalSkillSecurityUploadHook"
  - "NoopLocalSkillSecurityUploadHook"
  - "LocalSkillPackageRuntime"
  - "LocalSkillPackageRuntimeResult"
  - "SkillPackageValidator"
  - "SkillPackageManifestParserProtocol"
  - "ValidatedSkillPackage"
  - "DraftContentStore"
  - "DraftContentStoreConfig"
  - "DraftRevisionIdentity"
  - "DraftRevisionRef"
  - "OssDraftContentStore"
  - "DirectActivationService"
  - "LocalSkillDeleteService"
  - "BotCapabilityAuthorizationHookProtocol"
  - "SkillSetManagementService"
  - "SpaceSkillGrantService"
  - "SpaceSkillApplicationService"
  - "SpaceSkillOfflineService"
  - "PublishedVersionDraftBuilder"
  - "SpaceSkillApplicationServiceProtocol"
  - "SpaceSkillDraftRepository"
  - "SpaceSkillReadRepository"
  - "SpaceSkillVersionQueryService"
  - "SpaceSkillVersionReadRepository"
  - "SpaceSkillEditorRequestService"
  - "SkillEditorRequestResult"
  - "SkillCollaboratorApprovalHandler"
  - "DraftEditLeaseService"
  - "RuntimeProjectionResolver"
  - "resolve_effective_mcp_server_codes"
  - "BotCapabilityStateReader"
  - "SkillVersionResolver"
  - "SkillVersionResolverProtocol"
  - "SkillVersionMaterializer"
  - "SkillVersionMaterializerProtocol"
  - "PublishedMaterializedSkillVersion"
  - "SpaceSkillPublicationService"
  - "SpaceSkillPublicationServiceProtocol"
  - "SkillCenterPublicationGatewayProtocol"
  - "SpaceSkillPublicationTaskHandler"
  - "ACTIVE_SKILL_PUBLICATION_ATTEMPT_STATUSES"
  - "PublicationAttemptRecord"
  - "InstallationBackfillService"
  - "InstallationBackfillServiceProtocol"
  - "BotRuntimeProjector"
  - "BotRuntimeProjectorProtocol"
  - "RecoveringBotRuntimeProjector"
  - "SkillRuntimeDelivery"
  - "RuntimeServiceFactoryBoundary"
  - "DesktopSkillRecoveryServiceProtocol"
  - "DesktopSkillRecoveryService"
  - "DesktopSkillRecoveryTaskHandler"
  - "CapabilityProjectionReconcileProtocol"
  - "SkillParser"
  - "SkillMetadata"
  - "SkillManifestError"
  - "SkillManifestErrorCode"
  - "SkillManifestValidationIssue"
  - "SkillManifestValidationResult"
  - "SkillUploadErrorCode"
  - "SkillParameterStorage"
  - "DeviceFileSystemParameterStorage"
  - "SkillCenterGatewayService"
  - "SkillCenterReferenceService"
  - "SkillCenterReferenceProcessor"
  - "SkillCenterSyncService"
  - "TrackLatestService"
  - "TrackLatestPublishedVersionListener"
  - "PublicCenterSkillIdentity"
  - "CanonicalCenterVersionStore"
  - "CanonicalCenterVersion"
  - "CanonicalCenterVersionIdentity"
  - "CenterContentDistribution"
  - "CenterContentPackage"
  - "CenterContentRequest"
  - "CenterContentURLSigner"
  - "CanonicalCenterContentDistribution"
  - "build_desktop_skill_recovery_key"
consumes:
  - "BotRepository"
  - "BotCollabLogRepositoryProtocol"
  - "LocalSkillSecurityObservationRepositoryProtocol"
  - "CollaboratorServiceProtocol"
  - "Events"
  - "core/mcp services"
  - "CachePlugin"
  - "DeviceAccessor"
  - "DeviceContextResolver"
  - "DeviceAdapterTransport"
  - "MCPCenterPlugin"
  - "ObjectStoragePlugin"
  - "ImmutableObjectStorageCapability"
  - "LocalSkillSecurityProviderProtocol (Plugin API V1)"
  - "TaskQueueService"
  - "SecretResolver"
  - "SkillCenterClient"
  - "SkillCenterGateway"
  - "StaffDeptPlugin"
  - "SpaceSkillSourcePlugin"
  - "SkillRepoSyncPlugin"
  - "WorkspacePathFactory"
  - "BotRuntimeProjectorProtocol"
  - "SpaceAccessServiceProtocol"
  - "WorkOrderServiceProtocol — trusted Skill AUTO event creation"
  - "SpaceSkillRepository"
  - "WorkOrderRepositoryProtocol"
  - "DraftEditLeaseRepository"
  - "SpaceSkillDraftRepository"
  - "SpaceSkillReadRepository"
  - "SkillVersionRepositoryProtocol"
  - "CenterSkillAccessRepositoryProtocol"
  - "SkillVersionMaterializationRepositoryProtocol"
  - "SpaceSkillPublicationRepositoryProtocol"
  - "HttpClient"
  - "DesktopSkillRecoveryConfig"
  - "ServiceArtifactLineageReaderProtocol"
internal_dependencies:
  - agentclaw.community.core.repository.protocols.publishing
  - agentclaw.community.core.acli_clis
  - agentclaw.community.core.apply_engine.fetch_budget # execution ledger shared by exact package acquisition; absent outside Apply
  - agentclaw.community.core.ports.activation_port # deferred Direct Skill removal facts
  - agentclaw.community.core.ports.mcp_config  # shared Direct MCP preserve / clear / replace command types
  - agentclaw.community.core.ports.skill_package_upload_port  # Local Skill publication receipts
  - agentclaw.community.core.expert_market
  - agentclaw.community.core.digital_employee.contracts
  - agentclaw.community.core.bot_config_surface    # BotConfigCoords, the shared config-category address type
  - agentclaw.community.core.ports.shared_skill_port    # SharedSkillPort, which SkillQueryService implements for the apply engine
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.local_skill_security_observation
  - agentclaw.community.core.repository.protocols.skill_center    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.mcp_default_exclusion
  - agentclaw.community.core.repository.protocols.center_skill_access
  - agentclaw.community.core.repository.protocols.space_skill_version # published Space Skill read contract consumed by this module
  - agentclaw.community.core.repository.protocols.skill_center_types # query projection types consumed by this module
  - agentclaw.community.core.repository.protocols.space_skill_publication # Publication aggregate persistence contract
  - agentclaw.community.core.repository.protocols.local_skill_security_observation # immutable Local upload observation facts
  - agentclaw.community.plugin_api.local_skill_security_provider # outbound security provider contract
  - agentclaw.community.core.repository.protocols.skill_center_reference
  - agentclaw.community.core.repository.protocols.track_latest
  - agentclaw.community.core.repository.skill_center_reference_types
  - agentclaw.community.core.repository.track_latest_types
  - agentclaw.community.core.repository.protocols.work_orders
  - agentclaw.community.core.repository.protocols.space_skill_offline
  - agentclaw.community.core.repository.space_skill_offline_types
  - agentclaw.community.core.service_bot.service_artifact_lineage_reader_protocol
  - agentclaw.community.core.work_orders
  - agentclaw.community.core.repository.protocols.skill_installation
  - agentclaw.community.core.repository.protocols.skills_pool    # Skills Pool repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.config # environment-level Default Skill policy reads
  - agentclaw.community.core.repository.protocols.default_skill_allowlist # operator rollout transactions
  - agentclaw.community.core.repository.protocols.capability_desired_state
  - agentclaw.community.core.repository.protocols.devices # current physical binding for capability delivery
  - agentclaw.community.core.repository.capability_desired_state_types
  - agentclaw.community.core.repository.protocols.identity    # per-Bot MCP execution identity, read for the Passport scope
  - agentclaw.community.core.access
  - agentclaw.community.core.base
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.common_config
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.config
  - agentclaw.community.core.config_compose
  - agentclaw.community.core.devices
  - agentclaw.community.core.errors    # transport-free DomainError base for SkillSet control-plane errors
  - agentclaw.community.core.events
  - agentclaw.community.core.mcp
  - agentclaw.community.core.models
  - agentclaw.community.core.spaces.services
  - agentclaw.community.core.spaces.errors
  - agentclaw.community.core.spaces.models
  - agentclaw.community.core.spaces.protocols
  - agentclaw.community.core.skills_pool
  - agentclaw.community.core.task_queue    # durable enqueue for Bot-level activation sync
  - agentclaw.community.core.workspace
  - agentclaw.community.di.modules
  - agentclaw.community.di.config
  - agentclaw.community.di.runtime_mode
  - agentclaw.community.kernel
  - agentclaw.community.log
  - agentclaw.community.plugin_api.cache
  - agentclaw.community.plugin_api.http_client
  - agentclaw.community.plugin_api.models
  - agentclaw.community.plugin_api.device_adapter_transport
  - agentclaw.community.plugin_api.devices
  - agentclaw.community.plugin_api.device_sync_dispatcher
  - agentclaw.community.plugin_api.mcp_center
  - agentclaw.community.plugin_api.mcp_auth
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.plugin_api.object_storage
  - agentclaw.community.plugin_api.secret_resolver
  - agentclaw.community.plugin_api.skill_center_client
  - agentclaw.community.plugin_api.skill_center_gateway
  - agentclaw.community.plugin_api.local_skill_storage
  - agentclaw.community.plugin_api.skill_repo_sync
  - agentclaw.community.plugin_api.skill_scanner
  - agentclaw.community.plugin_api.space_skill_source
  - agentclaw.community.plugin_api.staff_dept
  - agentclaw.community.utils
  - agentclaw.community.utils.avernet_tenant
  - agentclaw.community.utils.env_utils
```

### Change impact

`SkillRuntimeDelivery` owns steady-state filesystem Skill delivery after plan
resolution: Legacy Local-only and empty snapshots retain DeviceSync, while
Pool, Repo, Center, and explicit retirement retain the logical Mapping route.
`PerDomainRuntimeProjection` only schedules the Skill and MCP halves, isolates
their failures, and combines results. Pool migration/recovery still consumes
`SkillsPoolRuntimeProtocol` directly, and Teclaw still uses Whole Artifact;
changing either route requires compatibility review across Projector, public
Runtime, community DI, and the Corp transport binding.

`SpaceSkillEditorRequestService` is an additional consumer of the existing
`StaffDeptPlugin` profile lookup: newly created Skill editor-request approval
notifications persist the applicant as `「花名」(工号)` when the directory returns
a nickname. The production composition supplies the corporate directory
implementation; community and local implementations, a missing nickname, and
`StaffProfileLookupError` all degrade to the previous work-number-only display
without blocking the approval request. This is write-time presentation data
only: public APIs, list reads, and already persisted notifications remain
unchanged. Contract coverage verifies lookup and fallback, while repository
coverage verifies the exact persisted notification text.

`SkillPackageValidator` is the pure package boundary shared by Local upload and
future Draft/materialization workflows. It owns safe relative paths, archive
limits, wrapper normalization, the single `SKILL.md` rule, manifest validation,
ignored platform metadata, and deterministic canonical ZIP generation. Its
default ZIP/directory entry points require frontmatter; only the existing Local
upload lifecycle calls the explicit legacy-compatible ZIP entry point. The
`ValidatedSkillPackage` value does not authorize a Bot, write a content store,
mutate desired state, or project Runtime; those lifecycle effects remain in
their owning application services.

`CanonicalCenterVersionStore` keeps the exact Runtime file tree under
`skills-center/<skill_uuid>/<sc_version_number>/` free of control objects. Its
write intent and integrity manifest live under the derived sibling
`skills-center-control/` prefix, which Engine Runtime must never mount or copy.
Those objects protect immutable writes and validate completeness; they are not
a publication state. Only `ac_skill_version.status=PUBLISHED`, owned by
`SkillVersionMaterializer` after exact download/hash, strict package validation,
scope-owned metadata, MCP dependency and Store verification all succeed, expresses
domain readiness. SC Public and Team/Space exact downloads trust the MCP facts
already established by SkillCenter publication: both consume upstream
`mcpServices` and skip a second remote Scanner pass. Local/Repo scan flows remain
owned by their existing services and are not changed by this trust boundary.
Publication and SC Reference producers consume the public
Materializer Service API; Runtime reads consume only PUBLISHED Versions through
`SkillVersionResolver`.

Bot-facing Center reads consume `CenterSkillAccessRepositoryProtocol` only for
tenant/env-scoped asset facts: PUBLIC or one bound Space, stable Skill UUID,
and offline state. `SkillQueryService` separately proves Bot access and live
Space membership, delegates latest-PUBLISHED selection to the formal
`SkillVersionResolverProtocol`, and reads the exact
`skill_uuid + sc_version_number` from `CanonicalCenterVersionStore`.
Only the returned view is enriched with the addressed Bot and owner; the shared
`ac_skill` row is never rebound. Content and shared README reads do not call
Engine or download from Skill Center. Bot parameters retain their historical
name-keyed Engine file and describe desired configuration, not observed
runtime.

`SpaceSkillPublicationService` freezes the current immutable Draft Revision and
persists its `frozen_draft_locator` on the durable Attempt before enqueueing;
the worker never re-reads mutable `Skill.zip_url` as its input. Its worker is the only owner of
the one-shot SC submit/status state machine: it records `sc_post_started_at`
before the external call, never submits the same Attempt twice, and moves an
uncertain response to `RESULT_UNKNOWN`. Once SC identifies an exact Version it
delegates exclusively to `SkillVersionMaterializerProtocol`; retries keep the
same `skill_version_id`. The returned `PublishedMaterializedSkillVersion` is
also the unified at-least-once Published event seam. Track Latest, Offline,
Reference and Artifact consumers remain outside the Publication transaction.

`DraftContentStore` persists one canonical ZIP per immutable Draft revision.
Its business reference is `draft://<skill_uuid>/v<target>/<revision_id>`; only
the OSS adapter knows the configured physical object prefix. The Store owns no
Draft status, TTL, READY marker, database command, Publication behavior, or
Runtime projection. OSS writes use atomic create-if-absent, then compare exact
canonical bytes for idempotency; storage read failures remain distinct from a
missing revision.

Capability activation is the highest-throughput flow in production. Changes here can break every chat session in flight. Coordinate with the propagation log schema before changing repository protocols. Changes to `SkillMetadataParserProtocol`, `SkillMetadata`, or stable manifest error codes affect Local folder upload immediately and the shared fixtures consumed by Git import, Draft validation and publication validation; coordinate those consumers before changing fields, limits or codes. List/detail/market readers must continue consuming parser-derived projections rather than inventing a second name or description source.

`SkillCenterGatewayService` is a typed consumer of the independent SC adapter
boundary. It accepts already-resolved Team requests and does not modify
`ac_skill`, create Versions, select an Attempt result, retry publication, or
materialize runtime content. It also preserves catalogue metadata, tag trees,
SC publish diagnostics (including lossless raw standard/security reports),
non-paged versions, and exact download facts without turning any of them into
HTTP presentation DTOs. A status lookup uses the globally unique `skill_code`
and returns SC's current version; the future Publication application service
compares that response to its persisted Attempt rather than making the Gateway
caller supply a Team or expected version.
It rejects response identity drift across Team, Skill, page, and exact version;
retry, Attempt, persistence, and materialization decisions remain above it.
Public version/download reads use an explicit scope and verify public visibility
before crossing the exact-version boundary.

Skill publication requires a contract-valid visibility. Both single-skill
publish and batch sync send `SkillCenterVisibility.PRIVATE` (`"PRIVATE"`), never
`"INTERNAL"`; SC accepts only `PUBLIC`/`PRIVATE` and rejects other values with
`400 ILLEGAL_PARAMETER`. The typed gateway's publish request defaults to
`PRIVATE`.

The catalogue Gateway, Space Publication, SC Public Reference, materialized-only
Sync, and Track Latest application modules now consume the typed seams above.
Track Latest repairs Skill delivery with a Skill-only projection when the
tracked Skill has no current or historical MCP dependencies. When dependencies
need reconciliation, the task compares the current Passport grants with the
complete desired MCP and CLI grants by code and execution identity before
writing Passport. Each retry reads the current grants again, so an incomplete
authorization write remains eligible for repair.

`TrackLatestPublishedVersionListener` is the single required EventBus bridge
from the unified at-least-once PUBLISHED event to durable fanout. Publication
still owns no Track Latest policy or task type, and Reference/Sync still own no
Publication Attempt state.

SC Public Sync's distributed cache lease is a best-effort batch coordinator,
not a transactional fencing token. If renewal is lost while one exact,
idempotent materialization is already running, that item may complete; Sync
observes the loss at the next item boundary, stops subsequent items, and reports
the stable coordinator error. A later periodic/manual pass converges the
materialized-only set again.

### One writer, migration-gated synchronization, one reader, one rule book

Installation (`ac_bot_skill_installation` / `ac_bot_mcp_installation`) is the
single source of truth for a Bot's active capabilities, and four seams keep it
that way. `ac_bot_mcp_config` is the adjacent desired-state fact for explicit
Bot MCP connection overrides; installation and one MCP override change share
the same UoW transaction.

- **One writer.** Each Installation/exclusion/Bot-MCP-config table's SQL lives in exactly one
  command module under
  `core/repository/implementations/skill_center/tables/`; only the
  `CapabilityDesiredStateRepository` unit of work composes them. An
  architecture test (`test_installation_table_write_ownership.py`) fails any
  other module that writes the models.
- **Staged synchronization.** Before an environment's Installation backfill is
  accepted, `flush_installations` is the complete reconciliation from Set
  configuration into Installation. The default-off
  `SC_INSTALLATION_DEFAULT_SYNC_ONLY` switch is enabled only after that
  acceptance; it retains Default membership + per-Bot exclusion materialization
  but does not repair ordinary Set history. The internal backfill endpoint
  always invokes the complete resolver, independent of this switch.
- **One reader.** `BotCapabilityStateReader` answers every "what is active on
  this Bot" question — it synchronizes the configured migration scope, then
  reads Installation alone. It has an explicit DB-only new-Bot initializer, so
  a create retry, `provision=False`, and desktop creation do not depend on a
  later effective read or Runtime projection.
  `SkillQueryService` (listing/detail/content/parameters) and
  `DirectActivationService.list_installed_mcps` answer through it.
- **One rule book.** `policies/capability_ownership.py` owns the ownership
  rules: R1 a Set-held capability (Default included, excluded or not) refuses
  direct control; R2 a directly-active capability refuses joining a Set; R3 a
  capability has at most one non-excluded Set source for this Bot; an excluded
  Default Skill/MCP may join an ordinary Set without becoming directly
  controllable. Engine/template Default MCPs are a
  separate platform policy input rather than Set membership; they likewise
  refuse Direct control and change only through Default exclusion/un-exclusion.
  Command services consult these policies before and inside the write
  transaction; nothing else re-derives those decisions.

Writes go through two command services, one per scope, with identical shape —
authorize, mutate desired state in one UoW transaction, then best-effort
project the runtime halves declared by `ProjectionScope`. A committed Desired
State is never reverted merely because Runtime observation is unavailable or
degraded; the command returns a structured `runtime_projection` result instead:
`SkillSetManagementService` for Set-scoped
mutations (Default-Set edits become per-Bot exclusion rows) and
`DirectActivationService` for Set-free single-capability activation, Skills
and MCPs alike.

`ac_bot_skill_installation` materializes the current active Desired State with
identity `(tenant, env, owner_id, bot_id, skill_id)`. Installation tables were
never globally backfilled, so flush-fronted capability consumers run the lazy flush
first: `CapabilityDesiredStateRepository.flush_installations` atomically makes
Installation agree with Set configuration for one exact Bot — inserting active
(and non-excluded Default) members' rows, Skills and MCPs alike, and deleting
rows only inactive claims account for. It runs before a complete runtime
projection, before a new Service Bot Artifact build, and before flush-fronted
reads such as `GET /openapi/v1/bots/{bot_id}/skills` (see
`specs/2026-08-23-openapi-v1-bot-skill-listing/` and
`specs/2026-08-24-installation-single-source-of-truth/`). It writes only the
difference, in one transaction, after the caller's Bot access has been checked,
and never touches runtime.

After the documented backfill acceptance, the explicit operator switch may
select `sync_default_installations`: it materializes only the currently
applicable Default and exclusions, still reads effective identity solely from
Installation, preserves active ordinary claims on malformed historical overlap,
and never infers a deletion from removed Default membership. Removing a global
Default member remains an operations cleanup that must protect Direct
Installation rows. To avoid one membership lookup per ordinary Set, the Default
plan resolver groups scoped ordinary Skill members and active ordinary MCP
members in batches of Set IDs. Inactive ordinary Skill members still count
toward membership, and Center members still require a stable UUID. The same
resolver runs in the read check and during locked write verification.

`InstallationBackfillService` runs the complete flush deliberately for one named
Bot, behind the Bearer-token
`POST /api/internal/skill-center/installations/backfill/bot` endpoint. The lazy
flush converges a Bot only when something reads it, which is enough for per-Bot
commands but not for configuration that reaches many Bots at once and has no
per-Bot write to ride on: platform Default-Set content edited through the
`/api/skillsets/admin/*` tooling, an `is_active` flipped straight on the row, or
a `center://` membership resolving to a newly published version. The endpoint is
the tool a backfill invokes for each affected Bot; selecting the Bots and pacing
the calls stays with whoever drives it. It is DB-side only, exactly like the
flush it runs, so a Bot converged this way still needs a runtime projection
before its engine sees the change.

### Read-only MCP supply

MCP connection validation must not reconcile unrelated Skill membership: a
Default Skill ownership conflict must not prevent saving a user's connection
settings for otherwise valid consumers. `read_effective_mcp_inputs` therefore
calls `active_capabilities(synchronize=False)` and adds applicable, unmaterialized
Default SkillSet MCP association members through `list_sets` / `list_mcps`.
The read explicitly includes Bot-owned legacy Defaults using the logical engine
scope, regardless of `is_active`, alongside the first available global Default
engine group. Those reads preserve Default engine precedence and per-Bot
exclusions without writing Installation. `active_mcp_server_codes` retains its flush-then-read
contract for consumers that explicitly need reconciliation.

`EffectiveMCPStateReader` combines these inputs with engine/template platform
MCP policy minus exclusions and the installed Skills' `mcp_dependencies`.
Unmaterialized Default **Skills** and their dependencies are outside this
read-only contract: they enter supply only after explicit initialization or
reconciliation materializes their Installation. It does not repair ordinary
SkillSet history or infer a Skill's installation from membership.

Scoped connection writes re-read installed and unmaterialized Default MCP
supply inside their transaction. Shared Default SkillSet rows and MCP
association rows use ordinary SELECTs, never per-Bot `FOR UPDATE` locks;
Bot-specific exclusion locking retains its existing semantics.

Connection settings commit before best-effort runtime projection. A subsequent
ownership conflict is isolated to that Bot and retains its stable reason and
optional `SkillSetConflictContext`; it does not undo the user configuration or
prevent sibling Bots from receiving it. Single-Bot OpenAPI writes report the
conflict as a non-retryable `DEGRADED` runtime issue. Context identifies only the
Bot, resource and conflicting Sets; connection headers, keys and URLs are not
diagnostic context or log fields.

### Legacy skill metadata updates and MCP routes

`PUT /api/skills/{skill_id}` requires the authenticated caller (`get_current_user`
plus a fail-closed permission interceptor). Only the Skill owner, an admin, or
(for a `local://` Skill) an authorized Bot collaborator may update it; a
spoofed body `user_id` is logged and ignored in favor of the authenticated
staff ID. Runtime-name syntax is validated (non-empty, no leading/trailing
spaces, no path separators or relative segments). Renaming a local Skill
locks the scope transactionally (`with_for_update()`) and rejects, with HTTP
409, a case-insensitive sibling `name` or `local://` directory-tail collision
on the same `(tenant, env, user_id, bolt_id)` (`LOCAL_SKILL_NAME_CONFLICT`) and
any runtime-name collision with Skills installed or referenced by SkillSets on
that Bot (`SKILL_RUNTIME_NAME_CONFLICT`, with conflicting IDs/names in the
detail). Normal metadata edits and non-conflicting renames remain supported.
`GET /api/skills/{skill_id}` returns the stored owning `bot_id` (`bolt_id`,
falling back to `"default"`).

The legacy `POST`/`DELETE /api/skillsets/{skill_set_id}/mcps` routes now return
the optional `runtime_projection` object (`AddMCPResponse` and the dedicated
`RemoveMCPResponse(MessageResponse)`); when the projection is `PENDING` or
`DEGRADED`, `sync_error` and `message` carry the first issue reason (or a
fallback pending message). The shared `MessageResponse` used by other legacy
routes is unchanged.

### Default Skill owner rollout

Platform Default Skills can be rolled out by the current Bot owner's staff ID.
Use the operator-only `/api/ops/default-skill-allowlist` API to prepare a rule
before adding the Skill to the platform Default. An empty staff list withholds
Default supply from every Bot. Patching an enabled rule changes supply on the
next read or backfill. Deleting the rule restores normal Default supply.
The revision is shared by all tenant rules in the environment and must match
on every edit. The operator response includes `enabled`, which is false
when the row is absent or disabled. PUT and PATCH return HTTP 409 for a
disabled row. A revision-checked DELETE can still remove its stored rules.
The generic Common Config API excludes the rules from its read and write surface.

Bot and SkillSet MCP checks use the persisted current Bot owner. The
authenticated caller must pass the Bot management ACL and remains the audit
operator. Only the current owner can apply for permissions (403 otherwise).
The standalone Skill catalogue still checks the caller.

Bot queries resolve the caller's locator first, then a unique Bot ID. They
include platform Defaults filtered by the owner's allowlist and private sets
matching both the Bot ID and stable entity. A set ID resolves its Bot by the
stored `bolt_id` and `user_id` (entity). Missing or ambiguous Bots and sets
without a Bot binding return 404 before querying any permissions.

Skill Set views use the scoped Bot entity when the requested Bot ID matches
the view and accept either its entity or current owner as the caller locator.
If an explicit caller locator conflicts with that entity, the view tries the
legacy locator on its own. An unresolved address hides restricted Default
Skills and keeps unrestricted entries visible.

Reconciliation can plan from an initial policy read. Before writing
Installations, it locks the Bot and re-reads the policy within the same
transaction. Explicit Default exclusions, restores, and Direct Skill writes
(including Apply claims and removals) also use the locked policy and the
persisted Bot owner. An invalid or unreadable enabled document stops
reconciliation before it changes Installations. Narrowing a rule withdraws
only Default provenance and records no opt-out. Runtime cleanup occurs on the
next complete projection. An already published Service Bot needs a new release
to receive the updated supply.

MCP Direct activation and ordinary SkillSet MCP membership share the same
active-only desired-state and best-effort projection boundary as Skills. The MCP
catalogue, user configuration, and permission grant remain separate facts;
the control plane consults the MCP authorization Service API before any MCP
membership or Direct-installation write.

Engine/template Default MCPs never become Installation provenance: Direct
commands reject them, while exclusion removes any legacy Direct row left by an
older process so the installed union cannot bypass policy. Runtime projection
resolves template Default MCP context strictly; a provider failure produces a
pending Runtime observation rather than becoming an empty Default policy.

`RuntimeProjectionResolver` is the only source of Projector snapshots.
`resolve_skills` produces the complete Local/Repo/Center Skill half for a
Skill-only command; `resolve` additionally receives Installation, System
Default MCP and CLI facts and produces the complete Skill/MCP/CLI projection.
`resolve(..., resolve_skill_mappings=False)` lets a pure MCP projection skip
logical Skill-mapping resolution while retaining `skill_assets`, so Skill
`mcp_dependencies` and whole-artifact inputs stay complete; `BotRuntimeProjector`
selects that mode only when the scope has no Skills and no retired mappings.
The two results have distinct types, so an Engine Adapter cannot interpret an
unresolved Non-Skill half as an empty final state. A whole-artifact runtime's
existing ConfigComposer still rebuilds its persisted MCP artifact at delivery;
CLI authorization remains an overwrite-style Passport projection.

`MutationProjectionFlow` snapshots Skill mappings before the desired-state
mutation for Skill scopes and passes the difference from the post-commit plan
as retired mappings. Pure MCP scopes (`scope.skills=False`, `mcp_claim_scope`,
`mcp_release_scope`) skip both the snapshot and mapping resolution, so an
existing duplicate Skill name cannot block an MCP mutation or its Passport
update. Deterministic plan errors are non-retryable `DEGRADED` issues rather
than outages: name conflicts map to `SKILL_RUNTIME_NAME_CONFLICT`, version
resolution failures to `SKILL_VERSION_RESOLUTION_FAILED`, and other `ValueError`
to `RUNTIME_PLAN_INVALID`; permanent non-retryable DEGRADED results do not
enqueue Desktop Skill recovery. A deterministic pre-mutation snapshot failure
proceeds to post-commit resolution using any available retirement candidates;
`RuntimeNameConflictError` carries per-asset candidates so duplicate historical
targets can be retired one identity at a time, retrying remaining candidates
when the engine reports `RETIRED_TARGET_IDENTITY_MISMATCH`. If retirement
candidates cannot be established, projection reports
`SKILL_RETIREMENT_SNAPSHOT_UNAVAILABLE`; other snapshot/runtime failures map to
`RUNTIME_SNAPSHOT_UNAVAILABLE` / `RUNTIME_PROJECTION_UNAVAILABLE`. Structured
warning/exception logs carry `stage`, `bot_id`, `engine_type`, `scope_skills`,
`scope_mcp`, `error_type` and `error`.

Direct activation and canonical SkillSet mutations commit desired state in the
repository transaction and then project the declared runtime projection
best-effort. A device outage, a missing managed source, or an unmanaged active
entry that cannot safely be replaced is reported as `PENDING` / `DEGRADED`; it
does not restore a committed Installation row.
They do not acquire `SkillsPoolEditGuard`: Pool editing is a file-corpus and
layout-migration concern, retained only by Local package upload/replacement/
deletion and Pool cutover/rollback paths. Skill membership and activation,
Direct Skill installation, Default Skill exclusions, Apply Skill claims and
installation reconciliation serialize their database transactions on the
scoped Bot row where row locks are supported. SQLite relies on its database
write transaction. This fence does not cover every Set or MCP command, runtime
projection, or global Default template changes.

`desktop_skill_recovery.py` owns the durable event-triggered follow-up:
`skill_center.desktop_skill_recovery`, one task type deduped by
`(env, app, owner_id, bot_id)`. Its payload contains only `owner_id + bot_id`;
it never freezes an action, Version, mapping, or signed URL. Set/Direct
mutation completion (including Reference final-add), Track Latest Center
waiting, and current-binding startup/reconnect events all call the same
`DesktopSkillRecoveryService.ensure` seam. There is no periodic full-fleet
sweeper; elapsed time alone never creates a new recovery task.

Ordinary `project` and direct `apply_plan` calls pass through
`RecoveringBotRuntimeProjector`, so callers such as active Local replacement
cannot bypass the same recovery completion. The recovery task alone receives
the undecorated projector; its own attempt returns `Reschedule`/`Retry` rather
than enqueueing itself again.

Each handler attempt checks the current Bot/binding and yields while Skills
Pool transition owns mappings, resolves the current Skill-only plan, prepares
its exact Center packages, then discards that plan and resolves again before
the only Runtime write. Healthy package/download/capacity waiting uses a
five-second `Reschedule`; transient storage/network/device failures use queue
`Retry`; permanent exact-package preparation issues replace any derived
package-pending observation for that same current mapping, while other
recoverable mappings continue. Permanent degraded items do not pin the live key. The configured task deadline
is 10 minutes, and terminal Queue transitions release the Bot-level key.
Skill recovery never declares MCP scope or updates Passport. Pool migration
retains its independent `skills_pool.reconcile` task and exclusive mapping
ownership during transition.

Phase 1 does not run a global Local Installation backfill. Normal
SkillSet/Direct commands continue to maintain Installation synchronously; the
lazy flush reconciles the rows that pre-date the new command path, treating a
Default-Set exclusion as that Set's per-Bot deactivation of the member.

Local Skill create/replace prefers the package-level Runtime contract when the
active standard Engine declares `skills.local_package.apply.v1`; Teclaw calls
its package endpoint directly. Backend sends one canonical ZIP plus logical
`LEGACY|POOL`, verifies the returned digest, then writes metadata. Engine owns
staging, exact replacement, rollback, and cleanup. A capability-absent old
standard Engine keeps the Legacy per-file adapter, but no fallback is allowed
after a new apply request may have written.

Create continues to persist the existing Backend compatibility locator and
replace preserves the historical `git_path` byte-for-byte; Engine
`target_path` is diagnostic only. Engine success followed by DB/audit failure
returns a storage error without reverse file deletion or Runtime Projection;
retrying the same complete package converges. Engine storage action and public
`created|updated` operation are intentionally independent so orphan or missing
canonical content can self-heal.

Public Local Skill deletion keeps authorization, readiness checks, the edit
lease, reference prechecks, and metadata deletion in Backend. It delegates the
complete package root to one runtime deletion operation before deleting the
metadata; Backend does not list, copy, quarantine, restore, or individually
remove package files. Only a positively reported runtime success permits the
metadata transaction. A later metadata failure is returned as a storage error
without restoring runtime files, so this flow is not a cross-storage atomic
transaction. The exact trade-off and Teclaw adapter semantics are recorded in
`docs/adr/0014-engine-owned-package-deletion.md`.

Deferred Manifest Replace limits Local cleanup to old candidate IDs. One edit
lease and device filesystem span a batch. The first reference check excludes
installed assets and raw-ID or legacy-UUID Set members before device I/O.
Deletion proceeds only after the device confirms removal or absence. The final
Bot/binding and asset locks protect the metadata write, which rechecks every
reference class before deletion. A new reference after device I/O retains the
asset row and surfaces a cleanup failure. Security observation records
tombstones only for committed metadata deletions and queues sync with the
existing provider identity keys.

### Stable references for Apply

Direct Skills and SkillSet members share `SkillReferenceServiceProtocol`.
UUID reads resolve an existing visible Center asset and its latest PUBLISHED
Version; public-code reads prefer the exact persisted locator and UUID.
First-time public references use `preview_exact` to validate the downloaded
package, digest, runtime name and dependency metadata without management writes.
The private preview keeps the exact content and actual `download_size` for the
caller's Apply fetch budget. Only `prepare_public_reference` may create the
shared asset/Version, publish canonical content and ensure Track Latest work.

Preparation checks Ready reuse and refuses competing unprepared versions in the
same existing Skill lock transaction that allocates the exact Version. A Ready
version must retain the previewed runtime name and dependency codes. Legacy
Reference/Sync allocation and by-name Genome resolution retain their contracts.
These contracts are exercised at the real repository and service seams in
`test_skill_center_reference_repository.py`, `test_skill_reference_service.py`
and `test_skill_version_materializer.py`.

`resolve_shared_skill_id` reads actual name, identity and dependencies for IDs
returned by the legacy by-name/path port. Repo assets retain the existing
NULL/empty dependency decoding; malformed collections or dependency entries
fail. Center dependencies always come from the resolved PUBLISHED Version.

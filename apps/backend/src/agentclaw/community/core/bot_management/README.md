# `agentclaw.community.core.bot_management`

Publication consumers resolve their Bot through
`BotAddressResolver.resolve_publish_source`: the stored `source_bot_pk` wins
over both historical Owner values and new entity values in publish `owner_id`.
The resolved Bot supplies the current Owner for authorization and the immutable
entity for resource coordinates. `get_bot_by_address(..., source_bot_pk=...)`
uses the same rule while retaining the enriched Bot response. Strict `get_bot`
remains Owner-scoped. A missing non-default source or conflicting source ID is
an error; only historical orphaned `default` lineages retain a unique legacy
metadata lookup, without changing their source PK or published stage bindings.

Bot lifecycle, creation policy, repository, engine resolution, render-screen models, and skill-set switching.

Bot avatar writes accept a URL or data URL of at most 24 KiB in UTF-8. The
merged `ext` must also fit the 65,535-byte portable TEXT limit after the Bot
repository's JSON serialization. Oversized avatar writes fail before mutation;
existing values remain readable. These limits avoid sending a value that the
Bot or collaboration profile stores cannot persist.

## OpenClaw runtime profiles

Deployments can register a personal cloud profile at startup via
[`register_openclaw_profile`](../workspace/runtime_identity.py). Creation uses
`engine=openclaw`, with the registered name as `engine_properties.template_type`
and an empty `template_config`. Authorization replay revalidates this shape.
The stored Bot retains its native engine and template type, not client image
or credential settings. The profile selects a separate BaaS routing bucket
and is forwarded as outbound metadata when device headers are rebuilt.
Inventory filters separate registered profiles from plain OpenClaw. Copy and
service conversion are unsupported for these profiles.

## Context Boundary

Managed draft operations expose `ManagedBotServiceProtocol`, consuming the
existing Bot lifecycle and a template-association read repository. The HTTP
trust gate belongs to deployment configuration; the service verifies persisted
template scope and delegates restart without changing backup or deduplication.
Guarded snapshot writes validate their revision under the existing row lock.
The engine's `restart_config_error_is_fatal` policy prevents a rejected mandatory
write from becoming an ordinary restart on the legacy unbound/recovery path;
other optional engine extensions keep their existing failure behavior.
See [the public contract](../../../../../docs/openapi-v1/managed-bot-operations.md).

```yaml
purpose: "Bot lifecycle, creation policy, repository, engine resolution, render-screen models, and skill-set switching."
provides:
  - BotOwnershipSyncService
  - OwnershipSyncRepairService
  - CollaborationRepairServiceProtocol
  - CollaborationRepairService
  - notify_bot_ownership_sync
  - bcn_bot_reference
  - bcn_channel_binding_targets
  - channel_cleanup_identity_ids
  - provider_address_kwargs
  - "OwnerHandoffServiceProtocol and durable OwnerHandoffService"
  - "BotService"
  - "ManagedBotServiceProtocol"
  - "BotCreateContext"
  - "BotCreateDeploymentMode"
  - "PreparedBotCreate"
  - "BotRepository protocol + impl"
  - "DataInitService"
  - "RenderScreenService"
  - "TeclawProvisionService"
  - "TeclawPublishTaskLifecycle"
  - "AicodingRestartLifecycle"
  - "AicodingRecycleMixin"
  - "AicodingArtifactTransferStrategy"
  - "ArtifactTransferStrategy"
  - "DefaultArtifactTransferStrategy"
  - "ArtifactTransferRegistry"
  - "CreateBotForOthersService"
  - "DefaultBotPassportRepairService"
  - "BotQuotaService and BotQuotaScope"
consumes:
  - BotOwnershipSyncProtocol
  - OwnershipSyncReadRepository
  - BcsOwnershipPlugin
  - "CollaborationRepairReadRepository"
  - "ManagerSyncReadRepository"
  - "BcsCollaborationMetadataPlugin"
  - "BcsManagersPlugin"
  - "DeviceAccessor"
  - "PassportPlugin"
  - "CallerIdentityRepositoryProtocol"
  - "AuthRelationshipPlugin"
  - "DeviceService"
  - "ArcaRestartBindings (binding reads)"
  - "ArcaRestartTransport (fixed-target Arca command execution)"
  - "BaasRestartRuntime (coding backup inventory/commands)"
  - "ResourceService"
  - "BotPublishService"
  - "SkillCenter factories"
  - "PolicyService"
  - "TaskQueueService"
  - "HandlerRegistry"
  - "CommonConfigService"
  - "BotSpaceAccessProtocol (implemented by the Spaces context)"
  - "SpaceAccessServiceProtocol"
  - "CachePlugin quota lock"
  - "CapabilityDesiredStateRepositoryProtocol"
  - "ChannelRepository"
  - "BotManagerSyncProtocol (api) — best-effort manager-set refresh after an owner handoff commits or a Bot's Space assignment changes"
internal_dependencies:
  - agentclaw.community.core.bot_dormant
  - agentclaw.community.core.caller_identity.scheduled_refresh
  - agentclaw.community.api.bot_ownership_sync
  - agentclaw.community.kernel.bot_ownership_sync
  - agentclaw.community.plugin_api.bcs_ownership
  - agentclaw.community.plugin_api.bcs_managers    # managers full-replace delivery port of the one-shot repair
  - agentclaw.community.plugin_api.bcs_collaboration_metadata    # profile/caller/exists delivery port of the one-shot repair
  - agentclaw.community.api.bot_manager_sync
  - agentclaw.community.core.execution_identity.protocols
  - agentclaw.community.plugin_api.staff_dept
  - agentclaw.community.core.bot_inventory
  - agentclaw.community.core.engine_runtime
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.chat    # ChannelRepository for Bot deletion local channel cleanup
  - agentclaw.community.core.repository.protocols.devices    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.identity    # MCP execution identity carried into the restart Passport refresh
  - agentclaw.community.core.repository.protocols.platform    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.publishing    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.skill_center    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.skills_pool    # persisted initial layout and restart selection
  - agentclaw.community.core.repository.protocols.capability_desired_state    # explicit Skill/MCP Installation purge during Bot deletion
  - agentclaw.community.core.agentswarm.identity_rule    # the one identity-source rule, shared with the submit seam
  - agentclaw.community.core.agentswarm.service.protocols    # that rule's refusal vocabulary
  - agentclaw.community.core.base
  - agentclaw.community.core.bot_app_grant.protocols    # sweep contract: deletion withdraws the bot's app authorizations
  - agentclaw.community.core.bot_startup_script.protocols    # sweep contract: deletion removes the bot's stored startup script
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.config
  - agentclaw.community.core.config_compose
  - agentclaw.community.core.common_config
  - agentclaw.community.core.cron.services.aicoding.cron_auto_setup
  - agentclaw.community.core.desktop_bot
  - agentclaw.community.core.mcp
  - agentclaw.community.core.devices
  - agentclaw.community.core.engine_runtime.errors    # EngineStageNotLiveError used by codefuse runtime-target resolution
  - agentclaw.community.core.engine_runtime.stage    # resolve_stage_bind_id / STAGE_* reused by codefuse runtime-target resolution
  - agentclaw.community.core.events
  - agentclaw.community.core.resources
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.bot_management.bot_space    # narrow cross-context Space membership contract
  - agentclaw.community.core.spaces.space_service_protocol
  - agentclaw.community.core.spaces.errors    # typed Space membership failures propagated by Bot Space assignment
  - agentclaw.community.core.spaces.models    # SpaceRecord/SpaceType used by Bot Space assignment
  - agentclaw.community.core.spaces.protocols    # Space lookup used by quota configuration
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool.native_creation
  - agentclaw.community.core.skills_pool.types
  - agentclaw.community.core.task_queue
  - agentclaw.community.core.workspace
  - agentclaw.community.di
  - agentclaw.community.di.modules
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.kernel.device_dto    # CommandResult contract for coding-owned Arca backup execution
  - agentclaw.community.kernel.bot_manager_sync    # SyncReason for the manager-set side-channel submits
  - agentclaw.community.kernel.collaboration_repair    # repair command/report DTOs and error vocabulary for the collaboration repair contracts
  - agentclaw.community.log
  - agentclaw.community.plugin_api.devices
  - agentclaw.community.plugin_api.drm
  - agentclaw.community.plugin_api.http_client
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.plugin_api.secret_resolver
  - agentclaw.community.plugin_api.auth_relationship
  - agentclaw.community.plugin_api.cache
  - agentclaw.community.utils
  - agentclaw.community.utils.avernet_tenant
  - agentclaw.community.utils.env_utils
  - agentclaw.community.utils.secret_utils
  - agentclaw.community.core.access.policy_service_protocol  # Service API Protocol consumed by this module
  - agentclaw.community.plugin_api.bot_create_extension  # the businessless create/delete lifecycle seam the flow drives
  - agentclaw.community.plugin_api.bot_template_write_extension  # the businessless template-write validation seam
```

### Change impact

Highest-fanout domain — 12+ other core domains import it. BotService signature changes ripple widely. Repository protocol changes break the corresponding plugin_impl repos.

Coding restart recovery policy, target checks and the direct-Arca command transport
contract are internal to `engines/aicoding/restart_arca.py`. `ArcaRestartBindings`
only reads the captured binding; `ArcaRestartTransport` wraps the existing provider
hook. The composition root selects that hook, while the shared device router and
its ordinary APIs stay unchanged. Changes require community strategy tests and OCB
corp sandbox/tenant execution-versus-release contract tests. Bound coding Arca
replacement orchestration lives in `engines/aicoding/restart_arca_lifecycle.py`;
the coding worker invokes it directly, just as it invokes the BaaS executor.
Shared stop/start primitives and allocation lock handoff remain unchanged.
`aicoding/restart_dependencies.py` owns the immutable, lazy
`RestartBackupDependencies` envelope and its BaaS runtime contract. DI supplies
it once; BotService and both coding executors pass the same envelope rather
than separate provider-specific backup factories. Published/Caller dispatch
passes the existing runtime unchanged; only the coding strategy adapts it into
this envelope. Other engines do not construct backup dependencies.

## Stable Bot addressing

Display metadata queries use `bcn_metadata.resolve_metadata_pairs` and the
repository's [bounded locator candidates](../repository/README.md#metadata-locator-batching).
They retain exact Owner/entity precedence, ambiguity rejection and stored BCN
reference validation after handoff; `default` never uses bare-ID fallback.
The HTTP schema, pagination, avatar and publication projections are unchanged.
The real-repository compatibility and SQL-count tests live in
`tests/community/repository/bot/test_metadata_locators.py`.

`addressing.py` owns the Backend-internal compatibility boundary. A request may
still supply the historical field named `owner_id`; repository lookup matches it
against either the immutable `entity_id` or the current owner and rejects more
than one live match. Internal flows resolve once to `ResolvedBotContext`, then
use `bot_pk` or `entity_id` for Bot resources while retaining
`current_owner_id` for authorization, notification and audit semantics.

The database tenant guard and current environment remain mandatory parts of the
lookup and are enforced by the persistence layer; `ResolvedBotContext` does not
duplicate them as fields. A bare `bot_id` is allowed only through the explicit
unique lookup and fails closed for repeated `default` Bots.

## Owner display name on OpenAPI creation

OpenAPI creation supplies the matching verified gateway user's nonblank
`display_name` as `nick_name`, stripping surrounding whitespace. When no matching
user display name is available, the owner ID remains the fallback. The existing
`ac_bots.owner_name` column persists this value; catalog search projects it
without substituting the entity ID.

Create-with-manifest freezes `nick_name` in the durable job's `spec` at submission,
so background completion does not depend on request identity context. Jobs queued
before this field was introduced remain readable and fall back to their `user_id`.
This requires no database migration and does not backfill historical Bot rows.

## Identity inheritance

For manifest creation, `identity_bot_id` selects a live source Bot in the
same entity. Before persisting the manifest, [create_flow.py](create_flow.py)
uses [identity_source.py](identity_source.py) to validate the source agent
code and reject declared CLI or Passport-scoped MCP capabilities outside
the source grant. Local stdio MCPs fall outside this comparison.

The child skips its own Passport application. Completion re-reads the
source to obtain the inherited agent code and fails if it cannot resolve
one. The Bot row records the source in nullable `identity_bot_id` and the
inherited code in `ext`. Ordinary Bots have no source.
[BotService](services/bot_service.py) skips Passport destruction for a child
and refuses to delete a source with live children.

## Ordinary coding restart

Only explicit `aicoding` / `claude_code` strategies durably admit ordinary restart
requests. `engines/aicoding/restart_task.py` owns the queue handler and admission;
`restart_state.py` owns the ext journal and mutation fence. Admission and
pre-mutation failure preserve the current runtime status, binding and startup
markers; failure belongs to the restart journal. Only the mutation owner enters
PENDING. Actual post-mutation failures retain the existing status/startup-error
contract. Both status routes project optional `data.ext.aicoding.restart` through the engine
strategy; runtime fields and callbacks remain authoritative. Published backup
vetoes likewise preserve the release record and expose operation-only failure.
See `engines/aicoding/restart-backup.md` for the public field contract.

The existing async entrypoint only supplies neutral dependencies to the strategy.
The synchronous restart, stop/start and provider upgrade flows are unchanged. The queue
and Bot repository provide dedup and ext CAS primitives. Repository contracts and implementations are unchanged. Journal and status
writes are separate; lifecycle-field CAS is not provided. No table migration is needed; frontend consumers must distinguish restart progress from runtime readiness.
See the 2026-10-08 durable-restart spec for recovery and query limitations.

Passport auto-recovery calls the standard `aicoding.bot.restart` submission
with `require_active_binding_id` so the existing coding backup, journal, and
idempotency flow run only while the Bot and its binding remain ACTIVE and idle.

### Restart backup scope

Only explicit `aicoding` / `claude_code` restart strategies run the guard. Direct
ARCA uses the captured old binding's sandbox/tenant through the existing
backup-only transport; BaaS uses the physical devices returned by its inventory.
No normal exec permission, provider transport or non-coding lifecycle is changed.

Before backup, Backend sends the embedded self-contained read-only restart detector to the
old container (`engines/aicoding/fastdisk_probe.py`). It does not require an
installed detector. The gate checks both workspace and sessions against actual
mountpoints and source/target inode identity, and preserves the scripts' valid
pending-cutover marker semantics. A ready marker alone is not proof of a live
mount. **Initial detection failure is treated as non-fastdisk** for restart
compatibility; publication/restore still fail closed on detection errors.

With the guard explicitly enabled, the confirmed fastdisk target
must return `committed` or `partial_success` from
`/opt/agentclaw/bin/restart_backup start/status` with a matching operation, boot
identity, generation and valid backup receipt. Valid partial receipts (including
success receipts with degraded completeness) allow restart with either switch
value and log WARN `status=partial_success reason=partial_receipt_valid
 action=continue_restart data_loss_risk=true`; they do not write frontend failure
fields or emit the restart-failed marker. Full success retains INFO logs. Actual
failure, missing helper, missing mounts, malformed output, transport error and
unconfirmed timeout block replacement when enabled. Strict backup has a shared **1500-second wait budget**
across replicas; command durations count against that budget. A successful terminal
receipt is validated once, without another helper query before mutation.
Non-fastdisk/unknown detection skips the backup helper. Binding checks, restart
locks and mutation fences remain mandatory in either case.

The existing `ac_common_config` key `aicoding / fastdisk_fail_block`
controls only fastdisk backup vetoes. Blocking defaults to `false`; only an enabled
row with JSON boolean `true` blocks after backup failure. Missing, disabled,
invalid or unreadable configuration remains non-blocking. The strategy lazily reads
configuration only for confirmed fastdisk and snapshots the value across its
backup/receipt precondition. The composition root supplies the config-service
factory without doing I/O at import time. No per-engine logic is added to the
shared restart flow. For confirmed fastdisk, both settings still run backup and retain the 1500-second
fastdisk budget; binding checks and mutation fences remain blocking. The previous
`fastdisk_fail_open` key is no longer read and is not interpreted in reverse.
See `engines/aicoding/restart-backup.md` for the operator curl and data-loss warning.

With blocking enabled, ordinary durable restarts persist positive target confirmations monotonically in
`ext.coding_restart.fastdisk_targets`, so redelivery cannot downgrade them. A
pre-mutation failure is recorded only in the restart journal. Published
restarts preserve the release status and record terminal engine vetoes in
`ext.restart` using status/ext CAS, preserve the old binding, and
finish the task without issuing a provider workflow. All veto classification,
operation failure, guard ownership, replay checks and failure persistence live in
`engines/aicoding/restart_backup.py`; there is no shared backup exception or
separate published-restart mixin. Failure-log formatting also lives in this file.
Backup logs retain their existing event names and include `operation_type=restart`
or `operation_type=recycle`. Backup failures use WARNING even when the configured
guard blocks the operation, preserving the current restart diagnostic severity.
Wrapped failure summaries retain the originating operation type after context cleanup.
The common publish flow keeps its original orchestration inside `execute_restart`
and enters the strategy's `published_restart_scope`; it does not extract a second
common execution function. The scope yields an empty result to proceed, or a
populated result to return before workflow execution. Only an engine that handles
an exception may fill that result on exit, after its required persistence succeeds.
The default scope performs no I/O and propagates exceptions unchanged. Workflow
acquisition still calls `acquire_restart_workflow`. Existing persistence operations
are supplied as `PublishedRestartServices`; only the strategy interprets its
restart metadata. Default strategies add no probing, metadata or status writes.
The operation runner accepts an acquisition callback, preserves the exact operation
identity and workflow adoption, and knows nothing about coding or backup failures.
The existing HTTP status surfaces add engine-namespaced operation progress through
`EngineProvisioningStrategy.project_status_ext`; shared schemas and handlers know
only the generic `ext` envelope. AICoding creates its own admission identity and
backup-only result, while default engines add no task/response fields. Frontend
restart consumers must handle the extension. No database schema or container-script
change is required.
The internal `published_restart_scope` hook replaces the callback-based
`execute_published_restart` hook; deploy the common flow, base strategy and coding
strategy together. Third-party overrides of the former hook must implement the
scope contract instead. Published task payloads optionally carry a per-invocation operation_id; legacy queued payloads remain supported.

The scripts may retain a maintenance barrier after partial backup, and a timed-out
backup worker may still be running. Backend does **not** delete that barrier.
On the blocking path, investigate/repair the existing backup operation before retrying. Explicitly disabling the guard can authorize replacement after
backup failure/timeout and may interrupt a running backup or lose unsaved data.
Published retries retain their existing deterministic helper operation key (so a
failed receipt on the same container is not silently replaced with a new attempt).
A committed backup is a recoverable generation, not a zero-RPO promise: live
writes after the backup are outside this guard's guarantees.

## Engine release inspection

`engine_version/` exposes an authorized, read-only Service API for personal and
service draft Bot release checks. It consumes existing repositories, the
DeviceContextResolver and DeviceAdapterTransport and never invokes lifecycle or
publish-policy writes. See its README for the contract and deployment boundary.

### Fastdisk transfer runtime layout and rollout

The artifact engine name is logical: `claude_code` may use the physical
`.aicoding` runtime. After a successful fastdisk gate, both upload source and
restore destination use the detected `layout.home`; OSS version/engine prefixes
continue to come from the build plan. Restore returns that physical draft path.
Only absent/null configuration blocks use defaults; non-mapping blocks fail
configuration validation.

Deploy schema-6 container scripts before this Backend change. Old/missing scripts
on fastdisk Bots fail closed. Non-target engines skip detection; non-fastdisk
coding engines retain NAS transfer only after successful detection and binding
checks. Restore is not transactional: completed replacements remain after failure;
required transfer failures stop subsequent stale-file cleanup.

To roll back, pause fastdisk transfers, retain compatible schema-6 scripts, and
revert Backend only after deciding how authoritative fastdisk files will remain
available. Do not resume the old NAS path on stale data; first establish a
verified migration to NAS or deploy the previous compatible fastdisk implementation.

### Runtime artifact allowlist parity (schema 6)

The shared build resolves `service_bot_runtime_artifact` once for the Bot owner
and environment. The same boolean is passed to the AICoding publication hook and
legacy NAS transfer; the strategy does not query a second allowlist. Schema 6
adds `include_runtime_artifacts` (boolean, omitted means disabled). With the gate
off, `.agentclaw` is untouched, while existing versioned `.local/bin` contents
are cleared without reading the draft CLI source or creating an absent OSS
subtree. Engine files and mount-path selection are unchanged. Historical draft
restore ignores today's publication gate and restores the selected version.
Schema-5 containers fail the pre-execution probe rather than ignoring the gate.


### Artifact transfer strategy selection

`engines/artifact_transfer.py` owns the neutral interface, default no-op and
registry. The composition root registers the coding implementation for
`aicoding` and `claude_code`; `BotBuildService` resolves using each build plan's
engine on both publication and draft restore. All other engines select the
default, whose `False` / `None` results retain the existing NAS flow without
reading coding configuration, runtime paths or container state. The default
never reports a completed transfer. Coding errors still propagate, not fall back.

Fastdisk detection, configuration, command execution and OSS request construction
remain in `engines/aicoding/`. DI assembly may reference the concrete coding
implementation; the shared build service imports only the neutral registry.
This is a selection refactor, not a script protocol change (schema 6 is unchanged).


The owner_handoff subcomponent owns the feature-gated responsibility-transfer
journal and TaskQueue coordinator. It preserves Bot/entity/tenant/environment
identity and commits mutable Owner responsibility only after fenced credential
and runtime cutover. See [its contract](owner_handoff/README.md). Legacy resource
addressing remains shared with normal Bot lifecycle callers.

### Resource lookup and deletion after Owner handoff

`BotService.get_bot_by_address(bot_id, user_id)` is an internal resource query:
`user_id` is a legacy entity/current-Owner locator, not caller authority. It uses
`BotAddressResolver` and enriches the resolved Bot through the strict current-Owner
`get_bot` query. Transport callers must authorize the authenticated actor before
using this resource lookup. Ambiguity and database errors propagate.

`validate_delete_bot` checks current ownership and existing deletion protections
without releasing devices or credentials. Publishing calls it before tearing
down any version container. Actual deletion repeats validation; current ownership
selects the Bot row while transferable service-Bot resources are cleaned using
immutable entity. Personal/default cleanup keeps its original Owner semantics.

Creation provenance is owned here: `creation_source` freezes trusted source
facts and their generic Manifest binding before the durable handoff, and
validates their association when a task is consumed. The Manifest layer owns
binding scope/document checks and does not interpret provenance. Existing task
payload keys and initial Bot INSERT metadata remain unchanged.

## BCN identity compatibility after Owner handoff

BCN Owner transfer preserves `bot_uuid` and `provider_bot_ref`. A non-default
personal or service Bot's provider reference is `bot_id:entity_id`; its current Owner is a
separate personnel value. `bcn_identity.provider_address_kwargs` accepts an
already-resolved Bot and supplies that stable reference to create/start/restart,
metadata synchronization and deletion. Deletion captures the reference from the
live Bot before soft deletion. Missing transferable Bot entity fails rather than
registering another identity under the new Owner. Default and desktop references
retain their Owner-qualified registration contract.

`BcnService.register_provider_bot` and `delete_provider_bot` accept an additive
internal `provider_bot_ref` keyword. Omission retains the legacy contract for
existing consumers; explicit values override only resource addressing, never the
registration `owners` list. HTTP/OpenAPI request parameters, database schemas,
BCN request fields and connection modes do not change. Provider registration,
metadata sync and deletion retain their existing best-effort behavior. This does
not implement the forthcoming BCN Owner-transfer/repair endpoints and does not
claim that registration performs an Owner transfer. Provider UUID and reference
are distinct external fields; no UUID is synthesized from a provider reference.

Validation covers stable references across successive Owners, ambiguous locator
rejection, pre-delete identity capture, current personnel in registration and
unchanged default/desktop calls. Production confirmation of existing
service references relies on the established service `owner_id == entity_id`
data baseline before handoff. Historical exceptions must be reconciled explicitly.
The central BotService remains on the existing oversized-module waiver; this
change adds no waiver. BCN lifecycle extraction remains follow-up cleanup.

A historical personal Bot may already have a Provider binding whose suffix is a staff number
while its entity is `staff_<number>`. Personal-to-service conversion keeps the
existing switch request unchanged and, only for differing coordinates, persists
its exact `bcn_provider_bot_ref` in Bot ext in the same update as `bot_type`.
Service lifecycle calls honor that stored reference instead of constructing a
second identity; the original ext is copied and other fields are preserved.
This introduces no table/column or client input. Existing anomalous service
bindings outside the validated pre-handoff baseline need explicit reconciliation;
we do not infer a remote UUID from a Provider reference or overwrite its history.

`bcn_identity.bcn_bot_reference` is also used by the Task/BCS bare-ID resolver and
metadata synchronization. Registration and task routing therefore agree for
personal entities and converted services retaining their old binding. Historical
personal bindings with a different suffix need explicit reconciliation before
rollout; this change does not migrate their remote history. Already qualified BCS IDs are not reconstructed. This shared TeamClaw
reference rule does not overwrite an external registration's returned UUID.
Bot deletion computes and validates Provider coordinates immediately after Bot
validation, before withdrawing grants, releasing devices, destroying credentials
or soft deletion. The post-delete notification consumes only that captured value;
a corrupt stored reference cannot strand an already-deleted Bot behind an error.

## BCS ownership delivery after handoff

After the complete Owner-handoff business operation commits, independent
best-effort helpers submit managers and explicit ownership work. Service API v1
`BotOwnershipSyncProtocol` shares the bounded managers runtime, not the durable
handoff task/journal. Only current committed facts are sent; delivery failure
cannot change `SUCCEEDED`. This does not enable handoff initiation or establish
real credential/device acceptance. See the
[ownership boundary](ownership_sync/README.md) and its operations link.

### Unified recycle and coding-only backup

Only confirmed-fastdisk coding Bots use the durable recycle worker in
`core/bot_dormant/recycle_task.py`. Non-coding and non-fastdisk coding Bots use
the original synchronous recycle path without a queue/journal state. Internal
manual operations and OpenAPI share this engine-owned admission decision and the
existing activation service. Neutral state/contracts live in
`engines/restart_contract.py`.

`EngineProvisioningStrategy.prepare_recycle` defaults to a no-op: non-coding Bots
never run the fastdisk probe, backup helper or failure-switch reader.
`AicodingRecycleMixin.prepare_recycle` alone reuses `prepare_restart`, lazily reading
`fastdisk_fail_block` only after confirmed fastdisk. Non-fastdisk coding skips the
helper and switch. Coding-specific backup vetoes are translated at this boundary
for the shared worker; backup implementation never moves into generic lifecycle code.

ARCA SDK primitives retain the existing `ArcaRecycleTransport` host import and DI
seam; BaaS/local release retains the existing `BaasRecycleRuntime`. Captured targets
are rechecked before release so a replacement does not inherit an old task.
After backup, a successful release call proceeds to transactional completion:
Bot RECYCLED, binding RELEASED and operation SUCCEEDED. Backup blocking or a release
failure leaves Bot state unchanged and marks only the operation FAILED. There is
no extra physical-state confirmation and no new NEEDS_CONFIRMATION result.
Existing legacy operations are neither automatically replayed nor repaired.

All engines honor the same recycle journal and resource-release/admission lock.
Deletion holds it across lifecycle recheck, grant withdrawal, release, Passport
destruction and soft deletion. Already admitted recycle vetoes conflicting
start/stop/delete/restart/activation; no extra lock type or state machine is added.

## Legacy search disclosure

`POST /api/bots/search` permits discovery of other users' basic Bot metadata.
It returns full configuration only for the authenticated Owner or a persisted
`admin`/`member` collaboration queried using that same authenticated user's ID.
A foreign `collaborator_user_id` is rejected with the legacy error envelope
(`success=false`, `error_code=403`) before searching. `owner_id` remains a search
filter and never grants access. Unbound roles are removed, and unrelated results
use the explicit basic-field allowlist, excluding `ext`, publication snapshots
and template configuration. See the
[route regression tests](../../../../../tests/community/api/bot_management/test_search_authorization.py).

## Passport refresh lifecycle admission

Historical Bot and binding records can outlive their sandbox. Passport device
refresh admits only `ACTIVE` / `PENDING` runtime targets, before device transport
or recovery observation. Personal refresh checks the Bot and its current binding;
service refresh checks draft Bot/binding independently from online, verify and
caller bindings. An inactive draft cannot suppress a live published/caller target.

Inactive targets are logged at INFO and omitted from successful bindings. If all
existing targets are inactive, the public result contains `skipped: true`, a
`reason` and `bindings: []`. An inactive Bot is skipped before binding lookup, so
its log records `binding_status=not_checked`. Running-target failures and missing
or invalid runtime records retain their existing error semantics. Successful
receipts and personal/draft recovery observations retain their existing shape;
this admission check does not add recovery observations to published/caller paths.
See the [lifecycle tests](../../../../../tests/community/services/test_passport_lifecycle.py).

During Passport hot-update, a structured 404 `BOT_NOT_FOUND` from BaaS becomes
`BaasBotNotFoundError`. Personal refresh catches it and returns a skipped target
with reason `personal baas bot deleted`. Service refresh treats it as an
inactive target at WARNING across draft, published online/verify and caller
binding updates, counting each skip in `skipped_targets` instead of failing the
whole refresh; other target failures still aggregate into an error. If all
discovered targets were skipped and none updated, the public result is
`skipped: true` with reason `all runtime targets are inactive` rather than a
missing-binding error. See the
[Passport lifecycle tests](../../../../../tests/community/services/test_passport_lifecycle.py).

A preview `verify` binding also skips a batch where every failed device is a
provider-confirmed dead device. The devices module exposes two typed verdicts,
both fail-closed:

- Narrow 502-only: `is_dead_device_connection_failure` requires an
  `httpx.HTTPStatusError` with status 502 and safe BaaS error code
  `DEVICE_CONNECTION_FAILED` in the cause chain; the batch-level
  `all_dead_device_connection_failures` / `batch_all_dead_device_connection_failures`
  verdict is True only when every failure in the batch matched that signal
  (wrappers preserve the verdict through the cause chain). A batch containing
  any 404 absence is NOT a connection-loss batch and keeps this verdict False.
- Broad: `is_dead_device_failure` matches the provider's confirmed dead-device
  signals — HTTP 502 `DEVICE_CONNECTION_FAILED` or HTTP 404 `DEVICE_NOT_FOUND`
  (sandbox deleted/reclaimed while its device entry still reports `ACTIVE`) —
  as exact status/code pairs; the batch-level `all_dead_device_failures` /
  `batch_all_dead_device_failures` verdict is True only when every failure in
  the batch matched one of those pairs. The `verify` skip reads this broad
  verdict.

Only `binding_key == "verify"` converts the broad verdict to a WARNING
`dead-device batch skipped` log (with the structured `error_code` from
`safe_baas_error_code`) and increments `skipped_targets`; online, caller and
draft targets and all other verify failures stay fatal. Batch summaries in
the device updater stay ERROR for every batch shape — including pure 404
absence batches — so live-sandbox outage visibility never depends on error
classification. Preview sandboxes can be reclaimed while their device entry
still reports `ACTIVE`. See
[`devices/errors.py`](../devices/errors.py).

## BCN A2A capability advertisement

`bcn_engine_capabilities.resolve_bcn_a2a_supported(active_engine)` is the only
engine-to-capability rule for BCN: `openclaw` (trimmed, case-insensitive) is
`True`; every other or missing engine is `False`. `BcnService.register_provider_bot`
and `onboard_bot` take optional `a2a_supported: bool | None = None`. `None` omits
the field and preserves legacy payloads; explicit `False` is sent rather than
advertised by omission. Lifecycle paths pass the resolved value through
`_register_bot_to_bcn_as_provider` for create, start, BaaS restart, Aicoding
restart preparation and desktop registration; update sync resolves it from the
saved `active_engine`, and daily collaboration repair loads it into
`ProfileSnapshot.a2a_supported` (default `False`) for the metadata adapter's
`onboard_bot`. When `a2a_supported=True`, BCS stores an explicit summary
verbatim and regenerates the AgentCard, so blank or whitespace-only summaries
are omitted to keep the stored BCS summary; without opt-in, blank summaries are
sent unchanged. BCS AgentCard generation requires `[agent_card_template]`
configured beside BCS config in any environment receiving `a2a_supported=True`
Bots (including pre/prod); public BCS configs omit it, and singlebox writes
loopback template endpoints unless a local `agent-card-template-<env>.toml`
exists or `SINGLEBOX_AGENT_CARD_BCN_URL` / `SINGLEBOX_AGENT_CARD_RPC_URL`
override them. See `tests/community/core/bot_management/services/test_bcn_a2a_supported.py`
and `singlebox/modules/bcs_runtime_config.sh`.

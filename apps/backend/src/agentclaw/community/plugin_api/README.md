# `agentclaw.community.plugin_api`

For current authority, layering, DI and verification, start at the
[Backend development guide](../../../../README.md). Protocol details and the
machine-checked Context Boundary below refine this outbound capability surface.


Plugin Protocol declarations (the kernel's outbound interface to swappable capabilities).

## Context Boundary

```yaml
purpose: "Plugin Protocol declarations (the kernel's outbound interface to swappable capabilities)."
provides:
  - BcsOwnershipPlugin
  - BcsOwnershipError
  - BcsCollaborationMetadataPlugin
  - "Plugin Protocol classes, including the independent SkillCenterGateway and TcResourceReadyPublisherPlugin"
  - "LocalSkillSecurityProviderProtocol V1"
  - "Plugin marker"
  - "@plugin_impl decorator + Mode/Flavor enums"
  - "IMPL_REGISTRY"
  - "BcsManagersPlugin + BcsManagersError — full-replace delivery of a Bot's BCS manager set"
  - "ServiceBotEvalPlugin + ServiceBotEvalContext / ServiceBotEvalFile — service-Bot certification gate"
consumes:
  []
internal_dependencies:
  - agentclaw.community.kernel.service_bot_release_audit
  - agentclaw.community.kernel.bot_ownership_sync
  - agentclaw.community.kernel.knowledge
  - agentclaw.community.kernel.file_count
  - agentclaw.community.kernel.publish_ignore
  - agentclaw.community.kernel.bot_manager_sync    # manager sync delivery DTOs
  - agentclaw.community.kernel.collaboration_repair    # metadata delivery snapshots + MetadataDeliveryError (kernel-owned error family)
  - agentclaw.community.core.base
  - agentclaw.community.core.service_bot.services.baas_service  # BAAS dataclass (BotWsConnectionInfoResponse) typed in BaasServiceProtocol
  - agentclaw.community.core.service_bot.types                  # PublishStage enum, default value in BaasServiceProtocol signatures
  - agentclaw.community.core.workspace
  - agentclaw.community.kernel.device_dto                       # OutBoundOperationRule — typed in OutboundRuleProvider + BaasServiceProtocol (B6)
  - agentclaw.community.utils.avernet_tenant_guard              # BotModel registers with the model-agnostic tenant guard
  - agentclaw.community.utils.env_utils
```

### Change impact

Changing a Plugin Protocol signature breaks every local + prod impl + the contract-test suite (Rule 25). `SkillCenterGateway` is separate from the legacy `SkillCenterClient`: its typed request objects carry no endpoint or credential configuration; Team catalogue and publish-submission operations require a request-level Team ID, while publish-status lookup follows SC's globally unique `skill_code` contract. Its adapters do not own publication retries or domain state. Version/download reads require an explicit `PUBLIC` or `TEAM` consumer trust scope; the scope and Team ID are preflight context and are not invented SC wire arguments. Public Reference reads omit Team only after the consumer verifies public visibility. Adding a new Protocol requires updating BOUNDARY_SIGNIFICANT_MODULES if it joins a new module, and adding paired impls (Rule 20).

`ServiceBotEvalPlugin` is the transport-independent seam for service-Bot
certification. It receives a server-derived `ServiceBotEvalContext` and uploads
already read into memory (`ServiceBotEvalFile`), and returns the gate decision,
certification view or pollable submission state as plain mappings. Community and
local profiles bind deterministic skip implementations that allow the release
trigger; an enterprise composition supplies the real evaluator instead of
importing private providers or tables into community. Its Rule 25 conformance
test drives an upper-layer consumer through the `world` fixture.

`save_standard_result`, `create_standard_environment`,
`get_standard_environment_status` and `destroy_standard_environment` extend the
same seam for standard evaluation. `save_standard_result` accepts a finished
orchestration result and persists or skips it; the environment methods return
`build_status`/`destroy_status`/`supported` mappings. Community and local
implementations return `SKIPPED`/`not_supported`; an enterprise composition can
persist the result and manage the server-side environment. The service-eval
router and service layer stay in community, while provider-specific tables and
SecurityAC semantics remain enterprise-owned.

Passport create, metadata-update, and credential-reissue operations may carry
the optional TeamClaw `bot_type`. Enterprise adapters use it together with the
existing owner work number to synchronize Agent Portal ownership metadata;
community implementations may ignore it. Omitting it preserves the previous
wire behavior.

`PassportPlugin.reissue_agent_credentials` separates the stable AgentPass
address (`entity_id`) from the principal that receives ALC/AAC/AEC authority
(`execution_workno`). The legacy `owner_workno` remains present for backward
compatibility and is not changed by this operation. Reissue implementations
must preserve the current Passport resource manifest; a pending authorization
returns without changing a running container, and only an issued AEC may be
injected by the caller.

`DeviceAdapterTransport` keeps a standard unmatched FastAPI 404 distinguishable
from application-level and proxy 404 responses. Skill logical delivery uses that
structured fact only together with a same-target `/health` Engine match before
selecting an older write protocol; other errors retain unknown-result semantics.
Its multipart operation carries one replayable in-memory package plus logical
form fields and optional provider headers. Standard Local Skill package apply and
Teclaw's provider wire share this transport without exposing HTTP or physical
paths to the Skill Center domain service.

`ImmutableObjectStorageCapability` is an optional structural capability beside
`ObjectStoragePlugin`, rather than a breaking expansion of its corp-facing
surface. It provides atomic write-once publication and FOUND/NOT_FOUND/FAILED
reads for immutable consumers. Composition fails closed when the selected
object store lacks that capability. Existing `put_object/get_object` retain
their compatibility behavior for mutable and legacy consumers. The Community
filesystem implementation stages conditional creates under a reserved internal
root on the same filesystem, outside every logical object-key tree; staging
residue is neither addressable nor returned by `list_objects`.

`LocalSkillSecurityProviderProtocol` V1 is the outbound Plugin API called by
Local Skill security workers. It accepts a verified immutable snapshot ref,
owns transport and credentials, and separates temporary artifact exposure from
scan submission, report polling, and formal asset metadata sync. An enabled
enterprise adapter must confirm that metadata sync accepts DETECTING/REJECT
assets and prevents an older revision from overwriting a newer one. The public
unavailable adapter declares both capabilities false and fails closed. This
interface does not infer a vendor wire contract.
The single scan ZIP is written by the upload observer. The worker verifies its
digest before asking the provider to expose that same object; the Plugin API
passes no ZIP bytes. The provider must not copy the object to another store.
``SecuritySkillInfo.snapshot_ref`` lets it refresh a short-lived access URL
when submitting a scan or synchronizing metadata later.

`ObjectCopyCapability` is the second optional capability beside
`ObjectStoragePlugin`, for consumers that duplicate an object within the store
(a CLI tool's bytes copied to a publish stage's prefix, W9). It is an
efficiency capability, not a correctness one: a consumer that finds it absent
reads the source and writes it back, so composition does **not** fail closed.
It exists because the objects it copies can be hundreds of megabytes, and a
copy performed by the store moves none of those bytes through the backend.

The Interface belongs here because Avernet-owned consumers include Space Team
binding today and the governed Publication/Reference flows in the Phase 2
contract. This does **not** make Skill Center a community implementation:
Community fails closed, while OCB owns the sole Prod HTTP Adapter and binds it
to this consumer-owned Interface at the corp composition root. Moving the
Interface into OCB would reverse the dependency direction and require Avernet
core to import `agentclaw.corp`.

The Gateway models the governed SC wire without exposing its envelope or field
names: public catalogue search/detail and tags, Team create/lookup and paged
Skill listing/detail, one-shot publish submission and status diagnostics,
non-paged version listing, and exact download metadata. Catalogue DTOs retain
stable SC facts needed by presentation and lazy Reference flows; presentation
aliases and TeamClaw persistence remain above this seam.
Public search preserves the already-published `belong_to` compatibility filter.
An SC Team lookup miss has the stable `TEAM_NOT_FOUND` category and is distinct
from upstream rejection or malformed data. Publish-status requests contain only
`skill_code`; their response carries the SC-reported current version, and raw
standard/security reports are retained losslessly in addition to normalized
fields so presentation adapters can preserve existing response data.
Exact-download metadata requires a 64-character hexadecimal SC SHA-256 so later
materialization cannot silently skip package integrity verification.
Team catalogue/detail methods return a distinct DTO with a required Team ID;
an adapter must verify and attach that identity rather than infer it from an
unscoped detail response. TEAM-scoped version/download reads preflight that
Team Skill before invoking SC endpoints that identify only the globally unique
skill code. Because SC exposes Team Skill detail through a paged Team list, an
adapter implementing `get_team_skill` must exhaust that listing (or use an
equivalent authoritative lookup) before concluding that an exact Skill is
absent.

`SkillCenterGateway` is an outbound, trusted-service integration executed in the
Backend process. It may call only the configured Skill Center endpoint with
composition-root-provided service credentials; it may not access TeamClaw
persistence, Runtime, Draft/Attempt/Version state, arbitrary hosts, or caller
credentials. DTO validation plus adapter-specific endpoint/auth configuration
enforce that boundary. It has no startup or shutdown phase and owns no durable
resource; each synchronous operation either returns a normalized DTO or raises
a stable `SkillCenterGatewayError`, with no cleanup callback or hidden retry.
This PR intentionally does not predeclare Catalog, Publication, Public
Reference, or Track Latest application modules; each is introduced only with
its real consumer workflow.

`LocalSkillStorageResolver` selects only a Legacy Local Skill package root.
It separates Bot-owned uploaded packages from the shared repository source owned
by `SkillRepoSyncPlugin`. Pool state and paths are resolved before this seam;
the resolver never changes layout state, locators, files, or symlink mappings.
The default implementation preserves configured addresses; the community runtime
implementation selects the existing Claude Code Engine source layout. The
factory's existing locator/device-I/O adapters remain responsible for address
translation, including enterprise host addresses and Teclaw namespaces.

`BcsManagersPlugin` is the outbound transport boundary for manager projection.
`replace_managers` sends one full `ManagerSnapshot` under an explicit deadline;
failures expose `BcsManagersError(kind, code)` without raw response bodies.
Missing targets use `REJECTED` with the kernel's `BOT_NOT_FOUND_CODE` instead
of an HTTP-shaped code. Background sync still treats this as a permanent
rejection; request-scoped repair stops remaining writes and reports
`collaboration_bot_not_found`. The HTTP plugin and consumer conformance suites
pin this mapping.
NOT_SENT and UNKNOWN are eligible for the consumer's bounded best-effort retry;
REJECTED ends the round. UNKNOWN does not prove whether BCS applied the write.
There is no coordination plugin or persistent block. Consumer conformance lives
in `tests/community/contracts/test_bcs_managers.py`, exercising the real
`BotManagerSyncService` through the `world` fixture and asserting plugin calls.



`ObjectPresignPutCapability` adds optional write-once PUT signing and existence
checks without changing the required storage interface. Managed CLI bundles use
`CliBundleUrlSignerProtocol` to sign GET and PUT URLs reachable from the target
container. Implementations must bind the requested content MD5, content type
and overwrite protection to the signature. The default adapter can use
`get_etag` for existence checks when the store provides only PUT signing.

## Token scope V2 and staff-directory errors

TokenScopeMatcher.is_allowed now requires bot_type alongside entity_id,
user_list_type and env. Consumers must pass a trusted actual service/personal type;
all is a stored rule scope, not a runtime identity. Sync OutboundTokenPlugin.match
runs in a worker thread and must be read-only, create/close any database session
there, and never capture a request-thread Session. Pipeline stage ordering and
failure isolation are unchanged.

DeptLookupError is owned by plugin_api.staff_dept, matching the StaffDeptPlugin
contract. The old HTTP errors module re-exports the same class identity for
compatibility; core consumers do not import HTTP exceptions. No-department still
returns StaffDeptInfo with null fields, and infrastructure failure remains distinct.

## Ownership delivery Plugin API v1

`BcsOwnershipPlugin.replace_ownership(snapshot: OwnershipSnapshot, *,
timeout_seconds: float) -> OwnershipChange` is async and sends once. Async
`aclose() -> None` releases owned resources on the shared delivery loop.
`BcsOwnershipError(kind, code)` exposes only `NOT_SENT`, `UNKNOWN`, or `REJECTED`
delivery classifications and stable codes; Core owns retries and interprets
confirmation against the snapshot. A missing-Bot 200 no-op is not alignment.

The v1 consumer is `BotOwnershipSyncService`; implementations are
`HttpBcsOwnershipPlugin` in `plugins/community/bcs_ownership.py` and
`RecordingBcsOwnershipPlugin` in `plugins/local/bcs_ownership.py`. The
`tests/community/contracts/test_bcs_ownership.py` consumer suite obtains the
service through `world`, checks success/failure and actual plugin calls; no
protocol waiver is required. Existing `BcsManagersPlugin` remains managers-only.

## Collaboration metadata delivery Plugin API v2 (2026-11-05)

`BcsCollaborationMetadataPlugin` (in `bcs_collaboration_metadata.py`) is the
collaboration repair feature's outbound port to BCS's Bot metadata:
`exists(bcs_bot_id) -> bool` probes remote presence, `update_profile(snapshot)`
sends one `ProfileSnapshot` (an explicit `""` avatar clear is a valid payload),
and `aclose()` releases delivery resources on the shared
loop. Every method performs one bounded attempt under `timeout_seconds`; any
unconfirmed outcome raises the kernel-owned `MetadataDeliveryError(kind, code)`
with the NOT_SENT/UNKNOWN/REJECTED classification, and no raw response body
escapes the transport implementation. Core owns component ordering, retries
and interpretation; implementations register nothing and never initialize
ownership.

V2 removes caller configuration repair; the normal caller configuration APIs
are unchanged. Empty/blank summaries retain BCS Keep semantics but a valid
onboard acknowledgement is successful profile delivery, not an unknown result.

For IAM-triggered outbound token plugins, the orchestrator authenticates the
requester separately from the Bot owner and the rollout-list entity. The optional
`f_user_id` is the caller's own friend-chat subject and pairs with an owned
`session_key`; it selects the authenticated friend's existing ready Caller
instance when the engine strategy requires an independent instance. Without it
the resolver uses the service stage binding; shared engines keep that binding
even with a friend selector. The optional `device_uuid` identifies one exact
active replica within
the resolved binding. The container locator resolves an already authorized
Bot/entity to an existing binding and its ACTIVE devices; it does not
authenticate the friend selector or authorize credential writes. Caller
authentication, subject equality, current binding and session validation remain
in their existing domains. OpenAPI supplies the verified gateway human
principal, including for a friend session. The public principal takes precedence
over a delegated query user ID. The legacy IAM route uses its authentication
plugin. Device identifiers are opaque and compared verbatim; an explicitly
empty selector is equivalent to omission, and multiple current replicas are
rejected rather than broadcast. The Bot entity determines the existing rollout
scope. The Caller refresh and plugin pipelines run concurrently and isolate
failures; the Caller result is returned even when plugin preparation fails.
`caller_runtime_target` is no longer part of the IAM/JIT contract; unrelated
session-file APIs retain their explicit selector.

# bcs-service-api Context

## Version 20.0.0 — Direct A2A delivery

The [runner](../../services/bcs-direct-a2a-runner/CONTEXT.md) can report a
complete status or emit an observation separately from artifacts. Update
all output matches, reply producers, dispatch holders and task readers.
`Initial` follows the admission cut. `StreamTail` follows the live snapshot.
The consumer checks the actual committed reply identity before continuing.
See the [feed](../../services/bcs-dist-store/src/task_feed/README.md) for
storage and rollout requirements.

## Version 19.0.0 — append-only Session output

The [TaskFeed contract](src/port/repo/distributed/README.md#snapshot-follow-and-retention)
removes `TaskPublisherPort::trim`, `RetentionRequest`, `TrimOutcome`,
`AppendOutcome::Compacted` and `CompletionCertificate`. Publishers keep all
events and their replay evidence until Session expiry. Update publisher
implementations and Worker outcome handling together. Reader `Gap` variants,
cursor encoding and the external A2A protocol stay unchanged.
Deploy matching Gateway, Worker, Connector and store versions in a clean
namespace. Previously shortened streams and mixed writers are unsupported.

## Version 18.0.0 — distributed Worker checkpoint recovery

[Distributed coordination](src/port/repo/distributed/README.md#worker-failure-and-recovery)
retires Session isolation and administrative resume. Embedders remove the
control and closure dependencies from `ProcessorPorts`, omit commit purpose
and the recovery quarantine flag, and handle the remaining admission and
Gateway outcomes. Effect publishers declare `verifies_current_owner` and
check `EffectSource.require_current_owner` alongside committed provenance.
Rebuild Gateway, Worker, Connector and stores together. Use a fresh namespace
for rollout and a matching namespace for rollback.

## Version 17.0.0 — public-group Bot policy contracts

The dedicated [`bot_policy` profile](src/types/bot_policy.rs) lets a Bot's
Owner independently control public-Group usage. [`BotPolicyRepoPort`](src/port/repo/bot_policy.rs)
and [`BotPolicyCoreService`](src/core/bot_policy.rs) each bind one environment at
construction; callers never pass `env` from the frontend. Owner use cases call
`registration_epoch` **before** `require_owner`, then `ensure_at` or `save_at`
with the original epoch, including on retry. An epoch change returns conflict;
ordinary transfers do not change it. GET seeds usage from the legacy visibility
exactly once (`public` → `true`, everything else → `false`); PATCH records
`actor` for audit only, so the repository does not decide Owner authority.
`facts` never writes and yields no row for a missing policy, and no
visibility field joins the eligibility types.

Stored policy JSON is read by parsing the named boolean field directly from raw
text so Serde rejects duplicate keys (including escape-aliased duplicates) and
non-boolean values; only `merge_policy` converts to `Value`, after validation,
to preserve unknown future keys. `admission_ids` and `blocking_ids` compute
incremental public-Group admission. The shared
[repository](../../test-support/bcs-test-support/src/contract/repo/bot_policy.rs)
and [core](../../test-support/bcs-test-support/src/contract/core/bot_policy.rs)
contract harnesses propagate to every SQL and in-memory implementation.

The major version moves to 17.0.0 because a following change adds an
`ApplicationError` variant that breaks exhaustive matches; every consumer of
`bcs-service-api` must recompile against 17.0.0.

Local acceptance covers the contract harnesses, SQLite/Memory stores, BCS HTTP
admission and Gateway forwarding; it is recorded with the remaining MySQL and
rollback gaps in the [public-group policy verification](../../../specs/2026-12-16-public-group-bot-usage/verification.md).

## Version 16.0.0 — caller-provided Chat Gateway contexts

`ChatGatewayConfig` adds `context_mode` (`downstream_assigned` by default, or
`caller_provided`) and `is_configured()`. `A2aRunRecord` carries the resolved
`context_mode` and whether `bcs_chat_dist_sessions` already holds a bound
session. When `caller_provided` is selected, fresh sessions use the local BCS
`session_id` as `message.contextId` on every new task. The mode stays local
and the [delivery driver](../../application/bcs-app-a2a-delivery/CONTEXT.md)
omits `metadata.contextMode`. Sessions whose stored `dist_session_id` differs
from `session_id` retain their established `downstream_assigned` context.

## Version 15.0.0 — distributed A2A session identities

The [Gateway](src/application/dist_gateway.rs) and [core](src/core/dist_gateway.rs)
resolve a task's public context from the immutable session binding after scope
and target checks. Cell, task and replay identities continue to use the SID.
Hosts that support caller-provided contexts use the
[shared directory](src/port/external_session.rs) and pass its winning reservation
to admission. Both the session definition and the directory use its fixed deadline.

[Runner input](src/core/dist_runner.rs) now includes the checkpoint's per-agent
context map. The [Connector](src/port/dist_agent.rs) retains remote task and
direct Message evidence and uses reliable Inbox admission for binding events.
Cancellation outcomes carry the observed remote identity, including fallback
task queries. Held dispatches persist cancellation observations with their identity.
Upgrade the model, store providers, Gateway, Worker, Connector and hosts together
in a fresh namespace. The previous checkpoint and dispatch formats require a
separate namespace for rollback. See the [session contract](../../contracts/bcs-dist-model/CONTEXT.md)
and [admission tests](../../application/bcs-app-dist-gateway/tests/gateway/external.rs).

## Version 14.0.0 — distributed Gateway task lookup

The distributed Gateway no longer supports `ListTasks`. Callers must keep the
Task ID returned by admission and use `GetTask` or `SubscribeToTask`.
`DistGatewayService`, `DistGatewayCoreService`, `DistTaskOutputReaderPort`
and `TaskReaderPort` drop their list operations and task-specific paging types.
Rebuild Gateway, Worker, store providers and embedding hosts together. Remove
the task index from `TaskFeedStores` and the ZSet argument from `StoreTaskReader`.
Existing tasks remain readable by ID. A rollback to list-capable readers cannot
enumerate tasks admitted without index entries.

## Version 13.0.0 — monolithic Chat Gateway delivery

This breaking release removes the general A2A Run repository, shared Task
revisions and Card availability projection. Embedding hosts must rebuild
against [ChatGatewayRepoPort](src/port/repo/chat_run.rs) and the revised
[delivery core](src/core/a2a_delivery.rs). `ChatGatewayRun` projects the Bot,
session, Task and lifecycle from ChatRun storage. Implementations atomically
bind the first context and remote Task, preserving the first committed
mapping if initial sends overlap. [Gateway IDs](src/types/a2a_delivery.rs)
must be nonblank, contain no control characters and fit within 256 characters.
The caller supplies the validated current interface for cancellation.
Only [eligible Direct Chat](../../services/bcs-message-flow/CONTEXT.md#chat-gateway-routing)
can use the configured gateway. Card administration, HTTP endpoints and
explicit distributed Connector routing retain their contracts.
## Version 12.0.0 — generated profile Cards

[AgentCardTemplate](src/types/generated_agent_card.rs) takes a runtime URL template
with one `{bot_id}` path segment and a complete business RPC URL. Both are
required by its Rust constructor, a breaking change for embedding callers. The first JSONRPC 1.0 interface addresses the
Bot via a single percent-encoded path segment and has no tenant. The second carries the original
Bot UUID as tenant. Explicitly supplied Cards do not use this template.

## Version 11.1.0 — Connector target resolution

`BotRegistryCoreService::resolve_connector_target` accepts a host-supplied
[`ConnectorA2aPolicy`](src/core/registry.rs) and defaults to an error. The
[Bot core implementation](../../services/bcs-bot/CONTEXT.md#provides) supports
Plugin ownership without a delivery binding and applies the requested credential
policy. The host selects a zero-based index from eligible URLs in Card order.
Custom interfaces use their declared URL or, when absent, the projected route.
An absent or invalid selection fails resolution. Existing callers of
`resolve_delivery_target` keep their current routing.
No storage migration is required.

## Version 11.0.0 — distributed hop timing

The [distributed repository contracts](src/port/repo/distributed/README.md#hop-timing)
use `bcs-dist-model` 0.3.0. Report cursors carry event creation time and task
progress retains trace context. Command deliveries distinguish retries and
compensating notifications. Formatted output carries the original hop and an
optional live read time. Gateway, Worker, Connector, providers and embedding
hosts must rebuild together and use a fresh namespace.

## Version 10.3.0 — ordinary chat routing

The ordinary Bot HTTP entry calls `A2aChatRunService::start_bot_chat`.
The default delegates to `start_async_chat` for existing implementations.
The metrics decorator forwards the distinction. `BotRegistryCoreService`
adds `resolve_chat_target` for explicit transport selection and
`has_enabled_provider_binding` for queue availability checks. Hosts that
enable [chat routing](../../services/bcs-message-flow/CONTEXT.md#chat-gateway-routing)
use the Bot core implementation. Existing specialized entries keep their
original resolver. Consumers rebuild together without a storage migration.

## Version 10.2.0 — outbound A2A delivery correlation

Version 13.0.0 supersedes this earlier Run and shared Task repository contract.

## Version 10.1.0 — directed relationship contracts

Add `DirectedEdgeService`, `DirectedEdgeCoreService`, `DirectedEdgeRepoPort` and
their business request/result types. Provider-admin management is implemented in
`bcs-app-directed-edge`; Core and SQL repository implementations remain in
`bcs-edge-permission` and `bcs-edge-permission-store`. HTTP consumes the
application contract; bootstrap injects the implementations. Existing traits and
HTTP responses are unchanged; workspace/path consumers rebuild together.

Request/trace IDs and the log-only task scope are not business contracts and are
not exported here. Conformance harnesses are in
`bcs-test-support::contract::directed_edge`; application, Core and SQLite store
tests invoke them. The minor version bump is for the new directed business APIs,
not for logging.

## Reciprocal Bot friendships

Two Bots are friends only while each holds an approved grant referencing the other
Bot's active default profile in the same environment. A Human's single outgoing
grant to a Bot's active default profile is visible from either end. Pair, batch,
list and Connect duplicate checks share this rule; directional execution grants do not.
Existing single Bot grants require a fresh Connect request to establish friendship;
there is no automatic repair, schema or Rust signature change. Custom implementations
of the edge port must enforce the same rule.

## Version 10.1.0 — BCS interfaces in A2A Cards

Additive only; every new trait method has a default. `types::a2a_bot` re-exports
`bcs_domain::a2a_card_bcs_interfaces` (`BcsInterface`, `BcsInterfacePolicy`) and
adds `BcsInterfaceReconcileOutcome` and `BcsInterfaceReconcilePage`.
`A2aBotRepoPort::cards_page` pages every A2A Card (URL-backed or inline).
`A2aBotCoreService::{normalize_card, card_page, reconcile_bcs_interfaces}` expose
the commit-point normalization and its per-Card reconcile; the default
`normalize_card` returns the Card unchanged. `A2aBotManagementService::
reconcile_card_bcs_interfaces` runs one Human-authorized reconcile page.
Implementations that commit Cards must apply the same policy at every commit
point; see `specs/2026-12-10-a2a-bcs-published-interface/spec.md`.

## Version 10.0.0 — strict edge-owned friendship reads

`EdgeGrantRepoPort::find_friend_peers(actor, env, peer_ids)` is the single
candidate-bounded friendship predicate. It returns `ServiceResult<HashSet<String>>`;
implementations deduplicate IDs and issue at most one read per 100 distinct
candidates, with no read for empty input. `has_friend_edge` now returns
`ServiceResult<bool>` and delegates to that batch predicate for one peer.
`list_friends` now returns `ServiceResult<Vec<String>>`; the previous
infallible bool/Vec signatures are removed rather than retained alongside
strict duplicates. `find_human_friend_bots` rejects non-Human IDs and delegates to
`find_friend_peers`; it does not implement a separate one-way check.

SQL and memory repositories, Connect's create/historical-approval/list checks,
Bot query edge-injected reads, test Noops and repo contract mocks migrate
together and propagate read errors. A failed storage read is not a missing
friend or partial list; `is_authorized` retains its separate any-approved-edge
admission semantics. This same 10.0.0 breaking release also removes the legacy
friendship ports/services, the mirror writeback and both legacy tables, and
makes request decisions and revocations atomic on the edge store; the staged
retirement commits carry no additional major versions. Workspace/path consumers
rebuild together; no Plugin API, HTTP wire or schema change is added.

`PermissionRequestRepoPort::create_connect_requests` returns `ConnectCreationOutcome`:
`Created(edge_ids)` owns the notification/sync; `ExistingPending(forward_id)` and
`AlreadyFriends` are replays, not new writes. A Bot↔Bot approval requires both
Connect request rows; a lone forward row cannot grant two directed edges.

## Version 9.1.0 — V1 message delivery operations

[V1 delivery operations](src/application/v1/message_delivery.rs) call the existing
`MessageFlowService` query, cancel and resolve methods without changing their
resource checks. The V1 HTTP adapter receives a public application error and a
separate log-only diagnostic. This is an additive Rust API; existing services,
HTTP responses and persistence contracts are unchanged.

## Version 9.0.0 — distributed Direct A2A

Distributed Gateway, Worker, Connector, and their host now consume session
targets, immutable mode configurations and logical agent IDs. The Gateway
directory port retains the admission hook. `DistSessionAuthorizerPort` lets a
directory delegate authorization independently of target/configuration resolution;
concrete policy integration is deferred to the host, with no default allow.
The Gateway passes the existing caller scope unchanged;
it does not define delegated identities or organization-based task ownership.
The Worker runner SPI prepares typed effects.
The Connector agent port resolves transport capabilities at call time. Workspace
consumers rebuild together. External implementations of the distributed ports
must update their signatures.

`DistRunnerCoreService::validate_session` is required: implementations explicitly
validate their supported session mode/configuration. The unused directory
`load_mode_config` method is removed; Worker reference resolution loads the
immutable payload before runner validation. Output contracts distinguish JSON
from ordered parts via `DisplayContentFormat` and `UpsertParts`/`AppendParts`.
Projection, Worker, TaskFeed and output adapters rebuild together. The unpublished
v1 display shape requires a fresh namespace, with no implicit record migration.

## Version 8.0.0: Owner-side friend removal contract

`DeleteFriendConnection` (application/v1) gains `actor:
Option<FriendConnectionActor>` — absent keeps caller-side self-removal,
present marks a managed-Bot Owner removal. `FriendConnectNotificationKind`
gains `RemovedByOwner`, emitted only after a non-empty owner revoke and
best-effort. `ConnectService` gains the defaulted `revoke_friend_as_owner`
and `EdgeGrantRepoPort` the defaulted `revoke_grant_if_active` (atomic
conditional revoke returning whether the transition happened).

Adding a field to a public struct and a variant to a public enum is
source-incompatible for Rust consumers (struct literals / exhaustive
matches), so this is a major Rust Service API version bump even though the
HTTP wire compatibility stays strictly additive (optional query params on
`DELETE /friend-connections`; GET untouched). All workspace consumers use
path dependencies and rebuild together; exhaustive matches on
`FriendConnectNotificationKind` must cover the new variant. The
compatibility promise is HTTP-level only. There is no Plugin API, route,
configuration, database schema, or migration change.

## Distributed output reads

`port::dist_output` owns the pure `DistOutputAdapterPort`, Worker-side
`DistTaskOutputReaderPort` and transient formatted event envelopes. These use
neutral model/JSON types and import no A2A DTOs. TaskFeed persistence continues
to use neutral display snapshots and artifact operations. The Gateway core and
application expose the facade's formatted results to delivery adapters, which
retain their protocol envelopes. Centralized harnesses cover both output ports;
the A2A adapter and Worker facade call those harnesses from conformance tests.

## Managed admission target failures

`DeliveryAdmissionRejection::TargetUnavailable` records a recipient's failed
delivery-target resolution as an unsent terminal Failed row alongside valid
siblings. The existing `DeliveryStatusView.admission_error` exposes the fixed
`delivery_target_unavailable` code, never arbitrary resolver text. Group message
and reply preparation share this behavior; stores retain atomic admission and
idempotency, including when every recipient fails. Persistence errors remain
request errors. The Rust enum gains one variant (exhaustive consumers must
handle it); workspace path consumers rebuild together. Existing stored rows
remain readable, and no schema, Plugin API or endpoint change is needed. See
the [admission contract](src/port/repo/message_delivery.rs) and
[message-flow boundary](../../services/bcs-message-flow/CONTEXT.md#queued-group-target-failure-isolation).

## Version 7.1.0: Connector core contract

Add `core::dist_connector::DistConnectorCoreService`, the pure rules of one
downstream call: what a holder does first in each dispatch phase, stable request
and key-event identities, how an unknown send is resolved from declared
capabilities, and how a remote event becomes a session input. It is additive:
no existing trait, type, endpoint or stored record changes; the Worker relies on
the reporting rules in the module documentation. The
[change record](../../../specs/2026-11-17-connector-runtime/spec.md) holds the
plan and validation.

## Distributed Gateway/Worker integration amendment

TaskAdmissionCoreService consumes a stable caller command; Gateway no longer
supplies initial TaskSnapshot or output policy/version. Worker admission uses
InboxProducerPort::lookup to retrieve scoped canonical content, checks caller
intent, and confirms/repairs that original through admit, including first-request
races. Lookup is not success proof. Accepted/Duplicate remain provider details;
CoreAdmission exposes one successful receipt. This supersedes the original
Accepted-only assumption documented below for this opt-in Worker composition.

DistOutputAdapterPort formats neutral snapshots and stable artifact operations.
DistTaskOutputReaderPort exposes converted views/events. WorkerOutputReader resolves
content and invokes an injected formatter; Gateway forwards output with its A2A
envelope. No A2A types enter the Worker or storage model. Byte quotas for units,
cumulative output and complete snapshots are removed; physical frames remain.

Propagation: Gateway app/core, Worker admission/output, Inbox/TaskFeed, harnesses
and explicit Singlebox test assembly rebuild together. These unpublished metadata
shapes require a fresh distributed namespace; automatic prototype migration is not
provided. Existing non-distributed A2A registration and endpoints are unchanged.

## Version 7.0.0: One admission success and Gateway waiting

Breaking for the unpublished distributed declarations only; no existing
runtime, wire endpoint or stored record changes.

- The original Gateway-only design collapsed provider admission outcomes. The
  integrated Worker provider retains `Accepted` and `Duplicate`; both map to the
  same `CoreAdmission` receipt, with no difference in HTTP success behavior.
- `GatewayError::NotCancelable` reports a cancel of a finished task.
- `DistGatewayService::wait_task` (`WaitTask`, `WaitUntil`) waits until a task
  needs input or is finished and the stored view covers that event, and
  returns the current view at its timeout. Blocking send and cancel use it.

- A session or task is reached only through the group it was created for.
  `get_task` takes the addressed group, and `SubscribeTask`, `WaitTask` and
  `CancelTask` carry it. Another group is answered as NotFound.
  `DistGatewayCoreService::session_target` reads the frozen target.

Consumers implementing `DistGatewayService`, `TaskAdmissionCoreService` or the
formatted output ports rebuild together with the explicit Worker composition.

## Version 6.1.0: Distributed coordination contracts

The phase-one refinement adds the pure
[`OutputProjectionCoreService`](src/core/dist_projection.rs), stable artifact
operations and frozen internal physical output profiles. Candidate projection
counts diagnostic usage only for newly committed output; read-side folding applies
the same transform and structural checks without charging again. No output-body
byte quota applies in this phase. The implementation is
[bcs-dist-projection](../../services/bcs-dist-projection/README.md).
Checkpoint Runner state is optional and bound to one task; finalization retains
the frozen archive record and terminal publication progress independently of it.
These unpublished v1 declarations require a fresh phase-one namespace and rebuild
of workspace consumers; no legacy records are migrated or HTTP endpoints changed.

Add opt-in Gateway, Worker and Connector service/port declarations plus
`bcs-dist-model` shared data. No existing trait method, wire endpoint, runtime
registration or stored record changes. All workspace path consumers rebuild;
the additive Service API version is 6.1.0.

The [distributed contract](src/port/repo/distributed/README.md) owns admission,
atomic checkpoint/effect replay, scheduling, consistent task recovery and
dispatch ownership semantics. State and queue adapters remain replaceable.
The [change record](../../../specs/2026-11-15-distributed-contracts/spec.md) links
ordered implementation tasks and actual validation. The public
[Inbox provider](../../services/bcs-dist-store/src/inbox/README.md) implements
scoped canonical admission, consumption and independent repair/discovery.
`AdmitRequest.scope` binds trusted scope; `FeedBatch.failures` requires Worker
watch recovery. `AdmissionControlPort` exposes gate/cut obligations, while
terminal/archive confirmation and authorized resume remain runtime duties.
Complete runtime assembly and provider acceptance remain separate.

`SessionStorePort::get_spec` owns frozen-session specification reads, even before
the first checkpoint. Inbox producer/consumer ports and the stateful shard feed
remain separate. Initial spec/task creation remains inside reliable admission;
the read-method move adds no trait, storage layout or required database call.

Distributed ownership uses `ShardOwner` for the shard-assigned identity and
`SessionOwnership` for the processing identity obtained by sealing a specific session.
Shard claims compare `expected_epoch`; business commits compare
`expected_commit_seq` together with the sealed owner. Owner/checkpoint records,
commit receipts and recovery responses expose no independent revision. Recovery
metadata has an idempotent control-write path that preserves business state and
outbox; dispatch recheck revisions and inbox scheduling tokens remain separate.
`ShardClaim`, `MembershipLease` and `SessionOwnership` contain identities, not authority
strings; providers still validate current claims and exact unexpired registrations.
Old incarnations cannot renew or drain a replacement, and a lost lease cannot
be revived by renew. Session commits validate sid-to-shard membership and the
exact sealed node/incarnation/epoch atomically with the sequence check/write;
caller-supplied identities alone grant no rights. Commit proofs remain.
These refine the unpublished 6.1.0 distributed declarations only; no existing
runtime or deployed persistence format changes.

## Version 5.1.0: Group Card snapshots

`GroupCoreService` and `GroupRepoPort` add `read_card_snapshot`, returning
`GroupCardSnapshot` with current Group publication metadata and an optional
stored template from one consistent read. Defaults fail explicitly, preserving
source compatibility for existing implementations without silently treating
unsupported reads as deletion. SQL and Memory implement the contract; GroupCore
forwards it, and Fuse V2 consumes it instead of building Cards from `Group`.
All workspace consumers rebuild together; no HTTP or Plugin API changes apply.

The store projects template names from label/ID and both Card/skill descriptions
from context (empty when unset), preserving interfaces and opaque extensions.
Legacy stored display fields are refreshed only in the read result until a
normal upsert/name/context write persists them. Missing templates remain missing,
and query/decode failures propagate. Shared Memory/SQLite conformance and catalog
integration cover the boundary. No schema migration or startup backfill is added.
See [Group template ownership](../../../docs/bcsfuse-catalog.md#group-template-ownership).

## Version 4.0.0: Provider initial authority

`OwnershipInitialization` adds required `initial_manager_user_ids`; existing Rust
constructors must supply it (empty for Human-token registrations). Provider Core
and the Bot Provider repo add separate fail-closed atomic multi-user admission
methods. Fresh ordinary identity/binding/authority commits together; initialized
replays preserve changes, and existing uninitialized multi-user targets conflict.
Empty snapshots preserve the legacy path. Workspace consumers rebuild together;
HTTP fields and Plugin APIs are unchanged. Shared registration/rollback tests
cover Memory and SQLite, with native MySQL migration-chain conformance.

## Version 5.0.0: Candidate viewer perspective and bound friend set

`BotCandidateReadQuery` adds required `viewer_kind: ActorKind`, and
`BotSearchCandidateQuery` adds `viewer_kind: Option<ActorKind>` plus
`name_only: bool`. Existing external struct literals must supply the new
fields, so this is a major Rust Service API version change even though no JSON
wire field changes. All workspace consumers use path dependencies and rebuild
together; there is no Plugin API or database migration change.

A Human viewer filters candidates on the target's `user_visibility`, while a
Bot viewer filters on the Bot-facing `visibility`. Collaboration adds the
approved friend set to that same dimension. The store applies the filter
before COUNT and before `offset`/`limit`, so `total` is the post-filter
pre-pagination value. The V1 candidate list and V1 candidate search now pass
the authorized perspective `acting.kind`, so a Human viewer filters on
`user_visibility` and a Bot viewer on `visibility`, with the approved
Connect/edge friend set. The legacy control-plane search keeps `viewer_kind:
None` and `name_only: false` (Bot-oriented filtering and the broader
name/summary/Bot-ID search), while the store's `Some(..)` viewer and
`name_only: true` (name-only matching for the V1 name fallback) are consumed by
the authorized Core search entry wired at the composition root.

Candidate stores bind the sorted, de-duplicated friend IDs as one JSON array
expanded with SQLite `json_each` or MySQL `JSON_TABLE`; page and COUNT share
the same CTE, conditions and bindings. This removes the per-friend
`UNION ALL` statement chain (which failed at 501 friends on SQLite) without
claiming constant set-construction or scan cost.

Measured SQLite shape evidence over 0, 100, 500, 501 and 1,000 friends:
1,000 friend IDs serialize to about 30,001 bytes of JSON; the candidate page
SQL is about 811–826 bytes and its COUNT about 357–372 bytes depending on the
viewer/purpose branch; the page statement binds 6 parameters (one friend JSON
array plus the fixed filters and page bounds), and COUNT binds the same shared
4 conditions. Each candidate query remains
exactly two statements (page + COUNT) and contains no per-friend `UNION ALL`
chain; the friend-set binding count does not grow with the set size.

The control-plane Core contract also exposes `search_candidate_records`, a
Provider-hydration-free search path for authorization. The production
`BotControlPlaneCore` delegates it directly to the repository's candidate
record query; authorized candidate search must use it for visibility/edge
filtering and hydrate Provider metadata only for the final displayed IDs.
The existing `search_candidates` path remains the hydrated projection for
callers that need Provider information.

The same 5.0.0 change adds the authorized shared-search contract.
`BotCandidateSearchCoreService::search_authorized_candidates` takes
`AuthorizedCandidateSearchQuery` (query text, acting actor, env, `ActorKind`
viewer, purpose visibility, approved `friend_ids`, display limit) and returns
`ServiceResult<BotCandidateSearchCoreResult>`. Its default explicitly fails, so
test doubles and legacy implementations keep compiling while an unwired
composition never returns an unauthorized success. `WorkerRecommendCommand`
gains the required `WorkerRecommendationScope` (`LegacyDefault` /
`AllVisibilities`), making the provider recall range an explicit choice at every
construction site. Recall scope is not authorization: the production Core
re-checks the bounded provider recall against the control plane before
hydration. This contract adds no JSON wire field of its own, no Plugin API
change, and no database migration; the same 5.0.0 delivery also adds the
BCSFuse request `filters` field in `bcs-fuse-client` to carry that recall
scope.

## Version 6.0.0: Candidate current-owner display projection

`BotCandidate` adds `owner_user_id: Option<String>`. Existing Rust struct literals
must supply the new field, and `BotAuthorityRepoPort`, `BotAuthorityCoreService`,
and `BotAuthorityPort` add required `ownerships_for` methods without defaults.
External constructors and trait implementors must therefore migrate together;
this is a major Rust Service API version change. Workspace consumers use path
dependencies and rebuild together.

The HTTP JSON field is optional and omitted when no owner projects, so existing
clients can ignore it. Owner display metadata comes from the current authority
owner edge rather than the historical `created_by` column. There is no Plugin
API, route, configuration, database schema, or migration change.

## Version 3.0.0: Bot response avatars

`PhysicalBot` and `HumanBot` add `avatar_url: Option<String>`. Existing Rust
struct literals must supply this field, requiring a major Service API version
change. Workspace consumers rebuild together; external constructors should use
`None` for an unset avatar and for Humans. JSON responses always include the
nullable key, while serde still accepts older payloads without it. All V1 Bot
projections share this shape, including mine, get, query, update and candidates.
The application reuses `BotRegistryCoreService::avatar_urls`; no Plugin API,
storage schema, HTTP route version, or configuration changes are needed.

## Version 2.0.0: avatar source compatibility

The avatar extension adds fields to public Rust structs, including
`AdminBotOnboardCommand`, `RegisterProviderBotCommand`, `Actor`, `Participant`,
`SessionParticipant` and Group/Session summaries. Existing external struct
literals must supply the new fields, so this is a major Rust API version change
even though the JSON fields are additive and serde accepts their omission.
Consumers should use `AvatarChange::Keep` for omitted write intent, `None` for
unknown display avatars, and construct the new participant summary vectors.
All workspace consumers use path dependencies and rebuild together. HTTP clients
retain the existing v1 routes, and no additional database migration is required.

`A2aBotManagementService::register_provider_bot` orchestrates Provider-admin
Card-aware creation using the existing Provider command/response. Its
`A2aProviderRegistrationCoreService` dependency owns reauthorization and the
atomic Bot/ownership/Card transaction through the existing repository port.
SDK/HTTP types do not enter Core. The management credential authenticates the
real Provider audit actor; owners are delegated Bot ownership, not a claimed
Human caller. A2A duplicate creation conflicts and never returns old credentials.

`RunBudgetService` is the application boundary for execution/wait budgets.
Initialization delegates pure policy; update_deadline orchestrates policy,
managed delivery and guarded Run-context deadline persistence. Its protocol-free
RunBudgetTarget/RunBudgetUpdate carry canonical scope and expected deadline.
The caller persists its protocol correlation before publishing a wait or sending
a continuation. A failure is not a rollback or terminal; callers fail closed.
The budget Core contract is consumed by application implementations and
composition/tests, not outbound wire adapters through a facade re-export.

`ManagedMessageDeliveryService::mark_run_transport_unknown` accepts only an
already-issued canonical Send and its exact Bot/Group/Session scope. It retains
the occupied slot and existing cancellation intent, is idempotent for uncertain
or terminal work, rejects aliases/unsent work, and propagates persistence errors.
Only a later trusted terminal or explicit operator resolution may release it.
The shared managed-deadline harness covers Memory and SQLite implementations.

`BotRegistryCoreService::resolve_abort_target` is cancellation-only. BotCore
retains current Bot/Provider affiliation, enabled downlink/binding and credential
checks. Failed refresh preserves the last successful snapshot for both new sends
and cancellation, subject to current deployment policy. The adapter still proves exact frozen
Task/context from the trusted Run; this method grants neither new send authority
nor a wider cancel scope. Default implementations delegate ordinary resolution
for backward compatibility. Queued and active-scope abort paths use the new
method. No HTTP/WS or persistence-plugin API changes are introduced.

Run budgeting adds the transport-independent `RunBudgetCoreService` policy and
typed executing/waiting state. ManagedMessageDeliveryService's canonical
`reschedule_run_deadline` and BotRunContextPort's expected-deadline
`reschedule_deadline` are separate contracts: neither revives expired/terminal
work, changes attempt/owner, or creates output producers. Unsupported defaults
fail closed. The orchestrator must treat partial cross-store failure as failed
budget publication and cancel before exposing input cards. Shared Core,
application and port conformance harnesses cover Memory/SQLite/Redis-backed
implementations. No HTTP/WS or storage-plugin contract/schema change is added.

A2A delivery targets carry typed extension declarations including `required`
and full `params`, rather than URI strings alone. Core projects declarations;
the outbound adapter owns draft/profile negotiation. This source-level contract
change requires rebuilding consumers; frozen Run records retain selected URIs.

Operation-boundary delivery admission (bot-authority spec §8.2 — 已准入输出不追溯):
`DeliveryAdmissionService::resolve_recipient_views` resolves each candidate
connection's delivery view ONCE per accepted operation per scope (one shared
snapshot batch, never per frame). `OutputAdmissionPort` installs the result as
read-only in-process permits at business-accept time; producers stamp trusted
metadata (`FrontendDeliveryCommand.operation_id` / `run_id` / `terminal`) and
the adapter checks frames against frozen permits at the enqueue boundary.
Mid-operation revocation never interrupts admitted output; new operations,
subscriptions and reconnects re-admit against current facts. Frames with no
operation tag are independent resource events authorized per publish against
current facts; their read failures skip fail-closed and never cancel streams.
Terminal frames are typed: after accept the producer registers the operation's
COMPLETE Send-run set (`register_operation_runs`) BEFORE the durable commit —
a terminal closes only its own stream, and the operation turns Draining when
EVERY registered stream is terminal (Run terminal ≠ operation complete);
producer visibility facts are frozen from the admission-time Group/Session
snapshot before the first callback, and managed deliveries pre-assign their
canonical run ids (`DeliveryAdmissionTarget.run_id`) so bindings, facts and
the full managed ∪ direct stream set exist before the commit — a queue
worker never runs an unbound admitted row, and a caller cancelled AT the
commit boundary changes nothing. Accepted operations are reclaimed only by
explicit end-states, never by age: stream terminals, recipient loss, or
`release_operation_runs`. Releases are exact: commit-side failure, duplicates
and admission-time rejections release only their fresh identities, a
`delivered=false` explicit rejection releases only that run, a transport Err
(uncertain) releases nothing, and an aborted send releases only runs that
never started — already-delivered siblings keep their binding until their
own terminal. A terminal that cannot enqueue within the bounded backpressure
budget retires the saturated connection (observable transport failure),
leaving no silent final-less stream.

Bot-view delivery admission consumes the existing batched `BotAuthorityPort::roles_for`
contract (one result per input in order), including fail-closed length/error checks.
SQL implementations read actual identity pairs in bounded chunks, never scalar
`can_manage` per viewer. Accepted Run aliases enter MessageFlow under their
canonical output identity after authenticated Bot/scope validation; no transport
or database details enter that contract.

MessageFlowService::publish_state_machine_result accepts the original one-shot
result command. Success acknowledges durable Group admission for managed targets
and synchronous acceptance for legacy targets, never Bot completion. Publication
must reject conflicting facts, empty admission and rejected/failed targets.
Stable history identity does not promise idempotent legacy network delivery.

## Provides

ProviderManagementService and ProviderCoreService expose public slug discovery
as `Option<ProviderBasicInfo>`, excluding complete config and credentials.
Slug-aware core mutation methods preserve legacy callers, while ProviderRepoPort
owns environment uniqueness and atomic slug/name/config updates. Existing
Provider admin/owner authorization remains on mutations.

- Internal `BotSelfService` authenticates Agent identity tokens through `AgentIdentityPort`
  before `BotRegistryCoreService::find_agent_registration`. The identity port
  exposes only verified `agent_code` and closed credential-free errors. The
  repository lookup is authoritative, environment-scoped, read-only and fallible;
  ambiguous mappings conflict, and only absence means unregistered. The shared
  `AgentBotRegistration` projection never contains credentials. The centralized
  `contract::bot_self` harness and HTTP/application/SQLite conformance entries
  cover consumers; deployment-owned SDK verification remains outside this tree.

MessageFlowService exposes a Human-scoped latest-queued cancellation command for
IM adapters. It selects only the caller's newest canonical IM source in the
requested Session and cancels only still-unsent Send deliveries; active work
remains the separate scoped `chat.abort` contract.

BotDeliveryResult distinguishes a complete downstream rejection
(`delivered=false`) from an uncertain transport error (`Err`). A rejection is
terminal and is never retryable by itself; safe retry still requires the
explicit DeliveryNotSent contract. HTTP Provider non-success responses and
decoded `ok=false` acknowledgements use the rejection result, while missing or
incomplete responses remain errors for Unknown handling.

TaskDispatchOutcome/TaskMessageOutcome may return `queued`: the canonical source
and target delivery have committed, but no Bot delivery result exists yet.
Managed tasks require an explicit canonical running Session. Task completion
includes durable queued/uncertain task work; an active Manager result may complete
its own Session, while other queued return legs still block closure. Worker final,
error and abort settle the assignment and admit a separate Manager result together.
No new Plugin API or database schema is required. Task lifecycle event projections
are not part of this atomic guarantee; no durable notification outbox is added.

SystemMessageQueueService atomically admits one producer event before any direct
delivery; admitted recipients expose delivery_id separately from delivered.
Group/Session initialization can return queued instead of running. The managed
and repository admit_batch contracts commit one Session's canonical sources and
targets together. Required initialization survives ordinary count/TTL limits,
and a scoped non-expired context lookup authorizes a carrier after policy disable.
Consumers are the System dispatcher, session/group launch and shared queue runtime;
Memory/SQLite conformance covers persistence, and queued System tests cover the
dispatcher-to-Send boundary without native inject.

- Terminal Run cleanup has an independent bounded Run-ID page. Each write
  rechecks terminal state, retires unfinished dispatch/Chat work and clears
  Node phase/lease without deleting payloads, outcomes or fencing tokens.
  Partial writes are resumable; cleanup performs no external IO.
- HumanInput recovery reuses saved request text/target/deadline. The Channel
  repository CAS from NotificationPending to Notifying grants one external
  invocation; Notifying, including legacy zero-attempt rows, is never resent.
  Runtime supplies a read-only Run/Session activation/node/deadline preflight;
  this is not a cross-Store transaction or an external exactly-once guarantee.
  Existing requests return covered execution node IDs so the active-Run
  scanner only reconstructs missing ready events from the immutable snapshot.

- Missing startup facts have a non-renewable 90-second preparation grace from
  saved Run creation. An active creator is protected during that interval;
  expiry permits conditional revocation, not a claim that its process died.
  The Run failure CAS and typed startup-failure fact share a small transaction
  only on this failure path. Restored facts or a terminal Run make stale CAS
  fail. Snapshot-less Session completion requires that matching typed fact and
  original activation; it neither recompiles a definition nor fabricates IM.
  Missing Bot dispatch payloads use the saved Node timeout/retry policy, or
  saved start + 90 seconds and FailRun when timeout is disabled (legacy absent
  start uses Run creation). The Node CAS rechecks absent payload, attempt and
  no artifact or Provider run ID; it never resends that attempt. A saved Provider
  run ID is positive acceptance evidence even without a checkpoint, so it keeps
  waiting under the original Node timeout policy. Legacy/mixed writers still require
  pre-FO drain. No normal-path writes, migration, new worker or cross-Store
  transaction is added.

- Terminal IM checkpoints freeze the original Run/Session activation, destination
  set, rendered text and deadline before Session completion. Per-recipient
  progress and a cleanup marker use short owner/token leases and JSON CAS;
  every send and acknowledgement requires the same Completed Service activation.
  Preflight is read-only and may retry while unsent; Sending/unknown is never
  resent because Channel delivery has no uniform idempotency guarantee. Partial
  delivery remains explicit and does not alter the terminal Run outcome. A
  separate bounded checkpoint page also covers already completed Sessions.
  Memory/SQLite/MySQL share repository contracts; Channel ports separate pure
  preparation, preflight, external delivery and existing terminal cleanup.

- Chat result publication checkpoints freeze the original command, timestamp and
  deadline in the existing delivery table. Only Pending may claim and start IO;
  owner/token/expiry and active-Run fencing protect acknowledgements. Delivered
  resumes Run completion without sending again; Failed resumes original failure.
  Delivering is never replayed: history deduplication does not cover message-flow
  Bot routing. Uncertainty fails at the original deadline and may have produced a
  visible result. Persistence errors propagate. Memory, SQLite and MySQL share
  conformance tests; the active-Run scanner uses the same foreground path. No new
  public state, migration, whole-workflow transaction or worker is introduced.

- `StateMachineLoopInstrumentationHook` observes committed entry/result transitions
  and typed v2 compiler rejection through closed metric enums. It cannot receive
  Run/Node/Bot IDs, raw outcomes or artifact payloads. The synchronous hook must
  not block or fail execution. Completed-node replay does not recount; a crash
  after commit can lose an observation. Runtime emits signals, bootstrap selects
  the Prometheus implementation, and test-support provides noop/conformance
  consumers. Existing HTTP/Event contracts and persistence are unchanged.

- State Machine Run views expose an optional `node_execution_metadata` map
  covering every Loop body execution node in start/get/rerun responses. Node
  queries and graph nodes use the same `execution` object; graph result edges
  preserve their real outcome and carry the saved `loop_route`. Graph definitions
  retain authoring graph_mode and add execution_graph_mode and
  execution_plan_compiler_version.
  Runtime reads the validated immutable plan, without parsing IDs, recompiling
  v2 authoring or consulting current limits. Read-only queries are independent
  of the execution switch. V1 omits these fields; legacy Run/Node rows without
  snapshots retain their existing raw read path. Present v2 snapshots with a
  missing, corrupt or unsupported plan fail instead of returning partial metadata.
  Compiler v2 nested leaves carry a nonempty outer-to-inner `loop_path`; the
  legacy loop fields continue to identify its nearest frame. Pending HumanInput,
  HumanInputReady and frozen State Machine history metadata reuse that same
  execution object. Compiler v1 payloads omit `loop_path` byte-for-byte.
  Both HTTP adapters, public Session creation, OpenAPI and panel DTOs preserve
  the projection. Graph node `outcome` is the saved actual outcome; consumers
  compare it with edge.outcome instead of inferring selection from target state.

- Public Node started/completed/retry_scheduled Events carry the same optional
  execution object from the saved plan. Existing Event CAS/transactions remain
  unchanged. Eventing full and metadata_only projections preserve this metadata.
  V2 Completed-node output history saves metadata.state_machine.execution with
  a stable message key before successor progression. Write failures propagate;
  the existing active-Run scanner can repeat the local history write. Bot output
  stays FullOnly, Human output is directed to its saved responder. History batch
  reads return the stored metadata verbatim; legacy v1/pre-persistence output
  retains the snapshot projection. This is not Chat final-result publication
  or terminal-Run cleanup, which remain separate FO work.

- Bot dispatch checkpoints freeze the rendered request, delivery identity, target
  reference and original deadline before external IO. URLs, credentials and
  forwarding headers are excluded. Normal dispatch and recovery share a short
  owner/token lease and a durable Pending-to-Delivering send marker. Only Pending
  requests may be sent; Delivering is never replayed without a transport guarantee.
  ACK and ambiguous-dispatch expiry fence the active Node/attempt and checkpoint
  together in a small local transaction. Rejected delivery preserves the existing
  fatal policy; expiry saves the original retry/fail_run decision. If Node timeout
  is disabled, the saved Provider deadline bounds ambiguity only. Missing payloads
  converge only at the saved timeout/preparation deadline, without rebuilding
  today's request or inferring an unsent state.

- Opening checkpoints save immutable rendered text/component and Run identity
  before startup. Pending/Running recovery persists that original history and
  marks its barrier before dispatching unstarted initial nodes. A fixed message
  primary key and a checkpoint CAS suffice for this local write; there is no
  external-delivery lease or frontend acknowledgement. Missing startup facts
  wait for the saved preparation grace, then fail through a conditional Run
  update and typed failure fact, without rerendering today's Group.

- Judge input persistence records an explicit Node judging phase and immutable
  artifact/responder. Normal Bot/Human responses and recovery share a short Node
  lease. FinishJudge fences active Run, Running Node, attempt, owner, monotonic
  token and lease deadline, then commits terminal state, saved failure action,
  existing Judge audit and optional public completion Event in one local
  transaction. Memory/MySQL/SQLite implement the same repo contract. Legacy
  artifact-only rows are not claimable; delivery correlation never uses this
  lease token. Completed Judges are not called again; a remote result lost before
  local commit may be reevaluated with the same saved input and attempt.

- Experimental completed-node progression recovery returns bounded cursor pages
  with explicit per-Run failures. The Run repository separately pages Pending
  and Running rows by exclusive run_id under environment/status filters; the
  runtime merges them under one bounded cursor. Memory and SQL share
  pagination and Pending/Ready/RetryScheduled skip-CAS conformance tests.
  Recovery requires immutable snapshots, retains uncertain Running attempts,
  and resumes Chat finalization from immutable publication facts. It does not
  infer creator death from absent payloads: bounded preparation expiry and
  repository conditions decide whether missing-fact convergence may commit.
  Terminal IM uses its own checkpoint recovery page, independent of active Runs.
  Already committed RetryScheduled attempts use
  their saved identity; no extra attempt is created by progression itself.

- Branch skipping uses scalar node-ID/status reads and atomic `skip_nodes` CAS
  batches of at most 200 distinct IDs. Every requested node must still be
  Pending/Ready/RetryScheduled in the active environment/Running Run; otherwise
  the entire batch rolls back and returns false. Runtime preserves shared joins,
  traverses already-Skipped ancestors, refreshes after a foreground race at most
  three times, and surfaces persistent contention/errors for scanner backoff.
  Recovery also batches skips rather than reading Run status per node. A
  single-row guarded UPDATE needs no explicit transaction. Memory, SQLite and
  real MySQL Text/Prepared use the same contract; no schema/Plugin API changes.

- Failed-attempt recovery uses a repo-only `StateMachineFailureAction` saved
  alongside Failed/error/completed_at by one Running-attempt CAS. Retry scheduling
  clears this action; a saved FailRun cannot be retried. Missing/unknown legacy
  decisions fail closed, without guessing from error text or current configuration.
  Memory and SQL share failure/retry/eventful conformance tests. SQL eventful CAS
  races may surface the existing Conflict error and are retried by a later scan.

- A separate terminal-Run recovery page scans Running ServiceInvocation Sessions
  by exclusive Session id, then completes only the Run's saved activation from
  its immutable snapshot and persisted terminal result. Session application and
  repository contracts provide an activation CAS; Memory/SQL implementations
  and the runtime-cleanup decorator must preserve it. Normal State Machine
  completion, failure, and cancellation use the same CAS, propagate write errors,
  and return the completed activation snapshot. Missing
  activation metadata is never inferred from the current Session. Completed/Failed
  Run recovery prepares the immutable terminal IM intent before completing the
  Session, then shares the foreground delivery path. Chat publication uses its
  separate checkpoint; no HTTP endpoint or new callback payload is introduced.

- Pending HumanInput views and HumanInputReadyEvent optionally carry the shared
  LoopContext. A Loop entry includes all four fields, with explicit null only
  for the first iteration's previous_result; ordinary nodes omit the context.
  Channel direct-assignee notifications show the complete prior result in a
  separate section. Shared-group notifications keep iteration information and
  point to Workbench without exposing private output/outcome/result identities.
  The structured context is never redacted into a false first-iteration null.
  Rendered text is saved in the existing HumanInputRequest before delivery;
  replay and queue activation use the original text/destination/deadline.
  Replayed Active/terminal requests do not send again. Notifying replay keeps
  the original interaction stream key; provider retry/exhaustion semantics stay
  unchanged. Queue activation propagates persistence errors instead of treating
  them as delivery failures. This does not add a recovery scanner or guarantee
  exactly-once external delivery across ambiguous multi-instance failures.

- State Machine snapshots return authoring, resolved bindings and an optional
  complete execution-plan envelope. Saving all snapshot fields is one immutable
  write; rerun copies the same envelope in its existing creation transaction.
  V1 omits the envelope; v2 requires plan, hash and compiler version together.

- Definition validation preview optionally projects a compiled acyclic graph
  with shared node execution metadata and result-edge loop routes, preserving
  the authoring graph mode. V2 preview reports VALIDATION_ONLY_FEATURE when
  the runtime's execution capability is disabled. Explicit deployment opt-in
  enables both validation and persisted-plan execution; v1 omits the added fields.

- Preview and Run graph optionally expose a `loops` map of StateMachineLoopGraphView.
  These logical descriptors come from validated authoring / immutable Run snapshots.
  Existing flattened nodes/edges remain unchanged; body logical IDs map to opaque
  execution IDs via execution metadata. No new persisted state or execution node kind.
  Consumers: both HTTP adapters, OpenAPI contracts, frontend preview and BCS panel.

- Preview/Run edges optionally expose `display_name`; Loop descriptors optionally
  expose `continue_display_name`. Names come from validated authoring or immutable
  snapshots, never replace actual outcomes, and do not select routes. Missing fields
  remain omitted for existing definitions/plans. Authoring transition names cover
  ordinary/body/break/exhausted edges; Loop continuation names cover the return edge.
  Both HTTP adapters, OpenAPI, frontend preview, panel and Skill preserve this contract.

- Run graph nodes optionally expose `assignee_display_name`, resolved from the
  saved definition's participant display name for a BotBinding assignee. Missing
  or blank names are omitted; consumers fall back to the binding ID. RuntimeActor
  assignments do not acquire participant names. Both HTTP adapters and the panel
  preserve this additive display field; execution bindings and snapshots are unchanged.

DeliveryAdmissionTarget carries a typed per-recipient rejection, committed as an
unsent Failed delivery without aborting other recipients. DeliveryStatusView
adds optional fixed admission_error codes, never arbitrary transport error text.

- `CoordinationIntentPort` with authenticated consumer identity and immutable execution receipts.

MessageRepoPort adds scoped run_chat_segments reconstruction with fail-closed
defaults. AdmitMessageDeliveries accepts an optional visible display companion
for internal run_reply admission; its message/event commit with summary, targets,
and lifecycle CAS. Public history excludes internal summaries before pagination;
canonical ID reads remain unfiltered. Memory/SQL implementations and caller/test
construction propagate this internal contract change together.

Failed Group terminals admit a primary chat_error string projection and an
optional preceding chat display companion, atomically with Failed lifecycle CAS.
The error has no delivery targets or message.created event and never enters
run_reply reconstruction. Bot history filters the projection before conversion.

MessageRepoPort also provides append_message_with_id for a caller-owned stable
logical message id. Memory and SQL return one stored message and one sequence
under concurrent replay; callers must verify original content and identity.
SQL relies on the existing message primary key and rolls back the duplicate
insert's sequence allocation. The old client_msg_id lookup alone is not a
concurrent uniqueness guarantee. Memory/SQLite/MySQL Text and Prepared contracts
cover this path; custom implementations default to an explicit storage error.

Control work_batch ignores the legacy ID cursor and reserves per-action shares
under one total limit; timeout classes use deadline order. This internal contract
change propagates to the runtime and both SQL/Memory repositories, with shared
conformance coverage. Recovery cursor semantics and external wire APIs are unchanged.

Managed/repository bounded_contexts returns a bounded newest-first metadata
page and complete bound count. Persisted Send selections and Inject's additive
discarded_context terminal propagate to queue preparation, storage, status
consumers and the fixed-column monitoring hook without changing Bot wire APIs.

Managed delivery query contracts distinguish scalar scheduling candidates,
complete active counts, scoped lifecycle reads and queue statistics. The
DeliveryInstrumentation hook observes fixed-name operations and post-commit
events without prescribing a metrics implementation or exposing payload labels.

MessageFlowService exposes Human-only environment-wide delivery-policy read/replace operations; policy values use the leaf bcs-config-api contract, and the delivery repository owns durable version CAS. Application validation rejects non-Human callers independently of HTTP.

- Application, core, and port trait contracts for BCS.
- Group human-mention notify mode is part of the Group patch contract.
  Normal creation also carries the concrete `HumanMentionNotifyMode` through
  `CreateCollaborationGroup` and `GroupCreateCommand`. Both HTTP adapters default
  omitted values to `all` and reject explicit null or unknown values. Management
  sets it before the first Group upsert, including inline provisioning and
  creation without an initial Session; no follow-up patch or extra write is
  needed. DM creation/reuse contracts and notification routing are unchanged.
  Both HTTP adapters translate the wire field into
  `application::v1::GroupPatch::human_mention_notify_mode` (`null` and unknown
  values are rejected at the adapter boundary); the V1 Group application copies
  `Some(mode)` into the working Group and the typed
  `GroupMutableFieldsPatch`, and `GroupCoreService` change detection treats an
  equal stored value as a no-op (no version increment, no Event) while a real
  change is persisted through `PatchMutableFields` — persistence failures
  propagate as errors. The four V1 response shapes (`NormalGroupSummary`,
  `DirectMessageGroupSummary`, `CollaborationGroupDetail`,
  `DirectMessageGroupDetail`) and the legacy `GroupDetailResult` /
  `GroupListEntry` carry the non-optional effective mode read from the
  persisted Group; projections perform uncached reads of the stored value and
  never read Session state for it. The outbound notify consumer
  (message-flow) reads the mode per candidate notification via the fail-closed
  `GroupCoreService::read_human_notify_policy` port.
- `GroupCreateCommand` requires an explicit `create_initial_session` boolean.
  Existing callers use true; false supports non-provisional normal groups, including StateMachine,
  creation without initial Session writes or bootstrap delivery. It is not a
  persistent prohibition on subsequent Session creation.
- Shared contract-level DTOs, error types, and service container types.
- Default `Noop*` implementations used to keep contract boundaries explicit in tests and local wiring.
- Current-session state-machine permission/start contracts and the outbound
  result-publisher port used to return a completed one-shot result to chat.
- V1 `AuthenticatedCaller` contract types that preserve User, Bot, App, and
  AccessKey context without retaining transport metadata or credentials.
- Session-scoped Workbench connection-token use cases, exact-session connect
  reauthorization contracts, and the outbound token signing/verification port.
- Channel conversation mapping lookup by BCS session id, with optional channel-type filtering.
- An optional `ChannelSenderIdentity` on Human WebSend commands. The Channel
  service may populate it only for an opted-in Bot binding after commands and
  HumanInput replies have been consumed; other application entry points leave
  it absent.
- Transport-neutral Session launch commands that receive adapter-normalized
  Human or Bot identity while keeping credential parsing and protocol response
  projection outside the application boundary.
- The state-machine run repository contract includes an atomic
  `create_run_if_session_idle` operation for one-shot session launch
  serialization; production stores must override its compatibility default
  with backend-level locking.

## Consumes

- `bcs-protocol` types only where protocol reuse is intentional at the contract boundary.
- Async trait, serialization, logging, error, and transport-neutral time types.

## Allowed dependencies

- `bcs-protocol` wire contract crate, currently located at `service-api/bcs-protocol`
- Contract-only support crates such as `async-trait`, `serde`, `time`, `tokio`, and `thiserror`

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/*`
- `services/*`
- `plugin-api/*` and `plugins/*`
- `external-clients/*`

## Configuration

- This crate does not read env or runtime config directly.
- Any policy or config knobs must arrive as typed inputs from bootstrap or owning services.

## Runtime ownership

The crate owns contract semantics and fail-closed default behavior. Its V1
authenticated identity types own no JWT, HTTP, Gateway signing, credential, or
Actor-selection semantics, and the crate does not own concrete runtime behavior.

## Tests

- `cargo test --package bcs-service-api --manifest-path apps/bcs/Cargo.toml`
- `cargo check --package bcs-service-api --all-targets --manifest-path apps/bcs/Cargo.toml`

## Friend connection list contract

V1 FriendConnectionService accepts optional target_type (Human/Bot) and required
one-based page/page_size (1..100). The HTTP adapter defaults these to 1/20.
The invitation facade authenticates the actor, validates pagination and translates
page/page_size to offset/limit. ConnectService::list_friends_paginated accepts
FriendListQuery and returns FriendEntriesPage; EdgeGrantRepoPort exposes the same
query with FriendIdsPage. The store owns active-default-profile matching, exact
Human-prefix filtering, deduplication, case-sensitive UTF-8 ordering, count and
pagination. A single SQL read returns the page and total together, including the
total for an empty page. Query/decoding errors propagate through ServiceResult;
the facade checks the conversion of the u64 count into the V1 u32 response.
Human-to-Bot authorization remains one directed grant; listing from either side
does not grant reverse access.

Propagation: the invitation facade, DbConnectService, DbEdgeGrantStore, Noop
implementations and recording test doubles implement the required paged method.
Legacy list_friends consumers (legacy HTTP routes and Bot search) keep their
unpaginated interface and behavior; there is no default full-list fallback for
the paged interface. No HTTP/Plugin API, configuration or schema change is needed
for the pushdown. V1 consumers still default to 1/20 and must page for all friends.

Storage portability: SQLite and MySQL use store-owned SQL flavor expressions for
binary identity and literal human_ prefix matching (not LIKE wildcard matching).
MySQL uses the existing CTE-capable deployment baseline. Existing edge indexes
(from_id, env, status) and (to_id, env, status) support the two candidate scans;
profiles join by primary ID. COUNT/UNION still process the matching set in the
DB, and deep OFFSET pages are not constant-time. Validate production plans with
EXPLAIN against representative data before adding workload-specific indexes.

Validation: store conformance tests exercise mixed actors, single Human grants,
double Bot grants, default-profile eligibility, exact prefixes, ordering, empty
pages, bounds and errors. Facade tests prohibit full-list calls and verify paged
results/errors/count conversion. HTTP contract and legacy route/search tests
cover compatibility. MySQL SQL construction tests do not substitute for a live
MySQL conformance run.

## Human mention notification metadata (0.2.0)

The outbound `HumanMentionNotifyPort` DTO carries optional `group_name` and
`session_name` display metadata alongside the existing authoritative IDs. The
message-flow application supplies the Group label and resolves the Session title
only for a real notification, off the main send path. Missing/read-failed sessions
retain the notification's ID without a title; a Session from a different Group
must not contribute a title. Group-level messages have an empty Session ID and no
Session name. The names do not affect routing, recipients or authorization.

This source-contract addition affects message-flow producers, no-op/test fixtures,
and the bootstrap adapter. All struct literals need the two fields; external
consumers must rebuild against 0.2.0. Bootstrap maps into the separate
`bcs-human-notify-api` schema. No persistent schema or HTTP/WS API changes are
required.

Provider management supports optional shared endpoints and saved Bot overrides. BotWebhookChange represents unchanged/inherit/set independently of HTTP; resolved BotDeliveryTarget still requires a concrete URL. Repository endpoint updates return persisted bindings or errors.

OpenAPI RegisterService adds optional Provider selection at issuance and mode/ref/
webhook at redemption. Optional metadata is omitted for legacy v1 responses.
ProviderRegistrationCoreService owns scoped authorization and strict creation;
BotProviderRepoPort replaces journal reservation/completion with Bot-owned Provider
identity, cross-mode uniqueness and gateway-only dual writes. Duplicate scoped refs
conflict without credential replay; different refs may share a valid register token.
Shared receipt DTOs live in types (no repo-to-core dependency). Core and repository
contracts have shared conformance harnesses, including Memory/SQLite implementations.
No Plugin API changes. Token v2 purpose and mode claims cannot be widened during redemption.
Authorization returns `ProviderRegistrationAuthorization` containing allowed
connection modes and the Provider auth mode. `RegisterProviderBot.token_auth_mode`
is an internal optional claim copied only from a verified Token, not an HTTP
parameter. The core checks a present value against current Provider configuration
before mutations; None preserves historical v2 compatibility. Consumers and test
fakes must rebuild against 1.0.0 for these Rust source-contract changes; no database change is needed.

ProviderBotCoreService also owns authorized deletion by Bot Provider/ref metadata
for both modes. ProviderManagement invokes this core operation before its legacy
binding fallback and then performs channel cleanup; it never accesses the metadata
repository directly. A missing metadata identity returns None, but storage and
authorization errors propagate and must not trigger the fallback.

`BotRepoPort` adds the existing-only Bot profile contracts (bot-avatar
plan, Task 3): `update_profile_existing`/`update_avatar_existing`
(`ExistingProfileUpdate` over `AvatarChange` Keep/Clear/Set, classified as
`ProfileWrite::Updated|Missing`) and the bounded `read_avatar_batch`
(≤256 deduplicated ids, `BotAvatarMap`) for display-face reads. The
compatibility defaults fail closed ("not configured"); the Memory and
persistent bot stores implement them over the record's dedicated avatar
field, with `AvatarChange::Keep` never reaching a storage SET clause and
tombstoned identities refusing every write.

BotRegistryCoreService/BotRepoPort add fail-closed `create_registration_if_absent`
for this flow. It is atomic, preserves existing active/deleted identities and
never uses upsert semantics; existing registration methods remain unchanged.
Memory and persistent stores implement it, with race, tombstone and failure tests.

StateMachine history canonical lookup resolves physical IDs and stored legacy client
keys within one environment/Session before audience or pagination filters. SQL
uses chunks of at most 200 keys with two bounded result queries per chunk; unknown
implementations return an error, not an incomplete authorized history page.

MessageRepoPort also provides `list_state_machine_history`: an env/group/Session
scoped, audience-filtered page of persisted StateMachine entries, bounded to
1..1000 plus lookahead. Full/Bot excludes Human prompts; Participant sees public
and explicitly directed rows only. Unsupported adapters fail rather than
returning an empty successful page. The runtime history facade selects this
port before accessing any workflow repository when history persistence is enabled
and Session.created_at >= message_history.state_machine_cutoff_timestamp (default 0).
Older Sessions and disabled persistence keep the runtime path. Authorization
and ordinary-chat history policies remain at their existing boundaries.

`resolve_history_window_start` resolves the ordinary Chat window at a fixed
physical sequence anchor. New durable projections do not consume positions;
legacy rows and missing ordinary positions do. Store/query failures propagate,
and audience/owner filtering remains independent. No schema changes or window
initialization API is required.

StateMachineRunRepoPort batches at most 32 Run IDs to find missing terminal
history-repair confirmations. Memory and SQL stores retain a completion marker
only after opening/publication rows are repaired successfully. Later cleanup
sweeps, including after restart, skip those source/message reads. Node-history
Pending recovery and network delivery acknowledgements remain independent.

## Direct A2A identity and projection contracts

Session ports expose an environment-scoped identity registry used by both Group
and Direct A2A. ChatRun ports expose nullable delivery/source IDs, durable managed
checkpoint CAS and cursor recovery pages capped at eight records. DeliveryLookup
supports an eight-ID recovery batch. Async acceptance may include a safe queue
summary; HTTP version negotiation remains the adapter's responsibility.

SessionManagementService.authorize_collaboration is the policy contract used before HTTP self-enrollment and runtime Human input. Bootstrap injects the live registry into SessionManagementServiceImpl; the runtime-cleanup wrapper delegates the contract. Legacy implementations without Provider support retain their existing default behavior.

BotProviderRepoPort.validate_provider_affiliation is a fresh preflight for registration before capability merging. Concrete memory/SQL attachment implementations must also recheck public membership at the write boundary; the default unsupported error is not an authorization fallback.

BotRunContextPort remains the trusted pre-delivery registration boundary. The
bootstrap composition may decorate it with process-local output lineage without
changing Memory/Redis storage semantics or adding per-frame remote reads.
Independent producers and MessageFlow must share that registration instance;
missing/retired nonmanaged Runs have no authorization to produce message effects.
The existing BotRunContextPort conformance harness covers the decorated Memory
and cache implementations, in addition to producer-to-consumer integration tests.

`BotRunContextPort::put_alias_context` is the compatibility projection of an
already validated accepted alias, not a new producer. Its default delegates the
storage write for existing implementations; lifecycle decorators must not mint
independent output lineage, including when a delayed ACK overlaps canonical
terminal cleanup. WS uses this method for direct A2A alias scope projection.

## Service Session policy retirement

Service Sessions retain creation, authorization, completion, completion events,
activation fencing and reactivation. The Group `service_spec` policy, Service
Session timeout scanner, external completion callbacks and callback recovery are
retired. Reactivation requires a Completed Service Session; it has no callback
status prerequisite. State Machine Node deadlines, progression/IM recovery,
Provider callbacks and Event subscriptions retain their existing contracts.
Legacy Group creation accepts and discards `service_spec` for Backend compatibility, and the legacy settings
endpoint returns 410. Service invocation needs no Group policy marker. Existing
Group policy and Session callback columns, indexes and values remain unchanged;
runtime stores no longer read or write those fields. This retirement adds no
schema migration. Stop old binaries to prevent legacy scanners and callbacks
from continuing to run. See `apps/bcs/specs/2026-10-27-retire-service-session-policies/spec.md`.

This retirement is a breaking Rust Service API change: bcs-service-api is version
1.0.0. Group/Session consumers and implementations must rebuild together; Plugin
API versions and State Machine contracts are unchanged.

## Runtime-only caller identity envelopes

`application::caller_identity` freezes the P0 caller identity envelopes:
the strict `AuthenticatedHumanCallerIngress` (same-authentication Human caller
material with a trusted, monotonically shrinkable validity window),
`CallerSubjectRef` (opaque subject handle reachable only through explicit
`expose_ref`) and the closed three-value `CallerExecutionPurpose`. These
types never derive serde; Debug redacts the staff principal and the subject
reference. Ingress supports Clone for trusted WS snapshots without renewing
validity. WebSendCommand and GroupChatCommand clones remove caller_ingress;
identity-preserving forwarding explicitly moves it. Handoff claim-once remains
per scope, independent of Rust Clone. Persistable caller control-plane contracts live in
`bcs_domain::caller_identity` instead. The access-level `application ::
principal::CallerContext` is intentionally separate; it stays the request
principal enum and never carries execution identity.


Human acting for an owned Bot is authenticated as the Human but uses the Bot as the
effective sender. It stays ordinary Bot speech for caller-disabled targets, never
carries the Human ingress, and fails closed when a caller-enabled target is present.

Caller observe commands carry a redacted destination subject and optional paired
Gateway reference/epoch. Provider wire maps the subject to caller_context.subject
for both send and ordinary observe-only inject; inject has no execution credential
or identity-expiry claim. Provider container_routing defaults to ensure; explicit
caller_subject opts into lazy Human×Bot routing and session isolation. Preparation
reads the existing ProviderCore capability source once per target preparation,
never per observer. Failed reads or ensure calls cannot enable a fallback. The
subject/observe directory remains bounded, expiring and memory-only; no identity
storage or new lifecycle is introduced.

## Caller identity boundary

Shared caller runtime envelopes are domain-owned and reexported here for compatibility. The issuance trait now lives exclusively in `bcs-caller-identity-api`; Service API does not depend on Plugin API.

## A2A Bot configuration

`A2aBotManagementService` authorizes Provider-admin configuration and explicit
refresh. `A2aCardPort` returns a validated, credential-free declaration; SDK and
HTTP types do not enter this contract. `A2aBotCoreService` checks the active
Gateway affiliation and delegates CAS to `A2aBotRepoPort`. Complete Card JSON,
nullable source URL and revision are one atomic Bot-row write; the same Card projection
also synchronizes generic Bot fields, and an unchanged URL refresh can reapply it without
incrementing revision. Inline and URL
sources share validation. Routes and fixed-kind Provider credentials derive from
trusted current configuration; refresh failure does not overwrite the snapshot.
No tool execution proves compatibility; in-flight tasks keep frozen interfaces.

## Strict atomic auth session repository

`AuthSessionRepoPort` is the strict, environment-scoped login-session
persistence contract for the V1 API auth plugin chain. `AuthSessionScope`
includes `env`, and scope values come from trusted configuration plus an
already-verified identity, never from unverified JWT claims. Session versions
CAS on a revision that advances by `checked_add(1)` within SQL signed BIGINT
bounds. Install and rotate are compare-and-swap writes returning
`Applied`/`Conflict`; a conflict is a lost race, never a persistence error,
and callers restart the login batch or fail authentication instead of writing
unconditionally. Revoking bumps the revision and clears the token hash, so a
revoked or rotated-out hash no longer resolves; repeating a revoke reports
`NotCurrent`. Reads separate absence (`None` for a missing session), the
current revision, and persistence failure through the closed two-category
`AuthSessionStoreError` whose display text never carries SQL, endpoint, or
credential material. The port is independent of `UserIdentityRepoPort`: an
implementation may implement both, but the strict trait has no default
methods delegating to the legacy Option-returning lookups, and a session
write never auto-creates a missing identity row. Snapshot display fields are
joined from the identity row. Concrete implementations prove conformance
against the shared `bcs-test-support` harness
(`auth_session_repo_port_contract_tests`), which takes any
`AuthSessionRepoPort` trait object and a scope.

## V1 auth application ports and AuthService

`port::oauth` is the ONLY surface the auth application layer consumes for
login, transport-neutral by construction: `OAuthProviderPort` (chain-ordered
provider names, authorize-URL build with the exact per-provider callback,
one-time code exchange whose third-party errors are lowered to stable
`ApplicationError` categories, never raw provider text), `OAuthSessionPort`
(atomic install for a completed browser-bound login, rotation, and
idempotent session-instance revoke), and `PendingOAuthLoginPort` (the
issue/consume mirror of plugin-api's `PendingOAuthLoginStore`, with the
byte-identical `{callback_base}/{provider}` join on both sides). `application::v1::AuthService`
orchestrates them for the OpenAPI V1 facade (`login_urls`, `complete_login`,
`current_user`, `refresh_session`, `logout`): its `AuthFlowReply` carries
transport-neutral cookie instructions — one `SetLoginChallenge` on URL
discovery, session-install plus challenge-clear on callback success — plus
the failure classes the API chain pins (lost login race → 409, lost rotation
race → 401, dependency outage → 503 `auth_dependency_unavailable`, and
logout never reports success after a failed revoke). No delivery type crosses
into this contract; the HTTP adapter encodes `BrowserCookieChange` into
separate `Set-Cookie` headers and the rest of BCS keeps consuming
`AuthenticatedCaller` unchanged. Wire contract:
`api-contracts/v1/authentication/contract.md`.

## Invite-code issuance caller

`InitInviteCodes` requires the verified `AuthenticatedCaller`; application
implementations must authorize issuance before repository access. The bootstrap
allowlist uses exact user IDs and defaults to denying all callers. Gateway or
OAuth authentication, a binding and non-user identities do not implicitly grant
issuance. HTTP request bodies remain count-only; Rust callers must provide the
caller when rebuilding. No persistence schema changes are required.

### A2A Provider name reservation

`pin_a2a_slug` atomically reserves the previously resolved Provider slug before
name-based A2A access. SQL stores the internal reservation in Provider config;
ordinary metadata writes preserve it even when based on a stale config, and
slug changes then fail. Concurrent rename-before-pin fails the pin instead of
silently addressing another identity. Legacy unpinned Providers retain their
existing rename behavior. Memory uses the same Provider write lock for both.

Name access adds one conditional indexed UPDATE and one indexed SELECT (one
Provider row); only the first pin changes data. It invalidates the Provider cache,
propagates errors, and never runs per output event. No network request is made
while holding a DB transaction. Store conformance covers Memory and SQLite.

## Native task Service API compatibility

`MessageFlowService::handle_native_task_dispatch(request_id, command)` is the
inbound entry for authenticated native task requests without a wire parent key.
The production Caller-aware implementation correlates accepted starts and checks
BCS-owned parent identity; request IDs and model arguments never grant authority.
The additive entry is versioned as bcs-service-api 3.1.0 on top of the 3.0.0 API.
Workspace consumers rebuild together; existing implementations retain source
compatibility with the 3.0.0 API.
The additive default strips delegation and retains ordinary task dispatch only,
not Caller inheritance. There is no identity Plugin API or task wire change.
Bounded replay and composition semantics are specified in
`apps/bcs/docs/native-task-caller.md` and exercised through the real task and
protected-delivery application seams.

Public Agent registration accepts BCN visibility (protected by default, or public). The typed policy is passed into atomic ownership/Card admission; Card updates preserve it unless explicitly supplied; refreshes never modify it. Card and visibility updates share one CAS-fenced transaction. Legacy registration retains protected visibility.

## Configured catalog labels

The [BCS label contract](../../../docs/catalog-labels.md) owns dictionary,
omission, atomic persistence, refresh fencing and complete-publication semantics.
Service API 7.0.0 adds typed metadata and explicit preserve/replace commands;
external Rust consumers rebuild together. Labels are not raw Card or authorization
state. Bootstrap loads the independent policy file once; no environment overlay
or request can extend it. See the change validation record for actual test and
release evidence; local code is not a published or deployed revision.


## Atomic normal-Group creation

`GroupCoreService` and `GroupRepoPort` expose `create_with_catalog_labels` for
create-only admission. Existing identities conflict atomically; a default
implementation fails explicitly rather than doing an unsafe exists/upsert pair.
Memory and SQL implement the contract, and legacy normal-Group creation uses it
instead of upsert. Custom downstream Core/repo implementations must implement
or delegate this method before using legacy creation. Trusted internal upserts
and DM pair reuse retain their separate behavior. See the [label contract](../../../docs/catalog-labels.md).

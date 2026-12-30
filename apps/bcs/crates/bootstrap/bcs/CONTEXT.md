# bcs Context

## Legacy Bot friend work-order delivery

`friend_work_order_base_url` enables the storage-backed HTTP notification
adapter and its existing `[gateway_principal]` signing material. Without the
URL, notification delivery remains a no-op (no applicant Owner lookup or
principal issuance). A newly committed pending `/friends/request` admitted
as the Bot itself can use a BCS-issued, 60-second Backend user principal when
the inbound request has no verified user. A valid inbound Human principal is
preserved; malformed principals fail delivery. The issuing adapter reads
the same environment-bound Authority repo via `ownerships_for`, including
its configured version-0 `created_by` fallback. Missing or corrupt authority
does not independently fall back. This is a work-order compatibility identity,
never an inbound authentication result, and the persisted request and
`biz_data.applicant_actor_id` still identify the actual Bot. The HTTP adapter
does not follow redirects or expose signed credentials to the caller. Delivery
failures keep the pending request; retries of existing requests do not resend.
The in-memory test assembly retains its existing no-op port.

## Provides

V1 HTTP server spans in the standalone runtime use the global context
propagator initialized by telemetry. Embedded tracer setup and response IDs
follow the [V1 response contract](../../../api-contracts/README.md).
For deployments behind a TLS-terminating proxy, `telemetry.trusted_proxy_ips`
lists the immediate socket peer IPs that overwrite `X-Forwarded-Proto` with
the original scheme. The list defaults to empty. An IPv4 address and its
IPv4-mapped IPv6 form identify the same peer. A single `http` or `https`
value from a listed peer determines the span's `url.scheme`. All other requests
use the URI scheme when present or the local HTTP listener scheme.

- Native `/collaboration/user` composition with the existing BCS Human browser
  auth chain and existing V1 Bot/Group services. Its verifier rejects Bot, Actor,
  Gateway and Draft credentials; it never promotes a Bot's owner to the caller.
  Gateway V1 verification remains independent and never falls back to this chain.
  Both Draft HTTP projections receive the same existing Draft service instance.

The Prometheus message-flow decorator transparently forwards one-shot result
publication, including its original command and errors. Enabling metrics does
not select the application's unconfigured default or change Group queue/legacy
acceptance. Its implementation is isolated in message_flow_metrics.rs and keeps
the existing metrics::InstrumentedMessageFlowService export.
Native Task dispatch also forwards to the matching inner entrypoint with its
request ID and command intact, rather than selecting the ordinary-dispatch
fallback. Parent correlation, Caller inheritance and replay checks remain owned
by the application; success and failure each record one Task dispatch metric.

- Composition of the internal Bot self facade with the shared registry Core and
  deployment-owned `AgentIdentityFactoryRegistration` verifier. Public builds
  without a registered verifier fail closed; multiple verifiers fail startup.
  SDK types and private endpoints stay in the internal deployment workspace.

- Fixed Loop metrics use the existing `prometheus-metrics` feature and enabled
  MetricsRuntime. All three CollaborationRuntime assembly paths inject the same
  `StateMachineLoopInstrumentationHook` implementation; disabled metrics leave
  it absent. The adapter records only closed outcome/reason labels plus env.
  Core logs remain independent of the metrics switch.

- `collaboration.loop_execution_enabled` defaults to false. Explicit
  opt-in injects the same v2 capability into all three runtime assembly paths,
  enables group/one-shot/rerun execution and Loop recovery, and removes the
  validation-only warning. The local config template
  opts in for testing; full product FO/release validation remains pending.

- `collaboration.nested_loop_execution_enabled` defaults to false and is valid
  only when the total Loop execution switch is enabled. It controls admission
  of new nested Runs; preview remains governed by compiler limits, while already
  admitted Runs must remain recoverable when this admission switch is disabled.

- The shared progression scanner starts with the service, without a separate
  configuration switch. It schedules bounded State Machine
  saved startup/dispatch/progression (including HumanInput request recovery), terminal Session completion, terminal IM and terminal checkpoint cleanup pages with the existing leader
  election, each bounded to 32 candidates per tick with independent cursors.
  Demotion cancels all four active pages and resets their cursors; shutdown aborts
  the task and waits for its exit before managed delivery and service lifecycles
  shut down. The final server cleanup uses the same idempotent stop operation.
  Opening/dispatch checkpoints and Node failure/Judge state require MySQL 028 / SQLite 029 before the
  new runtime starts. Session and terminal IM scans use the MySQL 028 / SQLite 029 cursor indexes.
  SQLite 029 contains the complete Loop and checkpoint schema and is the final
  migration in this PR. It supports fresh databases and upgrades from 028;
  earlier Loop development drafts are not an automatic upgrade target.
  Completed Sessions remain eligible through their pending IM checkpoints. The
  deferred Channel port forwards preparation, preflight, delivery and cleanup to
  the same Channel service, including saved HumanInput recovery and its covered-node IDs. Terminal cleanup does not publish messages or delete results.
  Ordinary workflow recovery always runs; Loop execution and recovery require
  `collaboration.loop_execution_enabled`. Scanner startup does not claim complete failover support.
  The same active-Run page conditionally fails absent startup/dispatch facts
  after their original preparation/Node deadlines. A typed startup-failure fact
  permits snapshot-less completion of only the failed Service activation;
  bootstrap adds no creator heartbeat, worker or scheduling policy for this.

Master epochs reconcile the durable policy version every five seconds to observe
late writes from the previous replica. Failed checks retain the last snapshot
and retry; they do not restart runs. Reconciliation is cancelled on demotion.
The queue monitor interval state belongs to the shared metrics object and is
retained when the same process regains leadership, without replaying emitted counts.

- Coordination store composition using the selected cache plugin without additional settings.

Durable delivery composition installs a post-commit in-memory instrumentation
hook and a shutdown-bound 10-second SQL aggregate sampler, independent of the
Prometheus feature/config. A dedicated tracing target emits fixed-column records
through the existing logging.outputs pipeline to message-delivery.log with the
message-only raw format. Rotation, cleanup, asynchronous writers and LoggingGuard
are shared with all other log outputs; no separate file infrastructure is used.
CSV v2 replaces the unused type/code protocol with one 23-column summary per
sample. Eight Send event delta columns support minute SUM aggregation; fixed
queue gauge and health columns need no metric-code filtering. Delta state shares
the metrics lifecycle across sampler restarts and requires no extra SQL queries.
Failed snapshots retain values and expose freshness/success; writer errors remain
visible through the logging system. No
Bot/session/message IDs, message text, Provider keys or credentials enter monitor records.
The scheduler shutdown waits for sampling to stop; the process LoggingGuard
subsequently flushes the shared logging workers when runtime shutdown completes.

Hosts install an HTTP peer through `BcsServerExtensions.a2a_http` using the deployment’s outbound URL guard.
Bootstrap shares ChatRun storage between the delivery core and cancellation,
injects the peer into the gateway driver and connects it to event ingestion.
Without a peer, gateway delivery reports `A2A transport is not configured`.
See the [delivery application](../../application/bcs-app-a2a-delivery/CONTEXT.md) and [wire contracts](../../plugin-api/bcs-a2a-binding-api/CONTEXT.md).

The HTTP adapter's fixed-column digest records go to
tracing target `bcs_a2a_http_client_digest`, routed through the existing
`logging.outputs` pipeline to `a2a-http-client-digest.log` with `LogOutputFormat::Raw`
and excluded from console and wildcard file outputs. Older explicit output lists
auto-register `a2a-http-client-digest` beside `main` via `effective_outputs`.

Delivery wiring also injects the existing message_history.new_participant_visible_limit
into read-only delivery authorization; no new config key or schema is introduced.

Delivery wiring loads DB policy, rejects non-default legacy file policy, and supervises a scheduler on durable storage even while flows are disabled. The existing LeaderElectionPort gates each master epoch; followers do not run recovery, expiry, dispatch, abort control or the queue aggregate sampler. Master acquisition reloads durable policy under the management write lock before recovery/dispatch. Failed reads or uncertain leadership fail closed. Demotion drops epoch futures without follower-side recovery; send-start records survive for conservative recovery by the next master. Management traffic must route to the master. This reuses deployment election, not a new distributed fencing/consensus protocol; already-issued network operations cannot be recalled on demotion. Lifecycle guards disable admissions and dynamic enforce when supervision stops.

- BCS process entrypoint and composition root.
- Legacy HTTP state shares the OpenAPI `RegisterService` instance for
  Provider-scoped v2 token issuance/redemption. Human authentication and bare
  legacy response translation remain in the legacy adapter.
- Config loading, logging bootstrap, runtime assembly, and adapter registration.
- Concrete selection of services, plugins, and external clients from validated config.
- Composition of the V1 Bot, Group, Session/Message, and Invitation/Friendship
  application facades from the same runtime stores and core services used by
  legacy HTTP, then direct mounting of the versioned collaboration Router.
- Composition of the Bot-attributes application facade consumed by the
  Provider-scoped HTTP adapter.
- Fail-closed resolution of the dedicated group-session WebSocket signing key,
  composition of one session-connection application service from the shared
  V1 Session facade, and mounting of its focused token issuance and WebSocket
  Upgrade Routers.
- Composition adapter that publishes a completed one-shot state-machine result
  through the message-flow service under the initiating Bot identity. Its fixed
  message primary key and original timestamp protect history identity, with
  explicit conflict checks before routing. History presence is not a successful
  routing acknowledgement; message-flow failures propagate to the runtime's
  publication checkpoint. Active-Run scans now include Chat finalization, with
  conservative no-replay handling of unknown publisher results.
- Composition of the Event Subscription application service from the selected
  Memory/SQL Event Store, shared outbound URL guard, Webhook client, and managed
  Eventing worker lifecycle.

## Consumes

- `bcs-config-api` config DTOs and bootstrap-owned config loading helpers.
- `adapters/*`, `services/*`, `plugin-api/*`, `plugins/*`, and `external-clients/*` crates.
- `bcs-api-http` and its application-only V1 contract boundary.
- `bcs-eventing`, `bcs-event-store`, and `bcs-webhook-client` concrete runtime
  assembly boundaries.
- Process env, config files, and CLI flags.

## Allowed dependencies

- `auxiliary/bcs-observability` for log-only operation observations and correlation.

- `service-api/*`
- `adapters/*`
- `services/*`
- `plugin-api/*`
- `plugins/*`
- `external-clients/*`
- Runtime/framework crates needed for startup and shutdown

## Forbidden dependencies

- New business rules duplicated from `services/*`
- Request-time protocol handling beyond adapter registration
- Contract definitions that belong in `service-api/*` or `plugin-api/*`
- Test-only fixtures in production wiring

## Configuration

- `[uplink].allowed_profiles` defaults empty and authorizes fixed MCP profiles
  for unaffiliated authenticated WS V3 Bots in the deployment. Provider-affiliated
  Bots, including plugin Bots without HTTP bindings, use their Provider policy
  and exact tool mappings instead. All Bot runtime assembly
  paths inject it. Changes require restart; no per-Bot DB migration or management
  API is introduced. See `docs/bot-integration.md` for the trust boundary.

- This crate owns config file discovery, env parsing, and CLI/bootstrap flags.
- `allowed_switch_provider_ids` controls backend-only Provider Bot operations,
  including delivery switching and Bot attribute management; an empty list
  denies both capabilities.
- Only this crate selects local, test, or remote concrete implementations.
- Production resolves group-session WebSocket JWT signing material through the
  configured `SecretAccessPort` using `[group_session_ws].signing_key_secret`
  as the logical secret name. The default logical name remains
  `bcn-group-session-ws-jwt` for backward compatibility; with the default
  `EnvSecretAccess` prefix this maps to `BCS_SECRET_BCN_GROUP_SESSION_WS_JWT`.
  Mist or other non-env deployments may set the field to their deployment-specific
  logical secret name. Missing or empty material aborts Router construction and
  is never replaced by another JWT secret.
- Production Eventing refuses weak outbound security or localhost/non-standard-port
  escape settings; local test assembly must opt in explicitly.

## Runtime ownership

The crate owns process lifecycle, adapter mounting, and startup/shutdown wiring.
The SQLite schema bootstrap and versioned migration chain are owned by the
`bcs-db-migrations` library (normal dependency); this crate re-exports that
API as `bcs::migrations` and calls it during startup.
Eventing workers initialize in orchestrator registration order and shut down in
reverse order; disabled Eventing injects a capability-disabled application
service and registers no worker lifecycle.
It selects concrete V1 application facades and injects their Gateway Principal
verifier, but does not own request-time business policy.
Provider-scoped registration receives the shared Provider credential repository
alongside Provider and Bot metadata repositories; gateway readiness policy stays
in ProviderRegistrationCore. All assembly paths inject one binding projection
selected by provider_http.downlink_detection_source (binding by default, or
bot_connection_mode). The switch changes reads only; gateway writes remain dual.
Historical membership correction is a separate deployment work order; no
dedicated correction executable or DB operation is shipped. Startup applies
additive schema but never guesses/backfills historical membership.

## Tests

- `cargo test --package bcs --manifest-path apps/bcs/Cargo.toml`
- `cargo check --package bcs --all-targets --manifest-path apps/bcs/Cargo.toml`

Eventing bootstrap resolves optional idle polling ceilings to the existing base
intervals, and supplies both limits to EventingLifecycle. Old configurations keep
fixed polling. Larger ceilings require deployment latency validation.

## WebSocket leadership supervision

`BcsServer` owns one shutdown-bound `ws_leadership` task after lifecycle
initialization, both for production and random-port servers. It observes the
existing `LeaderElectionPort::is_leader` once per second (sleep after each query,
one-second query timeout, no concurrent checks). A positive result enables
Bot and Workbench connection epochs; an explicit follower result cancels both.
Startup remains closed until leadership is confirmed. Subsequent errors/timeouts
retain the previous state and log warnings at most every 30 seconds. This is not
new election or distributed fencing: deployment must route reconnects to the
current master, and unavailable election observations cannot guarantee demotion
latency. An in-flight application operation is not rolled back on cancellation.

No DB schema or per-connection leadership lookup is added. There is at most one
extra election-port call per second per process; the public standalone
implementation is memory-only. The deployment-specific implementation determines
whether this call hits storage and must be checked during deployment validation.
Bot disconnect follows the existing local runtime cleanup, preserving credentials;
it does not write persistent Bot metadata. Connection cancellation wakes O(N)
local socket tasks, but does not scan database rows or issue N election queries.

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

## Chat Gateway composition

[Server wiring](src/server/a2a_wiring.rs) uses the selected memory or SQL
ChatRun repository for ordinary chat and gateway correlation. The driver
accepts only a registered Direct Chat Run and a matching gateway interface.
The same ChatRun store publishes inline cancellations. Persistent instances
share the [session mapping](../../services/bcs-message-flow/CONTEXT.md#outbound-a2a-run-correlation)
through SQL. Keep the gateway configured for Task cancellation even while
the rollout is disabled.
The monolith no longer selects business Card endpoints or resumes Structured
Input. Remove obsolete human-wait and outbound application identity settings
from host overlays. The distributed Connector assembles its own clients.

## V1 API auth assembly and the legacy boundary

Every server startup requires an explicit `[api.auth]`; an absent section is
`InvalidConfig("api.auth is required for V1 server startup")`, raised before
secret resolution, infrastructure/database construction, migrations or
listening. The raw parser keeps the section optional for offline/admin use, and
`select_v1_authentication` also enforces the requirement, so a direct Rust call
cannot bypass it. `select_v1_authentication` returns `Result<BuiltApiAuth>`;
the old `ApiAuthSelection` enum and its compat branch are removed.

The V1 verifier is the ONE composite built from the explicit `chain`; there is
no separate current-user compatibility verifier and no implicit gateway
fallback. `GET /openapi/v1/auth/user` uses that same verifier. The legacy
`/auth/*` entry and native `/collaboration/user/**` keep their independent
legacy chain and writers; they are not inherited by `[api.auth]`.

Explicit OAuth selection resolves its signing secret once and rejects a mismatch
with a configured legacy OAuth session reader/writer's `auth.oauth.jwt_secret`.
Both entries share one Cookie and session scope; independent signing keys are
not independent namespaces. Errors identify the configuration fields, not keys.

## Invite-code issuer policy

Bootstrap injects `[invite].issuer_user_ids` (default empty) into the invite-code
application facade. Only exact verified user IDs are authorized for manual
issuance, regardless of authentication source or the binding-gate switch.
Configuration changes require restart; policy enforcement and creator audit
metadata stay in application, not the router or authentication verifier.

## A2A anonymous access policy

`a2a_allow_anonymous` is a root boolean setting, false by default. Enabling it
allows anonymous calls only for Cards that permit them. It is injected into
Card registration and Connector target resolution. Chat Gateway calls always
require the configured gateway credential.
It does not disable Provider management authentication or satisfy a Card that
requires Bearer, OAuth or another unsupported scheme.


## Network tracing scope

Composition excludes exact matched routes for health/metrics, manifest/assets,
WebSocket upgrades, `/me/repair-info`, `/admin/secret/{name}` and the retired
`/groups/{id}/settings`. Their entire handler scope suppresses network tracing;
routing, authentication and responses are unchanged. Other matched business and
identity-support routes remain eligible, including error responses. The public
executable still defaults to no installed network tracing provider.

Logging owns the selected-event metadata fast path and bounded, reusable text
scratch buffer. Formatting still runs before asynchronous output; see
[request and operation observations](../../../docs/observability/request-operation-logging.md#semantics-and-cost)
for allocation, reentrancy and retention limits.
## Shared catalog queue for embedding hosts

`BcsServerExtensions::with_shared_card_changes` prepares an optional Fuse V2
queue for an embedding host. The host can inject its CatalogChangePort view into
independently assembled A2A cores and pass the same extensions to
`run_with_resolved_config_and_extensions`. Public bootstrap injects that queue
into its REST/Agent/Group producers and registers the existing single Fuse worker.
Explicit queue injection with disabled or V1 integration is rejected. The default
startup entry retains configuration-selected construction. Hosts own wiring only,
not a second synchronization implementation.


## Configured catalog labels

The [BCS label contract](../../../docs/catalog-labels.md) owns dictionary,
omission, atomic persistence, refresh fencing and complete-publication semantics.
Service API 7.0.0 adds typed metadata and explicit preserve/replace commands;
external Rust consumers rebuild together. Labels are not raw Card or authorization
state. Bootstrap loads the independent policy file once; no environment overlay
or request can extend it. See the change validation record for actual test and
release evidence; local code is not a published or deployed revision.

## Opt-in Worker process verification

The `worker-runtime-e2e` feature builds a separate `bcs-worker-e2e` companion;
normal bootstrap does not register it. It assembles public distributed services
with an explicit in-memory Store mock and the existing SQLite Result/Blob
provider. The external Singlebox story validates functional processing and
in-process ownership takeover; it cannot certify Store restart persistence or
capacity. See [companion boundaries and commands](tests/worker_runtime/README.md).

## Business warning output

Logging composition registers a dedicated failure-only `bcs-warning.log` output
for `bcs_business_warning` even with older explicit output lists. It is isolated
from console/main/error wildcard sinks; it does not copy every WARN event. File
creation and daily rotation use the standard rotating writer semantics shared with
other BCS log files, without a permission exception. See the request-operation
logging diagnostic contract for redaction, correlation, limits and runtime
verification boundaries.

## Distributed Direct A2A

With the `dist-direct-a2a` feature, [DirectA2aStores](src/dist_direct_a2a.rs)
assembles the Gateway router, Worker runtime, processor and dispatch supervisor,
and Connector engine for an embedding host. Mount the router behind a layer
that supplies the authenticated GatewayCaller. Direct targets use
`/a2a/agents/{target}`. The Gateway application's [DirectSessionDirectory](../../application/bcs-app-dist-gateway/src/directory.rs) provides
tenant/target validation and immutable Direct configuration. The host must inject
`DistSessionAuthorizerPort`; Gateway invokes the directory's authorization method
before admitting each send or reply, and the directory forwards the unchanged
caller scope and target to that port. Denials and failures propagate. Concrete
authorization policy is deferred; this composition supplies no default policy.
Caller principals and task ownership retain their existing meaning. Worker
executes the persisted input without repeating Gateway authorization.

All three roles use the same cluster, namespace and SQL Result/Blob archive.
Each Worker incarnation has its own `CoordinationStore`. Its Inbox, TaskFeed and
Dispatch providers reuse checkpoints confirmed by that instance. A cold Worker
recovers from shared storage. The Worker and its durable scan providers share
one scan budget. The host drives
the Worker, processor, supervisor and Connector lifecycles and supplies the
peer client for the registered Worker instance. `DirectA2aStores::connector`
requires an explicit `Arc<dyn DistAgentClientPort>`. The [test host](tests/worker_runtime/direct.rs)
injects the [distributed delivery adapter](../../application/bcs-app-a2a-delivery/CONTEXT.md#distributed-connector)
with a reference HTTP peer. Connector resolves the current
registered agent endpoint and credentials when it calls the agent. Agent IDs are
unique across the deployment: every Connector, in any pool, must resolve the same
AgentId to the same endpoint and credentials, so a pool never namespaces agents. The Worker's
`dispatch_pool` is the only place a Dispatch's pool is chosen and must name a pool
that has Connectors. Enable this
composition in the distributed host. The standalone server keeps its existing
Direct and group deployments.

The Direct directory has no dependency on single-process message-flow services.
Its conformance tests run with `cargo test -p bcs --features dist-direct-a2a
--test conformance_direct_session_directory`. See the [implementation amendment](../../../specs/2026-11-26-distributed-runner-spi/implementation.md)
for the explicitly deferred production authorization scope.

This assembly does not install the monolith's outbound content interception or
audit chain. Before accepting production traffic, the host must integrate those
policies at Gateway admission, covering both initial inputs and human replies
before Inbox writes. The authorization port alone cannot inspect message content.
Policy implementations remain deferred; admitted inputs are executed without a
Worker-side authorization recheck.

Use a Direct-only namespace with the same Runner mode/version on every Worker;
shard ownership does not route by mode. In-flight protocol capability changes or
switches to an unrelated stateful Agent backend are unsupported. Credential and
endpoint updates must preserve the same logical service/task store. Returned
context IDs are stored in RemoteTaskRef for the current dispatch; cross-task
Direct conversation continuity requires the Agent to honor the supplied context.

Registry resolution cost is implementation-dependent. RegisteredAgentResolver
calls resolve_delivery_target once per network operation, plus lazy capability
resolution per Connector holder. DbProviderStore caches binding, provider and
credential reads for 30 seconds with bounded entries and local invalidation;
PersistentBotRepo may serve Bot metadata from memory. The A2A card read still
issues one bounded SQL query. With warm caches, each poll therefore costs one
card query plus any Bot metadata reload; a completely cold successful resolution
also loads binding, provider and credential. At the default 1.5-second interval,
N polling dispatches issue about N/1.5 card reads per second before retries,
reattachment and cache misses. Streaming events do not each resolve the registry.
These are source-derived costs, not measured production throughput. This change
adds no second resolver cache; representative query-count/load measurements are
required before claiming production capacity or selecting another cache policy.

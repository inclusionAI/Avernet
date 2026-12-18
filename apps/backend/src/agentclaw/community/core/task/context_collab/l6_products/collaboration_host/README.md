# Production collaboration execution Host

This internal L6 adapter implements the collaboration-owned
[`CollaborationHost`](../../collaboration.py) contract. The L6 DSL interpreter owns
transitions; this Host bridges **real provider operations**, verified Skill
Center/runtime observations and deployment-network trusted task results. It does not install
skills, seed templates, grant Bot access or convert legacy executions.

## Execution and authority

- `select`/`recruit` may choose only from the supplied live `CandidateScope`.
  Only delegated HandOff auto-selection uses global ranking as described below;
  empty/revoked/error scopes never widen. Bot aliases are resolved through the existing address contract, not a
  new Bot repository behavior. The Todo hook remains business-owned: no
  `space_id` enters the Host, interpreter or handoff.
- Ordinary new tasks bind skills by name only. Every recipient must have exactly
  one active installation with each frozen name; the Host uses that Bot's actual
  installation metadata rather than platform-configured versions/sources. Engine
  mapping verification must be valid and CONVERGED. Resolve the source layout
  for the candidate's environment, entity and Bot before verification. Missing
  state rows use the repository's Legacy default; once Pool owns runtime paths,
  wait for `POOL_ACTIVE`. Never retry against the other layout on failure.
  Desired state, a name or a source prefix alone is insufficient. Historical frozen handoffs with exact
  name/source/version retain their original checks and are never rewritten.
  Todo platform_auto does not use this Host skill/runtime admission check;
  proxy-mode candidates still require unique address resolution, real candidate
  scope membership and sender/worker separation.
- Only a newly admitted restricted task with the frozen `openclaw-repo@1`
  lookup policy and the complete standard name-only operation map can defer a
  missing OpenClaw worker package to dispatch. Keep the active reader, layout
  fence and runtime probe. If every binding uses repository lookup, there are
  no active dependencies to verify. Otherwise the strict Engine verifier still
  requires the full snapshot (omitted shared links count as stale). Reader
  denials, duplicate names, invalid required mappings, non-OpenClaw missing
  packages, custom or historical bindings never
  qualify. The Host cannot infer filesystem access or distinguish an unlisted
  exclusion from absence using the active snapshot; the trusted worker runtime
  must enforce its own denials before repository access.
  [Worker lookup](../collaboration_runtime/worker_skills.py) gives each granted
  operation ordered pool/legacy paths; the deployed Worker uses a valid active
  binding first, otherwise reads only an allowed same-name repository package.
  Missing/unreadable files are not receipts. Report a block when permitted;
  without a reporting capability, surface the failure rather than claim success.
- Central relay planning calls the configured planning Bot via the existing L1
  OpenAPI delivery. Replies must conform to the bounded stage/finish contract;
  participants must belong to the admitted pool, finish must reference accepted
  artifacts. Model output is advice, never authorization.
- `single` dispatches the actual keyed message/run via L1. `group` creates a real
  BCS group/session, reads back membership and sends one targeted SEND per worker
  into that same session. The first frozen worker is coordinator/BCS driver.
  A **distinct configured platform Bot is only the provider observer/sender**:
  it is not in the execution roster and cannot upload/report for workers. Real
  BCS access/friendship and participant credentials must permit these operations.
  Untrusted text cannot add mentions or reroute recipients.
- The worker instruction contains the rendered task identity/objective/acceptance,
  the overall objective and relay progress, but no base64 handoff and no duplicated handoff in outbound provider metadata. The Worker first invokes
  the frozen `read_dependencies` operation with `task_id`/`attempt_id`; the trusted bridge
  resolves the Collet, validates membership/attempt fences and returns the frozen handoff,
  current Stage Rollout, predecessor Stage Rollouts and current/root Collet Rollouts.
  Operation-specific skills consume that returned frozen context and use host-provided
  task-command/artifact capabilities. The instruction deliberately contains no HTTP URL,
  raw transport envelope or caller-selected `bot_id`. A missing capability receipt is a
  reporting failure, never chat-only completion. Relay@3 handoffs expose
  `relay_stage`/`max_relay_stages`, and the instruction tells the final worker not to
  propose another hop. Relay instructions also require artifact registration,
  next/finish acceptance, then `report_final`, including historical relay grants.
  A premature final report is rejected without completing the Stage.
- The trusted task bridge remains deployment wiring behind those capabilities.
  **Deployment ingress must restrict its read/write routes to trusted callers.**
  The application implements no network ACL. The internal bridge carries an
  attributed frozen `bot_id`, which is not proof of identity. The service checks
  exact frozen membership and task/attempt fences, never borrows the Collet owner
  and never accepts caller-selected tenant/environment.
- Artifacts are immutable, scoped UTF-8 text (32 KiB per artifact; aggregate
  verification budget 256 KiB). Their hash, creator, Collet, task and attempt are
  recorded on trusted-network upload. The existing `task_artifact` table stores
  canonical `TextContent` and its standard domain hash. A scoped
  `collaboration_dsl.artifact_registered` Event binds the manifest to the attributed
  member, Collet, task and attempt; both INSERTs commit in one transaction under
  the Collet lock. Reads require that provenance and compare the actual manifest,
  never authorize from the shared table alone. The shared fields retain the real
  Task ID, Stage node ID, attempt number and provider session; the full Bot alias
  stays in the Event, while the manifest creator is its bounded stable hash.
  A group coordinator uses `read_dependencies` to read `member_artifacts` from the
  same task/attempt before aggregate reporting. Arbitrary remote URLs and legacy
  stage-file IDs are **not** provenance. `read_dependencies` returns actual accepted bodies.
  Completion records exact artifact IDs; the platform performs deterministic
  provenance checks only and does not use a reviewer Bot for semantic
  acceptance. Group all/quorum still requires distinct attributed contributors
  with original shared-session delivery evidence; only the coordinator can
  submit aggregate completion. `propose_finish` accepts only an exact
  `{"evidence_refs":[...]}` payload containing 1..100 unique 32-character lowercase
  hexadecimal IDs returned by registration for this Task/attempt and frozen
  roster. Prefixes (`artifact:`), prose, URLs and prior-task IDs are not references
  in this contract. This does not widen evidence access to other tasks or roots.
- Host/provider receipts are durable and scoped in append-only
  `collaboration_dsl.host_operation.reserved/observed` events in the existing
  `ac_context_collab_event` table, under the real Collet context. Operations are
  reconstructed by their immutable operation ID; Collet row locks serialize
  appends, and the existing scoped Event unique key fences duplicate reservations.
  No Event is updated, and no SQL lock is held during provider I/O. A timeout or
  lost acknowledgement becomes UNKNOWN: reconcile the **original** message/run/delivery, never invent
  a new provider call. Managed BCS cancellation requires terminal evidence for
  the exact message/delivery/target. Older unmanaged BCS only permits a stop
  notification: this is not terminal proof, so cancellation remains pending.
  Provider facts that cannot be proved remain blocked rather than falsely green.

## Configuration and rollout

Extend the existing `context_collab_dsl_runtime` TaskConfig JSON document with
`host` below. This TaskConfig remains `single_string`: its stored value is a
JSON-encoded string containing the complete runtime JSON. Preserve the name-only
`handoff_skills`, limits and timeout configuration. There are no product ACL or
system-installer whitelist settings; normal runtime authorization still applies.
URLs and IDs here are **examples**, not deployable credentials or installed assets.

```json
{
  "host": {
    "planner_bots": ["planner-bot-id"],
    "group_sender_bot": "platform-sender-id"
  }
}
```

The planner service pool is separate from the existing `context_collab_assistants`
set, which continues to select only the mode-prediction Bot using
`context_collab_mode_predict`. Workers still use the frozen three base handoff
operations and relay's `plan_next` operation. Configure their actual active
names, not uninstalled example names. The three task skill CLIs must accept
name-only handoffs; historical exact handoffs remain compatible. Reviewers must not alias a worker.

Production enablement order:

1. Inspect the database. The Host reuses the existing `ac_context_collab_event`
   and `task_artifact` schemas; it adds **no Host-specific table or migration**.
   Apply the existing baseline/DSL migrations only where they are not already
   installed; no startup/request performs DDL. Inspect partial DDL before retrying.
   Target MySQL/OceanBase transactions/locking require separate deployment
   validation; SQLite is not proof of that. The previously proposed two Host
   tables were withdrawn before commit; do not create or drop them automatically.
   If a deployment applied that earlier draft independently, preserve its data
   and resolve migration explicitly before switching readers.
2. Explicitly install ONLINE system templates and preserve existing
   frozen snapshots. Ordinary DSL still requires name-only handoff bindings,
   compatible task skill CLIs and verified activation. For the Todo
   `platform_auto` canary, active handoff skills/runtime mappings are no longer
   admission prerequisites, but workers still need the reachable bridge and real
   transport credentials.
3. Configure real L1 OpenAPI delivery/API grants, BCS client/participant sender
   credential and planning Bots. Do not configure a task-command URL in
   TaskConfig; the skill runtime/deployment owns capability routing, and the
   worker text stays transport-free. Restrict bridge access at deployment
   ingress. Outbound L1/BCS credentials remain necessary. Do not put secrets into
   TaskConfig, DSL or this repo.
4. Deploy DI and HTTP routes together. The production Host binds when its actual
   required outbound ports are installed; incomplete lightweight/legacy profiles
   retain the unavailable fail-closed Host. The harness lifecycle shares actual
   running readiness with admission. Schedule in every intended trusted tenant/env
   scope; a running process alone does not prove other scopes are being pumped.
5. Enable a canary `platform_auto` Todo. Verify selected mode, original Collet
   activation, real provider sessions, attributed artifact/report receipts,
   accepted stage/overall evidence and final Todo projection. Existing selected
   pending Collets resume admission in place through the harness; **do not create
   duplicate Collets or re-predict already persisted modes**.

Rollback closes new admissions while preserving DSL readers, receipts and
original-route reconciliation/cancellation. Never delete UNKNOWN routes or use
legacy workers to consume DSL state.

## Public candidate discovery

`HostCandidates.pool(CandidateScope("public"), ...)` delegates to the Task
module's `CatalogKeywordBotDiscover` through the transport-neutral
`PublicBotCandidateDiscovery` port. An empty keyword requests the bounded
catalog page of all externally dispatchable public Bots (at most 100 for a
collaboration admission), rather than re-implementing the narrow Task-viewer
filters in the collaboration Host. The task adapter owns BCS catalog visibility
and runtime readiness. The Host still validates item shape, unique `bot_uuid`
values and later Bot identity/skill readiness. An explicit allowlist never calls
this empty-keyword catalog path.

For automatic delegated HandOff `recruit` and `select`, the Worker supplies
`delegator` from the trusted initiator or the last accepted proposing task.
After journal replay and live scope checks, use the current objective for one
BCSFuse Top 10 request (online, public or protected). Preserve recommendation
order while intersecting full Bot UUIDs with the live allowlist and any proposed
candidates. Exclude the delegator and platform sender, then enforce readiness.
An assigned target bypasses ranking, not authorization. No match is journaled as
`no_matching_candidate`; never rotate, widen, or retry a completed selection.
Search transport failure releases the claim instead. Deploy the discovery port
and matching Worker code on every consumer before enabling delegated work.

## Diagnostics and verification

Missing Host config/schema/scheduler/bridge or verified runtime mappings rejects
new work. Side-effect-free pre-send unavailability releases its claim; after a
provider mutation is attempted, uncertainty is retained and cannot be retried as
new work. Inspect scoped Host journal progress and original provider facts; logs
must not include artifact text, model replies or credentials.

### Execution-chain logs

Key admission, scope, worker, Host, planner, group, task-command and
artifact entrypoints emit `CONTEXT_COLLAB， ` (full-width comma) with
`state=entered/returned` and elapsed time. Exceptions and handled failures use
`CONTEXT_COLLAB_ERROR, ` (ASCII comma). Todo `platform_auto` chains use
`CONTEXT_COLLAB_NEW， ` / `CONTEXT_COLLAB_NEW_ERROR, ` so proxy-mode incidents
are separable from ordinary DSL execution. Recoverable candidate skips and pump
failures keep WARNING severity; cancellation is INFO and rethrown. A normal
method return is not evidence that a task completed.

Filter by `collet_id` in the bounded JSON `fields`, then `operation_id`, `kind`,
`task_id`/`attempt_id` and `bot_id` where available. Task-local diagnostic context
propagates through async calls and IO threads, is reset on exit (including
failure/cancellation), and is never stored on the singleton Host. Before a
Collet exists, use its `profile_id`; `dsl.collet.activated` and
`mode_decision.pending_created` associate the persisted Collet ID. Exceptions
include `error_type/error_site` and the explicitly wrapped root
`cause_type/cause_site`, never exception messages or traceback locals.

| Marker / safe reason | Distinguishing evidence and next check |
| --- | --- |
| `todo.candidates.summary` / `todo.candidates.excluded` | Business hook listing and exclusion counts; inspect Todo eligibility/membership, not public discovery. No Space IDs enter generic collaboration logs. |
| `dsl.candidate_scope.resolved` / `empty_candidate_scope` | Scope kind and count; empty allowlist fails at G1 preflight, before the production Host. An empty scope need not surface as `CollaborationHostNotReady`. |
| `dsl.candidate.rejected`: `bot_address_not_found`, `bot_address_ambiguous` | Exact candidate reference and address failure type/site; check current address/owner uniqueness. |
| `dsl.candidate.skill_rejected`: `missing_active_skill`, `ambiguous_active_skill`, `historical_skill_mismatch` | Ordinary-DSL Bot, required skill name and match count; inspect active installations, not desired config. Historical bindings remain exact. Platform_auto does not emit this admission diagnostic. |
| `dsl.candidate.runtime_probe` / `dsl.candidate.runtime_verify`; `runtime_mapping_unverified`, `skill_check_timeout` | Probe/verify failure site, or valid flag and mapping status; inspect actual engine mapping readiness. No raw probe/evidence is logged. |
| `dsl.candidates.summary` / `candidate_time_budget_exhausted` | Pool, checked, rejected, duplicate and eligible counts plus time-budget exhaustion. Ordinary DSL raises `no_verified_candidates`; platform_auto reports `no_candidates` because skills are not admission evidence. |
| `dsl.candidate.sender_excluded` / `dsl.candidates.workers_ready` | Platform sender filtered from execution workers. `no_worker_distinct_from_sender` means none remain; `insufficient_eligible_bots` gives eligible/required counts. |
| `dsl.host.prepare`, `dsl.decision.prepare`, `dsl.group.prepare` | Read-only preparation failure, with phase and cause/site. `no_planning_decision_bot` distinguishes an empty planning pool; `bcs_credential_unavailable` distinguishes a missing sender credential. |
| `dsl.decision.invalid_reply` / `dsl.decision.provider_failed` | Invalid structured decision or a terminal failed run; no model output is printed. |
| `dsl.worker.preflight` / `dsl.worker.execute` / `dsl.worker.commit` | Locate the failed phase by operation ID. Preflight/HostNotReady remains releasable; attempted provider effects retain UNKNOWN as before. `dsl.worker.operation_committed` follows the durable transition only. |
| `dsl.pump_failed` | Per-Collet isolation boundary, now including safe root cause/site; search preceding operation/Bot diagnostics rather than inferring a cause from the wrapper class alone. |
| `mode_decision.fallback` / `mode_decision.selected` / `mode_decision.assistant_result` | Prediction failure, persisted selected mode and proxy-mode assistant Bot ID. `assistant_result` contains the actual bounded reply (at most 16 KiB) for incident triage; it is not persisted. |

Normal entries require INFO logging. Failure/rejection reasons remain available
at WARNING/ERROR, even when INFO is disabled. The
[diagnostic tests](../../../../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_runtime_diagnostics.py)
cover correlated candidate rejection, empty/sender-only scopes, preparation,
pump causes and UNKNOWN no-resend behavior. These logs improve diagnosis; they
do not establish the root cause of a previously observed live failure or repair
missing deployment prerequisites.

The [native Host tests](../../../../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_production_host.py)
and [trusted-network HTTP bridge tests](../../../../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_production_bridge.py)
use real local SQL, native services and real HTTP adapters with simulated external
transports. They do not constitute a live Bot/Gateway/BCS or production DB test.

## Context Boundary

```yaml
purpose: Bridge durable collaboration effects to scoped real Bot/BCS execution and attributed, provenance-checked task evidence.
provides:
  - ProductionCollaborationHost
  - HostCandidates
  - PublicBotCandidateDiscovery
  - HostJournal
  - HostArtifacts
  - TaskBridge
consumes:
  - CollaborationHost
  - CollaborationTaskBridge
  - DatabasePlugin
  - OpenApiBotDeliveryPort
  - BcsClientPort
  - BcsBotTokenProvider
  - BotAddressResolverProtocol
  - PublicBotCandidateDiscovery
  - BotCapabilityStateReaderProtocol
  - SkillsPoolLayoutRepositoryProtocol
  - SkillsPoolRuntimeProtocol
internal_dependencies:
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.task.repository
  - agentclaw.community.core.task.task_context.task_artifact
  - agentclaw.community.core.task.task_runner.client
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.bot_public
  - agentclaw.community.core.repository.protocols.skills_pool
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool
  - agentclaw.community.core.workspace
  - agentclaw.community.core.errors
```

### Change impact

DSL admission, harness recovery, internal task reporting and existing delivery/BCS
providers must agree on frozen task identities, name-only/legacy-exact skill shapes and
original-operation semantics.
Changes affect DSL task reporting but do not change legacy product reports,
commission A2A authentication, generic Bot APIs or the platform-wide Plugin API.
The internal bridge wire keeps its `bot_id` for frozen-member attribution, but
`command_base_url` is no longer a Host setting or worker prompt input. Deploy
Host instructions, capability routing and HTTP/core/DI together. Existing frozen
tasks/receipts are not rewritten; older prompts remain historical evidence and
must not be extended by rewriting published handoff snapshots.
Old signed evidence remains readable; new attribution is not authentication.

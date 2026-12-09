# Production collaboration execution Host

This internal L6 adapter implements the collaboration-owned
[`CollaborationHost`](../../collaboration.py) contract. The L6 DSL interpreter owns
transitions; this Host bridges **real provider operations**, verified Skill
Center/runtime observations and authenticated task results. It does not install
skills, seed templates, grant Bot access or convert legacy executions.

## Execution and authority

- `select`/`recruit` discover within the supplied live `CandidateScope` only.
  An allowlist never invokes public discovery; empty/revoked/error scopes never
  widen. Bot aliases are resolved through the existing address contract, not a
  new Bot repository behavior. The Todo hook remains business-owned: no
  `space_id` enters the Host, interpreter or handoff.
- New tasks bind skills by name only. Every recipient must have exactly one
  active installation with each frozen name; the Host uses that Bot's actual
  installation metadata rather than platform-configured versions/sources. Engine
  mapping verification must be valid and CONVERGED. Desired state, a name or a
  source prefix alone is insufficient. Historical frozen handoffs with exact
  name/source/version retain their original checks and are never rewritten.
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
- The handoff supplies the signed Bot-only HTTP bridge at `command_base_url`.
  The instruction includes the complete unchanged handoff as base64 (safe from
  group mention routing) and overall task objective. Existing offline skill CLIs
  prepare the six command arguments; `read_dependencies` transport unwraps
  `data.dependencies` for CLI checking and supplies actual bodies in
  `data.artifacts`/`data.member_artifacts`. Workers use their normal Gateway Bot
  Bearer credential; Gateway signs the principal. No browser cookie, owner impersonation, caller-supplied actor,
  self-signed header or anonymous legacy report fallback is allowed. The bridge
  independently matches the signed Bot AND current owner to an assigned member,
  and checks task/attempt fences and trusted tenant/environment.
- Artifacts are immutable, scoped UTF-8 text (32 KiB per artifact; aggregate
  verification budget 256 KiB). Their hash, creator, Collet, task and attempt are
  recorded on authenticated upload. The existing `task_artifact` table stores
  canonical `TextContent` and its standard domain hash. A scoped
  `collaboration_dsl.artifact_registered` Event binds the manifest to the signed
  author, Collet, task and attempt; both INSERTs commit in one transaction under
  the Collet lock. Reads require that provenance and compare the actual manifest,
  never authorize from the shared table alone. The shared fields retain the real
  Task ID, Stage node ID, attempt number and provider session; the full Bot alias
  stays in the Event, while the manifest creator is its bounded stable hash.
  A group coordinator uses `read_dependencies` to read `member_artifacts` from the
  same task/attempt before aggregate reporting. Arbitrary remote URLs and legacy
  stage-file IDs are **not** provenance. `read_dependencies` returns actual accepted bodies.
  A separately configured, non-worker reviewer must cover every acceptance
  criterion with supported artifact IDs before completion. Group all/quorum
  also requires distinct authenticated contributors with original shared-session
  delivery evidence; only the coordinator can submit aggregate completion.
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
    "command_base_url": "https://gateway.example/backend/api/v1/collaboration/task/dsl",
    "planner_bots": ["planner-bot-id"],
    "reviewer_bots": ["independent-reviewer-id"],
    "group_sender_bot": "platform-sender-id"
  }
}
```

Planner/reviewer service pools are separate from the existing `context_collab_assistants`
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
2. Explicitly install ONLINE system templates; preserve existing
   frozen snapshots. Set name-only handoff skill bindings and deploy compatible
   task skill CLIs; activate and verify those skills on all eligible workers.
3. Configure real L1 OpenAPI delivery/API grants, BCS client/participant sender
   credential, planning/review Bots and the reachable Gateway bridge URL. Install
   normal Bot Gateway credentials on workers and the signed-principal verifier
   on Backend. Do not put any of these secrets into TaskConfig, DSL or this repo.
4. Deploy DI and HTTP routes together. The production Host binds when its actual
   required outbound ports are installed; incomplete lightweight/legacy profiles
   retain the unavailable fail-closed Host. The harness lifecycle shares actual
   running readiness with admission. Schedule in every intended trusted tenant/env
   scope; a running process alone does not prove other scopes are being pumped.
5. Enable a canary `platform_auto` Todo. Verify selected mode, original Collet
   activation, real provider sessions, authenticated artifact/report receipts,
   accepted stage/overall evidence and final Todo projection. Existing selected
   pending Collets resume admission in place through the harness; **do not create
   duplicate Collets or re-predict already persisted modes**.

Rollback closes new admissions while preserving DSL readers, receipts and
original-route reconciliation/cancellation. Never delete UNKNOWN routes or use
legacy workers to consume DSL state.

## Diagnostics and verification

Missing Host config/schema/scheduler/bridge or verified runtime mappings rejects
new work. Side-effect-free pre-send unavailability releases its claim; after a
provider mutation is attempted, uncertainty is retained and cannot be retried as
new work. Inspect scoped Host journal progress and original provider facts; logs
must not include artifact text, model replies or credentials.

The [native Host tests](../../../../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_production_host.py)
and [signed HTTP bridge tests](../../../../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_production_bridge.py)
use real local SQL, native services and real HTTP adapters with simulated external
transports. They do not constitute a live Bot/Gateway/BCS or production DB test.

## Context Boundary

```yaml
purpose: Bridge durable collaboration effects to scoped real Bot/BCS execution and authenticated, provenance-checked task evidence.
provides:
  - ProductionCollaborationHost
  - HostCandidates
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
  - BotDiscoverServiceProtocol
  - BotCapabilityStateReaderProtocol
  - SkillsPoolRuntimeProtocol
internal_dependencies:
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.task.repository
  - agentclaw.community.core.task.task_context.task_artifact
  - agentclaw.community.core.task.task_runner.client
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.bot_public
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool
  - agentclaw.community.core.workspace
  - agentclaw.community.core.errors
```

### Change impact

DSL admission, harness recovery, signed Bot reporting and existing delivery/BCS
providers must agree on frozen task identities, name-only/legacy-exact skill shapes and
original-operation semantics.
Changes affect platform-auto Todo execution but do not change legacy product
reports, generic Bot APIs or the platform-wide Plugin API.

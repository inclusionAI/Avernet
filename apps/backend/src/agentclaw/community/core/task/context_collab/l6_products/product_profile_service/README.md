# Product configuration and durable rollouts

## Optional collaboration selection (config@3)

The original Product Collet route also accepts a [restricted task HandOff](TASK-HANDOFF.md).
This is an opt-in creation policy, not a new DSL mode or a reusable Profile option.

`create_product_profile(name, stages, *, collaboration=None)` and
`create_product_collet(profile_id, content, *, collaboration=None, mode="manual", candidate_scope_binding=None, candidate_scope=None)` accept
[CollaborationOptions](../collaboration_dsl/README.md). The value is either one
of the four explicit standard mode domain objects owned by [Collaboration modes](../collaboration_mode/README.md) (`CollabModeWorkflow`,
`CollabModeReact`, `CollabModeHandOff`, `CollabModeOpen`) with parameters, or
complete inline DSL. The old collaboration-template selection is not a public
input. All other product methods and URLs remain the same. The legacy description
below applies when the final definition is config@1/@2; it is not a restriction
on the explicit config@3 branch. [The internal adapter](../collaboration_runtime/README.md)
owns frozen standard-mode/DSL expansion, Collet override/receipt rules, platform
skill bindings and independent SQL storage. Query, interactive, review and Stage messages route by the actual
Collet engine. `query_collet_rollout` returns the same `ColletRollout`/
`StageRollout` domain objects for either engine. A DSL `all_rollout=false` list has
one current head per root, and its single `current_rollout_id` is the first root's
latest head for presentation/interaction focus; it does not name a sole winner or
replace the multi-root list. A pending platform_auto Collet has no rollout yet and
returns an empty list with a null pointer. The list's `execution_engine` metadata
identifies the wire result only and does not create a second rollout domain type.

An explicit standard mode can create a Collet with `profile_id=None` (HTTP: omit
`profile_id`). No Profile row or prerequisite Profile request is created. The
runtime freezes the selected definition directly on the Collet; the result's
`product_profile_id` is null. Without a Profile, `product_key` defaults to
`agent_collaboration` and bindings to `{}`. The caller must provide any inputs
required by its selected mode (for example workflow bindings or discussion bounds).
Explicit standard-mode multi-rollout creation defaults `max_rollout_num` to 1;
a supplied count wins. Open discussion has one root and does not accept that
parameter. Profile inheritance, inline DSL and existing frozen definitions retain
their prior semantics.

For the Todo product, **without an explicit standard mode**,
`mode="platform_auto"` commits a pending Collet and returns before assistant
prediction. It requires a server-side named candidate scope binding and accepts a
request receipt but no chosen collaboration definition. `profile_id=None` is valid:
no Profile is created before prediction or during admission. The selected definition
is frozen on the same Collet in the `todo` namespace. Supplied historical Profiles
remain supported and must be ONLINE config@3 Todo Profiles. The
[delegation contract](../collaboration_runtime/README.md#todo-platform-auto-delegation)
owns the three allowed modes, strict assistant JSON, default central relay,
original-user delegation and G2 recovery. An explicit standard mode bypasses
prediction even with `mode="platform_auto"`; that invocation still requires the
trusted candidate binding and admission checks.
No predictor service is required for an explicit choice. Ordinary HTTP callers
retain `manual`; this optional library parameter does not add a Product HTTP route.

An ordinary manual Collet can carry one explicit `candidate_scope` of
`CandidateScope("allowlist", ...)` when a trusted request context has already
selected its participants. The HTTP transport exposes the same choice as
`candidate_scope: {kind:"allowlist", bot_ids:[...]}`, bounded to 100 unique
nonblank IDs. It is mutually exclusive with `candidate_scope_binding`, is rejected
for `platform_auto`, and an empty list is rejected before a Collet is created.
The runtime freezes the allowlist in the Collet snapshot and resolves it after
restart through the product-owned `product_collet_candidates` hook; task text,
assistant output and DSL parameters can never select it. Runtime Bot identity,
active-skill and delivery-capability checks still apply independently. Omitting
the field keeps the public candidate policy described by the Host boundary.

The trusted deployment-network HTTP route may additionally send
`initiator_bot_uuid`; delivery maps that field to
`CandidateScopeBinding("initiator_bot_space_candidates", <bot_uuid>)`, never to
the library actor. The hook resolves a live owner-scoped Bot: a Space-owned
initiator yields all live Bot-degree candidates in that Space, while an initiator
with no Space yields the public pool. An unknown/inactive initiator, an
incomplete Space listing or an unavailable installed Bot repository of the same
tenant/environment fails closed and never widens to public discovery.


Owner: Backend `context_collab` L6. The [Service API](contracts.py) has eight async
methods, implemented by [ProductProfileService](service.py). A separate
`ProductProfileConfigAdminProtocol` / [ProductProfileConfigAdmin](config_admin.py)
exposes login-only cross-scope config replacement; it is not an additional ordinary
runtime operation. Canonical
[ProductProfile](../product_profile.py) contains only `id/name/composition/stages`.
`composition` records exact L5 Method contracts/policies; public creation takes
only `name` and strict [YAML](stages_yaml.py) `stages`, installing the product-owned
interactive MultiRollout NEST Swarm composition. YAML is the sole, static workflow
DAG input; no planning Agent chooses or changes that graph. Required Methods are
selected, optional Methods are validated and retained but never implicitly activated.

The [G2 Collet runtime harness](../../g2_keep_reliable_live/harness/README.md)
is an automatically scheduled sidecar using this same `interactive` API under an explicit system identity.
Human input is audited before planning through `ProductInteractionActivity`,
so slow/failed calls count as activity; automated feedback does not. The harness
guide owns its idle thresholds, 10-minute missing-work recovery rule and durable
delivery semantics. L6 supplies its [SQL adapter](../persistence/collet_harness.py)
for product facts and atomic claims/results, not a second supervision loop;
Product/L5 services retain all execution transition authority.

## Context Boundary

```yaml
purpose: Authorized product configuration, restricted Profile lifecycle edits, and durable rollout orchestration.
provides:
  - ProductProfileServiceProtocol
  - ProductProfileService
  - ProductProfileConfigAdminProtocol
  - ProductProfileConfigAdmin
  - ProductProfileRecord
  - InteractiveResult
  - ReviewApprovalResult
  - ProductShutdownResult
  - StageRolloutDetails
  - ProductProfileRepository
  - CurrentColletView
  - ProductProfileConfigRepository
  - ProductInteractionActivity
  - default_composition
  - InitiatorBotSpaceCandidateScopeHook
consumes:
  - ProductRuntimeAuthorization
  - ProductProfileConfigRepository
  - ProductInteractionActivity
  - RolloutExecutionPort
  - RolloutInteractionPort
  - StageSessionMessagesPort
  - MultiRolloutController
  - TaskConfigRepositoryProtocol
  - OpenApiBotDeliveryPort
  - RolloutIdentityPort
  - BotRepository
internal_dependencies:
  - agentclaw.community.core.errors
  - agentclaw.community.core.repository.protocols
  - agentclaw.community.log
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.task.task_runner.client
  - agentclaw.community.core.task.task_config
  - agentclaw.community.core.task.task_center.duty_candidate_catalog
  - agentclaw.community.utils.avernet_tenant
```

### Change impact

HTTP delivery injects the API reexport, not a concrete service. DI binds scoped
SQL persistence and fail-closed external capabilities. L5 owns allocation,
run observation, progress acceptance and rollout transitions; it never imports
L6. L4 values do not import L5/L6. Changes affect the product HTTP schemas,
worker/report consumers, runtime/message adapters, receipts and SQL snapshots.
Profile creation also consumes environment-scoped Task configuration and the
Bot identity/delivery ports for prerequisite-skill instructions.
Legacy v1 shapes have explicit names and cannot mutate v2 runtime tables.

### Caller scope and invocation identity

The eight methods do not accept `context` or `request_id`. HTTP delivery binds the
task-local G1 [`actor_context_scope`](../../g1_secure_govern/actor_context.py).
Login-protected routes use the shared authenticated human dependency. Two
delivery paths instead bind fixed deployment-network system identities without a
browser Cookie: the internal context-collab rollout GET uses the
`system:product-runtime-ingress`/`product_query` reader, and the original
`POST /products/collets` route uses the same principal with source
`product_create`. Neither is owner impersonation or a global anonymous fallback.
Their [delivery contract](../../../../../adapters/http/task/context_collab/README.md#product-creation)
requires restricted deployment ingress and retains G1 authorization and trusted
tenant/environment scope. Library callers must establish a trusted scope
around calls. An unbound caller is denied,
never treated as the stored owner. The scope is restored on success and error,
including nested/concurrent callers; singleton services do not retain an actor.
Tenant/environment keep their existing trusted scope and cannot be supplied in
the request body. The actor carrier is transport-free and does not authenticate
unverified claims itself. The default Product runtime authorization validates the
trusted caller, not ownership equality: authenticated callers in the current
tenant/environment can create/update, query rollouts and Stage messages, review gated stages, interact,
dispatch and report. Stored ownership remains execution/audit metadata and is
never substituted for the actual caller in receipts or report audit. Candidate
Bot identity validation and runtime/evidence capability checks remain independent.
A Stage may execute on another user's configured Bot; no equality between the Bot
owner, Collet creator or current caller is required. This does not change legacy
L4 Task/Method governance or grant unrelated resource access.

Creates generate internal receipt identifiers. Repeating a Profile create with the
same name in the same trusted tenant/environment returns the existing Profile. The
caller must make the stable name identify immutable configuration (for example a
BotTeam revision or one direct-Bot Todo); creation does not compare or replace
stored stages. Interventions instead require a caller-generated `interactive_uuid`:

```python
await service.interactive(collet_rollout_id, interactive_uuid, interactive_context)
```

The UUID is an opaque, nonblank string bounded to 128 UTF-8 bytes. Keep it stable
for every retry of the same intervention; use a new UUID for a new intervention.
Within the trusted tenant/environment and actor, the same UUID with identical
rollout ID and feedback returns the persisted original `InteractiveResult`, even
after a successor rollout or later state change. Reusing it for different content
or a different rollout conflicts. Current authorization always precedes replay.
The result, state changes, successor identities and cancellation/advance intents
commit atomically; repeated calls cannot add another committed side effect.
Receipts survive service/process reconstruction. For ordinary serial profiles,
concurrent duplicates may compute
a proposal more than once. The proposal capability may persist its planning
conversation reservation/binding, but cannot mutate workflow state, accept a
feedback decision or dispatch/cancel worker runs itself.

`interactive` no longer accepts `expected_revision`: it captures the loaded
revision internally and uses SQL CAS. A competing distinct write still conflicts,
not silently reapplies a stale proposal. A duplicate losing CAS re-reads its
committed receipt before returning; it does not rerun the proposal. New UUIDs
cannot control a superseded rollout. `limit` remains bounded. This signature
change is breaking: remove old `context`/`request_id` and interactive
`expected_revision` fields; HTTP interaction bodies contain only `interactive_uuid`
and `interactive_context` (unknown body fields are rejected). No SQL migration
is required for that signature change; existing receipts and independent Bot progress replay semantics are
unchanged.


## Exceptional config administration

`ProductProfileConfigAdminProtocol.replace_config(profile_id, config)` is a
separate maintenance capability, bound to a narrow config-only SQL repository.
It requires a trusted authenticated human actor, including for library/repository
callers, but deliberately checks neither super-admin membership nor target Profile
ownership/access. Every logged-in human may replace any reachable **legacy**
Profile across tenants and environments, including ONLINE Profiles. Non-legacy
engine rows are rejected before writing; this config@1/@2-only tool cannot
downgrade a config@3 DSL Profile or change its engine. The retained `Admin` API
name is for import/DI compatibility, not an administrator permission requirement.
It validates the entire versioned YAML config and stores the supplied text
verbatim. The repository selects by primary key without tenant/environment or
lifecycle restrictions; this exception is not available on the eight ordinary
runtime methods or the existing Profile edit.
Only `config` changes, not audit, lifecycle, scope or timestamp columns. The
repository intentionally does not parse the previous config so a broken Profile
can be repaired. Missing IDs fail, commit failures roll back, and successful
operations emit payload-free application audit logs.

The [internal HTTP contract](../../../../../adapters/http/task/context_collab/README.md#authenticated-config-only-replacement)
owns request/response examples, auth, limits, database reachability and rollback.
This operation does not grant access to a separate prod database, create runtime
work or migrate existing task state. In the five-table path, later queries use
the current Profile; structural Stage changes can make existing Collets invalid.
Ordinary lifecycle updates retain their existing isolation and frozen-ONLINE rules.

## Candidate prerequisite-skill instructions

After a new Profile is committed, or a same-name creation returns its existing
Profile, [candidate skill preparation](candidate_skills.py) reads
`task_config(config_name="to_do_task_pre_install_skill", env=<current deployment environment>)`.
The configuration must use `config_type="single_string"`; `config_value` is a
JSON-encoded message string, as written by the Task Config API. The decoded
message is sent verbatim, not treated as a skill list or wrapped in another
prompt. Missing or whitespace-only values disable these messages. Malformed
configuration and database read failures remain errors; no message contents or
provider exception payloads are logged.

Only `type: bot` candidates from the **persisted** YAML stages are notified.
Repeated candidates across stages, including bare/owner-qualified aliases that
resolve to the same Bot/owner/runtime identity, receive one message per call.
Identity resolution uses the existing Bot repository adapter; delivery uses the
existing OpenAPI Bot port with the actual owner and lifecycle metadata. The
instruction starts an independent Bot message: it does not create a Collet,
reuse a Stage session, report an Event, wait for installation or prove that any
skill is installed or active. Runtime participation/Skill Center grants are not
created or bypassed.

A configured message requires installed identity/delivery capabilities. Known
Bot delivery failures are recorded without private details, the remaining
recipients are attempted, and the call fails explicitly. The already saved
Profile is not rolled back. Retry creation with the same name: caller-supplied
replacement YAML is still ignored, while the saved candidates are retried with
stable provider message IDs scoped by tenant, environment, Profile, resolved
recipient and message content. The OpenAPI provider deduplicates those IDs;
there is no local success cache or new background scheduler. Changing the
configured instruction creates new IDs on a subsequent create call. This is
message-submission idempotency, not exactly-once installation. Profile updates
and Collet creation do not send these instructions.

DI binds this collaborator explicitly. Without a configured instruction, Profile
creation still works without Bot runtime capabilities; with one, notification
failure is visible even though Profile persistence has already succeeded. No
DDL, HTTP body or response-field change is required. See the
[creation/notification tests](../../../../../../../../tests/community/core/task/context_collab/product_profile_service/test_candidate_skills.py).

## Creation, queries and revision metadata

- `create_product_profile(name, stages)` creates the [default
  composition](configuration.py) internally and validates only the structural
  Method/YAML configuration. New Profiles are persisted as `ONLINE`; no separate
  publish transition is needed before Collet creation. Existing same-name Profiles
  retain their stored lifecycle status. Runtime execution, evidence, adaptation,
  isolation and MultiRollout notification capabilities are not required until a
  Collet is created. Configured prerequisite-skill messages separately require
  Bot identity/delivery during Profile creation, as described above.
  Callers cannot supply or override a composition; the stored/returned
  ProductProfile still includes it. Creation is name-idempotent within the
  authoritative tenant/env scope: when the exact name already exists, the service
  returns that Profile unchanged without creating a second row or updating its
  configuration. A concurrent creator takes the locked row that wins and returns
  it as the committed name owner.
- The HTTP input `stages` remains a YAML string. New five-table writes use
  `product-profile/config@2`, whose `stages` field is a readable structured YAML
  list. Reads reconstruct the `ProductProfile.stages` YAML string from that list;
  caller indentation, comments and line wrapping are therefore not durable data.
  Existing `product-profile/config@1` string-stages rows remain readable.
- `update_product_profile(profile_id, ...)` is a restricted edit/lifecycle method.
  The trusted caller is validated without an owner-only restriction. DRAFT
  Profiles may change `name`, `description` and `stages`, and may transition to `ONLINE`.
  `ONLINE` Profiles may transition only to `OFFLINE`; content edits are then
  rejected. A renamed Profile may not take a name already used by another Profile
  in the same authoritative scope. `DRAFT -> OFFLINE`, `OFFLINE -> ONLINE` and
  same-status-only no-op
  patches are not accepted. An update re-validates stage YAML and rewrites the
  closed `config@2` document without accepting a caller composition. It updates
  only `modifer` and never rewrites `creator`.
- `create_product_collet` validates that the persisted Profile can be executed
  with the installed runtime and evidence capabilities, then commits the Collet,
  independent first rollout/stage IDs, actual MethodBinding/relations, owner,
  frozen policy/graph, receipt and initial advance intent together. Network IO is
  never inside that transaction.
- `query_collet_rollout` is read-only and returns `list[ColletRollout]`. Its list
  result carries technical `revision`, `current_rollout_id`, `stopped` and
  `execution_engine` attributes; these are not domain fields. The DSL runtime maps
  persisted Task/attempt facts through the same staged `ColletRollout` shape. HTTP
  returns the metadata alongside `rollouts` in its Envelope data. The default
  `all_rollout=true` returns history; `all_rollout=false` returns only the persisted
  current pointer, not the last/largest ID. The repository seam supports a focused
  current read (`get_current_collet`) so the relational implementation selects the
  persisted current rollout and only its stages in SQL rather than loading all
  history and filtering in memory. Replanning skills explicitly use the
  current-only view; history consumers retain the existing default. Both views
  retain G1 read checks, including for the fixed internal read principal; a denied
  query remains forbidden and cannot trigger dispatch or persistence writes.
- `interactive` authorizes and checks the UUID receipt before rejecting a new
  intervention on a superseded rollout. It invokes a trusted proposal capability
  on a detached copy and commits against the internally loaded revision.
  RE_DO/OPTIMIZE invalidate
  targets and successors and create fresh IDs. Accepted unaffected evidence can
  be reused explicitly, but not its session ID. SHUTDOWN persists a stop fact
  and cancellation intents, then projects active Collet/current Rollout statuses
  to the existing `RUN_FAILED` terminal enum for readers. Existing terminal
  outcomes and running Stage status remain factual; a Stage fails only after
  provider cancellation is actually confirmed.
- `request_shutdown(collet_id, shutdown_uuid)` is the library-facing whole-runtime
  stop operation. It avoids duplicate Product stops for an already-stopped Collet.
  For the ordinary runtime it first commits the stopped fact, cancellation intents,
  and a stable receipt atomically; only the request that committed that state then
  makes one best-effort `请停止当前待办任务的执行。` interaction. That command is the
  canonical `EXPLICIT_STOP_COMMAND` defined next to the explicit-stop consent
  grammar in `l5_methods/feedback_shutdown.py`, so the generated stop is judged
  like a human stop request instead of being rejected by the fail-closed grammar.
  The interaction result or failure cannot undo the stop or trigger another send.
  DSL collaboration retains its typed `{"kind":"stop"}` command. Todo cancellation
  retries only when the durable stop write itself is not confirmed, without
  exposing an intermediate Product state.

  DSL stop may also supply `settle_routeless` in the typed JSON command. It is
  not a retry or replacement for reconciliation: the caller must supply the exact
  dispatch attempt, member and original operation for a still-`UNKNOWN`, routeless
  `CANCEL_PENDING` delivery after establishing the external side-effect fact. The
  runtime journals the settlement and can terminalize cancellation without
  inventing a provider route or issuing another provider call.
- `approve_stage_review(stage_rollout_id, review_id)` is the only explicit
  transition out of a review-gated stage. It validates that the frozen Stage
  spec has `review_required: true`, the Stage is currently `REVIEWING`, and the
  Collet is not stopped or beyond its MultiRollout deadline. A successful call
  changes the Stage to `ACCEPTANCE_SUCCEED` and commits a durable advance intent,
  but does not dispatch it inline. `review_id` is an opaque caller-generated
  UTF-8 string bounded to 128 bytes; the same ID, payload and actor replays the
  committed `ReviewApprovalResult`, while a different payload conflicts. This is
  a protocol operation for the Todo product orchestration, not a new browser-facing
  Product HTTP route.
- `query_stage_rollout_details` loads and authorizes the stage before reading its
  stored real session/provider/Bot/owner/runtime route. An unbound session is
  explicit; provider errors never become empty messages or SQL Event fallback.
  Limits are 1–200; ordering is provider-defined and completeness is unknown.

Inline POST bodies are bounded to 2 MiB before JSON parsing (including streamed
requests); individual domain content remains bounded to 256 KiB.
Creation paths emit operation-scoped INFO diagnostics for start, validation,
authorization, MultiRollout setup, and persistence. Failures log the failed step,
exception type/message, and stack; raw stages/content are not logged, only bounded
byte sizes.
HTTP base: `/api/v1/collaboration/task/products`. Routes are `POST /profiles`,
`PATCH /profiles/{profile_id}`, `POST /collets`,
`GET /collets/{id}/rollouts`, `POST /rollouts/{id}/interactive`, and
`GET /stages/{id}/messages`. Auth context and tenant/environment are not body
fields. Inline configuration and feedback bodies are redacted in error logs.

The [internal context-collab adapter](../../../../../adapters/http/task/context_collab/README.md)
also exposes `POST /api/v1/collaboration/task/context_collab/product_profiles`,
`POST /api/v1/collaboration/task/context_collab/collets` and
`GET /api/v1/collaboration/task/context_collab/stages/{stage_rollout_id}/messages`.
These aliases retain the authenticated actor scope, creation body limits and
bounded message `limit`. The same adapter also exposes the rollout query and
interactive feedback. Both rollout GET paths bind the fixed internal reader rather
than resolving login; the context-collab interactive suffix remains login-protected.
On the original `/products` surface, `POST /collets`, both read routes
(`GET /collets/{id}/rollouts` and `GET /stages/{id}/messages`) and the original
`POST /rollouts/{rollout_id}/interactive` use fixed deployment-network actors:
`system:product-runtime-ingress/product_create`,
`system:product-runtime-ingress/product_query`, and
`human:product-runtime-ingress/product_interactive`, respectively. Profile
management remains authenticated. These aliases and route-specific identity
bindings do not change service bindings, storage or worker scheduling.

### Stage execution instruction

Each Stage in the `stages` YAML accepts an optional `stage_instruction`. It is
text limited to 4,000 characters and defaults to an empty string. It is execution
guidance, not `completion_gate`/acceptance and not a review gate. For example:

```yaml
stages:
  - name: requirement_analysis
    candidates: [{type: bot, uuid: worker}]
    depends_on: []
    stage_instruction: |
      Read the original request first and record unresolved questions.
    acceptance: {condition: requirement understanding is complete}
```

The compiler keeps the field in `CompiledStage`. A nonempty value is stored in
the readable `product-profile/config@2` stage graph and in each frozen runtime
snapshot; an empty value is omitted to preserve the old wire shape. Old
config/snapshot rows without the field decode as an empty instruction, so no SQL
migration is required. New Stage dispatches prepend a nonempty instruction to the
readable task description before the original Collet text; existing frozen
unknown-delivery inputs are not rewritten. The instruction is still not completion
reporting, acceptance verification or the candidate prerequisite-skill message.

### Stage-level manual review

Each Stage in the `stages` YAML accepts optional `need_manual_review: true|false`,
defaulting to `false`. This is a strict boolean, not a quoted string, number or
null. It controls executor completion reporting and is independent of the
Product-level `review_required` gate: the latter turns successful acceptance into
`REVIEWING` until `approve_stage_review(...)`. Neither field aliases or overrides
the other; both policies can be enabled on the same Stage. Unknown fields remain
rejected. For example:

```yaml
stages:
  - name: player-one
    candidates: [{type: bot, uuid: worker-one}]
    depends_on: []
    need_manual_review: true
    acceptance: {condition: continue the idiom chain}
  - name: player-two
    candidates: [{type: bot, uuid: worker-two}]
    depends_on: [player-one]
    acceptance: {condition: continue from player-one}
```

The normalized Profile config stores enabled review flags, and runtime
reconstruction, snapshots and successor dispatch preserve them. Default/explicit
`false` is omitted from serialized config/snapshots to retain the old shape;
missing flags read as `false`. No SQL column/DDL migration is needed. New task text
supplies the actual flag alongside `stage_rollout_id`, including OPTIMIZE
continuations. Previously frozen dispatch text is not rewritten.

With `true`, the executor uses `context-collab-report report
--need-manual-review true` and reports normal completion as `RUN_FINISHED`, real
artifacts and empty `acceptances`. It does not decide approval. The engine saves
that completion without scheduling the next Stage; queued worker ticks leave the
review wait intact. A trusted human review then reports `ACCEPTANCE_SUCCEED` or
`ACCEPTANCE_FAILED` using the same Stage ID and a **new** `request_id`. It can
send `artifacts: []` to retain the executor's existing output and file IDs; a
nonempty list fully replaces that output, not merges it. The original review
event/receipt remains unchanged. Only successful acceptance enables dependents. The existing trusted ingress and
reporter authorization are unchanged; the flag is not a new identity boundary or
an additional review endpoint. With `false`, the Bot retains self-acceptance
reporting. Actual execution failures remain `RUN_FAILED` in both modes.
Human acceptance of a completed manual-review Stage is not limited by the old
execution lease; active-generation, delivered/non-revoked allocation, evidence,
CAS and any configured controller deadline still apply. Other reports still
require a live execution lease.
Deploy the backend event support and updated reporting skill together before
using manual-review Profiles; older backends reject `RUN_FINISHED` reports.

### Directed Method relation endpoints

`MethodRelationTemplate(source_method, target_method, relation)` describes a
source → target edge, not a generic parent/child relationship. `relation` owns
its meaning: for `NEST`, the source Method contains the target Method. Other
relations do not acquire containment semantics from their endpoint names.

Stored/returned composition objects and the standalone value codec use
`source_method` and `target_method`, not `parent_method`/`child_method`. Profile
creation no longer accepts a composition at all; HTTP rejects even a correctly
encoded caller composition as an extra field. The value codec still rejects
old, mixed and unknown fields. Persisted v2 Profile
reads alone translate the exact old tagged relation shape before strict decoding;
new writes use the new names, and reads never rewrite stored history. Ambiguous,
partial or unknown legacy shapes are rejected. No SQL DDL change is needed for
this endpoint rename. Existing L5 `parent_binding`/`child_binding` edge fields,
edge identities, direction and runtime snapshots are unchanged. Retained v1
storage also preserves its canonical bytes and digests; see [its storage
contract](../PROFILE-STORAGE.md).

Deploy compatible v2 readers before enabling new composition writes; old readers
cannot consume the new endpoint keys. Rollback requires stopping new writers and
retaining a compatible reader, not rewriting immutable configurations.

## Human-feedback replanning

The current five-table path uses the [L5 replanning contract](../../l5_methods/REPLANNING.md)
for new authenticated `interactive(...)` feedback on the current non-stopped
rollout in any execution/acceptance status, including `CREATE`, `RUNNING` and
`RUN_FINISHED`. It reads the dedicated Bot from `task_config.to_do_task_re_plan_bot`
(`single_string`), never from a failed Stage's candidate list. One durable planning
session is retained per Collet across interventions, callers, successor rollouts
and process reconstruction; it is not a worker session. The backend's first
message is labeled readable text containing the Collet ID, original task and
current feedback. Once the planning session is bound, all later messages contain
only the verbatim current user feedback in that same session; they repeat neither
the task nor a JSON envelope. Unresolved first-delivery retries retain the initial
handoff and reserved message ID. The installed `context-collab-replan` skill
retrieves current task context and complete
Stage names through the deployment-network trusted context-collab rollout-query
API (no browser login required) with `all_rollout=false`
and distinguishes plan changes from
consultation/chat. Consultations answer in `reason` with overall/all-Stage
`DO_NOTHING`, even after failure, and cannot schedule a rerun. Read failures cannot
justify invented current facts or plan changes; a no-op still requires complete
known Stage names. A failed first read cannot bypass the strict Stage-coverage
check. Concurrent changes remain subject to the existing receipt/CAS boundary.
Strict `todo-replan@1` parsing retains the same fields and four overall/per-Stage
actions. Overall and per-Stage `SHUTDOWN` require an explicit current stop request,
never failure or the planning Bot's judgment. Mixed optimize/redo keeps separate
Stage intent; any Stage shutdown requires overall shutdown (the DAG cannot skip
a node). No backend/skill path can change frozen candidates, topology or acceptance.
Structured decisions survive in receipts and successor context. On the five-table
path, versioned successor context retains overall action and original Collet text.
`previous_context` retains a bounded copy of the immediate predecessor decision:
its nested `previous_context` is replaced by the original task text. Full history
remains in predecessor rollout rows and receipts, not recursively escaped JSON.
Existing versioned envelopes remain readable and are compacted when used to build
a new successor; no historical row is rewritten.
`OPTIMIZE` inherits corresponding old worker sessions (unless a Stage explicitly
chooses `RE_DO`); `RE_DO` starts fresh. Continued messages contain only the current
Stage's concrete adjustment. Fresh redo messages contain original Collet text and
that Stage's adjustment; dependency escalation never discards a nonblank business
requirement. Raw feedback remains audit history. Accepted unaffected DO_NOTHING
Stages carry evidence without a send, with legacy-readable empty execution columns
and current identity projections restored from the carry audit. Both worker
message forms are flattened text, not iteration JSON;
new Stage/run IDs and report reminders remain mandatory. See
[successor execution](../../l5_methods/REPLANNING.md#successor-execution-and-worker-messages).
Shutdown also
commits a stop Event so reads/reconstruction cannot silently resume the Todo.
Previously committed UUIDs still replay their results; new hosted feedback after
shutdown is rejected. Active-task feedback invokes the planner rather than a
status-based informational no-op. Historical no-op receipts remain replayable;
a new evaluation requires a new `interactive_uuid`. The Bot call stays outside
transactions and existing receipt/CAS fencing remains in force. This is not an
automatic failure retry or an automatic post-success optimization. See the linked contract for configuration,
output fields, validation and the retained legacy MultiRollout admission limits.

## Runtime and authority

[SwarmStagesPolicy](../../l5_methods/method_policies.py) selects execution/evidence
capabilities and explicitly chooses `stages` or `owner` overall acceptance. It
contains no graph. Legacy `SwarmWorkflowPolicy.workflow` is rejected on the new
creation path rather than silently overriding YAML. The explicit [migration
preparer](migration.py) checks candidates, dependencies and reviewed condition
mappings before extracting the legacy graph; it does not authorize migration.

[RolloutEngine](../../l5_methods/rollout_engine.py) runs at most one serial step.
A host schedules [RolloutIntentWorker.run_once](../../l5_methods/rollout_worker.py)
in the intended tenant/environment. The public app does **not** silently start a
new background scheduler. The same engine's `report(ProgressEvent, ReportContext)`
is the independent ingress; it is not a direct additional ProductProfileService method.
The separate [RolloutProgressServiceProtocol](../../l5_methods/rollout_progress_protocol.py)
is DI-bound to that engine. Its [HTTP ingress](../../../../../adapters/http/task/context_collab/events.py)
is only `POST /api/v1/collaboration/task/context_collab/events`. It is trusted
deployment-network ingress and does not resolve a browser login or sign the
runtime Bot. Delivery delegates to `report_internal`, which resolves the stage's
persisted product owner and binds that owner as the trusted `product_progress`
actor for both runtime failures and acceptance facts. Tenant comes from the
shared internal middleware, never from report body/query/header claims.
The body carries only `event/request_id`; `attempt` and `expected_revision` are
removed from both HTTP and `ReportContext`. Use `ReportContext(actor, request_id)`
for library calls. The service resolves the persisted attempt by stage ID and
captures the loaded aggregate revision for CAS, rather than asking the reporting
Agent to discover either value. Successors get new stage IDs. Allocation, lease
and evidence checks remain enforced, with the completed manual-review exception
[described above](#stage-level-manual-review). `ACCEPTANCE_SUCCEED` and `ACCEPTANCE_FAILED`
directly settle a validly dispatched Stage in `CREATE`, `RUNNING` or `RUN_FINISHED`,
without waiting for runtime completion. `RUN_FINISHED` is additionally accepted
as an execution-completion event with artifacts and empty `acceptances`, without
advancement or an approval claim. Receipt identity retains the event/stored-attempt, not that revision:
unchanged requests replay after subsequent writes; CAS-conflicted duplicates
re-read their receipt without redispatching.
A competing distinct write still conflicts, and the same unchanged request can be
retried against freshly validated state. Existing revision-free receipts remain
replayable after removing the caller attempt. Older revision-bearing receipts are
not rewritten; reconcile their committed results rather than blindly resending.
The former `POST /api/v1/collaboration/task/product-progress` route is removed
(404); clients must change route/authentication. Actor-scoped receipts are not
migrated from Bot to human identities, so a previously committed Bot report must not be blindly
resubmitted as a new user report. Trusted Bot library callers retain their
allocated-executor/evidence checks. The old commission A2A report route remains
v1-only and keeps its own Bot authentication; it cannot write v2 state.

Stage dispatch uses the [L5 readable task-input contract](../../l5_methods/README.md#stage-dispatch-input):
`input` and the actual Bot message share task description, direct-predecessor
artifact information and the current Stage's YAML acceptance conditions, plus the
reporting-skill reminders defined by that contract. Handoff artifact types are
content-derived `text`, `link` or `file`, not historical display labels such as
`document`; a text artifact named `result.md` remains text, not an uploaded file.
The current `stage_rollout_id` and `need_manual_review` are included for reporting. MultiRollout instructions
and isolation context remain available as labeled text, not a nested JSON blob.
Only new dispatch reservations adopt this format; existing frozen inputs are not
rewritten, including unknown-delivery retries using the same provider key.

Every artifact in a **new progress report** must use `type=text`, `type=link`
or `type=file`, matching its exact text, link or file content shape. Arbitrary
labels such as `document` and canonical types paired with the wrong content are
validation errors before evidence verification, state/receipt writes or dispatch.
This applies to all event types, manual-review modes and HTTP/library callers.
The `context-collab-report` skill must enforce the same rule before sending HTTP;
normalizing only the dispatch message does not prevent invalid reporting.

Every file-content artifact in a **new progress report** must carry
`content.artifact_id`, the opaque ID returned by the
[internal file upload](../../../../../adapters/http/task/context_collab/README.md#object-file-upload-and-download).
The requirement applies to every event type and file-content shape, regardless of
its display `Artifact.type`; changing the display label cannot bypass it. The
runtime rejects missing/empty IDs with a validation error before evidence checks,
state/receipt writes or successor dispatch, including for in-process callers.
New file reports from `context-collab-report` retain the same upload's
`data.artifact_id` in `content.artifact_id` and `data.content.storage_id` in
`content.storage_path`. IDs are at most 128 bytes and contain only ASCII letters,
digits, `_` or `-`. They identify the `task_artifact` upload record, not the Stage,
session or object key. Presence/shape validation does not itself grant access or
prove that the report's locator matches an uploaded object; the download service
retains its namespace/key checks. Every file in a new predecessor handoff
includes the ID and `download-artifact --artifact-id` command. A historical file
missing its upload ID blocks a new successor dispatch before reservation or
send, even when inline file content exists; it does not yield an undownloadable
file message. Existing frozen unknown-delivery inputs are still reused verbatim.

Historical labels (including `document` or type/content mismatches) and file
content without an ID remain readable, but are **not accepted as a new progress
fact**. Exact already-committed progress receipts replay before these
requirements, without rewriting their evidence or dispatching again. An
absent/empty historical ID is still omitted by canonical artifact, progress,
rollout-query and snapshot serialization, preserving old receipt digests. Thus
read compatibility is separate from new-write validation; no DDL or automatic
historical-row migration is required. Update deployed reporters with the required
canonical type/content pairs and upload-ID propagation before enabling the new
server validation; old reporters fail explicitly rather than creating another incomplete file report.

Historical missing IDs are not generated from filenames, Stage IDs or object keys.
Recovery requires a verified upload record in the same scope, matching its Stage
and storage locator. Named-key reuploads may produce several IDs for the same
locator, so do not silently pick the newest or guess. An operator-reviewed repair
must preserve original event/receipt payloads; if no upload can be identified,
recover the original bytes and upload/report them through an approved correction
flow. A successful code deployment alone does not repair historical data.

### Stage candidate selection

The driver validates **all** configured Bot candidates, then uniformly randomly
selects one valid candidate, rather than taking the first or dispatching every
candidate. Hosted validation resolves a unique live Bot/current owner in the
current tenant/environment. Both bare IDs and `bot_id:owner_id` are supported;
an explicit owner must match a unique live repository record, but need not equal
the Collet creator or caller. Missing, deleted, ambiguous or invalid identities
are excluded. If none remain, dispatch fails explicitly without sending a message.
Database/infrastructure failures propagate instead of silently excluding a Bot.
This does not check runtime readiness, load or prerequisite-skill installation.

`OPTIMIZE` continuation is restricted to the original Bot/owner/session. An
explicitly reconciled unknown dispatch is restricted to its reserved assignee;
neither can randomly switch to another worker. A fresh execution or `RE_DO`
selects again and may choose the same Bot. The actual provider owner is persisted
in a version-2 dispatch audit and restored independently of the Collet owner for
session reads, observation, reporting, cancellation and continuation. Historical audits
in version 1 without a route retain their original same-owner interpretation;
they are not rewritten. New version-2 audits require a complete actual route;
missing or malformed metadata fails instead of substituting the Collet owner.
See the [SQL/DI dispatch regression tests](../../../../../../../../tests/community/repository/task/context_collab/product_relational/test_candidate_dispatch.py).

The driver commits the actual allocation, attempt/lease and unknown-delivery fence before dispatch. A dispatch return only
binds a real session; RUNNING comes from runtime observation (or the five-table
delivery attachment), while RUN_FINISHED can come from observation or an explicit
validated completion report.
[L1 message submission](../../l1_interoperate_deliver/README.md#send-retries-and-message-identity)
retries send errors up to three times with one fixed provider key. After exhaustion,
unknown delivery is not blindly resent with a new key. Late dispatch after stop/replan is
recorded as a cancellation reconciliation intent. Pending/claimed/unknown and
requested-but-unconfirmed cancellation remain distinguishable durable facts.

Progress checks the current rollout, persisted allocation, lease, revision and
trusted validator. Both successful and failed acceptance persist the caller's
acceptance results before provider completion is observed. For every accepted
progress event, a nonempty artifact list replaces the complete stored list, while
an empty list preserves it (including text/link/file contents and file IDs).
Validation, Event audit and receipt identity use the original submitted evidence;
no saved output is inserted into a retry's payload. Acceptance/error-field updates
are unchanged.
Success may advance a dispatched Stage; failure follows the configured failure
or feedback policy. A stage with `review_required: true` instead enters
`REVIEWING` after successful acceptance and produces no automatic advance intent.
Runtime polling cannot regress that stage to `RUNNING` or `RUN_FINISHED`; only
`approve_stage_review(...)` moves it forward. Neither path synthesizes provider
completion; later worker ticks skip settled Stages and cannot overwrite them with
stale runtime observations.
Acceptance content need not exactly cover the frozen conditions; successful
acceptance cannot contain a failed result. Failure facts can have no artifacts.
Confirmed runtime failures stop the failed candidate; interactive MultiRollout
waits for human feedback before an Agent can propose a successor. Autonomous
MultiRollout still terminates on runtime failure instead of treating it as
automatic quality feedback. Unknown dispatch is never a confirmed failure.
Accepted facts, state and receipt commit under one aggregate CAS, competing
with interactive/stop. Separate owner/root Task
acceptance remains separate: `overall_acceptance=owner` leaves a fully accepted
rollout's Collet RUN_FINISHED; it does not fabricate a root Work transition.

The [OpenAPI runtime adapter](../../l5_methods/openapi_rollout_execution.py) and
[OpenAPI/BCS message adapters](session_messages.py) use existing Bot/session ports.
Identity resolution and evidence validation remain injected governed capabilities. Public defaults deny execution/verification and
use a conservative no-op proposal; missing capabilities cannot produce a runnable
profile with installed seams. The five-table path synchronously dispatches the first
ready stage during Collet admission and the next ready stage after a verified
successful progress report. `RolloutIntentWorker` provides the explicit host pump for
its durable Event intent ledger: claims are lease-fenced child Events, unknown delivery
requires explicit reconciliation and is not automatically resent, and cancellation
closes only after a real terminal observation. OpenAPI Stage callers omit an
explicit `message_id`; L1 allocates a fresh UUID per send call and reuses it for
its initial submission and at most three retries. Independent calls use new keys.
Query/polling failures are not retried. Sessions are fresh unless an authorized
OPTIMIZE explicitly targets the validated predecessor session. The business execution key stays in
correlation metadata, while the actual returned run ID is saved in the dispatch
audit and restored for observation/cancellation. The public app still does not
silently start this scheduler.

The shared Avernet composition root installs the neutral
[OpenAPI config reader](../../../../../di/modules/openapi_bot_config_module.py) and
[Product Bot delivery module](../../../../../di/modules/task/product_bot_delivery.py)
on every profile. Both `OpenApiBotDeliveryPort` and `OpenApiRolloutExecution` are
assembled in Avernet; no enterprise runtime binding or enterprise config DTO is
required. Infrastructure still supplies `BotRepository`, `TaskConfigRepositoryProtocol`,
`NotifyMessagesProvider` and, for named credentials, the public `SecretResolver`
port.

`user_config.openapi_bot` remains the configuration source:

- The reader supplies the neutral `OpenApiBotConfig` independently of any
  same-named host DTO. The legacy community task-runner module inherits the same
  reader; Product delivery does not depend on that task-runner module.
- `prod` uses `api_key_secret_prod`; all other normalized environments use
  `api_key_secret`. There is no cross-environment credential fallback.
- Community/test/singlebox retain literal env-injected keys and explicit
  `base_url_pre` selection in pre; other environments use `base_url`.
- The already-selected corp/corp_test/local-k8s profiles use secret **names**,
  resolved through `SecretResolver.get_secret(...).secret_value`. Pre prefers
  `base_url_pre` when supplied, otherwise the host's overlay-selected `base_url`.
  Configuration and client construction perform no secret lookup or HTTP I/O.
  Keys resolve off-loop at request time; a failed lookup is not cached and never
  falls back to sending the secret name as a Bearer token.
- Missing host/key or Bot repository keeps the execution capability unavailable.
  An installed dependency whose provider raises produces an explicit redacted
  initialization error, rather than being silently treated as unconfigured.
  Credential lookup failures likewise fail closed without exposing secret values
  or backend exception messages. Metadata availability is not proof of a working
  secret backend or remote Bot.

With those dependencies, the shared
[product runtime module](../../../../../di/modules/task/product_profile_runtime.py)
installs the same hosted seam in pre and production:

- `BotRepositoryRolloutIdentity` resolves a unique live Bot/current owner and
  uses the BaaS `online` lifecycle stage. Explicit owner-qualified IDs are checked
  against the scoped repository rather than trusted as ownership claims.
- `BotProductRuntimeAuthorization` validates candidate identity without requiring
  the Bot owner to equal the Collet creator or caller.
- `OpenApiRolloutExecution` dispatches the actual Bot and observes/cancels the
  real provider run.
- `OpenApiProgressEvidence` accepts any authenticated user on the report path (or
  the allocated Bot for trusted library calls). Acceptance content is caller-owned,
  not required to cover every frozen condition. HTTP reports retain the user's
  identity and never impersonate the stored owner or allocated Bot.
- `AdaptiveStageImprovementStrategy` reads the dedicated Bot from
  `task_config.to_do_task_re_plan_bot` as `stage-improvement-agent@1`, persists its
  Collet-scoped planning session, and hands context/intent decisions to the
  installed `context-collab-replan` skill; its JSON response is parsed into a typed `AdjustmentProposal` and rejected for an unknown
  action/shape or any `SHUTDOWN` without an explicit current-user stop request.
- `AdaptiveProductFeedbackInteraction` maps that governed typed proposal to the
  service interaction contract. RE_DO/OPTIMIZE commit a bounded successor rollout and
  dispatch its first ready stage; SHUTDOWN/DO_NOTHING cannot edit stages. Active
  task feedback invokes the dedicated planner in every execution/acceptance
  status; only its validated decision can return `DO_NOTHING`. A standalone
  explicit user stop command bypasses planning; substituted strategy proposals still cannot authorize their
  own shutdown. See the bounded stop grammar in the replanning contract.
- `OpenApiCandidateIsolation` derives the per-candidate namespace used in the
  Bot input, admits one adaptive candidate at a time, and requires a complete
  real route/artifacts before attachment.
- `ChannelFeedbackNotifications` sends human feedback waiting through the
  configured notification sender; unavailable infrastructure binds the
  previous fail-closed capability and blocks Collet admission.

Assembly diagnostics use the `CONTEXT_COLLAB， ` prefix:
`runtime.delivery.configured` / `runtime.execution.configured` identify installed
adapters, not successful external calls. `runtime.delivery.unavailable` reports
only host/key presence booleans; `runtime.execution.unavailable` reports delivery
and Bot repository availability. `runtime.dependency.failed` distinguishes an
installed provider failure from `runtime.dependency.unavailable` for an absent
binding. `runtime.delivery.credential_failed` / `credential_unavailable` identify
request-time credential problems. No token, secret name, raw config or exception
payload is logged.

No port discovery failure is reported as capability availability. The same
module deliberately binds the explicit fail-closed old defaults for standalone
public/test injectors that have no work-row infrastructure. Installing these
seams lets `create_product_collet` pass capability admission and persist the
five-table business graph; it does not bypass the later storage boundary below.

## Storage, recovery and compatibility

> Five-table cutover: profile/Collet creation, business reads, synchronous dispatch,
> user-authenticated progress persistence and progress-triggered next-stage
> dispatch now use the [relational adapter](../persistence/product_business_repository_adapter.py). New
> Profiles are ONLINE; only ONLINE Profiles admit Collets, and Collet creation still
> validates execution/evidence and MultiRollout capabilities before persistence.
> The schema still deliberately omits separate control/identity/receipt/Outbox/slot
> tables and the removed runtime control columns. The L5 execution key is derived from
> the immutable stage ID; operation results replay from deterministic receipt audit
> events. Product runtime intents are also Event rows: the worker's claim/lease and
> finish outcomes are auditable child Events. Delivered routes and cancellation
> can recover after process death; an unknown dispatch is not automatically resent
> because each actual OpenAPI send creates a fresh provider run. Human
> RE_DO/OPTIMIZE feedback creates a bounded successor rollout and dispatches its
> first stage. Full MultiRollout budget/deadline control remains an explicit remaining
> boundary; no automatic host scheduler is installed by profile creation.

The service reads and writes the [business DDL](../../sql/2026_11_27_product_relational_storage.sql):
Profile, Collet, ColletRollout, StageRollout and Event rows are the authority for
creation and business history. The adapter reconstructs frozen method declarations
and the static stage graph from immutable configuration for current query views.
It does not store a second complete snapshot or extra runtime control columns: repository
saves update stage/rollout/Collet business fields, use the existing Collet CAS revision,
and append dispatch/late-delivery/receipt audit events. Dispatch audits carry the
actual provider `run_id`, separate from the business stage key; reads validate it
against the stored session and restore it without parsing engine-specific session
formats. Historical dispatches without a stored provider ID retain their original
`stage-execution:<stage_id>` run identity. No SQL migration is required. Deploy
compatible readers before new writers and retain them on rollback: old readers
would incorrectly reconstruct a business key for a provider-generated run.
The older [v2 runtime DDL](../../sql/2026_11_26_product_runtime_v2.sql) and
[MultiRollout upgrade](../../sql/2026_11_27_multi_rollout.sql) are retained only for
historical deployments and unit fixtures; the new service DI does not call
`ac_product_*` repositories. They are not valid fallbacks for the five-table path.

V1 Python consumers use `LegacyProductConfiguration`, `LegacyProductProfileKey`,
`LegacyCollet` and `LegacyArtifact`; there is no Python `ProductProfileDefinition`
alias or two canonical Artifact shapes. V1 storage retains its original JSON
discriminator, string IDs, wire primitives and Task authority. Its pure authoring
operation is compatibility-only, not the new create API. Compatibility owner:
Backend context_collab; review/removal deadline: **2026-12-31**. Removal requires
migrating remaining legacy product facades and their stored configurations.

Cutover must stop v1 writers and drain in-flight process-local Methods first.
Only a complete trusted snapshot may be imported for continuation. SQL child
Tasks alone, lost admissions/leases or unknown sessions fail closed. A proposed
string-ID/version → integer mapping must retain the exact source digest and
repository-allocated target ID; IDs are never parsed/hashes/list positions.
The migration preparer validates mappings but deliberately does not bulk-import
unrepresentable roles, governance, artifacts or runtime history. Those require
an explicit operator-reviewed adapter; existing history is retained, not erased.
New v2 state must never be sent back through a v1 writer. Rollback requires stopping
v2 writes and validating readers, not overwriting newer facts with a v1 snapshot.

## Verification and boundaries

The focused SQLite/DI suites use real isolated transactions and real
execution/message adapter code with recording external Protocol doubles. They cover
models/YAML, governance, atomic rollback, receipts, CAS, late delivery, shutdown,
next-stage dispatch, Event intent claims, lease recovery, explicitly authorized
unknown-delivery resend, cancellation terminal observation and human successor rollouts. They are
**not** evidence of a live Bot/provider, target MySQL/OceanBase migration or locking
behavior, enterprise deployment, or remote cancellation.
The change's actual commands/results and remaining migration work belong in its
[delivery report](../../../../../../../../specs/2026-11-26-context-collab-protocol-optimization/delivery.md).


## MultiRollout NEST Swarm (default creation)

The [L5 runtime contract](../../l5_methods/MULTI-ROLLOUT.md) owns execution,
state, bounded strategies, isolation, unknown outcomes and recovery. New public
Profiles always select exactly `MultiRollout@1.0 NEST Swarm@0.2` through the
[product-owned default](configuration.py). The original five execution/query
interfaces remain unchanged; the added update interface changes only Profile
lifecycle/persistence semantics and no runtime execution contract. existing persisted serial, parallel or autonomous Profiles are not
rewritten or silently reconfigured.

```python
# Profile creation needs an authenticated actor and, when configured, skill-message
# delivery. Governed execution capabilities are required when a Collet is created:
profile = await service.create_product_profile("coding", stages_yaml)
collet = await service.create_product_collet(profile.id, "Implement the feature")
```

The HTTP `POST /api/v1/collaboration/task/products/profiles` body likewise has
only `name` and `stages`. Supplying the removed `composition` field is a 422 error.
The response still contains the generated composition for inspection. This is a
breaking creation-contract change: Python callers must remove the positional or
keyword composition argument; HTTP clients must omit it rather than send null.
No DDL or stored-Profile migration is needed. Roll back clients and API versions
together; do not rewrite immutable configurations to restore an old request body.

### Static Swarm plan and human-gated iteration

- `SwarmStagesPolicy` executes the frozen YAML dependency graph as a static
  workflow. It does **not** use dynamic `SwarmMethodPolicy` planning or embed a
  second, independently writable legacy `SwarmWorkflowPolicy.workflow` graph.
  Stage candidates, dependencies and acceptance conditions come only from YAML.
- One candidate starts at a time. Confirmed execution failure (`RUN_FAILED`) or
  trusted acceptance failure (`ACCEPTANCE_FAILED`) enters `WAITING_FEEDBACK` and
  emits one idempotent human notification. Repeated worker ticks cannot start
  another rollout or invoke an adaptation Agent while waiting.
- Only after an authorized human submits feedback using `interactive(...)` does
  `stage-improvement-agent@1` receive the failed snapshot and feedback. The
  hosted adapter reads the dedicated Bot configuration and validates the
  [replanning schema](../../l5_methods/REPLANNING.md). Both overall and each
  Stage distinguish `DO_NOTHING`, `OPTIMIZE`, `RE_DO` and `SHUTDOWN`; consultations
  can keep even a failed plan unchanged. Only optimized Stages
  become instruction patches; redo retains instructions, and any Stage shutdown
  must explicitly select overall shutdown, backed by an explicit stop request in
  the current user feedback. Neither feedback alone nor a failure automatically
  authorizes a retry. Successful Swarm acceptance completes a legacy snapshot-backed
  controller without calling a planning/adaptation Agent; the current five-table
  feedback path above can evaluate a later human request after success.
- New-Profile defaults target 1,000 human interventions and at most 500 total
  rollouts: 2,592,000 seconds (30 days) overall, 50,000 stage dispatches,
  2,000 strategy operations and 2,000 no-progress counts. Each human-feedback wait
  is bounded to 2,592,000 seconds (30 days) and the overall absolute deadline;
  a wait entered later cannot extend the original 30-day task deadline.
  Strategy/no-progress headroom covers repeated failure evidence and recomputation;
  it is not a separate message-count limit. See the [L5 finite budget bounds](../../l5_methods/MULTI-ROLLOUT.md#finite-budget-bounds).
  Existing Profiles, including same-name create replays, keep their stored values;
  these defaults do not migrate an existing task or add missing five-table budget
  control. Every successor reruns the workflow; current session continuation follows
  the five-table replanning contract above, not the initial snapshot controller's
  fresh-session rule.

These defaults require installed exact capabilities: `openapi-bot/v1`,
`trusted-evidence/v1`, `stage-improvement-agent@1`, `per-candidate-workspace@1`
and idempotent feedback notifications. They identify host contracts, not import
paths, URLs or bundled production Agents. The shared Avernet root installs
real delivery only when the selected host and credential are configured;
`ProductProfileRuntimeModule` retains unavailable defaults for missing host
capabilities. Capability admission fails before business writes; a later
credential lookup or network dispatch failure is a separate runtime failure
and does not imply that already committed business rows were rolled back. Host adapters
must implement these exact references. No Agent/provider integration is fabricated.

### Query and interaction contract

Only MultiRollout profiles (including all newly created profiles) receive
`multi_rollout_control` in the HTTP Envelope alongside existing
rollouts/revision/current_rollout_id/stopped. The published
HTTP response schema describes the extension. It includes controller phase/outcome,
focus/winner, all actual candidate IDs, plan versions/digests, body Bindings,
trusted scores, hard budget usage, reservations/peak, absolute waiting deadline,
strategy-call dispositions/durations and cancel requested/unknown/confirmed facts.
No raw feedback or credentials are in this projection. Legacy HTTP JSON omits the
extension; `all_rollout=false` returns the focus only, not all active candidates.

Interactive UUID/actor authorization and its signature are unchanged. MultiRollout
adds a durable in-flight operation fence: same or competing adaptive feedback
cannot call two Agents at once. Committed results replay before focus/terminal
checks, with fresh authorization. New UUIDs cannot alter a terminal run. Parallel
interaction permits only SHUTDOWN; adaptive adjustments require WAITING_FEEDBACK.
Trusted SHUTDOWN can fence an in-flight selection/adaptation. Ordinary serial
profiles retain their previous proposal/CAS behavior.

User-authenticated progress retains its separate request_id and server-resolved
attempt, with the
**aggregate** CAS revision captured inside the service. A valid non-focus candidate
may report; concurrent sibling reports can CAS-conflict normally. Retry the
unchanged request ID/body without discovering a revision, following the
[progress/recovery contract](../../l5_methods/MULTI-ROLLOUT.md#scheduling-progress-and-recovery).

### Legacy runtime storage and scheduling compatibility

The following paragraphs describe the historical `ac_product_*` runtime deployment
and its unit fixtures. They are **not** instructions for the active five-table
ProductProfileService deployment: creation/read DI is already bound to the business
adapter and deliberately schedules no runtime worker until the missing execution
protocol in [RELATIONAL-STORAGE.md](../persistence/RELATIONAL-STORAGE.md) is delivered.

New historical installations used the old [bootstrap DDL](../../sql/2026_11_26_product_runtime_v2.sql).
Existing v2 installations must stop writers/workers and apply the additive
[MultiRollout upgrade](../../sql/2026_11_27_multi_rollout.sql) **once** before running that
legacy code path: outbox logical-key/claim lease/fence columns/indexes and a tenant-wide
candidate admission table are required. No separate tables per plan/decision.
Existing JSON snapshots and receipts are not rewritten. This is not a claim that
the MySQL script has been executed against a production installation.

The host schedules both worker `run_once` and `check_deadlines`. Claimed leases
recover with fencing; unknown dispatch and unconfirmed cancellation retain quota.
Without provider query/idempotency reconciliation, an unknown attempt is not
redelivered. A late route remains cancellation work. A positive cancellation
acknowledgement or actual terminal provider observation settles external occupancy;
it does not manufacture a cancelled business event. No implicit timer/thread is
started by profile creation, and a configured Agent alone is not a running worker.

Rollback must first stop/drain/reconcile MultiRollout executions and preserve a
reader for `product-runtime/multi-rollout@1`; never point an old writer at this new
snapshot or delete quota rows for unknown external runs.

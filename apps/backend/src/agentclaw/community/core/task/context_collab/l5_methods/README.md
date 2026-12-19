# L5 Method contracts and operations

## DSL composition belongs to L6

The [collaboration interpreter](../l6_products/collaboration_runtime/EXECUTION.md) belongs to L6 together with its compiler and IR. Its SQL-backed task/attempt/operation protocol is separate from
legacy RolloutEngine, MethodStore and MultiRollout@1.0. Public deployment requires
an explicit host capability adapter, scheduling and trusted-network skill bridge;
no legacy execution fallback is used.


## MultiRollout local extension

[MultiRollout@1.0](MULTI-ROLLOUT.md) nests one durable Swarm body through explicit
MethodCompositionTemplate relations. It supports bounded parallel best-of-N and
human/autonomous feedback iteration, with candidate-scoped execution, SQL tenant
admission, trusted scoring, immutable stage plans and fenced strategy operations.
New Profile creation selects interactive MultiRollout over a static YAML Swarm
workflow; execution remains unavailable without governed host capabilities. The
existing four ACCS core profile versions and legacy MethodStore path are unchanged.

## Durable product rollout path

[RolloutEngine](rollout_engine.py) owns candidate-scoped product-stage transitions (serial for legacy profiles) and the
independent [ProgressEvent Service API](rollout_progress_protocol.py). [Runtime contracts](rollout_contracts.py)
and the bounded [intent worker](rollout_worker.py) use durable allocation,
attempt/lease, actual runtime session and revision facts. They do not import L6
or use the legacy process-local Swarm Plan as a second write authority.
Report callers supply only the trusted actor, request ID and event; the service
resolves attempt and revision from the persisted stage/aggregate, not caller claims.
[Product runtime integration](../l6_products/product_profile_service/README.md)
owns assembly, graph-free SwarmStagesPolicy, SQL boundaries and compatibility.
The existing Method controls below remain the legacy v1 path.

New progress facts accept only `Artifact.type` values `text`, `link` and `file`,
matching `ArtifactContentText`, `ArtifactContentLink` and `ArtifactContentFile`
respectively. Unknown labels such as `document` or mismatched content are rejected
before evidence verification and state/receipt writes, for every event type and
for both HTTP and library callers. This is report validation, not merely dispatch
presentation: the reporting skill must submit canonical types, never silently
rename invalid artifacts. Historical labels remain readable and exact committed
receipts replay before the new-fact guard; their original evidence is not rewritten.

For a valid delivered allocation, `ACCEPTANCE_SUCCEED` and `ACCEPTANCE_FAILED`
directly settle a Stage in `CREATE`, `RUNNING` or `RUN_FINISHED` and save its
acceptance results. For every accepted progress event, `artifacts: []` preserves
the Stage's existing artifacts; only a nonempty list replaces the complete list
(not a merge/append). This lets human review settle a `RUN_FINISHED` Stage without
resending or erasing its output, including file download IDs. An empty list is not
a clear operation. Evidence validation, audit Events and idempotency receipts
retain the original submitted list; preserved output is not injected into the
request payload or used to redefine a retry. Acceptance/error fields and existing
receipt replay semantics are unchanged. Neither acceptance event waits for a provider terminal observation
or synthesizes a `RUN_FINISHED` fact. Subsequent worker observations cannot
regress the settled Stage. Only success enables successor advancement; failure
follows its configured failure/feedback policy. Caller/evidence, allocation/lease,
historical/stopped/terminal,
MultiRollout isolation/deadline, receipt and aggregate CAS checks remain in force.
`RUN_FINISHED` is also an execution-completion report: it persists artifacts with
empty `acceptances` and never queues successor advancement. It uses the same
allocation/lease, executor-or-human authorization, isolation, receipt and CAS
fences as other execution facts, without claiming verified acceptance. A Stage
configured with `need_manual_review=true` waits at `RUN_FINISHED`; worker ticks do
not re-observe that completed run. A later trusted review reports
`ACCEPTANCE_SUCCEED` or `ACCEPTANCE_FAILED` with a new request ID. Only the former
unblocks dependent Stages. Reviewer authentication is not expanded by this flag;
the existing trusted internal ingress remains the authority boundary.
Human acceptance of a completed manual-review Stage may outlive its execution
lease; a valid delivered allocation, evidence, active-generation, deadline and CAS
checks still apply. Other reports retain the live-lease requirement.

The public Product runtime authorization hook validates trusted caller identity,
not equality with the stored owner. Reads (including Stage session messages),
interactions, dispatch and reporting are available to authenticated callers in
the current tenant/environment scope. The legacy-named
`OwnerProductRuntimeAuthorization` retains its import path but no longer imposes
owner-only operations. Stored owner/provider identities are not rewritten; audit
and receipts remain caller-scoped. Stage dispatch validates all Bot identities
and randomly chooses one valid candidate, including Bots owned by other users;
it does not compare Bot ownership with the Collet creator or caller. Known
candidate identity failures are filtered; infrastructure failures propagate.
Missing identity capabilities fail closed. OPTIMIZE continuations and unknown
reserved dispatch retries remain pinned to the original worker, not rerandomized.
The [product candidate-selection contract](../l6_products/product_profile_service/README.md#stage-candidate-selection)
owns the hosted rules and SQL route-recovery behavior. Trusted Bot library report
checks remain separate from operation access.

### Runtime requirement clarification

`CLARIFICATION_REQUIRED` freezes the delivered Stage route and moves only that
Stage from `RUNNING` to `REVIEWING`; it does not enter acceptance or
`apply_progress()`. `CLARIFICATION_RESULT` persists the paired result first, then
uses the existing `RolloutExecutionPort.resume()` operation to send a stable
message into the frozen original Session. A successful resume must return the
same Session identity with a new provider run. Repository close atomically stores
that route audit, closes the clarification and restores the Stage to `RUNNING`, so
subsequent observation follows the resumed run rather than the pre-confirmation
run. Failed delivery leaves the Stage reviewing and the clarification open for
idempotent retry. While a clarification remains open, new ordinary lifecycle
reports (`RUN_FINISHED`, `RUN_FAILED`, `ACCEPTANCE_SUCCEED` and
`ACCEPTANCE_FAILED`) are rejected before evidence verification or state mutation;
an exact previously committed receipt still replays before this guard. The
ordinary `start(..., continuation=...)` interaction/replanning path remains
available while the Stage is reviewing. Only the matching
`CLARIFICATION_RESULT` closes the clarification and restores the Stage to
`RUNNING`.

### Human-feedback replanning

The [replanning contract](REPLANNING.md) owns dedicated planning-Bot configuration
(`to_do_task_re_plan_bot`, `single_string`), durable per-Collet planning sessions,
an initial readable task/feedback handoff followed only by verbatim user feedback
in the same session, and the strict
`todo-replan@1` overall/per-Stage decision schema. New
feedback on the current non-stopped rollout invokes the dedicated planner even
in `CREATE`, `RUNNING` or `RUN_FINISHED`; explicit user stop commands still take
the direct shutdown path. The installed `context-collab-replan` skill owns context
retrieval and intent classification. Consultations/chat answer in `reason` with
`DO_NOTHING`, including on failed tasks; failure does not force a replan.
Overall and each Stage distinguish `DO_NOTHING`, `OPTIMIZE`, `RE_DO` and
`SHUTDOWN`; typed intent survives executable projection and durable receipts.
Overall or per-Stage `SHUTDOWN` requires an explicit stop command in the current
user feedback; failure or a planning Bot judgment cannot authorize it.
Planning never implicitly selects the execution Bot. On the five-table path,
`OPTIMIZE` continues corresponding original worker sessions with current feedback
and that Stage's adjustment; explicit per-Stage/overall `RE_DO` starts fresh with
original Collet content and current feedback. Both are readable text, not stored
iteration JSON. [Successor execution](REPLANNING.md#successor-execution-and-worker-messages)
defines inheritance, pending targets and retry invariants.

### Stage dispatch input

[`stage_task_input.py`](stage_task_input.py) renders the persisted Stage `input`
and the Bot message as the same readable text, rather than a JSON object. The
sections are `你的任务描述：`, `前序节点产物信息：`, and `你的产物验收标准：`, followed by
`注意：如果前序节点有文件产物，可以使用 context-collab-report skill 下载文件产物。`
and `注意：任务完成之后一定要使用 context-collab-report skill 上报产物信息（包含上传文件产物）。`.
The task section retains initial rollout content or renders successor content
according to the replanning action, and identifies the current Stage name and
`stage_rollout_id` and the frozen boolean `need_manual_review` for reporting.
Before the completion reminder,
reporting instructions repeat this execution's actual `stage_rollout_id` and tell
the Bot to remember it and copy it into the request body's `event.stage_rollout_id`,
never a predecessor's or historical execution's ID. The handoff also repeats the
review flag and tells the reporting skill to pass `report --need-manual-review
true|false`. `true` reports normal completion as `RUN_FINISHED` with artifacts and
empty acceptance results, awaiting human review; `false` retains Bot-owned
`ACCEPTANCE_SUCCEED`/`ACCEPTANCE_FAILED` reporting. Actual execution failures still
report `RUN_FAILED` in either mode. Five report-discipline lines follow, before the
completion reminder. Retrying an uncommitted report reuses the same `request_id` and
payload — the ID is a locator, not a counter, so the Bot never mints a new ordinal for
the same fact. The next line tells the Bot that a rejected (`HTTP 409`) report is
classified by reading the response body's `data.reason` field, never message text,
and the three branch lines after it map the values:
`revision_conflict` lost a concurrent CAS race on an active allocation and is retried
unchanged; `terminal_stage`, `terminal_controller` and `historical_candidate` mean
the Stage/controller/candidate really is stopped, historical, terminal or revoked,
so the Bot records the unaccepted report and stops; `allocation_missing` means a
`RUN_FAILED` arrived with no running allocation, so the Bot notifies the scheduling
side instead of retrying. That closed `reason` set lives in
[`../errors.py`](../errors.py) and is published in the public 409 error envelope
(`openapi_v1` error payloads), which is the only contract an executor can observe.
Only declared direct predecessors
are included, in dependency order; their artifact names and complete text,
link/description or file metadata/content are rendered without fetching locators.
The handoff's artifact types are exactly `text`, `link` and `file`, determined by
`ArtifactContentText`, `ArtifactContentLink` and `ArtifactContentFile` respectively,
not by the historical display label `Artifact.type`. Thus a legacy `document`
with text content is handed off as `text`; a Markdown filename alone does not
make it a downloadable file. Original artifact labels and receipt evidence are
not rewritten.
No predecessors is shown as `无。`; a predecessor without artifacts as `无产物。`.
Acceptance enumerates this Stage's frozen `CompiledStage.conditions`, never a
predecessor's conditions or already-submitted acceptance claims. MultiRollout
retains supplemental Stage instructions and all governed run/candidate/plan and
isolation fields as labeled text within the task section; isolation preparation
and route verification are unchanged.

The download reminder tells the Bot it can use `context-collab-report` to download
predecessor file artifacts when present; rendering itself never fetches files.
Every file in a newly rendered handoff must carry the upload record's nonempty
`content.artifact_id`; the handoff includes that exact ID and
`download-artifact --artifact-id <ID>`, including when inline file content is
also present. A historical file without an ID blocks new successor dispatch
with a validation error before its reservation or Bot send. Historical queries
and exact receipt replays remain readable, and frozen unknown-delivery payloads
remain unchanged; no download ID is invented from the filename, object key or
Stage ID. Recover missing IDs through the operator-reviewed process in the
Product file-report contract below. New progress facts require a nonempty
file `content.artifact_id` before verification or writes; only exact previously
committed receipts replay with the old shape. The
[Product file-report contract](../l6_products/product_profile_service/README.md#runtime-and-authority)
owns serialization and compatibility.
The completion reminder directs the Bot to use the same skill
for artifact reporting, including file artifact uploads, instead of instructing
it to call the event endpoint directly. This prompt does not install or activate
the skill.

This format applies to newly reserved dispatches. Stored history is not migrated.
OpenAPI Stage callers omit an explicit `message_id`;
[L1 delivery](../l1_interoperate_deliver/README.md#send-retries-and-message-identity)
allocates a fresh UUID per send call and reuses it for an initial submission plus
at most three retries. Independent calls still create new runs. The caller omits
`metadata.session_id` for fresh execution, but explicitly
passes the validated predecessor session for an authorized OPTIMIZE continuation.
`stage-execution:<stage_id>` remains only the internal allocation/report correlation
key and `product_stage_attempt` metadata; it is not the provider run ID. The
returned provider run/session handles are authoritative. After send retries are
exhausted, unknown delivery is not automatically resent: the host must reconcile any possible earlier delivery
before explicitly retrying the frozen input bytes (including legacy JSON). Such
a resend creates a new provider run, not an idempotent replay. Bot consumers must
read task text, not require a JSON envelope. Allocation and progress validation
follow the report contract above, including completed manual review. Event-report
body fields are unchanged; the closed event vocabulary additionally accepts
`RUN_FINISHED`.

Owner: Backend `core/task/context_collab/l5_methods`. L5 composes L4 primitives
into Methods and owns their profiles, bindings, composition, publication and
admission constraints. [L6](../l6_products/README.md) selects these contracts to
compose products; L5 does not import L6 or concrete product definitions.
This is the local implementation boundary, not a new ACCS wire operation.

## Context Boundary

```yaml
purpose: Method contracts and operations over L4 primitives, independent of product composition.
provides:
  - MethodProfile
  - CurrentColletView
  - MultiRolloutMethodPolicy
  - MultiRolloutController
  - MethodRunPort
  - MethodBinding
  - MethodPolicy
  - OpenMethodPolicy
  - SwarmMethodPolicy
  - SwarmWorkflowPolicy
  - SwarmWorkflowPolicyReader
  - SwarmArtifactEvidenceValidator
  - AdmissionRole
  - OpenAdmissionPolicy
  - OpenPublicationProfile
  - BotSelfApplicationAdmission
  - OpenMethodOpsServiceProtocol
  - SwarmMethodOpsServiceProtocol
  - stage_role_candidates
  - SwarmDriver
  - SwarmExecutionControl
  - SwarmExecutionOperations
  - ProductBusinessReader
consumes:
  - MultiRolloutStrategyPort
  - MultiRolloutIsolationPort
  - MultiRolloutNotificationPort
  - MethodStoreProtocol
  - CollaborationReader
  - EventWriter
  - ContextServiceProtocol
  - TopLevelBindingRecovery
  - SwarmPlanningService
  - StageExecutionService
  - SwarmInteractionPlanner
  - OpenApiBotDeliveryPort
  - ReplanningConversationRepository
  - TaskConfigRepositoryProtocol
internal_dependencies:
  - agentclaw.community.core.task.domain
  - agentclaw.community.core.task.task_config
  - agentclaw.community.core.task.context_collab.errors
  - agentclaw.community.core.task.context_collab.l2_agent_network
  - agentclaw.community.core.task.context_collab.l4_context_primitives
  - agentclaw.community.core.task.context_collab.l5_methods
  - agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context
  - agentclaw.community.core.task.context_collab.g1_secure_govern.method_authorization
  - agentclaw.community.core.task.context_collab.g4_contracts_consistency.execution_report
  - agentclaw.community.core.task.context_collab.g4_contracts_consistency.method_state_machines
  - agentclaw.community.core.task.context_collab.g4_contracts_consistency.state_machine
  - agentclaw.community.core.task.context_collab.persistence.method_store
  - agentclaw.community.core.task.context_collab.swarm_planning
  - agentclaw.community.core.errors
  - agentclaw.community.core.task.context_collab.l1_interoperate_deliver
  - agentclaw.community.utils
```

### Change impact

Method contracts affect generic Method services, L6 composition/validation,
product definitions, product services and DI authorization/admission adapters.
Preserve pinned versions and runtime authority; changing Python ownership alone
does not migrate ProductInstances, alter stored facts or authorize participation.

The [bounded execution controls](SWARM-EXECUTION.md) are an internal L5 capability
assembled in the existing Swarm operations module. The existing task-commission
Service API exposes the three caller-facing methods; L5 has no dependency on
that product implementation and does not publish another execution Service API.

Public DI binds `StageExecutionService` to a fail-closed unavailable capability
until a host explicitly replaces it with its worker adapter. The service graph
can resolve without a worker, but dispatch raises a domain validation error and
completion acceptance returns false; this is not simulated successful execution.

## Runtime diagnostics

Normal Method runtime diagnostics use the exact message prefix `CONTEXT_COLLAB， `
(full-width comma followed by a space). Errors and handled failures instead use
`CONTEXT_COLLAB_ERROR, ` (ASCII comma followed by a space), including Product
creation, candidate validation, failed advance-after-report, worker retry, harness
and unexpected artifact failures. Unexpected entrypoint exceptions are ERROR, while
existing recoverable WARNING cases retain their severity. Cancellation remains a
separate INFO state and is rethrown, not classified as a failed task. Entrypoints
may declare rethrown domain outcomes as `expected`; each such outcome is logged as
a normal-prefix INFO `state=expected` diagnostic with the same identity fields —
for example the stage artifact download's `TaskArtifactObjectNotFoundError` (HTTP
404) — so only failures outside the declaration keep the error prefix.

The shared [layer-neutral logger](../runtime_logging.py) supplies
`runtime_logged`, `runtime_span` and payload-free `runtime_event`/`runtime_failure`;
[`runtime_logging.py`](runtime_logging.py) retains the existing L5 import aliases. It records sync/async entrypoint and individual
Bot API boundary entry, return, failure/cancellation and `elapsed_ms`. Moving the
helper outside L5 lets the L1 delivery implementation reuse it without an upward
business-layer dependency. Covered paths include Product queries/review,
MultiRollout strategy reservation/selection/adaptation, nested
`DurableSwarmMethodRun`, `RolloutEngine`, the explicit intent worker, hosted Bot
execution/improvement and the retained legacy Swarm/A2A/Todo dispatch paths.
Prerequisite-skill and harness Bot sends also have API timing spans. A returned
API span proves only that the call returned, not that the Stage completed.

Correlate the available `collet_id`, `rollout_id`, `stage_id` (or
`stage_rollout_id`), `request_id`, `attempt`, `revision`, `intent_id`, `generation`,
`bot_id`, `session_id`, `message_id` and `run_id`. Entry metadata is a bounded JSON
allowlist, captured per invocation, never retained on singleton services. Nested
spans inherit allowlisted IDs through task-local context, including IO threads,
and reset it on normal/error/cancel exit. Only technical envelope IDs are read
from a DSL payload, never task bodies or handoff contents. Errors record exception
class and innermost code filename/line plus the explicitly wrapped root cause's
class/site, not exception text or traceback locals. Content, YAML, human feedback, proposal prose, artifact bodies,
signed headers and claim fences are not serialized.

`replanning.bot.call` measures dispatch through terminal-run polling, including
failed sends, polling failures and timeout. `replanning.bot.result` records the
terminal status and result shape **before** parsing, so malformed/FAILED results
remain diagnosable. `multi_rollout.improvement.parsed` records the validated result
summary: overall action, patch/rerun counts and per-stage action enums indexed in
frozen workflow order. It never logs the full untrusted model reply or generated
instructions; parsing is not adoption of the decision. The outer strategy
entrypoint logs total duration and parsing/configuration failures as well.

Useful progression markers:

| Marker | Evidence and limits |
| --- | --- |
| `http.progress.entered` / `http.progress.returned` | Authenticated HTTP report handler and its result; auth/body rejection before handler entry is outside these markers. The sole product event-report route uses this handler. |
| `rollout.report.loaded` | Server-loaded aggregate CAS revision, correlated by Collet/stage/request ID; no caller revision is required. |
| `rollout.report.committed` / `rollout.report.replayed` | Progress transaction committed, or its existing receipt replayed. The commit includes event type, prior stage status, revision and controller phase when reconstructed. |
| `rollout.stage.ready` / `dispatch_reserved` / `dispatch_committed` | YAML dependencies satisfied, pre-I/O reservation committed, then real route attachment committed. Reservation alone does not prove delivery. |
| `rollout.stage.observed` | Actual provider observation; this marker precedes its state write and does not itself prove commit. |
| `rollout.candidate.skipped` | A configured Bot was excluded by identity validation; logs only Stage ID and exception type, not provider payloads. |
| `worker.intent.claimed` / `retry` / `finished` | Intent lease acquired, contention retry requested, or outcome persisted. `superseded` and `not_claimable` are distinguishable from work done. |
| `multi_rollout.transition.committed` / `strategy.reserved` / `selection.committed` / `adjustment.committed` | Controller phase changes, charged strategy operation, winner selection and governed adjustments. |
| `multi_rollout.improvement.dispatch` / `replanning.bot.call` / `replanning.bot.result` / `multi_rollout.improvement.parsed` | Hosted replanning Bot dispatch/wait duration, terminal result shape and validated decision summary; parsing is not adjustment adoption. |
| `swarm.control.event_committed` | Legacy execution-control request/decision/result journal committed without printing its payload. |
| `swarm.planning.*` / `swarm.stage.dispatch.*` / `swarm.report.committed` | Legacy planner, dispatch and accepted worker report; dispatch return alone never completes a Stage. |

`state=returned` means the method returned normally, including legitimate no-ops;
it does not mean a Stage succeeded. `rollout.report.advance_failed` with
`progress_committed=true` means the report is durable but immediate advancement
failed; look for the host worker's intent/reconciliation logs next. Diagnostics do
not install that worker or close the documented five-table MultiRollout gaps.

The [production DSL Host diagnostics](../l6_products/collaboration_host/README.md#execution-chain-logs)
list scope/candidate rejection reasons, active-skill/runtime checks,
planning/group/dispatch phases and the per-Collet `dsl.pump_failed` boundary.
These use the same prefixes and redaction rules, without changing claim/retry or
UNKNOWN reconciliation semantics.

## Base methods and product compositions

`MethodKind` contains exactly four base methods: `Single`, `Group`, `Swarm`
and `Open`. `Open + Group`, `Open + Single` and `Open + Swarm` are product
composition wire expressions, not enum members. `parse_method_kinds` handles
these existing selection/legacy binding strings separately; `MethodKind.from_wire`
and composition-edge endpoints accept only base methods. G1 allows the supported
product compositions at creation, but parsing still rejects undeclared expressions,
including reversed `Swarm + Open`.

## Method policy ownership

- [method_policies.py](method_policies.py) defines `MethodPolicy` and
  `OpenMethodPolicy`, `SwarmMethodPolicy` and `SwarmWorkflowPolicy`. L6 co-locates each policy with its
  exact L5 Profile in `MethodTemplate(profile, policy)`; the policy must match
  that Method. Only required declarations enable runtime policy lookup; optional
  declarations do not implicitly activate capabilities. L6 defines an authoring
  envelope, not a second Method Profile or policy type.
- [publication.py](publication.py) defines `OpenAdmissionPolicy`,
  `OpenPublicationProfile` and `BotSelfApplicationAdmission`. Shared constraints
  require named, required role mappings, positive capacity and a typed
  participation outcome. Publication permits delivery only after `ADMITTED` and
  preserves `propagate_without_rollback` failure behavior.
- `OpenAdmissionPolicy` also declares who executes the admission decision and
  which bounded rule selector describes the judgement:
  `decision_actor`, `decision_agent_ref` and `decision_rule`. The
  `accountable_role` / `product_policy` defaults preserve existing owner
  behavior. `configured_agent` selects the exact `decision_agent_ref`; it is
  the admission decision identity, not an initial task executor or role
  binding. `capability_evidence` is the currently supported configured rule.
  These declarations do not bypass L5 G1/G4 execution: product composition must
  authorize and orchestrate the configured Agent's explicit `screen`/`admit`
  calls.
- `required_capabilities` is an immutable, keyword-only tuple of capability
  declaration refs needed by the recruiting product. It defaults to empty to
  preserve existing policies; non-string, blank or duplicate refs are rejected.
  This field declares matching input, not an automatic evaluator or permission
  grant. The product reviewer must explicitly consume it. The local Open + Swarm
  reviewer below accepts an application when any exact declared capability ref
  matches the needs; empty needs or declarations produce no match. It does not
  require every Bot to cover every Swarm stage.
- `AdmissionRole` is L5's read-only structural view of role name, requiredness
  and participant source. L6 `ScenarioRole` satisfies it without an upward
  import, including in type-checking-only annotations.
- `BotSelfApplicationAdmission` retains designated Bot self-application,
  `COLLET_PARTICIPANT`, capacity 1, an executor applicant and accountable owner.
  These values do not themselves submit, screen, admit, select or start Work.
  Product services and DI still orchestrate those explicit operations.
- The commission-specific `DesignatedOpenAdmission` compatibility strategy stays
  in [the product](../products/task_commission/publication.py). Other products
  can select L5 policies without importing commission templates or services.

The former `l6_products.method_policies`, `l6_products.publication` and commission
`BotSelfApplicationAdmission` imports remain identity reexports. Internal
consumers import the canonical L5 definitions directly. Existing constructor
fields, validation, strategy IDs, installed versions, wire shapes and persistence
remain unchanged.

## Verification

- [Policy regressions](../../../../../../../tests/community/core/task/context_collab/test_l5_open_method_policies.py)
  cover standalone structural role validation, immutable policy values,
  self-application bounds, dispatch gating and legacy import identity.
- [L5 architecture gate](../../../../../../../tests/community/architecture/test_context_collab_l5_dependencies.py)
  rejects L6/product dependencies, including relative and type-checking imports.
- [L6 profile creation tests](../../../../../../../tests/community/core/task/context_collab/test_l6_product_profile_operations.py)
  cover policy selection, role mappings and shared creation/catalog validation.

## Swarm stage handoff and role matching

Swarm's Stage DAG, not a second product workflow stage variable, owns internal
execution order. `start_plan`, successful `complete_stage`, and `resume_plan`
project dependency satisfaction through the registered G4 `swarm_stage` machine:
only PENDING stages whose predecessors have all SUCCEEDED become READY. A
paused plan defers this projection until resume; failed predecessors do not
satisfy dependencies. Projection is scoped to the current plan, binding and
Collet. It does not automatically complete the plan or the L4 Task.

[`operations/swarm/matching.py`](operations/swarm/matching.py) exposes a read-only
`stage_role_candidates` helper over actual L4 Participation/RoleBinding facts.
Stage `requirement_refs` using the local `<collet>/role-bindings/<role>/<participant>`
reference format require the same Agent Participant to satisfy every referenced
binding. Unknown/foreign role references fail closed. Other opaque requirements
are not evaluated by this helper. Allocation rechecks these role requirements
and requires an `AGENT` target and an `A2A_AGENT` execution profile that both
reference that exact Participant. Stages without role references retain their
existing allocation behavior.

Matching is not admission, an allocation, or a resource grant. Having a worker
role does not authorize Swarm governance operations: the existing G1
owner/designated-executor checks still apply. External computation and authority
remain separate; worker reports pass evidence validation before the protocol
handler explicitly calls `complete_stage`. There is no artifact predicate engine or external
Agent transport adapter in this increment.

Evidence:
- [Dependency regressions](../../../../../../../tests/community/core/task/context_collab/test_swarm_stage_dependencies.py)
  cover fan-in, plan isolation, paused completion/resume and failed predecessors.
- [Role regressions](../../../../../../../tests/community/core/task/context_collab/test_l6_fixed_agent_roles.py)
  cover scoped assignments, exact local refs and role intersections.
- [Multi-role coding journey](../../../../../../../tests/community/core/task/context_collab/products/test_task_commission_end_to_end_swarm.py)
  exercises real DI/SQLite/L4/G1/G4 through L5 in one numbered end-to-end case:
  explicit product planning, unified Stage/worker decisions, worker reports,
  independent child Work, five different artifacts and separate root acceptance.

## Open + Swarm recruitment journey

The
[combined journey](../../../../../../../tests/community/core/task/context_collab/products/test_task_commission_end_to_end_open_swarm.py)
authors a local Profile with independent Open/Swarm bindings and an explicit
Swarm --support--> Open edge; it does not change installed product defaults.

The Profile uses an OPEN participant scope and general `OpenAdmissionPolicy`,
not the capacity-1 `BotSelfApplicationAdmission`. Seven local Bots discover and
apply; the accountable owner calls the test-local
[capability reviewer](../../../../../../../tests/community/core/task/context_collab/products/open_admission_support.py)
with the pinned `OpenAdmissionPolicy` and each submitted application. The Profile
explicitly lists five `required_capabilities`. The Bots submit capability refs
as self-declarations through the existing `capability_evidence_refs`; the reviewer
uses exact set intersection, not applicant IDs or preassigned roles. Five Bots
match, one declares unrelated copywriting ability and one declares nothing.
The case checks that all seven applications reach the reviewer; separate
[reviewer regressions](../../../../../../../tests/community/core/task/context_collab/products/test_open_capability_admission.py)
check configuration changes, different Bot identities and empty/unmatched input.
These local declarations are not remotely verified evidence or proof of actual
capability. The owner still explicitly calls L5 `screen` and `admit`/`reject`;
review alone grants no participation. Capacity covers all seven simultaneous
applications, not just the five eventual admissions. Admission creates correlated
scoped Participant/Decision evidence, not a placeholder Swarm allocation.

The product does not preassign these applicants or their worker roles at
Instantiate. It omits scenario-role/governance/compatibility boilerplate and uses
safe resolved L6 defaults. At runtime, published role requirements and actual
admission supply the recruited team's L4 facts through bounded
[L6 pre-Work enrollment](../l6_products/README.md#runtime-open-enrollment-for-swarm).
Open.admit itself still creates scoped participation evidence, not a Swarm
allocation, resource Grant or Task. Initial ProductInstance role refs stay pinned;
current L4 participation includes the append-only enrollment delta.

[`operations/open/participation.py`](operations/open/participation.py) rechecks
the current ACTIVE Open binding, ADMITTED application, correlated decision and
scoped participant before enrolled Swarm planning, role-based allocation and
worker reports. Revocation cannot be bypassed using retained role facts. This
L5-owned validation never imports L6; fixed-team Swarms without enrollment retain
their original behavior. The product-aware L4 policy independently guards root
start/progress/submission. SQL and MethodStore still have no distributed
transaction, and typed AgentRef mapping does not verify remote identity.

After recruitment/enrollment, explicit L4 creation leaves root Work unstarted;
Driver wake performs the real L4/G1/G4 start. The journey verifies every executed
worker against admission evidence, each Stage and child Task's artifacts,
released allocations and completed Swarm. Root submission and owner acceptance
remain separate operations. Planning and worker computation remain local doubles;
the verification worker runs real unittest cases. No live Bot/LLM/PR is exercised.
[Enrollment regressions](../../../../../../../tests/community/core/task/context_collab/products/test_open_swarm_enrollment.py)
cover late-bound identities, authorization/evidence rejection, revocation and
pre-Work/write-failure fences.

## Bounded Swarm coordination

[`SwarmDriver`](swarm_driver.py) owns an in-process loop. The caller
supplies only `collet_id` through DI's `AssistedBuilder[SwarmDriver].build`;
ports are constructor-injected, not obtained from a global injector/registry.
The composition adapter resolves the pinned ProductProfile's explicit
`SwarmMethodPolicy.plan_service_ref` or `SwarmWorkflowPolicy.workflow` on its
required Swarm declaration and the one ACTIVE Swarm binding. An omitted or unknown
capability fails closed. No coding names, L6 imports or filesystem predicates
belong in L5. [Runtime assembly tests](../../../../../../../tests/community/di/modules/test_swarm_runtime.py)
cover startup identity selection; [wake regressions](../../../../../../../tests/community/core/task/context_collab/test_swarm_driver_wake.py)
cover construction, startup, coalescing and failure propagation.

Product Instantiate creates/binds the Collet first; explicit L4 `create_task`
then creates unstarted root Work while retaining the installed selection and
executor bindings. Construction accepts that root Task in CREATED or
IN_PROGRESS and makes no Work transition. The initial `wake()` starts CREATED root Work through the
injected L4 `ContextServiceProtocol.start` (G1/G4 and SQL CAS), preserving its
identity/objective, then enqueues unified planning. Subsequent wakes reconcile
already-started Work without another start; pending wakes coalesce. Start errors
propagate before planning is queued. This explicit driver entrypoint does
not add automatic dispatch to the generic L4 Work.start contract. With the
standard Task contract, the composition adapter supplies the designated root
executor as `SwarmRuntimeConfiguration.start_actor`; `actor` remains the
accountable principal for planning and Method administration. The adapter reads
the pinned Task/workflow start action and actual L4 role facts: it uses the
principal if permitted, otherwise requires exactly one startup role holder.
Missing or ambiguous role holders fail closed, without guessing an executor.
Already-running Work needs no startup identity selection. These trusted internal
contexts do not grant roles or bypass L4/G1/G4; startup is still adjudicated by
`ContextServiceProtocol.start`. The Open + Swarm example has no product workflow
and calls only `wake()`; the workflow-based Swarm example retains principal
startup. Custom runtime resolvers must now supply `start_actor` explicitly;
there is no fallback to the coordinator. No public command or persisted schema
changes are required.

The outbound [`SwarmPlanningService`](../swarm_planning.py)
interface is outside L5. One `plan` call proposes BOTH the next Stage and its
Agent Participant plus I/O contracts; the first decision also supplies the DAG.
Every call receives fresh authoritative Stage states, output refs and L4
participation. There is no separate MATCH interface. A read-only role helper
still serves validation, not an independent decision service. Decisions confer
no authority. The driver fences stale results, validates/submits/adopts the
initial DAG, and checks READY/dependencies/roles before generating the selected
worker's runtime execution profile and allocating. Authoring/instantiation and
external planning never call `declare_execution_profile`.

Each driver Stage has a distinct L4 child Task under root Work. Dispatch
creates/starts it with the selected executor through G4 and atomic L4 SQL
creation/event/CAS. The worker actively calls
[`StageReportProtocol`](../g4_contracts_consistency/execution_report.py), carrying
allocation, Stage and artifact refs. Returning from dispatch alone completes
nothing. [`SwarmStageReportService`](operations/swarm/report.py) validates the
exact allocated Agent (type AND ID), binding, Stage, lease and injected artifact
predicate before accepting Work. It submits the child Task as the worker,
accepts that internal Work under its accountable principal through G4's pinned
Task machine, and invokes `complete_stage` to release allocation, persist
`Stage.output_artifact_refs`, mark SUCCEEDED and project dependency readiness.
Unknown, wrong-worker, duplicate or unacceptable reports do not advance Work.
The child acceptance is internal Stage evidence acceptance, not root/product
acceptance. Artifact-specific predicates remain in the execution capability.

A planner may return `finished=True`, but `complete_plan` independently requires
a nonempty plan/termination contract, all Stages SUCCEEDED with artifacts,
corresponding done child Tasks, and no live allocations. It then transitions
through G4 `swarm.plan.complete` to COMPLETED; no direct store mutation invents
success. `is_completed()` verifies the plan, stages, evidence and child Work.
Root submission/user acceptance remain separate G1/G4 operations. Arbitrary
product termination-condition expressions are not evaluated by a new DSL.

Calls/exceptions are synchronous and propagate. The queue and MethodStore are
in-process, not durable; a remote completion needs a driver wake after its
report. The Driver itself is not a production scheduler or automatic retry engine.
The [bounded execution Service API](SWARM-EXECUTION.md) now adds authenticated
HTTP step/stages/interactions, explicit execution revisions and journaled human
feedback/clarification. It does not add a distributed SQL/MethodStore transaction.
SQL child Work uses CAS; a failure between SQL and Method completion propagates,
and the same report can reconcile already-submitted/accepted child Work only
when its artifacts match the committed Task evidence. The coding journey covers
the successful path, not failure recovery, child CAS conflicts or SQL rollback.
Existing candidate provenance is not an external compute-job lifecycle record.


## Managed Swarm workflow

The immutable [workflow contracts](swarm_workflow.py) and
[compiler](workflow_compilation.py) add a managed DAG mode without changing
root Task workflow semantics or the dynamic policy's required planning ref.
The [product storage guide](../l6_products/PROFILE-STORAGE.md) owns publication,
cutover and configuration details. No L6 or DI dependency is introduced in L5.

`SwarmWorkflowPolicyReader` resolves the pinned, trusted product policy for both
the driver and direct Method callers. Managed candidate submission must match
the complete compiled graph; allocation independently rechecks the configured
Agent whitelist, actual participation/admission, exact execution-profile I/O and
dependency success. One live allocation across the plan is admitted under one
MethodStore lock, together with the frozen named input manifest. Stable IDs are
not a recovery mechanism; existing SQL children with lost Method history block
redispatch. Managed allocation IDs derive from Stage/attempt; exact request
replay (including a concurrent replay) returns the first allocation without
renewing its lease or overwriting frozen inputs. Current G1 authorization still
applies, while a changed target/profile/lease under the same key conflicts.
Duplicate in-flight wakes neither reselect nor redispatch.

Each node declares named required outputs, type/content contracts and cardinality;
inputs bind only named accepted outputs of direct predecessors. Control-only
edges do not copy artifacts. `ArtifactPortBinding` is G4-owned evidence over L4
Artifact references, never transferred resource bodies. Resource revisions must
be exact and provider-guaranteed immutable. Stage output role names are projected
from declarations, not separately configured. The selected Agent's current
resource access is checked before allocation and again at dispatch.

`SwarmArtifactEvidenceValidator` is a narrow read-only port: it owns no dispatch
or Method write capability. Public DI defaults to unavailable/fail-closed for
managed evidence. A host must install its immutable-resource, content-contract
and access adapter. The existing executor `accepts(stage, report)` signature
remains compatible, but cannot alone authorize managed completion. Report
validation occurs before any child Work submission; direct completion rechecks
actual resources, done child Work, actor identities and full versioned manifests.
Manifest and Stage success/allocation releases commit together in MethodStore;
child SQL and external I/O remain separate failure domains. Exact-manifest retry
may reconcile partial SQL reports, while changed ports/revisions are rejected.
The root standard Task payload contract is unchanged.

The planner proposes the next configuration-order READY node and uniformly
chooses one actual eligible configured Agent. Fork/AND join is supported with
serial dispatch; graph layer width remains structural, not execution parallelism.
The driver event budget scales with validated node count (dynamic mode retains
100). Asynchronous completion still needs an explicit host wake. No automatic
retry, reassignment, scheduler, persistent Method recovery or root acceptance is
provided. The [local acceptance test](../../../../../../../tests/community/core/task/context_collab/products/test_swarm_workflow_end_to_end.py)
uses DB publication, real SQLite, G1/G4 and content-addressed temporary resources.


## Swarm execution Service API

[Bounded execution and Stage conversations](SWARM-EXECUTION.md) owns the current
step/stages/interactions contract, authorization, request journaling, execution
revision semantics, clarification notification/reply flow and public-local
integration limits. This supersedes the earlier Driver-only exclusion of explicit
replanning and HTTP delivery, not immutable workflow publication or root Work
acceptance. The execution Service API is exported through the flat `api/` surface;
L5 still imports neither L6 nor a delivery framework.

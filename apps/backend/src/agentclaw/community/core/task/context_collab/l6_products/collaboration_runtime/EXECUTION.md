# Durable collaboration interpreter

The L6 DSL engine evaluates a versioned inert Program through an explicit method executor
registry. It has no HTTP, DI, concrete provider or process-local recovery
store dependency. `RuntimeState` is only a SQL-transaction workset reconstructed
from business rows and append-only `collaboration_dsl.*` control events.

## Execution and recovery

- Root `multi_rollout` allocation belongs to L6 admission: exactly
  `max_rollout_num` roots and their ready Stage/Task/dispatch intents commit
  atomically for newly compiled v2 methods. Nested v2 fan-out uses the same count.
  Frozen v1 methods retain their original initial count and static `workflow`
  payload; new v2 static swarm consumes `stages` with the same DAG document shape.
  Nested composites stay in that root's namespace. Each stage has an active Task; confirmed same-goal failure
  adds an attempt, not another Task. Stage attempts include the first execution
  (default 3); swarm failure retries default to 30. Global budgets/deadline remain
  frozen across retries, precise interventions and successor generations.
- `CollaborationWorker.run_once(limit)` is an **explicit host-scheduled** entry
  point. DI exposes it; importing/installing the module does not start a loop.
  Hosts must schedule it for each trusted tenant/environment and implement the
  host's `schedule` capability. The worker acts as an explicit system identity,
  not the stored Collet owner. It never holds SQL locks over external IO.
- Each external operation and group member delivery is reserved/claimed with a
  persistent identity and fence. The business-neutral G1
  [candidate-scope hook](README.md#candidate-scope-hooks)
  is re-queried outside SQL locks before each new effect and before admitting
  selected Bots. Dispatch revalidates the whole group roster; original-operation
  reconciliation also validates recovered selections. No business Space ID or
  repository is part of the interpreter. Side-effect-free preflight failure releases the
  claim. After an external call, unknown/invalid results or an expired send lease
  block automatic resending. Restarting does not synthesize a new provider call.
  Explicit `reconcile_delivery`/`reconcile_operation`/`reconcile_cancel` accept only evidence for the
  original operation; no proof keeps it unknown. Stop/supersession retains route
  evidence and cancellation intents; a late real route still needs cancellation.
- `single` fans an admitted roster into independent Stage/Task results; `group`
  has one Task and an actual shared session, distinct member deliveries and a
  frozen coordinator/completion policy. The Host records and checks aggregate group
  evidence before the coordinator may complete it; a model's claim is not evidence.
  For relational projection, each Stage row records the frozen task coordinator in
  `assignee_type`/`assignee_uuid`; `session_id` records the group's shared session
  or, for direct single-Bot delivery, the active returned provider route. Empty
  values remain observable until the corresponding fact exists.
- Agent planning and current-worker proposals pass the same bounded typed Stage
  validator. Distributed relay@3 is bounded by its frozen `max_stages` value
  (default 8; 1..100). Its first worker is the Bot selected by `open`, not
  a second independent selection. Next/finish commands require the active assigned
  Bot and a relay grant. Every relay grant carries `relay_stage` and
  `max_relay_stages`; at the final allowed hop, `propose_next` is rejected and the
  worker must submit an evidence-backed `propose_finish`, or fail. A final-hop
  finish is consumed before the exhausted-stage check. Historical frozen @2
  snapshots retain their previous implicit limit and grant shape. Overall finish
  always requires recorded artifact evidence.
- A `stop` interaction may carry a bounded `settle_routeless` list. Each entry must
  name the exact dispatch attempt, member and original operation and may settle
  only a `CANCEL_PENDING` member whose delivery is still `UNKNOWN` with no route.
  The operation is audited as `routeless_stop_settled`, marks that member
  `CANCELLED`/`HUMAN_SETTLED`, and completes the dispatch when every member is
  cancelled. It performs no provider call and never repairs a routed delivery;
  operators must first establish externally that the original operation is absent,
  terminal or otherwise safe to abandon.
- Rollout intervention creates one successor on the targeted root. Precise Stage
  intervention creates a Task revision, invalidates consumed downstream evidence
  and defers static dependents. Dynamic subsequent plans are discarded and must
  be proposed again. Old reports and operation results cannot advance replacements.

Task commands are an internal capability consumed by a trusted host skill bridge,
not a new public product API. `report_blocked` records a bounded, nonempty reason,
moves the active Task/Stage to `RUN_BLOCKED`, does not consume a retry and requires
the existing exact Stage intervention to create a replacement Task and resume.

`DslProductRuntime.task_command` binds the existing
G1 actor context and checks the actual assigned Bot/attempt. A deployment must
provide authenticated Bot ingress and verified active named skills or the
restricted task-only repository lookup for missing standard packages (the
[production Host](../collaboration_host/README.md) supplies the
bridge and real provider adapter); the legacy trusted
owner-derived progress ingress is **not** such a bridge and is unchanged.

## Context Boundary

```yaml
purpose: Execute bounded collaboration IR with durable intents, task-attempt fencing and root-aware intervention transitions.
provides:
  - Program
  - CollaborationWorker
  - CollaborationStore
  - MethodExecutorRegistry
  - RuntimeState
consumes:
  - CollaborationStore
  - CollaborationHost
  - CollaborationCandidateScopeHook
internal_dependencies:
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.errors
```

### Change impact

Compiler type rules, SQL journals, handoff skill bridges and host effect adapters
must agree on method/command versions. A new engine never consumes legacy rows
or routes new progress through legacy owner impersonation. Recording-host tests
pin consumer assumptions but do not establish production provider parity.

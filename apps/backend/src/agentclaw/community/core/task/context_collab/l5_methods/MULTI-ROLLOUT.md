# MultiRollout@1.0 durable controller

Owner: Backend L5 `context_collab`. This is a **local extension**, not an assigned
ACCS RFC or a claim of compliance with an inaccessible external document. The
four existing Method profiles remain pinned to `@0.2`; `get_profile` still defaults
to `0.2`, so request `get_profile("MultiRollout", "1.0")` explicitly.

## Contracts and authority

- [Policies](multi_rollout_policy.py) are closed typed values. All five hard
  budgets are mandatory; booleans are not integer budgets. References resolve to
  installed exact capabilities, never import paths or arbitrary URLs.
- [Controller facts and outbound ports](multi_rollout_contracts.py) define the
  side-effect-free strategy proposal boundary, isolation/notification capabilities
  and candidate-scoped MethodRunPort. [DurableSwarmMethodRun](multi_rollout_execution.py)
  uses the real engine, provider routing and trusted acceptance ingress.
- L6 selects methods with `MethodCompositionTemplate`; L5 resolves **active
  Bindings and the unique NEST edge**, not L6 templates or declaration order.
  Only Swarm has an executable body adapter. Single/Group matrix entries are
  structural seams, not installed execution support. Open and recursive
  MultiRollout bodies are rejected. The old MethodStore bind path rejects this
  extension; it cannot become a second runtime authority.
- Each candidate is an actual ColletRollout with independently allocated stage
  identities, a derived Swarm Binding/edge, plan, execution namespace and sessions.
  `current_rollout_id` is a stable display/interaction **focus**, not an execution
  allowlist. Parallel completion order never moves it; adoption moves it to the
  sole winner. Adaptive successors move focus to the new candidate.
- The [SQL snapshot](../l6_products/product_profile_service/snapshot_codec.py), CAS,
  receipts, outbox and admission rows commit atomically. Schema is
  `product-runtime/multi-rollout@1`; an explicit no-discriminator legacy decoder
  preserves serial profiles. No automatic migration of running legacy Collets.

## Finite budget bounds

The policy accepts the following inclusive integer bounds. Product creation
selects the defaults below to accommodate 1,000 human interventions and at most
500 total rollouts (the initial rollout counts). Strategy and no-progress budgets
include headroom for recomputation, no-op discussion and repeated failure evidence;
they are not an exact human-message quota. The dispatch default covers 500 full
runs of the maximum 100-Stage YAML workflow before additional dispatch attempts.

| Field | New-Profile default | Allowed range |
| --- | --- | --- |
| `max_rollouts` | 500 | 1–500 |
| `max_elapsed_seconds` | 2,592,000 (30 days) | 1–7,776,000 (90 days) |
| `max_stage_dispatches` | 50,000 | 1–250,000 |
| `max_strategy_calls` | 2,000 | 1–10,000 |
| `max_no_progress` | 2,000 | 1–10,000 |
| `feedback_timeout_seconds` | 2,592,000 (30 days) | 1–2,592,000 (30 days) |

Interactive feedback timeout must not exceed the total elapsed budget;
autonomous mode must still omit it. Total elapsed time includes human waits, and
no-op feedback does not reset an existing wait deadline. The unchanged parallel
strategy remains limited to 32 samples and 8 concurrent candidates; this change
widens adaptive lifetime budgets, not concurrency or execution authority.

Existing stored Profiles and running snapshots retain their explicit budgets;
there is no automatic upgrade or budget reset. Deploy policy readers and writers
together: older validators reject Profiles above the former bounds, so rollback
must account for newly stored configurations rather than silently clamp them.
Wider policy validation does not install missing runtime control: the current five-table path persists the rollout
count bound but still has the [documented remaining budget/deadline-control
boundary](../l6_products/persistence/RELATIONAL-STORAGE.md).

## Strategies and guarded plans

New [public Profile creation](../l6_products/product_profile_service/README.md#multirollout-nest-swarm-default-creation)
accepts only name/YAML and defaults to interactive AdaptiveUntilAccepted NEST
Swarm with a static YAML workflow. Other strategies remain valid for existing
stored Profiles; creation no longer accepts arbitrary Method selections.

An environment-scoped `to_do_task_plan_bot` task config selects a second
creation mode: the Profile installs `ParallelBestOf` with the
`plan-bot-fanout/first-accepted@1` selection reference. At each Collet creation
the configured plan Bot expands the input into distinct plan texts, and each
plan becomes one real candidate ColletRollout. This still uses the same
controller, isolation, quota, acceptance and CAS rules below; only candidate
content and the deterministic ordinal selection capability differ.

`ParallelBestOf(samples, max_concurrency, selection_ref)` creates one fixed batch
of 1–32 independent runs, at most 8 concurrently. It waits for all actual terminal
candidate outcomes; one failed candidate does not fail its siblings. There is no
first-success shortcut or hidden replacement sample. Only independently verified
PASS candidates qualify. [HighestScoreStrategy](multi_rollout_capabilities.py)
requires a host **trusted evaluator** with a frozen rubric/version/range. Selection
validates complete, unique, finite scores and breaks ties by candidate ordinal,
not completion order. Worker self-reported scores are not trusted inputs.

`AdaptiveUntilAccepted(feedback_mode, adaptation_ref, ...)` runs one candidate at
a time. Interactive mode enters WAITING_FEEDBACK after trusted ACCEPTANCE_FAILED
or a confirmed RUN_FAILED; it stores one notification key and an absolute bounded
deadline. No Agent runs and no successor is created until human feedback arrives.
Autonomous mode treats only ACCEPTANCE_FAILED as quality adaptation; runtime
failure terminates it. Unknown delivery, unavailable authority or validator never
becomes quality feedback in either mode. Autonomous mode requires an explicit
host delegation grant, rechecked at the actual strategy call. Autonomous no-op may request bounded human
feedback; otherwise it terminates NO_PROGRESS rather than spinning.

Human and autonomous proposals pass the **same controller validator**. Hosted
human-feedback decisions additionally carry the complete four-way per-Stage
intent from the [replanning contract](REPLANNING.md), which is validated against
patches/rerun targets and retained in the decision journal. These hosted
human-feedback proposals may select overall or per-Stage `SHUTDOWN` only when
the current human feedback explicitly requests stopping; failure, task history
or the planning Bot's judgment never provides that consent. Generic autonomous
controller budget/deadline termination remains a separate policy, not user
shutdown consent:

- RE_DO creates fresh candidate IDs under the unchanged plan; it may record
  existing Stage rerun targets, but cannot carry instruction patches.
- OPTIMIZE creates a new immutable RunPlan, limited to existing stage instructions,
  original-candidate narrowing/selection and a recomputed rerun successor closure.
  Instructions/selection are projected into actual per-stage provider input.
- SHUTDOWN revokes scheduling and writes real cancel/reconcile work. It cannot
  invent cancelled provider facts, stage failures or root Work acceptance.
- DO_NOTHING does not reset a human deadline. Repeated no-op, unchanged patches or
  repeated failures are bounded by persistent progress/rollout/strategy budgets.

The initial implementation **fully reruns** every successor. A requested partial
rerun is recorded, but is not evidence that unaffected artifacts are immutable,
equivalent or still authorized. It never reuses sessions or unverifiable evidence.
Profiles, stage topology, acceptance, permissions and global budgets cannot be
changed by a proposal. PASS with `overall_acceptance="owner"` projects only to
Collet RUN_FINISHED; owner/root Work acceptance remains independent.

## Isolation, quotas and host installation

The public DI module installs unavailable strategy/isolation/notification ports.
Publication and Collet creation fail closed unless the host explicitly supplies:

1. Strategy/evaluator exact versions, frozen rubric and current authority; an
   adaptation Agent for adaptive mode and explicit autonomous delegation.
2. Isolation attesting independent mutable sessions, workspaces, external keys,
   artifact namespaces and **safe external side effects**. Workspace separation
   alone does not authorize email, deployment, payment, merge or other irreversible
   effects. Preparation is idempotent by namespace; route/artifact access is checked
   through this capability on real execution/report paths.
3. A consistent, current tenant-wide quota (1–8). The built-in SQL admission rows
   arbitrate **across Collets and workers**. Candidate slots are reserved before
   dispatch and held across stages. Verified acceptance (success or failure) can
   settle the candidate and release its slot before provider completion is observed;
   this is business acceptance, not proof that the provider process has exited.
   Unknown delivery and unconfirmed cancellation keep their slots.
4. An idempotent notification sender, deduplicating its stable key even after a
   crash following delivery. No raw feedback or credentials are notification keys.

All provider/Agent calls are outside SQL transactions. Strategy operations have a
persisted key, payload digest, generation, lease and unique fence. A duplicate or
competing in-flight adjustment returns a retryable conflict without calling another
Agent. Trusted shutdown can fence an in-flight selection/adaptation. Every actual
recomputation reserves another strategy call; committed receipts/decisions replay
without a new call. External proposal awaits are bounded below the claim lease.

## Scheduling, progress and recovery

The host must explicitly schedule `RolloutIntentWorker.run_once(limit)` **and**
`check_deadlines(limit)`. There is no background thread or perpetual retry loop.
Candidate external IO is concurrent; short same-Collet SQL writes remain CAS
serialized. Multi intents are fenced by run/generation/plan/allocation, **not**
superseded merely because a sibling advanced the aggregate revision. Outbox claims
have durable owner/fence/lease. Lease recovery cannot bypass unknown allocations.

A validly dispatched Stage may report `ACCEPTANCE_SUCCEED` or `ACCEPTANCE_FAILED`
directly from `CREATE`, `RUNNING` or `RUN_FINISHED`; neither waits for a provider
completion observation. Business results participate in candidate qualification,
selection or failure/feedback handling normally, without synthesizing a runtime
completion fact. Product queries, interaction, dispatch and reports do not require
the authenticated caller to be the recorded owner. Isolation, allocation/lease,
deadline, active-candidate, receipt and CAS fences remain unchanged.

Progress uses `ReportContext(actor, request_id)`; callers supply neither `attempt`
nor `expected_revision`. The service resolves the persisted execution record by
stage ID and captures the loaded **aggregate** revision for CAS, so two valid
sibling reports can still conflict normally. Successor executions have new stage
IDs, not a caller-selected attempt on an old stage. Receipt identity retains the
event and server-resolved attempt, not that server-owned revision:

1. Unknown result: retry the identical request ID and body for its original receipt.
2. Confirmed CAS-conflicted/uncommitted: retry that same request unchanged. The
   service loads fresh state, revalidates allocation/attempt/evidence and commits
   against the newly loaded revision. It does not blindly overwrite a competing
   stop/replan. An identical concurrent commit is replayed after CAS conflict.
3. Do not submit new facts for terminal, revoked, expired or old-generation
   allocations. Existing receipt replay remains distinct from a new state write.

HTTP/library callers must remove both server-owned execution fields. Existing
revision-free receipts keep their event/stored-attempt identity and replay without
a caller attempt. The older revision-bearing request/receipt contract is not
migrated; reconcile those committed historical reports rather than treating them
as new facts under the revision-free receipt identity.

Queries expose [bounded control metadata](multi_rollout_projection.py): phase,
outcome, focus/winner, counts, plans, namespaces, reservations, peak concurrency,
strategy-call disposition/elapsed time, waiting deadline and cancellation state.
They do not expose raw feedback or become another write authority.

| Symptom | Distinguishing facts and next action |
| --- | --- |
| Candidate queued | Check candidate slot reservation, configured concurrency and tenant SQL slots; do not add a process-only semaphore as quota proof. |
| Unknown start/no route | Persisted attempt is authoritative. Without a host query-by-key/idempotency reconciliation capability, do not resend; inspect/settle the external run explicitly. Deadline can revoke scheduling but cannot pretend the external run stopped. |
| Cancel requested/unknown | Continue explicit cancellation reconciliation. A late returned route is retained as cancellation work. Release a slot only after positive cancellation acknowledgement or an actual terminal provider observation; neither manufactures a cancelled business event. |
| Strategy call interrupted | Expired claimed work can recompute side-effect-free proposals under a new fence and an additional charged call. A known failed/unknown outbox item needs explicit host recovery; inspect the persisted operation and limits before retrying controller select/adapt or the original interactive UUID. |
| Feedback wait survives restart | Use the original `waiting_until`; neither a no-op nor worker reconstruction extends it. |
| Snapshot limit | 12 MiB is a hard streamed-encoding bound. Do not truncate acceptance, decisions or receipts to continue. Create a new governed run or archive outside this writer. |

MySQL DDL, host/provider cancellation semantics and deployment require separate
integration verification; local SQLite/recording-provider tests are not evidence of
those external integrations. See [delivery evidence](../../../../../../../specs/2026-11-26-context-collab-multi-rollout-method/delivery.md).

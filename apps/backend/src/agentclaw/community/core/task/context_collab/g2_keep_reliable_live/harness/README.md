# G2 Collet runtime harness

Owner: `context_collab/g2_keep_reliable_live/harness`.

Sidecar supervision of the durable five-table Product runtime, not the legacy
TaskGraph harness or the Bot diagnostics harness. It proposes recovery through
the existing Product interaction authority; it never forces lifecycle states,
changes artifacts, reassigns workers or fabricates execution evidence.

## Context Boundary

```yaml
purpose: Detect idle or missing-work CREATE/RUNNING Collet executions and dispatch bounded, durable interventions.
provides:
  - ColletHarness
  - ColletHarnessScheduler
  - ColletHarnessRepository
  - HarnessAction
  - HarnessActionKind
  - creation_window
  - due_action
  - intervention_id
consumes:
  - ProductProfileServiceProtocol
  - PendingModeRecovery
  - OpenApiBotDeliveryPort
  - ColletHarnessRepository
  - CollaborationSchedulerReadiness
internal_dependencies:
  - agentclaw.community.core.task.context_collab.collaboration
  - agentclaw.community.core.task.context_collab.errors
  - agentclaw.community.core.task.context_collab.g1_secure_govern
  - agentclaw.community.core.task.context_collab.l1_interoperate_deliver
  - agentclaw.community.core.task.context_collab.l2_agent_network
  - agentclaw.community.core.task.context_collab.l4_context_primitives
  - agentclaw.community.core.task.context_collab.l5_methods
  - agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts
  - agentclaw.community.core.task.context_collab.runtime_logging
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.log
  - agentclaw.community.utils
```

### Change impact

The Product runtime DI installs this lifecycle participant and its scoped SQL
adapter. Changes affect automatic intervention timing, direct Stage conversation
messages and Event audit consumers. Product APIs, CAS revisions, G1 checks,
execution routes, acceptance/manual-review gates and the static DAG retain their
existing authority. No new HTTP endpoint, table or schema migration is required.

## G2 supervision and L6 adaptation

There is one supervisor, not separate G2 and L6 harnesses. G2 owns the scheduler,
history-query retry policy, action precedence, delivery uncertainty and the pure
[policy](policy.py) for creation windows, timing and deterministic intervention
identity. These are local Product-runtime recovery rules, not new ACCS wire
operations or mandatory protocol-wide thresholds.

The L6 [SQL adapter](../../l6_products/persistence/collet_harness.py) implements
`ColletHarnessRepository`: it selects the current authoritative rollout/Stage,
interprets persisted dispatch and human-activity audits, reads the exact route,
and atomically reserves claims and appends outcomes in the existing Event ledger.
It reuses the same G2 policy during candidate reads, locked claim revalidation
and the final pre-send check. Keeping that revalidation in the storage transaction
prevents stale history reads from authorizing an action for a changed execution;
it does not give L6 a second supervision loop or an independent threshold policy.

The G2 supervisor consumes `ProductProfileServiceProtocol`, never its concrete
implementation or SQL repository. The existing Product/L5 runtime alone decides
whether to accept `RE_DO`, create a successor and dispatch its Stage. The
[DI fragment](../../../../../di/modules/task/collet_harness.py) assembles the G2
supervisor, L6 adapter, Product service and delivery port.

The ownership move preserves the `product-harness-v1:` identity bytes, claim and
result event schema, system identity, thresholds and no-resend semantics. Existing
claims therefore continue to fence the same action; no database migration is
needed. Internal Python consumers use the canonical G2 import path.

## Bounded scan, queue and worker pool

The scheduler tick is a **scanner**, not a request loop. Each tick:

1. reads one keyset page of at most `limit` candidate Collet ids in a short SQL
   read with its own `scan_timeout_seconds` bound;
2. places each id into a bounded in-process FIFO, deduplicated by
   `(tenant, environment, Collet)` for the queued *and* in-flight lifetimes;
3. returns immediately. A fixed set of `workers` tasks owns every remote
   observation, SQL claim and external send for that page.

Because the scanner never awaits provider IO, one slow history request cannot
delay the other candidates in the same page or the next minute's scan. The
worker count and queue capacity are configuration-driven and validated at
startup; an illegal value refuses to start rather than silently shrinking.

| Environment variable | Default | Bound |
| --- | --- | --- |
| `CONTEXT_COLLAB_HARNESS_WORKERS` | 4 | 1..64 and ≤ `min(db_pool_limit, external_api_concurrency_limit)` |
| `CONTEXT_COLLAB_HARNESS_QUEUE_CAPACITY` | 256 | 1..4096 and ≤ `external_api_queue_limit` |
| `CONTEXT_COLLAB_HARNESS_OBSERVE_TIMEOUT_SECONDS` | 10 | (0, 300] |
| `CONTEXT_COLLAB_HARNESS_CLAIM_TIMEOUT_SECONDS` | 5 | (0, 300] |
| `CONTEXT_COLLAB_HARNESS_SEND_TIMEOUT_SECONDS` | 30 | (0, 300] |
| `CONTEXT_COLLAB_HARNESS_SCAN_TIMEOUT_SECONDS` | 10 | (0, 300] |
| `CONTEXT_COLLAB_HARNESS_SCAN_BUDGET_SECONDS` | 15 | ≥ scan timeout, ≤ 300 |
| `CONTEXT_COLLAB_HARNESS_DRAIN_TIMEOUT_SECONDS` | 20 | (0, 300] |
| `CONTEXT_COLLAB_HARNESS_DB_POOL_LIMIT` | 10 | ≥ workers |
| `CONTEXT_COLLAB_HARNESS_EXTERNAL_API_CONCURRENCY_LIMIT` | 16 | ≥ workers |
| `CONTEXT_COLLAB_HARNESS_EXTERNAL_API_QUEUE_LIMIT` | 1024 | ≥ queue capacity |

Admission and cursor discipline are deliberately tied together. When the queue
is full, the scan budget is exhausted, or the pool is closed, the scanner stops
accepting and advances its keyset cursor **only over ids it actually accepted**
(enqueued or already scheduled). The first unarranged candidate therefore stays
at the cursor and is re-read on the next tick; no async task is created past the
queue bound.

Enqueuing does not claim an intervention. A worker re-reads the authoritative
facts when it starts the item, rechecks environment-wide scheduling ownership,
and only then reserves the action in the existing short SQL transaction, followed
by the unchanged pre-send `is_current` check. The SQL claim, not the queue, still
coordinates multiple replicas and restarts.

Each worker explicitly restores the item's trusted tenant and the harness actor
scope before touching storage or the provider. A process-environment mismatch
fails closed instead of guessing a route.

Shutdown revokes scheduler readiness first, then the scheduler cancels the scan
loop and calls `ColletHarness.shutdown`: acceptance stops at once, already
scheduled work gets a bounded drain (`drain_timeout_seconds`), and any remaining
worker task is cancelled with its durable claim left in place (unknown delivery,
never resent).

Pending-mode recovery and the DSL pump are scheduled on a **separate task** with
their own capacity (`PlatformAutoService` keeps its `_slots`/`_inflight`
bounds). They never share the ordinary supervision worker pool, so a burst of
history reads cannot starve deferred-mode recovery or the pump.

### Timeout and cancellation semantics

| Stage | Timeout | On timeout / cancellation |
| --- | --- | --- |
| Read-only history observation | `observe_timeout_seconds` per attempt (four bounded attempts with the existing backoff) | Cancelled and retried within the bound. The final result is explicitly `timeout`/`failed`, **never** "queried successfully with no messages"; it cannot authorize a history-derived intervention. Ordinary idle rules still apply. |
| SQL claim / `is_current` / `finish` | `claim_timeout_seconds` | The wait is cancelled but the worker thread may still commit. No send follows a claim the worker could not observe; a committed claim remains the durable fence and is never re-claimed. |
| External send | `send_timeout_seconds` (provider call only) | The action keeps its persisted identity, `product_runtime.harness.result` records `unknown`, and the harness never automatically resends. A task cancellation (`CancelledError`) writes no outcome, leaving the claim as the unknown-delivery fence. |

The `sent`/`unknown` result write is a short SQL statement bounded by
`claim_timeout_seconds`, not by the send timeout. A provider call that returns
successfully is therefore always recorded as `sent` even when the ledger write
outlives `send_timeout_seconds`; it is never reclassified as
`unknown`/`send_timeout`. `harness.send.*` latency covers only the external
call, and both the local deadline and a provider-raised `TimeoutError` increment
`harness.send.timeouts`.

### Metrics

`ColletHarness.metrics_snapshot()` and the per-tick `harness.tick` log expose:

- `harness.queue.enqueued`, `.deduplicated`, `.full`, `.depth`, `.depth_max`,
  `.wait.ms`/`.count`/`.max_ms`;
- `harness.oldest_unobserved_seconds` (age of the least recently scanned scope);
- `harness.observe.ms`/`.timeouts`/`.failures`, `harness.claim.ms`/`.timeouts`,
  `harness.send.ms`/`.timeouts`;
- `harness.unknown_delivery`, `harness.job.sent`/`.skipped`/`.errors`,
  `harness.scan.ms`/`.timeouts`/`.failures`/`.budget_exhausted`,
  `harness.mode_recovery.inflight` and `harness.drain.abandoned`.

## Detection and actions

Each minute, the scheduler processes a page of up to 50 active Product Collets
**created within the last 12 hours**. Eligibility uses the original
`product_runtime.collet.created` audit in the current tenant/environment, with
an inclusive window `[now - 12 hours, now]`. Older tasks, future creation times
and missing creation evidence are excluded. A successor rollout, a new Stage or
human interaction does not renew the Collet's creation window. This prerequisite
applies to all four actions below, during SQL scanning, claim reservation and
immediately before sending; an action that ages out is skipped.
Per-tenant/environment keyset pagination prevents already-handled Collets
from starving later ones. The scan filters the creation window before pagination.
`Collet.current_rollout_id` selects the authoritative latest execution, not an
arbitrary historical rollout. Both Collet and rollout must agree on CREATE or
RUNNING. The runtime preallocates future CREATE Stages: for RUNNING, the harness
selects the latest actually RUNNING Stage, not the greatest preallocated Stage ID.
For an all-CREATE rollout, the last Stage represents the same unstarted graph.
Stopped, terminal, REVIEWING and RUN_FINISHED/manual-review waits are excluded;
a RUNNING aggregate with no RUNNING Stage is not a working-session target.

For the existing 15-minute/two-hour/six-hour rules, idle time starts at the
**later** of the current state-entry audit and the latest human interaction
anywhere in the Collet. Thus a newly dispatched Stage or new
rollout gets its own full grace period, even if the user's last input was old.
CREATE uses the creation/successor audit; RUNNING uses that Stage's committed
dispatch audit. Routine SQL `gmt_modified`, progress observations, Bot reports,
planner replies and automated harness messages do not reset this clock.
Event GMT is explicitly Beijing wall time and converted to an aware UTC instant;
SQL TIMESTAMP defaults/session timezones are not used to infer elapsed time.
Missing state-entry evidence fails closed rather than guessing a historical age.

| Current rollout / Stage | Strict threshold | Action |
| --- | --- | --- |
| CREATE / CREATE | >15 minutes | `ProductProfileService.interactive(..., "任务一直没有开始运行，请重试")` |
| RUNNING / RUNNING | >10 minutes since Stage dispatch, and history empty/unavailable | Request `RE_DO` through `ProductProfileService.interactive` (see below) |
| RUNNING / RUNNING | >20 minutes since Stage dispatch, and newest history message >10 minutes old | `ProductProfileService.interactive(..., "检测发现任务执行异常，请整体重试RE_DO")` (see below) |
| RUNNING / RUNNING | >2 hours idle, at most 6 hours | Send a progress question to the Stage's existing working session |
| RUNNING / RUNNING | >6 hours idle | `ProductProfileService.interactive(..., "任务为什么运行这么久还不结束")` |

A qualifying missing-work intervention takes precedence over an ordinary idle
intervention in the same tick. With nonempty history, the ordinary rules are
unchanged. Among those rules, the six-hour intervention takes precedence on a
first late scan; it does not also send the overdue two-hour question. A previously sent question does not postpone
the six-hour escalation. The question uses the **persisted dispatch route's**
Bot, owner, lifecycle and session, never a newly resolved/random candidate. It is
a new message, not a Stage redispatch: it does not replace the Stage's original
run/session route or mark execution finished. The provider must support messages
to an existing working session; no live provider compatibility is asserted here.
The intervention result is the existing planner's governed decision, not a
promise that the harness itself has repaired or restarted the task.

## Missing-work recovery without a startup receipt

For the latest actually RUNNING Stage, the harness reads the existing session
history once its committed dispatch audit is **strictly more than 10 minutes**
old. This is Stage runtime age, not time since human input: later human input
does not restart the 10-minute grace period. No startup receipt, engine change,
BaaS change or additional database table is required.

The query uses `OpenApiBotDeliveryPort.get_session_messages` with `limit=1000`
and the committed dispatch route's session, actual Bot/owner and lifecycle.
BaaS applies a prefix limit to the provider's returned history, so the harness
requests the supported maximum rather than assuming the first entry is newest.
This does not expand the provider's own history window or guarantee a full
session history. Any returned message counts; the harness does not filter by role
or infer work from message text. Nonempty history consumes no intervention claim
and remains eligible for inspection on later ticks. A successful empty response
immediately qualifies for recovery. A failed or timed-out query is retried at
most **three times after the initial attempt** (four attempts total), with a
one-second wait between failures, and each attempt is bounded by
`observe_timeout_seconds`.
A later successful response wins, whether empty or nonempty. If all attempts
fail or time out, the observation is reported as `failed`/`timeout`: it is **not**
an empty session and does not authorize the missing-work intervention. Only the
independent ordinary idle rules can still apply on that tick. Cancellation
propagates without retry or recovery. Missing delivery configuration or an
untrustworthy persisted route fails closed rather than pretending a history
request was made.

After empty history or exhausted query retries, a short SQL transaction reserves
an intervention only if the exact execution, human-activity epoch and eligibility
still match the pre-query candidate. The runner revalidates again before sending.
No SQL lock is held over history queries, retry backoff or planner I/O. The
intervention uses this exact template with the persisted Stage name:

```text
经检测，当前任务的stage：{stage_name}长时间处于RUNNING状态，但是检测不到实际工作消息，判定为任务异常，总体需要重试，请RE_DO
```

The action kind is `missing_work_intervention`. It calls the existing Product
`interactive` API with its durably reserved action ID; it does not send a progress
question to the worker, directly redispatch, force a failure state or bypass
planner/budget/CAS/cancellation authority. The actual planner decision may still
be `DO_NOTHING` or fail. A given execution/human epoch gets at most one reserved
missing-work intervention, including when the planner call times out or a process
crashes. Later ordinary idle actions remain independent.

This is an operator-selected **recovery heuristic, not proof that the engine did
not start**. A history outage, an empty response masking an upstream failure, or
work that has not appeared in history can cause an unnecessary retry request.
The message intentionally requests `RE_DO` even after read failures; it is not a
new engine execution fact or a guarantee that the original run has stopped.

Diagnostics include `harness.history_checked` (message presence and attempt
count) and `harness.history_query_failed` (attempt, maximum attempts and exception
type), in addition to the existing claim/result audit and send/failure logs.
Neither message bodies nor provider exception text are logged or persisted.

## Stale nonempty-session retry

A missing startup receipt is not the only silent failure. The Stage may have
produced some work and then gone quiet. For the same latest actually RUNNING
Stage, once the session history is nonempty the harness also parses the newest
message timestamp by taking the maximum parsed instant across the returned
messages, independent of their order. When the Stage has run for **strictly more
than twenty minutes** since its committed dispatch audit and that newest message is
**strictly more than ten minutes old**, it reserves a
`stale_work_intervention` and calls the same Product `interactive` API with this
fixed template:

```text
检测发现任务执行异常，请整体重试RE_DO
```

The two clocks are independent on purpose: the twenty-minute gate is Stage runtime
(not time since human input), and the ten-minute gate is the age of the newest
work message. Exactly twenty minutes of Stage runtime or exactly ten minutes of
message age does not qualify. A session with recent traffic yields no history
action and keeps the ordinary two-hour/six-hour rules. A message without a
parseable timestamp counts as present (so it never masquerades as an empty session) but cannot prove
staleness, so no stale retry is sent. The timestamp is read from the provider
message (`created_at`, with legacy `gmt_created`/`timestamp` tolerated) and
normalized to UTC; an offset-less value is treated as UTC rather than guessing a
host timezone.

The stale claim reuses the same probe-then-reserve fencing as missing work: a
short SQL transaction re-checks the exact execution and human-activity epoch
before reserving, and the runner revalidates eligibility immediately before the
send. The action kind is `stale_work_intervention`; it does not send a worker
progress question, redispatch, force a failure state or bypass planner/budget/
CAS/cancellation authority. A given execution/human epoch gets at most one
reserved stale retry, and it is never automatically resent after a timeout or
crash.

## Human activity and trusted identity

The shared Product service records human `interactive` input after validation,
authorization, receipt replay and current-rollout checks, **before** calling the
planner. `ProductInteractionActivity` records a deterministic
`product_runtime.interaction.received` audit, without message plaintext or a CAS
revision change. Slow/failed planning therefore does not erase incoming activity;
a retry with the same UUID/input keeps its first timestamp and changed input is
a conflict. Older accepted human `interactive` receipts remain readable as a
fallback. When both the received event and receipt exist, only the received
event counts; a delayed receipt is not another human message. Legacy runtimes
without this optional activity adapter keep their existing interaction behavior.

The harness binds `system:context-collab-harness`, source `product_harness`, only
at its trusted library entrypoint. It never impersonates the Collet owner and
never writes human-input activity. Normal Product authorization, receipt replay,
explicit-stop consent and current-rollout/CAS checks still apply.

All SQL reads, claims and outcomes retain the current trusted tenant/environment.
The automatic lifecycle loop inherits the bootstrap's tenant (normally the
default tenant) and deployment environment; it does not bypass tenant guards to
enumerate other tenants. Hosts scheduling another tenant must call `run_once`
inside that tenant's trusted scope. A request cannot supply scope or actor data.

## Environment-wide scheduling

The [deployment policy](../../../task_config/scheduler_owner.py) controls **all**
Collet supervision, pending-mode predictions and DSL workers in an environment,
including Todo, other products and existing Collets. It does not route HTTP,
change Product task ownership, expand tenant access or transfer notification jobs.
Both applications keep the loop running for readiness. Each tick checks admission
before scanning; every new reservation rechecks inside its short SQL transaction.
Work already claimed may settle under its original fence. No provider I/O holds
the configuration lock. Switching does not restart terminal work, bypass review,
or authorize a resend of an unknown operation.

Deploy the gate to **both** applications and drain older binaries before switching.
Verify the same database, tenant scope, frozen definition support and provider
capabilities. Manually maintain `task_config` key `context_collab_scheduler_owner`
with type `single_string`. Only `pre` (including `prepub`) and the exact value
`agentclawengine` select the alternate application. Set `agentclaw` to switch
back. The configuration API takes a plain string; the stored value is JSON
string text including quotes. Outside `pre`, including `prod`/`gray`, the
scheduler is always `agentclaw`.

Missing, empty, malformed or unreadable configuration defaults to `agentclaw`.
Check `scheduler.owner_fallback` on read or validation errors. A scan fallback
does not bypass the in-transaction check. If only one application cannot read
the configuration even at claim time, the two can disagree on the owner. Per-work
reservations still apply, but the switch is not an exclusive distributed lock.
A failed transaction cannot authorize an external send. Configuration write
access is unchanged.

No restart is needed. Check the next minute ticks and claim events on the target;
recovery still observes pagination, leases and existing timing rules. Direct
`platform_auto` creation on a non-owner persists `PENDING_MODE` but must wait
for the owner's strict >5 minute recovery window unless retried on the owner.

## Deduplication, races and delivery uncertainty

A short transaction locks the Collet, re-evaluates eligibility and appends one
`product_runtime.harness.claimed` Event. Its deterministic identity covers scope,
Collet, rollout, Stage, state entry, last human-input epoch and action kind.
Multiple replicas and process restarts therefore reserve at most one action per
epoch/threshold. A new human message or execution opens a new epoch; a polling
tick does not. Claims do not mutate business status or hold SQL locks during IO.
The runner revalidates eligibility immediately before IO. Subsequent Product
state changes are protected by the existing interactive current-rollout/CAS
checks. There is no distributed transaction with the provider: a transition or
human message arriving after that last check can race with an already-started
remote send. The harness does not cancel or resend it based on guesses.

`product_runtime.harness.result` records `sent`, `skipped` or `unknown`. A failed,
timed-out or cancelled/crashed claimed send is **not automatically retried**:
the provider may already have accepted it. A claim with no result also means
unknown delivery, not permission to resend. Operators must inspect the provider
and audit before an explicit new intervention; no automatic claim deletion or
lease expiry authorizes another message. An independent six-hour escalation is
still eligible after a failed two-hour question. Logged failures contain only
exception types, not private provider payloads. Per-Collet failures are counted
and isolated; scan failures are logged and the lifecycle continues next tick.

## Verification

Pure timing/identity tests:
`tests/community/core/task/context_collab/test_harness_policy.py`.
Work-pool tests (bounded queue/cursor, deduplication, slow-request isolation,
distinct timeout semantics, tenant/actor rehydration, shutdown ordering and
independent mode-recovery capacity):
`tests/community/core/task/context_collab/test_harness_work_pool.py`.
The dependency gate is
`tests/community/architecture/test_context_collab_harness_boundaries.py`.
Offline consumer/SQL/DI tests:
`tests/community/repository/task/context_collab/product_relational/test_collet_harness.py`.
The missing-work rule's SQL/consumer tests are in
`tests/community/repository/task/context_collab/product_relational/test_harness_work_messages.py`.
Stale-work checks, including prefix-limited multi-message history and message
ordering, are covered in
`tests/community/repository/task/context_collab/product_relational/test_harness_stale_work.py`.
Together they exercise the 12-hour creation window (including expiry before
delivery), thresholds, input receipt timing, persisted identity routing,
concurrent claims, restart behavior, scope isolation, history-query retry bounds,
state changes during queries, exact Stage feedback and lifecycle discovery.
Activity-port failure and concurrent receipt replay are covered separately in
`tests/community/core/task/context_collab/product_profile_service/test_interaction_activity.py`.
The harness module is registered in the module-boundary architecture gate.

## Deferred Todo collaboration-mode recovery

The injected `PendingModeRecovery` port adds an independent strict **>5 minute**
rule for `collaboration_pending_v1` Collets. Its L6 adapter selects scoped pending
rows, schedules asynchronous assistant decisions, and resumes already-decided
admissions without a second prediction. The pure `mode_decision_due` policy is
shared with the locked claim. Keyset pagination, a bounded process queue and
persisted 240-second leases/fences keep restarts and replicas safe. This rule
uses the explicit pending creation instant, not GMT modification/human activity,
and has no twelve-hour upper cutoff. Exactly five minutes is not yet due.

This recovery is separate from the four legacy intervention kinds: it needs no
Stage or existing rollout, never calls legacy `interactive`, and cannot dispatch
before DSL capability admission. Its port only schedules work; slow Bot I/O does
not block a harness tick. The adapter also pumps committed DSL execution intents.
See the [owning delegation contract](../../l6_products/collaboration_runtime/README.md#todo-platform-auto-delegation)
for response format, trusted actor continuation and fail-closed deployment rules.


## Production DSL Host readiness

The lifecycle scheduler shares running readiness with the
[production DSL Host](../../l6_products/collaboration_host/README.md). Startup
sets readiness only after creating the actual loop; shutdown clears it before
cancellation. Admission requires that evidence plus schema/configuration,
provider ports, exact observed skills and the trusted-network task bridge.
A Gateway signing key is not a prerequisite for this direct Backend ingress. A DI binding
alone is not scheduler readiness. The existing mode-recovery tick also pumps
DSL intents and reconciles original UNKNOWN operations before claiming new work.
Per-Collet failures remain isolated by the pump; failed persistence writes are
propagated, not swallowed by automatic reconciliation. Trusted tenant/env
scheduling restrictions above remain unchanged.

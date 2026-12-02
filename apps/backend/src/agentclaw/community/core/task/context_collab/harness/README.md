# Collet runtime harness

Sidecar supervision of the durable five-table Product runtime, not the legacy
TaskGraph harness or the Bot diagnostics harness. It proposes recovery through
the existing Product interaction authority; it never forces lifecycle states,
changes artifacts, reassigns workers or fabricates execution evidence.

## Context Boundary

```yaml
purpose: Detect idle CREATE/RUNNING Collet executions and dispatch bounded, durable interventions.
provides:
  - ColletHarness
  - ColletHarnessScheduler
  - ColletHarnessRepository
  - HarnessAction
  - HarnessActionKind
consumes:
  - ProductProfileServiceProtocol
  - OpenApiBotDeliveryPort
  - ColletHarnessRepository
internal_dependencies:
  - agentclaw.community.core.task.context_collab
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

## Detection and actions

Each minute, the scheduler processes a page of up to 50 active Product Collets
**created within the last 12 hours**. Eligibility uses the original
`product_runtime.collet.created` audit in the current tenant/environment, with
an inclusive window `[now - 12 hours, now]`. Older tasks, future creation times
and missing creation evidence are excluded. A successor rollout, a new Stage or
human interaction does not renew the Collet's creation window. This prerequisite
applies to all three actions below, during SQL scanning, claim reservation and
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

Idle time starts at the **later** of the current state-entry audit and the latest
human interaction anywhere in the Collet. Thus a newly dispatched Stage or new
rollout gets its own full grace period, even if the user's last input was old.
CREATE uses the creation/successor audit; RUNNING uses that Stage's committed
dispatch audit. Routine SQL `gmt_modified`, progress observations, Bot reports,
planner replies and automated harness messages do not reset this clock.
Event GMT is explicitly Beijing wall time and converted to an aware UTC instant;
SQL TIMESTAMP defaults/session timezones are not used to infer elapsed time.
Missing state-entry evidence fails closed rather than guessing a historical age.

| Current rollout / Stage | Strict idle threshold | Action |
| --- | --- | --- |
| CREATE / CREATE | >15 minutes | `ProductProfileService.interactive(..., "任务一直没有开始运行，请重试")` |
| RUNNING / RUNNING | >2 hours, at most 6 hours | Send a progress question to the Stage's existing working session |
| RUNNING / RUNNING | >6 hours | `ProductProfileService.interactive(..., "任务为什么运行这么久还不结束")` |

The six-hour intervention takes precedence on a first late scan; it does not also
send the overdue two-hour question. A previously sent question does not postpone
the six-hour escalation. The question uses the **persisted dispatch route's**
Bot, owner, lifecycle and session, never a newly resolved/random candidate. It is
a new message, not a Stage redispatch: it does not replace the Stage's original
run/session route or mark execution finished. The provider must support messages
to an existing working session; no live provider compatibility is asserted here.
The intervention result is the existing planner's governed decision, not a
promise that the harness itself has repaired or restarted the task.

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

Offline consumer/SQL/DI tests:
`tests/community/repository/task/context_collab/product_relational/test_collet_harness.py`.
They exercise the 12-hour creation window (including expiry before delivery),
thresholds, input receipt timing, persisted identity routing,
concurrent claims, restart behavior, scope isolation and lifecycle discovery.
Activity-port failure and concurrent receipt replay are covered separately in
`tests/community/core/task/context_collab/product_profile_service/test_interaction_activity.py`.
The harness module is registered in the module-boundary architecture gate.

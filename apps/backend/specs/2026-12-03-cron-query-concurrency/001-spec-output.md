---
agent: tc-review
status: ready-for-implementation
created: 2026-12-03
iteration: 1
---

# Cron query preparation concurrency

## Requirement and scope

Prevent synchronous device reads and targeted connection resolution from blocking
the event loop while Cron requests already execute concurrently. Keep the change
inside the existing Cron service and preserve its API, routing and failure
contracts. The authoritative implementation baseline is GitHub `inclusionAI/Avernet`
`dev` at `44c75767616ce511183222062f4a81ff9d5fd414`.

The user authorized implementation, local verification, rebase onto remote `dev`,
a single-commit source PR, and repair of related CI/review failures. Deployment
and environment QA are outside this delivery. Any host gitlink update is manual.

## Coding specification

### Existing flow and allowed changes

`list_all_crons` builds runtime targets, expands instances with bounded concurrent
coroutines, and gathers per-target reads. Ordinary reads already offload query
preparation under the service preparation semaphore. Two synchronous operations
still run directly on the event loop:

- `_expand_runtime_target` reads the binding device before its asynchronous
  instance query.
- `_forward_runtime_target_request` resolves connection context before invoking
  the asynchronous transport. Auto-selected Caller reads use this path.

Use the existing `asyncio.to_thread` approach for these operations. Retain the
existing instance-expansion bound and share the service's existing preparation
semaphore for targeted connection resolution. Release the preparation permit
before awaiting the transport. Do not acquire the same semaphore twice around
nested operations.

Do not replace targeted resolution with `_prepare_runtime_query`: that method
performs additional checks and maps exceptions into result dictionaries. Targeted
operations must retain their current exceptions and response mapping. Moving
the shared forwarding helper may also affect scheduling of explicit read/write
requests; their authorization, routing, payload and exception behavior must remain
unchanged.

### Explicit exclusions

- No concurrency-limit increase, new executor, shared cache or pipeline redesign.
- No parallelization of the initial Bot/Caller target-building loop in this change.
- No provider transport, repository, auth, schema, runtime binding or provisioning changes.
- No changes to Caller identity, stage filtering, instance membership or fallback rules.
- No claim of a specific production latency improvement without deployed evidence.

### Key methods

| Method | Responsibility | Inputs and outputs | Preserved effects |
| --- | --- | --- | --- |
| `_expand_runtime_target` | Validate the device and expand a runtime target without a synchronous device read on the event loop | Existing target and optional supplied device; existing expanded targets and failures | Existing provider lookup, status validation, instance enumeration and failure reasons |
| `_forward_runtime_target_request` | Prepare a targeted connection off-loop under the existing preparation bound, then forward once | Existing target, method, path, body and params; existing response or exception | Resolve the same identity/binding/instance, invoke the same transport and retain read timeout/write semantics |

No new domain model, persisted field or public interface is needed.
`CronRuntimeTarget` remains immutable and unchanged; worker-thread code receives
the existing target and must not mutate shared request state.

### Diagnostics

Use the existing logger and compact stable preparation events to identify the
operation, Bot, binding and stage, with monotonic elapsed time and outcome.
Where queue timing is added, measure waiting separately from worker execution;
do not label combined time as network duration. Existing HTTP boundary request,
response and error diagnostics remain in force; this change introduces no new
HTTP boundary or transport contract.

Never log connection objects, `conn_info`, headers or credentials. Existing
exception mapping and diagnostic behavior must remain intact; do not introduce
a generic redaction framework or dump arbitrary resolver return values. Tests
must cover success/failure event identity and absence of credential placeholders.

### File scope

| Path | Change |
| --- | --- |
| `apps/backend/src/agentclaw/community/core/cron/services/cron_runtime_targets.py` | Offload the two synchronous operations, retain bounds and add focused preparation diagnostics |
| `apps/backend/tests/community/core/cron/services/` | Add behavior-oriented concurrency, failure and compatibility regression coverage |
| `apps/backend/src/agentclaw/community/core/cron/README.md` | Document the verified preparation behavior and its limits |
| `apps/backend/specs/2026-12-03-cron-query-concurrency/` | Record specification and actual validation/review/PR status |

### Acceptance criteria

- A blocked device read during instance expansion permits an independent event-loop task to progress.
- A blocked targeted/Caller resolver permits an independent event-loop task to progress.
- Multiple independent targets enter preparation concurrently, bounded by the existing limits; transport waits do not hold preparation permits.
- A supplied device still avoids another provider read; expansion ordering and failure classifications remain unchanged.
- Targeted resolver exceptions still propagate through the original targeted error mapping; transport is not called after resolution fails.
- Caller authentication/owner separation, Teclaw service-stage selection, explicit instance membership and no-provisioning behavior remain unchanged.
- New behavior tests fail against the baseline and pass against the implementation, without private-method replacement as a substitute for behavior.
- Run affected Cron tests, relevant architecture/lint checks, and diff whitespace checks. Record measured changed-line coverage (target at least 90%) and actual remote gate results separately; never lower repository thresholds.

## Review specification

Review the exact diff against `dev`, with special attention to whether the worker
receives immutable routing data, semaphore lifetime, cancellation, exception
classification, and accidental changes to write paths. A cancelled await cannot
stop a synchronous worker already running; preserve the existing bounded-work
model and do not claim hard cancellation of provider I/O.

Reject new authorization shortcuts, provisioning/fallback, replacement of the
targeted resolver with a different preparation policy, unbounded fan-out,
credential-bearing logs, unused imports/variables, unrelated refactors, and
coverage-gate relaxation. Keep modified source files within repository size rules.

## QA specification

| Case | Action | Expected evidence |
| --- | --- | --- |
| Q1 | Block a synchronous device-provider read while scheduling a heartbeat | Heartbeat progresses before the read is released; correct target returned after release |
| Q2 | Run more targets than the expansion bound against a blocking provider | More than one operation enters, peak stays within the bound, ordering and failures remain stable |
| Q3 | Block a targeted resolver and schedule an independent coroutine | Coroutine progresses; the exact existing routing arguments reach the resolver |
| Q4 | Exercise more targeted preparations than the service bound | Preparation remains bounded and frees capacity before a blocked transport finishes |
| Q5 | Raise existing device/resolver errors | Original failure/exception classification remains; failed resolution performs no transport call |
| Q6 | Exercise Caller, Teclaw, stage and explicit-instance suites | Authentication, membership, stage selection and no-provisioning assertions remain green |
| Q7 | Capture success and failure preparation logs with credential-bearing fake connection data | Identifiers, elapsed time and outcome are available; connection credentials are absent |

Use controlled synchronization events and finite test timeouts to avoid flaky
latency thresholds and deadlocks. This suite validates scheduling behavior, not
external provider performance.

## Delivery specification

Create only an Avernet source worktree. Rebase onto fresh GitHub `dev`, verify
the task-only diff and squash local work into one commit before initial push.
Create an English PR with Problem, Solution and Validation sections and inspect
its actual head-specific checks and reviews. Keep local unit results, remote CI,
host integration and deployment as separate statuses. Rollback is a revert of
the single source commit; no data or configuration migration is involved.

Owning behavior reference: [Cron domain README](../../src/agentclaw/community/core/cron/README.md).

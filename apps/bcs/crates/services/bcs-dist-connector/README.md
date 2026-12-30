# Distributed Connector observations

The [Connector engine](src/lib.rs) accepts one optional synchronous callback
through `ConnectorEngine::install_observer`. Hosts that know the cell use
`install_scoped_observer` to attach it to the dispatch ID during the first
capability lookup and subsequent actor work. Install it before `run`. Clones
share the callback. The first installation wins and callback unwinds are
isolated. Hosts supply nonblocking callbacks, aggregation and output policy.
The [event types](src/observer.rs) carry identifiers, outcomes, durations and
counts. Observation adds no store reads or remote calls.

Each acquired holder generation produces one attempt when the actor ends or
is dropped. A repeated hint for a running actor only wakes it. Timing begins
at claim and samples the frozen dispatch timestamp as soon as the claim
succeeds. Resume and takeover are recovery attempts. Compensating and
redelivered hints are retries unless the holder is recovering. Use live
attempts for normal queue latency.

The host's resolver calls `observe_resolution` with bounded labels and the
elapsed duration. Each completed outbound operation calls `observe_outbound`
with both monotonic endpoints and any measured byte counts, including stream
completion or cancellation. These hooks are scoped to the claim or actor
future. Outside that scope they do nothing. The engine merges overlapping
intervals and keeps at most 1,024 disjoint intervals per attempt. Missing,
invalid or overflowing coverage leaves the downstream duration unavailable.
Callback writes can overlap an open stream. Compute overhead by subtracting
only the union of downstream intervals from the full attempt duration.

`capacity()` reads local partition and live actor counts. `AtCapacity` counts
receive or recovery opportunities deferred for lack of slots. The engine
does not read more hints to estimate demand. Renewal events separate uncertain
failures from confirmed membership loss. Ownership events cover partition
claims, takeovers and incoming handoff decisions.

Failed, canceled, and rejected terminal callbacks do not emit a progress signal.
In particular, a [conservative recovery](tests/recovery.rs) can report a
local failure without establishing that downstream execution resumed.

For live concurrency, `install_observers` adds an optional actor-scoped
activity callback. A transport can keep the guard from `outbound_started`
through stream closure. Dropping the guard closes that sample even after the
calling future has ended. No active actor means no guard. The control
snapshot includes orphans in pending work. Do not count them twice.

See [attempt tests](tests/observer.rs), [membership scheduling tests](tests/membership_latency.rs)
and [Worker observations](../bcs-dist-worker/README.md#optional-observations).

## Downstream contexts

The [actor](src/context.rs) and [A2A client](../../application/bcs-app-a2a-delivery/CONTEXT.md#distributed-connector)
omit the context on an unbound Start. The first nonempty context from the
agent is evidence for that dispatch. The holder saves it on the remote Task
or direct Message before admitting a reliable `ContextBound` control input.
Context IDs must pass [the model check](../../contracts/bcs-dist-model/src/session.rs).
Once the dispatch has a context, including one supplied by the caller,
subsequent replies use it and a differing ID fails the call without publishing
the mismatched result. A direct Message can omit its ID entirely.

For a cancellation, the agent's Task may arrive in the cancel response or
in a follow-up query after a refusal. The holder checks the Task and context
before using its status. A changed identity leaves cancellation unconfirmed
and fails the dispatch. A first context is stored in the same fenced write
as the cancellation observation, then admitted before any terminal event.

After a takeover, the new holder repeats the binding from durable evidence
before querying or resubscribing. The [Inbox](../bcs-dist-store/src/inbox/README.md)
deduplicates it by dispatch across holders. An accepted direct Message
replays from the dispatch without sending again. Network uncertainty before
the response becomes durable retains the normal uncertain-send policy.
The [dispatch limits](../bcs-dist-store/src/dispatch/README.md#explicit-initial-capacities)
allow inline-only deployments to retain a direct reply within the usual Inbox
budget.

The INFO event `Connector downstream context reported` identifies the dispatch
and holder epoch. A WARN event `Connector rejected downstream identity` carries
a bounded reason code. Both include the optional trace ID and omit the opaque
context. The per-attempt observer counts confirmed admissions (including
duplicates) in `context_reports` and rejected responses in `identity_rejections`.
Callback timing includes the binding while the chunk counter covers remote
content only.
See [recovery and validation tests](tests/context.rs) and the
[held dispatch tests](../bcs-dist-connector-store/tests/conformance_dispatch_board.rs).

## Frame admission

[Classification](../../contracts/bcs-dist-model/src/input.rs) is shared by
streaming, polling and recovery. `Stream` carries progress, observations or a
live Task. `ArtifactDelta` carries a chunk. The reliable path uses `Waiting`
with the input or authorization status, `Terminal` with one of four task
outcomes, and `ContextBound` for the validated downstream context. The
[Runner](../bcs-direct-a2a-runner/CONTEXT.md#protocol-projection) projects the
public frame after resolving its payload. Local failures keep their code.
A refused reply is recorded as control evidence outside the protocol message.

## Reply recovery

The existing Inbox key identifies a wait. Its business digest includes the
original message, so a repeated key with different options is a conflict.
`confirmed_input_through` tracks accepted inputs. A separate durable refusal
records the retired sequence and waiting message digest. Both survive claim
changes. Re-query the bound task before re-opening a refused HITL wait.
On takeover, a queryable HITL dispatch with a pending reply checks the
previous holder's send intent before opening a new subscription. This keeps a
later question from being admitted under the previous round's key.
Never replay a resolution whose outcome is uncertain without explicit remote
idempotency. Repeated reads of the same batch cannot acknowledge a send.
See [control](src/control.rs) and [runner](../bcs-direct-a2a-runner/CONTEXT.md#waiting-and-continuation).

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

See [attempt tests](tests/observer.rs), [membership scheduling tests](tests/membership_latency.rs)
and [Worker observations](../bcs-dist-worker/README.md#optional-observations).

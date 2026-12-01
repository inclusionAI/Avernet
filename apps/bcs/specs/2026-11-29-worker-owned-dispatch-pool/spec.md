# Worker-owned Dispatch pool

## Decision

The Agent a session may call and the pool that executes a call are separate
concerns. Authorization says *which Agent*; execution routing says *where*.

- `AuthorizedAgent` is `{ agent }`. No Agent, session or Gateway setting names a pool.
- A Runner returns `ActionIntent::StartDispatch(DispatchRequest)`, which is
  `DispatchSpec` without `pool`. A Runner cannot name a pool, even optionally.
- The Worker validates that the Agent is in `authorized_agents`, then builds the
  `DispatchSpec` with `DispatchRequest::route(dispatch_pool)` before the
  `CreateDispatch` effect is committed. `dispatch_pool` is a required argument of
  `WorkerProcessor::new`; there is no default. `new` rejects a pool that cannot be a
  command-stream key segment (`PoolId::validate`, which the Store's key layout also uses: empty, over 256 bytes, `:`, `{`, `}`,
  whitespace or control characters), since such a Dispatch would never be claimed.
- `DispatchSpec.pool`, per-pool Store notification and per-pool Connector
  consumption are unchanged.

## Invariants

1. A committed Dispatch keeps the pool recorded in its `CreateDispatch` effect.
   Outbox replay, restart and takeover read the persisted `DispatchSpec`; they never
   consult the Worker's current `dispatch_pool`. The effect digest and the Store's
   `Intent` equality include `pool`, so a different pool for the same `did` is a conflict.
2. Changing `dispatch_pool` affects only Dispatches committed afterwards.
3. An Agent outside `authorized_agents` is rejected with `dispatch_binding`.

## Required deployment properties

- **AgentId is unique across the deployment** and every Connector, in any pool,
  resolves the same AgentId to the same endpoint, credentials and protocol
  capabilities. Pools are interchangeable executors, not registry namespaces.
  Nothing in code enforces this yet; Agent Port onboarding is expected to guarantee it.
- `dispatch_pool` must name a pool that has Connectors. A Dispatch committed to a
  pool without Connectors stays pending without an error.
- When changing `dispatch_pool`, drain the old pool's Connectors before removing
  them: Dispatches already committed there stay there.

## Compatibility

`SessionSpec.authorized_agents` is part of the session digest, so the digest of
new sessions differs from sessions created before this change. No code compares
that digest, and the feature has not shipped, so there is no migration and no
version bump. Use a fresh namespace for development environments created earlier.

## Not in scope

Per-Agent or dynamic pool selection, moving a running Dispatch between pools,
Agent-level quotas, and scope authorization policy.

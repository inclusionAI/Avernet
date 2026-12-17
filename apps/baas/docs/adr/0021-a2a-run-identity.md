# ADR-0021: Use one ID for an A2A task and its BaaS run

## Status

accepted

## Date

2026-12-16

## Applies to

community

## Context

The gateway creates one queued run per new task. A separate lookup column
would require upgrading the shared run table, including for non-A2A traffic.
The server transport may already have assigned an ID before dispatch.

## Decision

This supersedes only the identity decision in [ADR-0020](0020-a2a-gateway-http-server.md).
Use the server-assigned task ID as `run_id`. If the transport has not assigned
one, the dispatcher generates a UUID and returns it as both receipt IDs.
Caller metadata is not an ID source. Dispatch creates new tasks only; a
transport must not dispatch a continuation as another new run.

Look up results and cancel directly by `run_id`. The downstream agent can
assign its own ID without changing the inbound task or queue identity.

## Consequences

**Positive:** No table migration, extra index or reverse lookup is required.

**Negative:** The gateway does not model multiple runs per inbound task.

**Risks:** Drain any tasks created with distinct IDs before switching. An
existing optional mapping column can remain unused; no column is dropped.

## Evidence

- `src/secbaas/community/core/service/a2a/_dispatch.py`
- `src/secbaas/community/core/service/a2a/_task_engine.py`
- `tests/unit/core/service/a2a/test_a2a_domain.py`
- `sqls/baas_schema.sql`

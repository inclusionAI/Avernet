---
status: implemented
date: 2026-12-02
owner: BCS distributed coordination
---

# Connector peer split

## Scope and authority

This is a follow-up to
[2026-11-26-connector-partition-ownership](../2026-11-26-connector-partition-ownership/)
(inclusionAI/Avernet#4484). That change gave each Connector command partition
one owner and, on drain, hands each partition to a peer Connector over HTTP.
To ship quickly it borrowed the Worker's peer machinery. This spec moves the
Connector's part out of the Worker crates. It changes names and crate
locations only; the handoff protocol and its behavior stay exactly as adopted.

## Problem

- The Connector's peer route (`POST /internal/bcn/connector/handoff`) lives in
  the Worker's HTTP adapter, so the Worker adapter has to know the Connector's
  application service.
- The Connector calls peers through the Worker's HTTP client (built with the
  Connector route prefix). A Connector deployment pulls in crates named after
  the Worker, and its errors are reported as `worker_peer_*`.
- The outbound port the Connector depends on is named after the Worker and
  carries a second step (`source_done`) the Connector never calls.

Two `TODO(connector-peer-refactor)` comments mark the first two points.

## Behavior

1. **One role-neutral peer port.** Both roles offer a partition to a peer
   through the same port, which has only the handoff step. The Worker's
   second step (telling the target the source is done) is a Worker-only
   extension of it. The Connector depends only on the role-neutral port, and
   keeps the port's security contract: the caller's exact instance is bound by
   the transport, and target addresses come only from current member records.
2. **One shared peer client.** One outbound client serves both roles. It is
   built for the target role's route prefix. A Worker-only wrapper adds the
   Worker's second step; the Connector variant cannot offer it. The client
   keeps every existing check (address validation, 16 KiB response cap, no
   redirects, no proxy, source/target identity checks, validation of an
   `Accepted` answer). Its error codes lose the Worker prefix
   (`worker_peer_*` → `peer_*`).
3. **Each role owns its HTTP adapter.** The Connector's peer route moves to a
   Connector HTTP adapter of its own, with its round-trip test. The Worker's
   adapter serves Worker routes only.
4. **Nothing on the wire changes.** Paths (`/internal/bcn/worker/handoff`,
   `/source-done`, `/wake`; `/internal/bcn/connector/handoff`), JSON request
   and response bodies, the 16 KiB request and response limits, and the caller
   binding (an `Extension<Instance>` the host sets; 401 without it) are
   unchanged, so old and new processes keep handing off to each other during a
   rolling deploy.
5. **No compatibility aliases.** Old crate and type names are removed, not
   re-exported. The downstream host is updated separately.

## Acceptance criteria

- AC1: The Connector's ports hold the role-neutral peer port; nothing in the
  Connector service names the Worker's peer port or client, and the Connector
  service has no HTTP dependency.
- AC2: The Worker's peer port extends the role-neutral port with only the
  Worker's second step; the Worker runtime keeps using it.
- AC3: The shared client crate replaces the Worker client crate; the
  Connector-prefixed client has no `source_done`; error codes are `peer_*`.
- AC4: The Worker HTTP adapter exposes only the Worker router; the Connector
  router lives in its own adapter crate under `adapters/http/`.
- AC5: Round-trip tests pass for both routes: the Worker route (handoff,
  source-done, wake) and the Connector route (handoff only; Worker paths
  answer 404 there).
- AC6: No `TODO(connector-peer-refactor)`, `HttpWorkerPeer::connector` or
  `bcs-dist-worker-client` remains outside the adopted 2026-11 specs.
- AC7: Workspace check, the named crates' tests and clippy (`-D warnings`)
  pass; no file exceeds 1,000 lines.

## Out of scope

- Any change to the handoff protocol, its timing, or the owner-record types
  (`ShardLeasePort`, `HandoffRequest`, `ShardClaim`, `ShardId`, `WorkerEpoch`).
- Mounting either router or wiring the client in this repository's binary.
- The downstream host's update.

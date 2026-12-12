# Peer HTTP client

Outbound peer client shared by Workers and Connectors, using member-record
addresses.

- `HttpPeer` implements `DistPeerPort` (`handoff`). Build it for the target
  role's routes: `HttpPeer::worker` (`/internal/bcn/worker`) or
  `HttpPeer::connector` (`/internal/bcn/connector`, served by
  `bcs-dist-connector-http`). The Connector variant offers no `source_done`.
- `HttpWorkerPeer` wraps a Worker `HttpPeer` and implements
  `DistWorkerPeerPort`, adding the Worker's `source_done` step
  (served by `bcs-dist-worker-http`).

The composition root supplies headers for this exact instance and a bounded
request timeout. The receiver authenticates them or accepts them only from a
mutually trusted network of peers of the same role. The client connects
directly to member addresses, bypassing proxies. If a member advertises a
mount path, appended role routes are relative to that mount.

The client rejects mismatched source/target instances and credential-bearing or
ambiguous addresses, disables redirects, caps response bodies at 16 KiB,
validates an `Accepted` answer, and does not retry mutations automatically.
Network/protocol/error responses remain uncertain (`peer_outcome_unknown`); the
runtime reconciles current durable ownership. This is not a historical receipt
service. Credential headers are never returned in RuntimeError.

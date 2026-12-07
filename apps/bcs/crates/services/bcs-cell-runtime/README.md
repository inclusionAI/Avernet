# Distributed Cell runtime

The Cell runtime defines routing policy, view freshness, and per-Cell runtime
supervision. A Cell has a stable storage identity. A site can own its own Cell
and adopt a Cell from another site. This deployment topology uses the site name
for its default Cell.

Hosts implement `CellRoutingSource` to read the committed `RoutingState`.
They must supply an authoritative source and preserve stable per-Cell grants
across unrelated revisions and when clearing a completed return override.
Configuration persistence, activation confirmation, and host-specific discovery
belong to the composition root. An activation can specify a positive
generation floor for each Cell being promoted. Policy raises each Cell's
previous floor by at least one. The host uses the stable grant revision
and floor to acquire or reuse the persisted storage generation.
Routes established before generation tracking keep revision zero and generation
one until a confirmed transfer creates a tracked grant.

A fresh active view permits only its owner to start a Cell runtime and begin
new work. During draining, only work already admitted under the retained source
grant can finish. Cold, expired and revoked views deny writes. Even when the
same site owns the Cell again after missed transitions, the supervisor cancels
the previous runtime before starting the new grant. Rolling process shutdown
keeps its current grant and can hand off to a peer in the same Cell and site.

`cargo test --locked -p bcs-cell-runtime` covers startup, drain, revocation,
skipped transfers, same-site shutdown and peer scoping.

Singlebox coverage runs the [Cell failover integration tests](../../adapters/http/bcs-dist-gateway-http/tests/cell_failover.rs)
as a companion. From the Avernet root, run `bash apps/bcs/scripts/cell_e2e_coverage.sh`
to exercise Gateway forwarding and SSE, planned takeover, routing expiry,
and Inbox write fencing against a shared store model. The test executable
writes LLVM profiles for the same report as the Singlebox stack.
Authoritative source consistency and replication isolation remain deployment
responsibilities.

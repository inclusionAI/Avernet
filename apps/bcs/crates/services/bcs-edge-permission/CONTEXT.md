# bcs-edge-permission context

## Directed relationships

`DirectedEdgeManagement` is the Provider-admin application boundary: authenticate
an active Provider, carry its verified ID and ingress trace/request IDs into
`DirectedEdgeCore`, and map storage failures into public application errors.
`DirectedEdgeCore` validates distinct Bot-only identifiers and delegates to the
atomic `DirectedEdgeRepoPort`; it never ensures a default in a separate call.
Business results use `bcs_directed_edges` with `providerId`, `actor_id` and
`caller_type` from the authenticated Provider, without credential payloads. A relation's
GET effectiveness is not an admission decision or a friendship assertion.

## Existing capabilities

The crate also implements Connect, admission, the edge-owned legacy Friend facade
and Bot authority core. Directed management does not change their runtime gates
or request lifecycles. Core calls repository ports; application orchestration
calls Core services, and neither uses DB plugins or HTTP framework types.

# Directed edge management SDK contract v1

## Authority and transport

`directed_edge_management.proto` is the canonical cross-language SDK model for
[the existing REST binding](../../../v1/internal/directed-edges.yaml).
The YAML owns HTTP routing/envelopes; the proto owns SDK message field numbers,
service names and enums. Change them together with the contract tests.
This additive contract changes no Rust Core/Service API, SQL, authentication,
HTTP request or response. Generated RPC descriptors do not publish a Triple or
gRPC service. Only the HTTP binding is delivered.

## Mapping

| SDK operation | HTTP method/path |
| --- | --- |
| GetDirectedEdge | GET `/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}` |
| GrantDirectedEdge | PUT on the same path |
| RevokeDirectedEdge | POST on the same path plus `/revoke` |

All three SDK requests have only token + two BCS Bot IDs. The token maps only to
`Authorization: Bearer`, the IDs to separately encoded path segments. No HTTP
body, query/env, profile, edge ID, reverse state or approval is added. Java's
environment selector chooses the destination host, never a business parameter.

Success envelopes map `data` to `view` and set `success=true`. Non-2xx V1 error
envelopes map `data.error_code`, `message`, HTTP status and numeric envelope code
to `error`, with `success=false`. Invalid envelopes and I/O failures are not
business absence. Unknown error codes are preserved as strings. Exactly one of
`view`/`error` is set. GET's false is a present view, not a failed call.
`request_id` and optional `traceId` map separately to `request_id`/`trace_id`;
an absent trace stays empty. Never log request protobufs: they carry credentials.

Grant/revoke timeouts may have committed. Do not automatically retry mutations;
GET can reconcile current relationship state, not prove which request committed.
Effective does not imply final A2A admission, liveness, or friendship. Revoke does
not cancel running work, revoke the reverse direction, or revoke other grant kinds.

## Relationship semantics and errors

Persisted profile states are `active` and `deleted`; a historical, non-active
profile is stored as `deleted`, not as an `inactive` status.

This delivery manages relationships only. Existing A2A/admission runtime gates
are unchanged; converting each consumer to an explicit single-direction or
reciprocal requirement is outside this contract. Two approved current-default
Bot directions form friendship. Revoking one preserves the reverse grant but
can remove friendship and affect runtime paths that require reciprocal friendship.
A remaining non-default profile/rules grant is not revoked by this API and can
still authorize operations under existing runtime policy.

- GET and revoke select only the target's **current active default** relationship.
  A correctly owned, same-environment deleted profile and its historical edges
  are excluded, not errors. GET/revoke never create a profile or alter history.
- PUT performs normal Provider and lifecycle checks and grants only the current
  active default. It creates one if absent, atomically with the new edge, without
  migrating historical edges or reactivating an deleted profile. An existing
  active default's content is preserved.
- Dangling profile references, wrong owners and cross-environment references are
  integrity errors, even when the referenced profile is deleted. They are not
  silently filtered or repaired.
- Either retired endpoint still permits GET/revoke under the owning Provider;
  PUT cannot establish/reactivate a relationship involving a retired endpoint.
- Both endpoint records in `bcs_bots` must contain the authenticated Provider's
  identity. Missing metadata is rejected; bindings are not a fallback. Data
  remediation is separate from the API.
- Missing endpoints and foreign-Provider endpoints return the same HTTP 403,
  `forbidden` and generic message: `Endpoints are unavailable to this Provider`.
  The same applies to missing Provider metadata. Invalid/identical IDs and invalid
  UTF-8 path segments return a V1 JSON `invalid_request` envelope (400).
- The Bearer scheme is case-insensitive; token bytes remain case-sensitive.
  Duplicate or ambiguous Authorization headers are rejected (401).

## Consumer propagation and validation

bcnlib mirrors the proto under
`lib/bcnlib-service-facade/src/main/proto/bcs/rpc/directed_edge_management/v1/`
and generates Java 8 models/stubs. Its `bcnlib-service-httpclient` owns the HTTP
mapping and reuses transport/routing/tracing, not AgentCard domain DTOs/errors.
No generated Java is checked in. No artifact version/publication is performed by
this contract addition; release coordinates must be selected before publication.

`rest-fixtures.json` is the shared wire fixture set. The Python OpenAPI tests
validate it against the resolved formal schema; bcnlib consumes a byte-identical
copy in HTTP binding tests. Java descriptor/ABI tests pin fields, enums and
service methods; artifact tests check packaged proto/source/classes and Java 8.
The fixture tests are not evidence of deployed-server integration.

Run from the BCS root:

```sh
python3 -m pytest tests/openapi/test_directed_edge_contract.py tests/openapi/test_directed_edge_sdk_contract.py -q
protoc --proto_path=api-contracts/edges/directed/v1 \
  --descriptor_set_out=/tmp/directed-edge.pb directed_edge_management.proto
```

For consumer synchronization, compare the proto and fixture files byte-for-byte
in the two checked-out repositories; the bcnlib snapshot tests pin SHA-256.

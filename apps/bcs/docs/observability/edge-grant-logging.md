# Edge relationship logs

## Output and lookup

`bcs_edge_grants` (DAL results) and `bcs_directed_edges` (directed application
results) use the dedicated text output named `edge-grants`. They are excluded
from console and ordinary file outputs, following the same routing convention
as business-warning, delivery-monitor and A2A HTTP digest logs. `RUST_LOG` does
not override that exclusion; there is no edge-specific console switch.

The output location is **the configured `logging.outputs` entry's `path/file`**,
not a hardcoded deployment directory. If `edge-grants` is absent from an explicit
output list, bootstrap adds `edge-grants.log` beside `main` (otherwise the first
output, otherwise `./logs`) and inherits that output's retention. Explicit
`edge-grants` output configuration controls its path, filename, level and
retention. Inspect the effective deployment logging configuration before reading
or collecting the file; `kubectl logs` alone is not the source for these records.

Example text fields (values are illustrative, ordering is not a contract):

```text
bcs_edge_grants: edge grant upsert committed operation="insert_grant" request_id="http-42" actor_id=human_user-7 caller_type="user" providerId="missing" traceId=trace-42 change="unknown" result="committed"
bcs_directed_edges: directed relationship request completed operation="grant" request_id=http-43 actor_id="prv-example" caller_type="provider" providerId="prv-example" traceId="trace-43" change="created" result="success"
```

Set `EDGE_LOG_FILE` to the absolute configured file path, then locate a request:

```bash
grep -F 'http-42' "$EDGE_LOG_FILE"
```

Parse named fields rather than positional columns. Use `request_id` to join
shared-writer records with HTTP access records; directed business/DAL records
also share their ingress `traceId`. `request_id` here is the **HTTP request ID**,
not the persisted permission/friendship request ID from an accept/reject URL.

This output is for relationship **write operations only**. Directed GET emits
neither application-result nor DAL audit events, on success or failure. Grant
and revoke retain success, failure and idempotent/no-change records, including
failures during their read/preflight phase. Ordinary HTTP access/error logging
is unchanged; unrelated HTTP writes are not added to this audit scope.

## Attribution contract

| Field | Meaning |
| --- | --- |
| `request_id` | Existing ingress request ID, propagated through awaited service/DAL calls; if absent, `missing`. DAL never generates one. |
| `actor_id` | Authenticated caller: `human_<user_id>` for User, actual Bot ID for Bot, actual Provider ID for Provider. Not the beneficiary/managed Bot. |
| `caller_type` | `user`, `bot`, `provider`; `missing` when no trustworthy identity is available. |
| `providerId` | Authenticated Provider caller only; otherwise `missing`. Never inferred from an endpoint Bot's ownership. |
| `traceId` | Ingress-selected trace ID propagated to the shared writer; existing ambient trace is a fallback. Without either, `missing`. |

The log field is `providerId`, not `provider_id`; there is no duplicate legacy
log-field alias. Database columns, Rust command fields and unrelated API fields
named `provider_id` are unchanged. User IDs are not mapped to employee numbers,
and no `staff` field or identity lookup is added for logging. The legacy adapter
already names its authenticated user-ID slot `staff_no`; logging reuses that
resolved ID without another lookup or employee mapping. Bot credentials are
recorded as Bot identity, not as the Bot's owner.

The V1 friend-connections route scopes attribution after principal verification.
The older V1 friendship route family was retired on `dev` and is not restored.
Legacy create/accept/reject scope it after the existing token/ownership resolver;
User management of a Bot retains the authenticated User as the caller. Directed
management records the Provider only after successful active-Provider auth.
Raw actor/provider headers, request bodies and target ownership are not sources
of authenticated identity. Tokens, Authorization, cookies and principal payloads
are not part of the context or these log events.

The log-only task scope does not authorize operations, alter network tracing,
change business return values or add DB/network calls. It restores context on
return/error/cancellation, isolates concurrent futures, and is not implicitly
inherited by detached tasks. Background calls without context report `missing`.
The retained V1 friend-connections routes and legacy create/accept/reject copy the existing
`HttpServerTraceId` into the awaited log-only scope and the DAL reads that scope.
Thus extension-only ingress (without an ambient tracing provider) reaches actual
writes, including approvals and revocations. The ingress ID takes precedence
over a different ambient ID; absent/empty ingress IDs fall back to the existing
ambient correlation. Raw `x-trace-id`/`traceparent` headers are never interpreted
here, and neither adapter nor DAL generates a replacement trace or span. A
request with tracing disabled/no ingress identity and no ambient correlation
therefore still reports `missing`; this is not an exporter or sampling change.

Directed routes likewise only consume `HttpServerTraceId` selected by the shared
HTTP tracing ingress; they do not generate a local ULID when it is absent.
The shared V1 response middleware omits `traceId` without that extension, while
`request_id` remains available for request correlation. No tracing provider,
exporter, sampling or propagation policy is changed by this logging feature.

## Outcomes and limits

- Directed mutations: `created`, `reactivated`, `revoked`, `unchanged`, `absent`.
  GET produces no records in this output.
- Shared `insert_grant` / `revoke_grant`: `unknown`. Affected rows alone cannot
  distinguish an UPSERT create, update, reactivation or replay across dialects.
- Atomic Connect `create_connect_requests` / `decide_connect`: one `unknown`
  UPSERT record per committed approval edge. Pending creation, decision losers,
  negative decisions and duplicate replays do not produce edge-write events.
- `revoke_friend_relation`: one `revoked` record per actually changed row;
  a no-op produces no mutation event.
- `absent`, `unchanged`, `none` are not new data mutations. `unknown` must not be
  counted as either a definite transition or definite no-op.

Committed events follow successful DB execution/transaction replies. Shared
UPSERT and its subsequent ID lookup are not one explicit transaction. Directed
preflight and guarded write are separate transactions; the write transaction
atomically includes necessary default creation and the directed edge mutation.
File output and DB commit are not jointly atomic; log failure cannot roll back
an already committed authorization. These are operational observations, not a
durable audit/CDC stream or evidence of atomicity for the entire friend workflow.

Coverage is limited to the directed repository, shared `DbEdgeGrantStore`
writers and the atomic Connect approval writes in `DbPermissionRequestStore`. Authority/lifecycle SQL elsewhere and external SQL do not automatically
emit these events. No deployment, remote dashboard or collector is changed by
this field update. In-repository consumers/examples must use the fields above;
no edge-specific parser or remote observation definition is assumed to exist.

## Architecture ownership

The log-only future scope lives in
[`bcs-edge-log-context`](../../crates/auxiliary/bcs-edge-log-context/CONTEXT.md),
a small Tokio-only auxiliary crate. It is not exported by `bcs-service-api`,
not an authorization context, and not a replacement for network tracing.
`DirectedEdgeRequest` and `DirectedEdgeCommand` contain no log-only identifiers.
The HTTP response still carries its existing request/trace identity.

Provider authentication and application-result logging live in
[`bcs-app-directed-edge`](../../crates/application/v1/bcs-app-directed-edge/CONTEXT.md).
Core validation and SQL stores remain behind their respective contracts;
bootstrap alone selects the implementations. Missing/forged diagnostic context
cannot change Provider authentication, environment or relation state. Diagnostic
attribution adds no SQL or identity lookups and does not change transaction plans.

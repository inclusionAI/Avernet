# Edge relationship logs

## Output and lookup

`bcs_edge_grants` (stored-edge changes), `bcs_directed_edges` (directed
application summaries), and `bcs_friend_relationships` (Connect application
summaries) use the dedicated text output named `edge-grants`. They are excluded
from console and ordinary file outputs, following the same routing convention as
business-warning, delivery-monitor and A2A HTTP digest logs. `RUST_LOG` does not
override that exclusion; there is no edge-specific console switch.

The output location is **the configured `logging.outputs` entry's `path/file`**,
not a hardcoded deployment directory. If `edge-grants` is absent from an explicit
output list, bootstrap adds `edge-grants.log` beside `main` (otherwise the first
output, otherwise `./logs`) and inherits that output's retention. Explicit
`edge-grants` output configuration controls its path, filename, level and
retention. Inspect the effective deployment logging configuration before reading
or collecting the file; `kubectl logs` alone is not the source for these records.

Example text fields (values are illustrative, ordering is not a contract):

```text
bcs_edge_grants: edge relationship change committed operation="insert_grant" env="dev" from_id="human_user-7" to_id="bot-1" previous_status=absent status=approved change="created" result="committed" request_id="http-42" actor_id="human_user-7" caller_type="user" traceId="trace-42"
bcs_friend_relationships: friend relationship changed operation="accept_connect" env="dev" from_id="human_user-7" to_id="bot-1" change="created" changed_edges=1 directions="[{\"from_id\":\"human_user-7\",\"to_id\":\"bot-1\",\"change\":\"created\"}]" request_id="http-42" actor_id="human_user-7" traceId="trace-42"
bcs_directed_edges: directed relationship request completed operation="grant" env="dev" from_id="bot-a" to_id="bot-b" change="created" result="success" request_id="http-43" actor_id="prv-example" caller_type="provider" traceId="trace-43"
```

Set `EDGE_LOG_FILE` to the absolute configured file path, then locate a request:

```bash
grep -F 'http-42' "$EDGE_LOG_FILE"
```

Parse named fields rather than positional columns. Use `request_id` and `traceId`
to join records. `request_id` here is the **HTTP request ID**, not the persisted
permission/friendship request ID from an accept/reject URL. Application summaries
reuse the trace ID already selected in their committed stored-edge details; if
no trustworthy trace is available at that point, both layers report `missing`
rather than inventing one.

## Audited behavior

This output contains only final, actual committed relationship transitions:

- `created`: an absent runtime edge became approved.
- `reactivated`: a revoked runtime edge became approved.
- `revoked`: an approved runtime edge became revoked.

Other values are not relationship changes and are not emitted to these targets.
In particular:

- GET/list/query operations emit no edge-relationship audit events, on success
  or failure.
- Idempotent repeats and no-change writes emit no event.
- Failed, rolled-back, rejected, cancelled, preflight-failed and not-found
  operations emit no event.
- Request creation, rejection, cancellation and other workflow events emit no
  event. If approval eventually creates or reactivates an edge, only that edge
  change is recorded.
- Owner and Manager management edges are excluded even though they use
  `edge_grants`. Changing their rules/policy content is also not a relationship
  transition.

Ordinary HTTP access records and ordinary `WARN` diagnostics remain unchanged and
independent. Examples include directed read/write storage failure warnings,
Connect transaction warnings and post-commit audit decode warnings. They are not
part of `edge-grants.log` and must not be counted as committed-relationship
facts.

## Attribution contract

| Field | Meaning |
| --- | --- |
| `request_id` | Existing ingress request ID, propagated through awaited service/DAL calls; if absent, `missing`. DAL never generates one. |
| `actor_id` | Authenticated caller: `human_<user_id>` for User, actual Bot ID for Bot, actual Provider ID for Provider. Not the beneficiary/managed Bot. |
| `caller_type` | `user`, `bot`, `provider`; `missing` when no trustworthy identity is available. |
| `providerId` | Authenticated Provider caller only; otherwise `missing`. Never inferred from an endpoint Bot's ownership. |
| `traceId` | Ingress-selected trace ID propagated to the shared writer; existing ambient trace is a fallback. Without either, `missing`. |
| `change` | One of `created`, `reactivated`, `revoked`; application summaries use `mixed` only when a bounded multi-edge operation contains different transitions. |
| `changed_edges` | Application summary count of directions that actually changed (at most two). |
| `directions` | Application summary JSON array with `from_id`, `to_id` and `change` for every actually changed direction. |
| `previous_status` / `status` | In-transaction pre-state and committed stored-edge state. |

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
The retained V1 friend-connections routes and legacy create/accept/reject copy the
existing `HttpServerTraceId` into the awaited log-only scope and the DAL reads
that scope. Thus extension-only ingress (without an ambient tracing provider)
reaches actual writes, including approvals and revocations. The ingress ID takes
precedence over a different ambient ID; absent/empty ingress IDs fall back to the
existing ambient correlation. The committed diagnostic fact carries that selected
trace ID to the application summary, so both records agree. Raw
`x-trace-id`/`traceparent` headers are never interpreted here, and neither
adapter, DAL nor the summary layer generates a replacement trace or span. A
request with tracing disabled/no ingress identity and no ambient correlation
therefore still reports `missing`; this is not an exporter or sampling change.

Directed routes likewise only consume `HttpServerTraceId` selected by the shared
HTTP tracing ingress; they do not generate a local ULID when it is absent. The
shared V1 response middleware omits `traceId` without that extension, while
`request_id` remains available for request correlation. No tracing provider,
exporter, sampling or propagation policy is changed by this logging feature.

## Coverage and limits

- Directed Provider management produces one `bcs_directed_edges` application
  record and one `bcs_edge_grants` detail record for each actual transition. GET,
  unchanged, absent and failed requests produce no audit fact. Directed
  application and storage failures instead emit ordinary WARN diagnostics to
  `bcs_business_warning`/`bcs-warning.log`, retaining request, trace and trusted
  attribution context with a sanitized `error_kind`; they do not count as
  relationship changes.
- The generic SQL-backed `EdgeGrantRepoPort::insert_grant` and
  `revoke_grant` primitives are not runtime audit boundaries. Runtime
  transitions use the directed and Connect writers below; seed/admin callers retain
  their existing repository behavior.
- Atomic Connect `create_connect_requests` and `decide_connect` read the exact
  pre-state within the existing write transaction. Each actual transition emits
  one `bcs_edge_grants` detail. The shared Connect application boundary then emits
  one `bcs_friend_relationships` summary carrying every changed direction.
- `revoke_friend_relation` emits one detail per actually changed direction;
  a one-way relation therefore emits one detail and a summary with
  `changed_edges=1`.

Committed events follow successful database transaction replies. Directed
preflight and guarded write remain separate transactions; the write transaction
atomically includes necessary default creation and the directed edge mutation.
File output and DB commit are not jointly atomic. Log failure cannot roll back an
already committed authorization, and a database failure prevents the record.
Post-commit row-decode/pre-image failures do not fabricate a change; they raise
an ordinary diagnostic warning and still return the unchanged business result.
These are operational observations, not a durable audit/CDC stream and not
evidence of atomicity for the entire friend workflow.

Coverage is limited to directed management, atomic Connect approval writes,
direct Connect revocation and the shared Connect summaries that wrap those
bounded operations. Generic SQL-backed edge-grant repository primitives,
Authority/lifecycle SQL, other writes to `edge_grants` and external SQL do not
automatically emit these events. No deployment, remote
dashboard or collector is changed by this field update. In-repository
consumers/examples must use the fields above; no edge-specific parser or remote
observation definition is assumed to exist.

## Architecture ownership

The log-only request and committed-fact scopes live in
[`bcs-edge-log-context`](../../crates/auxiliary/bcs-edge-log-context/CONTEXT.md),
a small Tokio-only leaf crate. `CommittedEdgeChange` is diagnostic-only: the
Connect application may summarize it, but neither its presence nor its values
may decide authorization, business success, retry behavior or API fields. It is
not exported by `bcs-service-api`. `DirectedEdgeRequest`,
`DirectedEdgeCommand`, friend Connect commands and Connect service contracts
contain no log-only identifiers. The HTTP response still carries its existing
request/trace identity.

Provider authentication and directed application summaries live in
[`bcs-app-directed-edge`](../../crates/application/v1/bcs-app-directed-edge/CONTEXT.md).
Connect summaries live at the shared Connect application implementation boundary,
not in HTTP routes. Core validation and SQL stores remain behind their respective
contracts; bootstrap alone selects the implementations. Missing/forged diagnostic
context cannot change Provider authentication, environment or relation state.
Audit queries are bounded to the existing relation write transactions; no audit
table, MQ, CDC, event framework, schema migration or authorization-gate change is
introduced.

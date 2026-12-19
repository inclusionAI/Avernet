# bcs-observability Context

## Provides

- Log-only operation timing, termination, request aggregation and correlation.
- Parent/child observation IDs and explicit propagation into spawned tasks.
- Request-scoped correlation independent of distributed tracing.

## Consumes

- The logging subscriber installed by bootstrap through tracing events.
- Tokio task-local context and a diagnostic timer; no operation deadline is imposed.
- Caller-provided operation names, outcomes and correlation IDs.

## Allowed dependencies

- Tracing logging/subscriber APIs, async timing, UUID and serialization utilities.
- `bcs-tracing-api` for the optional, read-only log identity contract.

## Forbidden dependencies

- OpenTelemetry APIs/SDKs, tracing-opentelemetry, bcs-telemetry and metrics implementations.
- BCS business services, adapters, concrete plugins or dependency clients.
- Exporter/client creation, environment/configuration loading, retry or routing policy.
- Company-specific SDKs, identities or endpoints.

## Runtime ownership

This auxiliary crate observes caller-owned futures and preserves their results and
cancellation. Operation names and outcomes are bounded constants. It never inspects
or logs operation arguments, values or raw errors. It emits tracing log events;
bootstrap controls filtering, formatting, files and subscriber lifecycle.

`with_request_context` scopes request IDs and operation summaries. Nested scopes
restore outer values, and scope completion/cancellation removes the inner value.
Detached work inherits IDs only through `in_current_context`, which copies the
request/operation correlation, scoped upstream and dispatch IDs, and logging subscriber.
The helper neither enters a span nor prolongs its lifetime. New tasks without an
explicit wrapper do not inherit task-local correlation automatically.

Distributed callers can scope an existing upstream ID with `with_trace_id` and
capture it with `current_trace_id` for a durable handoff. IDs are 1–128 ASCII
letters, digits or `._:-`. An absent or invalid value clears the scope. This
helper generates no IDs, records no fields on ordinary operation logs, and
does not change the tracing provider or authentication context.

`DispatchContext` carries a dispatch ID and an optional cell from the owner of a
dispatch attempt. It is scoped to the claim and actor. Clients can capture it
before returning a response stream so late completion retains the original IDs.
This context is for log correlation only. It does not select routes or establish ownership.

`with_request_id` carries only log identity for long-lived tasks such as upgraded
WebSocket connections. It retains no HTTP aggregate and emits no request summary.
Capture the ID before the upgrade/spawn boundary. `process_instance_id` is a lazy
process-lifetime UUID; it is log metadata, independent of distributed tracing.

`CurrentRequestId` is a display value for synchronous log fields. It borrows the
active ID while the subscriber formats the event, avoiding a string clone at each
call site. Use `current_request_id()` to capture an owned ID before spawning work
or when cancellation can outlive the task-local scope. This also gives the lookup
one ordinary Rust implementation instead of duplicating its expression across
tracing and legacy-log macro branches, whose source coverage can map to the unused
branch. Existing log targets, fields, levels and request IDs are preserved.

`observe_key_result` is explicit opt-in for selected outer dependency operations.
It marks only error/cancelled/panicked completion and the existing one-time stalled
warning as `log_class="business_key"`. Successful slow calls stay ordinary. The
operation captures a bounded optional `bcs-tracing-api::LogCorrelation` and uses
it during emission, including Drop outside the original request scope. Bootstrap
owns field serialization. It creates no network spans, changes no headers, and
never imports a provider/SDK implementation. Ordinary observe helpers and request
summaries remain unselected. Request-ID helpers do not propagate this separate
identity; derived tasks must explicitly capture it at their owning boundary.

## Change impact

Public and internal operation callers depend on this package. GenAI encoders stay
in bcs-telemetry. Ordinary correlation uses request/operation IDs. Levels, thresholds and result semantics
are unchanged. Existing A2A tracing and dependency protocol trace fields remain
independent. The public revision and internal path dependencies must move together.

## Tests

- `cargo test -p bcs-observability` covers result preservation, redaction,
  cancellation, stalled calls, nested/spawned IDs and request scope isolation.
- `cargo test -p bcs-http --test request_observations` covers the real HTTP bridge
  and proves detached logs do not delay either existing A2A span's export.
- `cargo test -p bcs-ws --test frame_compat` covers WebSocket callback trace
  correlation, run aliases and missing trace mappings remain intact.
- `bash scripts/ci/check-observability-deps.sh` checks the normal/build dependency
  tree with all features for trace/metric implementations.

## Explicit business warning snapshots

`business_warning` is an opt-in, failure-only diagnostic scope, separate from
argument-free operation observations. Delivery adapters supply the bounded
original request body and parsed Provider token; applications report typed
code/field/reason before their facade removes details. The first report wins
within a request. The helper emits WARN to `bcs_business_warning`, with request
and neutral trace/RPC log identities; it does not start spans or change results.
Payload JSON is recursively credential-redacted, known token occurrences are
removed, and output is capped at 64 KiB after redaction. Invalid JSON is omitted
with an explicit marker rather than falling back to unsafe raw bytes. Token
prefixes expose at most four characters, and short tokens are fully hidden.
No automatic task inheritance or durable payload storage is introduced.

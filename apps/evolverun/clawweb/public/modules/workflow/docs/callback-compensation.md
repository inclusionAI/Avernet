# Workflow terminal callback compensation

Notification-only recovery for already-terminal workflow runs. Time-range mode
offers runs missing a workflow terminal-event record in the **existing**
`http_callback_logs`; explicit run-ID mode permits deliberate resending even when
such a record exists, for example after HTTP receipt without downstream business
persistence. Run IDs here are `flow_runs.flow_id`, not workflow definition IDs.
It does not call ClawMind, rerun a workflow, change run/node state or replay
business actions. The
native ClawWeb workflow module owns this UI; `apps/frontend-nextgen` is unaffected.

## Operator flow and storage

The run overview exposes **终态回调补偿** to verified administrators:

1. **选择范围** — choose an existing callback configuration, then a completion
   range of at most 31 days or up to 100 explicit run IDs. Time-range previews
   default to 20 records per page, with a server limit of 50. Explicit run IDs
   select terminal resends regardless of prior terminal callback logs.
2. **数据预览** — read actual runs and configuration, and check callback logs
   only for time-range eligibility; show redacted records and select eligible runs. Preview performs no writes or HTTP delivery.
3. **补偿进度** — choose either the manually selected current page (the default)
   or explicitly authorize the entire selected range. Entire-range execution
   rereads the original range from its first page, submits eligible runs one at
   a time, and automatically previews and processes subsequent keyset pages
   without another selection or confirmation. Each server request rechecks its
   eligibility, attempts one HTTP callback, then records the outcome in the
   existing `http_callback_logs`. Cumulative counts and current-batch progress
   come only from actual responses; the whole-range total remains unknown until
   the scan reaches a page without a next cursor.
4. **最终结果** — distinguish received, failed, unknown and skipped items. Only
   HTTP 2xx means receipt; it is not proof of receiver business completion.

**No new tables or DDL are required.** There are no persisted previews, batches,
leases, workers, manifest files or compensation keys. Startup does not send or
resume anything. The former compensation-v160 migration and SQL provisioning
script are removed; existing installations are not automatically altered or
cleaned up. Previously installed metadata is not consumed by this request-driven
implementation, and no DROP statements are issued.

Progress belongs to the current page session, not a durable server job. Stop
prevents subsequent requests; it cannot undo an in-flight HTTP request. Page
refresh cannot resume an old batch. Preview again to refresh the selected runs
and configuration; time-range mode also checks current terminal logs. Never infer
an unrecorded attempt was not received. The browser does not persist payloads,
reasons or secrets. Unknown outcomes and logging failures immediately stop
subsequent items and pages, are not automatically retried, and must not be displayed as successful
delivery. A next-page read failure also stops the sequence, without inventing an
unknown delivery for a request that was never sent. A stopped or partial scan is
never reported as whole-range completion. Normal closing of the modal retains
this page-owned sequence; actor, workflow, environment or page disposal stops
it and ignores late responses.

## Bounded preview queries

Time-range selection filters terminal statuses and missing terminal logs in SQL
using a correlated `NOT EXISTS`, before loading run/node snapshots. It returns
only the requested page plus one candidate to determine whether a next page
exists; no full-range count or unbounded snapshot scan is performed. A validated
completion-time/run-ID cursor provides keyset pagination, not an ever-growing
OFFSET. The page's next cursor is captured before its items are sent. Current-page
mode requires an explicit next preview and never carries manual selection to a
new page. Entire-range mode uses the same frozen configuration/time/ID bounds
and those cursors to automatically preview and process the remaining pages;
there is no restart-at-head loop or growing OFFSET. It also advances over pages
without eligible items. A repeated cursor stops the scan, and a run already
seen in the page sequence is never sent again under a changed fingerprint.
Previously logged terminal records remain excluded by the server in time-range
mode only. Explicit-ID ranges stay bounded to 100 IDs, ignore terminal-log
presence for eligibility and do not introduce pagination. A selected explicit run
is still sent at most once within one browser-owned sequence; a deliberate later
resend requires a new operator-confirmed sequence.

Only one bounded page of source snapshots is loaded per preview; the browser
retains cumulative execution outcomes in memory for this page session. Explicit IDs remain bounded, and the time
range must still be narrowed for high-volume workflows. This bounds result
materialization and per-page detail work; it does not prove how many rows a
production query planner examines. Existing run/workflow and log/flow indexes are
reused, with no automatic index or table creation. Real database query plans and
latency must be verified against the deployed schema and volume rather than
inferred from isolated SQLite regression tests.

## Eligibility

Supported terminal states map to the existing sender protocol:

| Stored `flow_runs.status` | Callback body `status` | Log `notify_event` |
| --- | --- | --- |
| `succeeded`, legacy `completed` | `succeeded` | `workflow_succeeded` |
| `failed` | `failed` | `workflow_failed` |
| `cancelled`, legacy `canceled` / `aborted` | `cancelled` | `workflow_cancelled` |

The original stored run status remains unchanged in `ext_info.flow_runs.status`.
Failure/cancellation results may be absent or plain text; they are preserved.
Nonterminal/unrecognized states are not eligible in either mode. Time-range
compensation checks for all terminal event kinds:

```sql
SELECT 1
FROM http_callback_logs
WHERE workflow_id = ?
  AND flow_id = ?
  AND notify_event IN ('workflow_succeeded', 'workflow_failed', 'workflow_cancelled')
LIMIT 1
```

**Any** matching terminal row blocks **time-range** compensation, regardless of
event, delivery status, configuration or callback URL. Started/node events do not block. The
preview label `delivered` means **a terminal log exists**, not proven receipt.
Database failures are errors, never evidence of a missing callback record.

An explicit-ID preview bypasses this log-existence check, including when a prior
terminal attempt has HTTP 2xx or an unknown/failed outcome. Its eligible reason is
`EXPLICIT_RUN_RESEND`; it does not claim the previous callback failed or was
missing. This is intentional redelivery, not a business replay or automatic
retry. Every actual resend appends a new outcome to `http_callback_logs`; old
rows are not replaced. Operators must account for duplicate notifications.

The selected configuration must remain enabled and valid, with a safe target.
Compensation is an explicitly authorized manual recovery action, independent of
normal `notify_on` event subscription. Success, failure and cancellation runs
(including legacy cancellation aliases) may be selected without requiring a
matching event subscription or human approval, subject to the mode-specific
terminal-log policy above. This does not modify subscriptions or change the normal callback sender. A cancelled run
alone is not a review condition. Other genuine malformed-run or configuration
conditions remain non-executable. Existing run/config validity, snapshot and workflow/node ownership
checks remain in place. Trial runs are excluded. Preview item identifiers are
snapshot/configuration fingerprints, not persisted rows or delivery-idempotency
keys. Fingerprints bind the selection policy as well as the run/configuration
snapshot. Execution rereads authoritative data and checks the fingerprint;
changes require a fresh preview; entire-range execution reads each next page
afresh. Immediately before a send, one read-only authority checkpoint rechecks
run, nodes, trial relation and configuration; it rechecks terminal-log absence
only for time-range compensation. Client data never supplies the destination,
secret, request body or a way to promote a time-range preview into a resend.

Missing logs are not proof of non-delivery. This recovery tool accepts that
compensation can duplicate a notification; receiver/Cortex idempotency and
cross-process exactly-once delivery are not prerequisites or guarantees. There
is no new distributed reservation or lease protocol.

### Run labels are not deployment provenance

`flow_runs.env` is a caller-supplied traffic/run-purpose label, not a deployment,
authorization boundary or routing selector. Its historical `prod` default is not
proof of where a run executed. Do not compare it to the serving deployment to
decide eligibility. See the [marker contract](../../../../docs/flow-run-markers.md)
and [schema](../../../../public/shared/server/schema-flow-run-markers.ts).

## Service and browser boundary

The server's library-style
[Service API](../server/services/callback-compensation/types.ts) provides
`capabilities`, `preview` and synchronous single-item `execute`. The
[HTTP adapter](../server/routes/callback-compensations.ts) exposes these under
`/api/workflows/:workflowId/callback-compensations`. Execution accepts only the
configuration ID, run ID, preview fingerprint, optional boolean `resend` and an
optional operator reason. A preview with `flowIds` binds its item fingerprints to
explicit resend; its execution must send `resend: true`. Missing or `false`
retains the time-range missing-log policy. Both the HTTP adapter and the Service
API reject non-boolean values. Changing this flag cannot upgrade a time-range
fingerprint or downgrade an explicit-ID fingerprint: a mismatch fails before
HTTP delivery. The UI derives the flag from the frozen, confirmed preview range,
not from subsequently edited controls or the current-page/entire-range execution
choice. The reason may be omitted, empty, whitespace-only or shorter than 10 characters;
when supplied it must be a string of at most 500 UTF-16 code units after trimming.
It is not forwarded to the receiver or persisted as callback audit data. Both
browser safety acknowledgements remain required before execution. Browser-local
batch IDs and counts are display state, never server authorization.

Every request uses a trusted host-provided administrator principal. Display
headers, arbitrary user IDs, legacy administrator flags and ordinary workflow
edit rights do not grant access. Writes require an exact trusted `Origin`, JSON
and `X-Callback-Compensation-CSRF: 1`; security runs before generic CORS/logging.
No payload, credential or raw receiver response is exposed to the browser.

Only an HTTP 403 carrying the exact `ORIGIN_NOT_ALLOWED` or `CSRF_REJECTED` code
stays inline with the selection retained. It diagnoses request security, not a
revoked role. HTTP 401 and other/malformed 403 responses clear sensitive state
and prevent further sends. No mutation is automatically replayed. Read failures
and empty results stay visible; neither closes a successful preview nor starts
execution. Capabilities and identity checks remain fail-closed.

## Reused HTTP protocol and audit

The current `http_callback_configs` row owns the exact destination, secret,
subscription, output projection and timeout. No manifest, protected evidence
file, new secret or ClawMind deployment is required.

[Payload projection](../server/services/callback-compensation/policy.ts) preserves
JSON text strings in `ext_info.flow_runs` and `node_executions`, replaces
credentials with `null`, and includes node outputs only when configured. Preview
shows only redacted structure. The top-level payload contains `workflow_id`,
`flow_id`, mapped `status`, and `ext_info`.

[Signing and transport](../server/services/callback-compensation/transport.ts)
reuse `HMAC-SHA256(secret, timestamp + '.' + rawBody)` with `Content-Type`,
`X-Callback-Config-Id`, and, when a secret exists, `X-Callback-Timestamp` and
`X-Callback-Signature-256`. There is one attempt, no redirect following and no
transport retry. The configured timeout bounds the attempt. Response bodies and
headers are not collected; logs omit request body and signature/secret values,
and record only the target origin rather than a sensitive path/query. The
`request_body`, `request_headers`, `response_body` and `duration_ms` log columns
are intentionally `NULL` for compensation attempts; they are not evidence of a
missing HTTP request or a receiver error.

The actual attempt outcome is written to existing `http_callback_logs` using
that run's mapped terminal event. A received HTTP 2xx response records
`status = delivered`, the actual `response_status_code` and
`error_message = NULL`. The UI-only receipt warning
`HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION` is not an error and must not be written
to `error_message`. Non-2xx or uncertain outcomes retain `status = unknown` and
a sanitized outcome code in `error_message`, with the actual HTTP status when
available. Successful HTTP receipt and uncertain or failed outcomes remain
distinct; HTTP 200 alone does not establish receiver business completion. A logging
failure propagates as an error, never as a successful audit; the UI must stop rather
than automatically resend. There is no audit-repair worker or durable record of an
unlogged network attempt.

## Change propagation and verification

The public server, native ClawWeb UI and paired enterprise consumer must be
released together: the former durable create/get/stop API is replaced by
single-item execute. Existing callback configuration/log schema and the normal
ClawMind sender protocol are unchanged. The single-item Service/HTTP API and
pagination wire format are unchanged by automatic range execution; sequence
metadata is browser-local and is never sent as authorization. Explicit-ID resend
adds the optional execute boolean and policy-bound fingerprints. Older clients
without the flag cannot execute new explicit-ID fingerprints; older servers
reject the new execute field. Release the paired UI and server together, and
keep omitted/false execution on the original missing-log policy. Do not pair an
old durable-batch UI with this server. Existing tables are neither created nor dropped for compensation.

Run focused service, route/security, UI/protocol, migration and runtime lifecycle
regressions plus shared/workflow/app type checks. Test fixtures use local data and
isolated transports. A local passing test does not establish deployment, actual
production receiver receipt or receiver business completion. Real sends require
an explicitly selected run and destination; preview alone sends nothing.

# Workflow terminal callback compensation

Status: implemented in ClawWeb. This is a notification-only recovery path for
runs that are already terminal but do not have a corresponding workflow
terminal-event row in `http_callback_logs`. It covers success, failure and
cancellation, including legacy terminal-status aliases.

It does not invoke ClawMind, rerun a workflow, change run/node state, or replay
business actions. It reads the existing workflow-level HTTP callback
configuration and sends the same callback shape/signature that the normal
ClawMind HTTP callback sender uses.

## Operator flow

In ClawWeb's workflow workspace (`/workflows/workspace?workflowId=…`), an
administrator can open **终态回调补偿** beside Refresh on the run overview's
Runs tab. The UI is part of the native ClawWeb workflow module and does not
depend on or modify `apps/frontend-nextgen`.

The dialog has four stages:

1. **选择范围** — choose one callback configuration and either a completion
   time range (at most 31 days) or up to 100 run IDs.
2. **数据预览** — inspect redacted run structures and select eligible items.
3. **补偿进度** — create a persisted batch and poll its per-item progress.
4. **最终结果** — show whether each callback was received, unknown, skipped or
   otherwise incomplete.

A preview is valid for 15 minutes. Only items whose run is terminal, whose
configuration is enabled and subscribed to that run's mapped terminal event, and
whose callback log query has no matching terminal-event row can be selected.
A selection can contain different terminal states; every item keeps its own
run status, callback status and notification event.

The server always rechecks administrator identity, environment, workflow,
selected snapshot, callback configuration and callback-log history before the
POST. Closing the dialog does not cancel a persisted batch. Stop affects only
items that have not started sending.

### Preview, progress and identity lifecycle

Generating a preview keeps the scope view open with an in-flight indicator, then
shows server records in the data view. Validation/read failures remain inline
with the selected scope retained. An empty result never expands the scope or
starts delivery. A range with more than 100 matching runs must be narrowed;
scanning is not limited to the current run-list page and is never silently
truncated.

Only eligible items can be selected. Confirmation identifies the environment,
workflow and receiver, requires a 10–500-character reason, and retains the two
acknowledgments for notification-only semantics and HTTP-receipt/unknown-outcome
boundaries. An unresolved create response must retry the same frozen request
and request key, not create a new selection. Reopening restores the persisted
batch. **新建补偿** becomes available only for a resolved terminal batch and
starts another explicit preview without deleting server records.

While open, progress polls the persisted batch every 2.5 seconds. Processed
progress is `(received + failed + unknown + skipped) / item count`; queued and
sending do not advance it. Audit progress separately counts terminal items
without `auditPending`. The final view requires a completed or stopped batch
with no queued/sending items or pending audits. Only a nonempty completed batch
whose items are all `received` receives the HTTP-receipt success presentation.
Unknown, skipped, failed, stopped, empty or mixed results are not success. A
failed refresh is visible and does not turn the old snapshot into a new receipt.

Visible-window focus/pageshow/storage revalidation preserves an unchanged
actor/role/scope and UI generation during a three-second read deadline. Repeated
events cannot extend it. Identity changes, malformed/failed identity reads,
timeouts and hidden documents invalidate sensitive state. A mutation
authorization denial removes sensitive details. These browser checks do not
authorize delivery: every API still rechecks server identity and scope.

## Terminal states and callback-log eligibility

The service uses the workflow-run terminal states recognized by ClawWeb, not
node/fanout-only states or arbitrary strings. Callback statuses and event names
remain compatible with the existing ClawMind HTTP callback protocol:

| Stored `flow_runs.status` | Callback body `status` | Audit `notify_event` |
| --- | --- | --- |
| `succeeded`, legacy `completed` | `succeeded` | `workflow_succeeded` |
| `failed` | `failed` | `workflow_failed` |
| `cancelled`, legacy `canceled` / `aborted` | `cancelled` | `workflow_cancelled` |

The stored run status is retained unchanged inside `ext_info.flow_runs.status`.
Running, queued, waiting, blocked and unrecognized statuses are not eligible.
Legacy aliases do not introduce new `workflow_completed` or `workflow_aborted`
events. Failure/cancellation can have no result or a plain-text result; these
values are preserved rather than manufactured into a successful output.

For every supported terminal state, the log rule is intentionally the same:

```sql
SELECT 1
FROM http_callback_logs
WHERE workflow_id = ?
  AND flow_id = ?
  AND notify_event IN ('workflow_succeeded', 'workflow_failed', 'workflow_cancelled')
LIMIT 1
```

Any matching row is treated as **already recorded**, regardless of its `status`,
`config_id`, callback URL, or receiver alias. This prevents a second compensation
for the same workflow run once ClawWeb has any terminal-event audit row. Even
a row for a different terminal event blocks another compensation; node events
and `workflow_started` do not. A missing row is only the condition for offering compensation; it is **not proof** that no
HTTP request was received, because audit writes and network delivery are
separate operations. The current implementation therefore accepts the duplicate
notification risk requested for this recovery tool. Receiver-side idempotency is
outside this change.

Database read failures are errors. They are never converted into “no callback
log” and never authorize a POST.

## Security and scope

The browser cannot provide a URL, signing secret, arbitrary headers, callback
body, or an eligibility override. The host supplies the verified administrator
identity and exact trusted browser origins. Mutations require an approved
`Origin`, JSON content type and `X-Callback-Compensation-CSRF: 1`.

The compensation path reuses the callback configuration already stored by
ClawWeb:

- `http_callback_configs.url` is the POST destination;
- `http_callback_configs.secret` signs the request when present;
- `notify_on` must include the terminal event mapped from the selected run;
- `include_node_output` controls the explicit payload projection;
- `timeout_ms` controls the single network attempt.

No `CLAWWEB_CALLBACK_COMPENSATION_MANIFEST`, extra compensation key, protected
evidence file, or ClawMind call is required.

## Payload and HTTP protocol

For a succeeded run, the body is:

```json
{
  "workflow_id": "…",
  "flow_id": "…",
  "status": "succeeded",
  "ext_info": {
    "flow_runs": { "status": "succeeded", "result_json": "{}", "credentials_json": null },
    "node_executions": []
  }
}
```

For failure and cancellation the top-level `status` is respectively `failed` or
`cancelled`. `flow_runs` and `node_executions` use an explicit projection. Existing
JSON text stays text, absent failure/cancellation results stay `null`, and
credentials are replaced with `null`. Node outputs are
omitted unless the callback configuration enables them. The preview only shows
redacted structure; it never exposes the wire body or signing secret.

The worker uses the same signing contract as ClawMind:

```text
HMAC-SHA256(secret, `${timestamp}.${rawBody}`)
```

with these headers:

- `Content-Type: application/json`
- `X-Callback-Config-Id`
- `X-Callback-Timestamp` and `X-Callback-Signature-256` when `secret` is set

The transport makes exactly one POST attempt, rejects redirects, aborts on the
configured timeout, and does not persist the response body. A 2xx response is
recorded as `received`; non-2xx, timeout and transport uncertainty are recorded
as `unknown` and are not automatically resent. A consumer that requires
`result_json` to contain valid JSON may still reject a retained plain-text
failure result while returning 2xx. Compensation preserves the existing sender
projection; it neither repairs receiver parsing nor treats 2xx as business
completion.

The persisted compensation rows contain only item ownership metadata and
snapshot/config fingerprints. The callback body is rebuilt from the current
verified snapshot immediately before POST; payload and
secret values are not stored in compensation tables. Existing legacy encrypted
`v1.` rows are not executable by this metadata-only implementation. Queued legacy/invalid records
are marked `skipped` with `FROZEN_SNAPSHOT_INVALID`, without HTTP, so they cannot
block later batches. A fresh preview is required to compensate those runs.
Already attempted legacy records with pending audits keep their outcome and
`auditPending` flag. They report an error and persist `FROZEN_SNAPSHOT_INVALID`
as the reason, which excludes them from automatic audit repair so they cannot
starve healthy pending audits. They remain visible for manual resolution; no
key is guessed, no pending flag is cleared and no HTTP is repeated. They must
not be interpreted as metadata or silently sent with a different snapshot.

## Persistence and concurrency

Migration v160 adds preview, batch and item tables. `frozen_cipher` is retained
as the historical column name, but now stores a compact JSON metadata record;
it is not an AES ciphertext and does not require a separate key. `delivery_key`
is an internal item-ownership token only, not a Cortex receiver idempotency key.

Queued items use a durable claim/lease so concurrent ClawWeb workers do not
send the same compensation item at the same time. The final SQL authorization
compares the run/config/node snapshot and checks that no
workflow terminal-event log appeared after preview. This is a local race guard,
not a transaction with Cortex and not a receiver-side deduplication guarantee.

Audit repair writes one row with the item's frozen terminal notification event
to `http_callback_logs` after a compensation outcome is durably settled. It does
not derive the event from a later live run status, including after a retry or
restart. Audit failures remain visible as `auditPending` and are repaired without sending the HTTP callback again.

## API

All routes are relative to
`/api/workflows/:workflowId/callback-compensations` and return
`Cache-Control: no-store`:

| Method/path | Input | Result |
| --- | --- | --- |
| GET `/capabilities` | none | safe callback labels/origins and execution capability |
| POST `/preview` | `configId`, ISO `from`/`to` or `flowIds` | preview with redacted structures |
| POST `/` | `previewId`, selected `itemIds`, `reason`, `requestKey` | persisted batch, HTTP 202 |
| GET `/:batchId` | none | current per-item progress |
| POST `/:batchId/stop` | `{}` | stop queued items |

A request key can be retried when the create response is uncertain. This
protects the ClawWeb batch record; it is not a Cortex delivery-idempotency
contract.

## Host compatibility

`CallbackCompensationHost` now accepts only `principal` and `trustedOrigins`.
Hosts using the earlier evidence-provider/protection-key interface must remove
those properties and the deleted evidence-helper import, then rebuild against
the same public revision. The HTTP route paths and progress DTO shapes remain
compatible. Preview and batch items add optional `runStatus` and `notifyEvent`
display fields. Current items use `metadataVersion: 2` and persist their terminal
state/event. Only historical unversioned metadata without either terminal field
is the earlier success-only format and retains its success-event audit semantics.
Versioned records missing either field, contradictory pairs, and unsupported
metadata versions are not accepted as valid frozen metadata. No database column/type migration beyond v160 is needed for the
metadata format; provisioned column comments may still show the older wording.

## Rollout and validation

Provision
[`callback-compensation-v160.mysql.sql`](../../../../scripts/sql/callback-compensation-v160.mysql.sql)
through the normal DDL review before enabling the feature. Opening the UI never
performs production DDL or sends a callback. Verify the callback payload and
HMAC against ClawMind, then run the callback-compensation unit tests and the
ClawWeb type checks.

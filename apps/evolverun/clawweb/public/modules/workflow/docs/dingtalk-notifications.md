# Run DingTalk notification evidence

The run detail page adds a **钉钉通知** view and a notification-evidence block
below an expanded approval node's existing approval details. These are additive:
the default node view, approval decisions, execution controls, DAG, diagnostics,
and other detail-page behavior are unchanged. Read-only child-run views show
evidence but cannot query reading status or resend notifications.

The **运行档案 → 运行过程 → 运行日志** view remains the existing ordinary log
list. Notification evidence is not a second archive panel. The host writes it to
the existing `run_logs` table; the normal archive API reads those same records.
There are no new tables, columns, migrations, or separate notification outboxes.

## Evidence and status

Each event uses `source=dingtalk-delivery` and a bounded, sanitized JSON
`message`. `notificationId` groups a logical notification; `attemptId` identifies
a particular send. `send_requested` records intent, `send_response` records the
upstream response, and `send_error` records a transport or pre-send failure.

The interface distinguishes request outcome, platform acceptance, and reading
status. Platform acceptance is **not** proof of delivery to a terminal. Missing
receipts, unsupported message kinds, unsuccessful queries, and unrecognized
upstream status values remain unknown. They are not interpreted as unread or
undelivered. Historical runs without structured evidence remain without evidence;
the interface must not fabricate a send or backfill a successful receipt.

## Host Service API

All paths are relative to the host's existing `/api/runs` mount:

| Method | Path | Input | Result |
| --- | --- | --- | --- |
| GET | `/:flowId/dingtalk-notifications` | none | `{ items: Notification[] }` |
| POST | `/:flowId/dingtalk-notifications/:notificationId/query-read` | `{ attemptId }` | `{ notification: Notification }` |
| POST | `/:flowId/dingtalk-notifications/:notificationId/resend` | `{ attemptId, reason, idempotencyKey }` | `{ notification: Notification }` |

`Notification` contains its ID, exact node/card association, purpose, title,
target type, recipients, robot identity, attempts, and server-calculated
`canQuery`/`canResend` with blocking explanations. Each attempt preserves its
request time, HTTP result, acceptance outcome, receipt, query result, and
sanitized request/response events. Responses never expose credentials or an
arbitrary stored log payload. Identifiers must be URL-encoded by consumers.

Query and resend controls use the latest selected attempt. Repeated clicks are
blocked while busy. A resend requires a 4–180-character reason and explicit
acknowledgment of duplicate-notification risk. A new attempt preserves the old
attempt and receipt; it does not overwrite historical evidence. Mutations
invalidate notification and existing run-log/archive query caches, including
error outcomes that may already have appended audit evidence.

## Authorization and persistence

The host must verify run-level workflow/Bot-owner access. A resend also requires
an authorized operation principal and a matching, currently pending approval
record. Recipients and approval links are resolved from server-owned current
records, not accepted from the browser or replayed from arbitrary log content.
Completed/rejected approvals cannot resend their old action links.

Queries append `query_requested` and `query_response`/`query_error` events.
Resends append a new attempt's `send_requested` and `send_response`/`send_error`
events, with `operation=resend` identifying the manual operation.
The operation's verified actor and reason hashes, original attempt, and
idempotency identity are audited without storing tokens, secrets, or raw message bodies. If the
required pre-operation audit write fails, the host must not call DingTalk. An
uncertain post-send result must not be reported as guaranteed success or silently
retried.

Hosts that cannot resolve the exact robot's credentials fail closed and explain
why querying/sending is unavailable. The public UI does not contain robot
credentials or assume that the web-login application is the sending robot.

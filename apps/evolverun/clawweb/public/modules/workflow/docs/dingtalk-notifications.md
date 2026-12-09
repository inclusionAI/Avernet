# Run DingTalk notification evidence

The run detail page adds a **钉钉通知** view and a notification-evidence block
below an expanded approval node's existing approval details. These are additive:
the default node view, approval decisions, execution controls, DAG, diagnostics,
and other detail-page behavior are unchanged. Read-only child-run views show
evidence but cannot query reading status or resend notifications.

The **运行档案 → 运行过程 → 运行日志** view remains the existing ordinary log
list. Notification evidence is not a second archive panel. The host writes it to
the existing `run_logs` table; the normal archive API reads those same records.
For this legacy audit view there are no new tables, columns, migrations, or separate
notification outboxes. Independent notification executor records use their own
business tables and are shown alongside this audit; see
[Notification node and read-only UI](notification-node.md).

## Workflow DingTalk configuration

The existing editor API is `/api/workflows/:workflowId/notification-config`.
TeamClaw reads it with `?projection=management`: the response contains
`hasSecret` (a boolean) but never `appSecret`. The existing native
ClawWeb read without the projection keeps its legacy response shape.

The PUT request requires a real `appSecret` for a new configuration or one with
no stored secret. On edits, omit the field to keep the stored value; a provided
value must be non-blank and cannot be a display mask. Omission does not copy the
secret out of the database and write it back. The PUT response never includes it.

Omitted `notifyOn` writes SQL `NULL` (legacy failure subscriptions). An explicit
`[]` is stored as `[]` and returned separately from `null` in the management
projection; non-empty arrays are saved with their selected lifecycle events.
This is a settings persistence distinction, not a guarantee that every running
engine disables delivery for `[]`: ClawMind's current DB loader still falls
back to legacy failure notifications when its persisted list is empty.

## Evidence and status

Each event uses `source=dingtalk-delivery` and a bounded, sanitized JSON
`message`. `notificationId` groups a logical notification; `attemptId` identifies
a particular send. `send_requested` records intent, `send_response` records the
upstream response, and `send_error` records a transport or pre-send failure.
A request/response pair is one send, not two notifications. A lifecycle event
may send independently to private users and one or more groups. The host
preserves those target-specific histories even when they share a logical
`notificationId`; different start/success events are separate notifications.

The interface distinguishes request outcome, platform acceptance, and reading
status. Platform acceptance is **not** proof of delivery to a terminal. Missing
receipts, unsupported message kinds, unsuccessful queries, and unrecognized
upstream status values remain unknown. They are not interpreted as unread or
undelivered. Private-message queries retain the returned read/unread/unknown
status and `readAt` when available. Group queries return an already-read list,
not the group's full membership or an unread count, so their `readStatus`
remains **unknown**, even when the list is nonempty. Optional attempt fields
`readUserCount`, `pagesQueried`, and `hasMore` aggregate the **latest** query's
evidence, not a sum of historical queries. The existing reading-status block
shows “已读 N 人” (including zero), queried pages, and a partial-query warning
when `hasMore=true`. A list without more pages still does not establish that
the entire group has read the message. An unsuccessful new query hides old
counts as a current result while preserving them in that attempt's history.
An unrecognized successful HTTP body (for example an empty object) is not
proof of zero readers or more pages. Counts require a recognized reader list
and explicit, valid pagination evidence.

Historical runs without structured evidence remain without evidence;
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
`canQuery`/`canResend` with blocking explanations. An optional opaque
`recordKey?: string` identifies a stable target-specific history; consumers use
it for component identity, cache updates and unresolved resend intents, falling
back to `notificationId` for older hosts. It is not a credential or an action
request field. Action URLs retain the logical `notificationId`; the original
`attemptId` selects the exact private/group history without trusting a
browser-supplied destination. A response for one history must not replace a
sibling history sharing that logical ID. Optional
`lifecycleEvent?: string` identifies the original workflow/node lifecycle event,
so start and completion at the same node can be distinguished. The host's
`title` takes priority; an available event label can supply a missing title and
appears in the existing notification context. Older DTOs without this field
remain supported. It does not add a field to either action's request body.
`recipients` describes the latest recorded send, not today's configured targets;
its reading status must not be relabelled as evidence about new recipients.
Optional `resendRecipients?: string[]` supplies the server-validated current
resend destinations. The dialog separates recorded recipients from these
current destinations; neither field is accepted from the browser as authority.

Each attempt preserves its
request time, HTTP result, acceptance outcome, receipt, query result, and
sanitized request/response events. Responses never expose credentials or an
arbitrary stored log payload. Identifiers must be URL-encoded by consumers.

Query and resend controls use the latest selected attempt. Repeated clicks are
blocked while busy. A resend requires a 4–180-character reason and explicit
acknowledgment of duplicate-notification risk. A new attempt preserves the old
attempt and receipt; it does not overwrite historical evidence. Mutations
invalidate notification and existing run-log/archive query caches, including
error outcomes that may already have appended audit evidence. The existing
`run-archive`, `run-timeline`, and `run` cache keys remain in use; notification
operations do not replace the ordinary `runLogs` list with a separate log UI.
Both controls continue to honor the host's independent capability gates;
lifecycle purpose or receipt presence alone never enables an operation. Equal
blocking explanations are shown once, with both controls' `aria-describedby`
pointing at that shared explanation. Distinct explanations and read-only child
restrictions retain their own descriptions.

## Authorization and persistence

The host must verify run-level workflow/Bot-owner access. Both operations use
the verified operation principal and server-side capability checks, never
browser-supplied credentials, recipients, links, or arbitrary stored payloads.

- **Read query:** query the selected original attempt's saved receipt with that
  send's exact robot identity and original target context. A change to today's
  notification recipients does not retarget a historical receipt query.
- **Lifecycle resend (`purpose=lifecycle`):** resolve the workflow's **current**
  notification configuration, ensure the **original event** is still enabled,
  require credentials for the **exact** robot, and resolve the current matching
  private/group targets on the server. The dialog labels recorded recipients as
  historical, not a promise of today's destinations. The host sends a bounded
  **original-event summary**, not arbitrary historical sensitive text, node
  input/output, or an old action payload. This is a manual supplemental notice;
  it does not imply that the event happened again, re-execute the workflow, or
  relabel an old start/completion from today's run status.
- **Approval resend (`purpose=card-web`):** additionally require the matching
  approval record to remain **pending**. Resolve current approval recipients
  and links from server-owned records. Completed/rejected approvals cannot
  resend their old action links. Lifecycle summary semantics do not weaken this
  restriction.

Current configuration, target, card, or access changes must fail closed when
the host cannot safely validate the operation. Known safe explanations include
`LIFECYCLE_EVENT_UNAVAILABLE`, `LIFECYCLE_EVENT_NOT_SUBSCRIBED`,
`WORKFLOW_RECIPIENTS_UNAVAILABLE`, `TRUSTED_GROUP_TARGET_UNAVAILABLE`,
`WORKFLOW_ASSOCIATION_UNAVAILABLE`, `LIFECYCLE_NODE_ASSOCIATION_UNAVAILABLE`,
`LIFECYCLE_SUMMARY_UNAVAILABLE`, `CONFLICTING_ROBOT_EVIDENCE`, and
`CARD_OR_ACCESS_CHANGED`, in addition to exact-robot, permission, cooldown, and
unknown-operation blockers. Only allowlisted machine codes receive fixed UI
text. Arbitrary exception messages, HTTP bodies, unknown codes, and private
backend details are never displayed as operation errors.

Queries append `query_requested` and `query_response`/`query_error` events.
Resends append a new attempt's `send_requested` and `send_response`/`send_error`
events, with `operation=resend` identifying the manual operation.
The operation's verified actor and reason hashes, original attempt, and
idempotency identity are audited without storing tokens, secrets, or raw message bodies. If the
required pre-operation audit write fails, the host must not call DingTalk. An
uncertain post-send result must not be reported as guaranteed success or silently
retried. The UI retains the same unresolved resend intent (original attempt,
trimmed reason, and idempotency key) across closing/reopening the dialog or
switching the view with the same query client. A retry never silently creates
a fresh intent or changes its body; even a safely translated rejection does not
erase unresolved bookkeeping. Success clears only the matching intent.

Hosts that cannot resolve the exact robot's credentials fail closed and explain
why querying/sending is unavailable **to the host now**, not that the original
sender lacked credentials or failed to send. A received message and a disabled
host operation can coexist when they use different credential sources. The
public UI does not contain robot
credentials or assume that the web-login application is the sending robot.


## Public verification boundary

`web/components/dingtalk-notifications/__tests__` exercises the real public
components, action hooks, and query client with only HTTP requests mocked
(native dialog methods are polyfilled for jsdom). Coverage includes lifecycle
private/group queries and summary resends, read/unread/unknown evidence,
partial group results, safe failures, independent/updated capability gates,
shared accessible descriptions, target-isolated histories sharing a logical
notification ID, unresolved idempotent intents, and ordinary
run-log cache invalidation on success and error. These tests do not contact
DingTalk or send real messages. Host credential resolution, authorization,
current-configuration validation, and audit persistence require the host's own
integration tests; public UI tests do not establish those backend guarantees.

From `apps/evolverun/clawweb` with existing workspace dependencies:

```sh
npm run test --workspace=@avernet/workflow -- web/components/dingtalk-notifications/__tests__
```

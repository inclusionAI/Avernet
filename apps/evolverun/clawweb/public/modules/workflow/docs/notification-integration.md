# Notification host and node-output integration

The [notification executor](notification-node.md) is an ordinary workflow node,
not approval/HITL, a human wait, or the lifecycle notification scheduler. The
runtime delivers notifications and returns its result through the existing node
execution tracker. This Web module validates authoring and renders the recorded
`WorkflowNotification` DTO; it owns no sender, credentials or retry worker.

## Composition and trust

The runtime result contains `notificationId`, `detailUrl` (`/runs/${flowId}`),
`acceptance`, `counts` and `notification`. The existing tracker serializes that
result directly as the node's output, so the DTO is at `node.output.notification`,
not an extra `result` wrapper. The ordinary node-execution APIs persist and read
`output_json` in `node_executions`; they need no notification repository, separate
notification API, or `/notifications/:id` page.

Run detail passes its existing node executions to the notification tab and node
details. These views render the stored snapshot and original delivery fields;
they never fetch `/api/runs/:flowId/notifications` or `/api/notifications/:id`.
Missing, malformed or outer `_truncated: true` output is explicitly unrecorded or
invalid evidence, not proof of delivery success or failure. Node completion alone
must not be used to infer notification acceptance or recipient reading.

Notification body and targets remain behind the existing run/node read permission
boundary. Do not add recipient-only public access, browser send actions, extra
payload logging, or infer identity from query parameters or arbitrary headers.
Existing DingTalk delivery audit/read/resend controls retain their own identity
and read-only rules. Business notification records do not replace those records,
and approval capabilities are unchanged.

## Schema compatibility

No new tables or notification-specific SQL provisioning are required. The Web
notification migration proposal at **v170** is retired from the migration
registry and its SQL artifacts removed. Published workflow snapshot migrations
**v147/v148** and all unrelated registrations remain unchanged. Existing legacy
`workflow_notifications` / `notification_deliveries` tables, contents and ledger
entries are left untouched: this change neither drops tables nor rewrites or
resets historical migration versions. Rollback must likewise preserve them.

## Acceptance and verification boundaries

Local tests cover DTO contracts, ordinary node-execution write/read and write
failure behavior, source-based React rendering without notification requests,
truncated/missing evidence, and retired migration behavior. The
[visual fixture](../e2e/notification-preview/README.md) retains editor preview and
synthetic node-output records rather than a dedicated notification details route.

These tests do not certify external runtime deployment, production authorization,
actual delivery/reading, live MySQL/ZDAS servers, or browser host assembly. Runtime
changes are coordinated separately; older node outputs without the DTO remain
explicitly unrecorded rather than being reconstructed from legacy tables.

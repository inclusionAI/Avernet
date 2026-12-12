# Approval handler visibility

The approval page shows **可处理人员** for ordinary approvals, `HUMAN_CONFIRM`, and `SUPPLEMENT_COMPLETE`. The list uses the persisted `approverIds` and corresponding `approverNames`.

- Named handlers display both name and employee ID, so viewers can distinguish people with the same name.
- A missing, empty, or whitespace-only name falls back to the employee ID. This also works for historical cards.
- Current-user and decision indicators are preserved. The list is visible to viewers who can open the page, including people who need to forward it.
- Displaying or forwarding a card does not grant approval permission. Server-side authorization and approval policy remain unchanged.

The internal card-creation API pairs employee IDs and names before filtering empty IDs. Missing names fall back to the matching employee ID, so later names cannot shift onto earlier handlers. This fixes newly created cards; already persisted records whose names were previously compacted cannot be reconstructed automatically.

The workflow producer is responsible for normalizing alternative employee ID fields such as `no` into `approverIds`, and for including the same authorized handler list in notification text. Notification recipients are not necessarily authorized handlers.

## Notification recipients

The approval detail and run-list Service API reads (`GET /api/approval/:id`
and `GET /api/approval/by-flow/:flowId`) can also return `notificationIds` and
`notificationNames`. Both are `string[] | null` when present, matching the
[approval workbench](approval-workbench.md). They describe the recipient
configuration resolved and saved for that card at creation time, not delivery
or read receipts. They never use the current workflow configuration, workflow
owner, or handlers as a fallback. A historical card without recorded recipients
has `null` values; a recorded empty list has `[]`. Name positions match ID
positions, and the UI can show the ID when a name is missing.
All approval surfaces display a dash (`—`) when the recipient fields are
omitted, null, or empty. Missing recipient metadata is not a card error and
does not block approval. The legacy detail/run-list reads also tolerate a
database that has not yet added the recipient columns.

On these two reads, the fields are only visible to a server-verified session
whose employee ID is an authorized handler or a recorded recipient on that
card. For other sessions, anonymous callers, cross-origin requests, and hosts
without a verified session resolver, the fields are omitted and the existing
card response is unchanged. The `empId` query parameter remains a display hint,
not an authorization input. Workbench list/detail access and its verified admin
support (`GET /api/approval/workbench/:id`) are unchanged. No launch-input
snapshots are exposed by these two reads. Hosts that terminate HTTPS at ingress
should pass the browser-facing `publicBaseUrl` to both approval routers so they
can compare the request's `Origin` to that URL, not the backend transport.
For deployments with multiple browser origins, pass the same exact
`trustedOrigins` allowlist to both routers. When set, it replaces the origin
from `publicBaseUrl` for reads; it does not change the canonical URL or legacy
approval authorization. Raw forwarding headers do not authorize the recipient
projection.
Status polling, engine polling, and approval decisions do not require or load
the optional recipient projection.

Validation: `server/routes/__tests__/internal-approval-card-snapshots.test.ts`
covers recipient visibility, historical cards, and separation from inputs,
status, engine polling, and approval authority.
`web/pages/__tests__/ApprovalDisplay.test.tsx` covers all three page variants and
employee-ID fallback. `server/routes/__tests__/approval.test.ts` covers the
existing approval route contract.

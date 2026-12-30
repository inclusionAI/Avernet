# bcs-edge-permission context

## Directed relationships

`DirectedEdgeCore` validates distinct Bot-only identifiers and delegates to the
atomic `DirectedEdgeRepoPort`; it never ensures a default in a separate call.
Provider authentication, application errors and business-result logging belong to
[`bcs-app-directed-edge`](../../application/v1/bcs-app-directed-edge/CONTEXT.md).
The Core command contains endpoint IDs and the verified Provider ID; it has no
request/trace IDs or dependency on the log-only context. GET effectiveness is not
an admission decision or a friendship assertion.

## Bot public-group policy

`BotPolicyCore` implements the T1 `BotPolicyCoreService` over an injected
`BotPolicyRepoPort`; it never touches a DB. `facts` sorts/deduplicates complete
Bot IDs, reads in `POLICY_BATCH` (100) chunks and rejects an out-of-batch or
duplicate row for the whole call. `blocking` derives only from `facts`. Neither
read path calls `ensure`, so an uninitialized Bot stays uninitialized until an
authenticated GET, PATCH or the maintenance backfill. The Core delegates
`registration_epoch`, `ensure_at` and `save_at` without replacing the epoch;
Owner authority is decided above this layer.

Local acceptance (BCS HTTP, SQLite/Memory, Gateway forwarding, Frontend unit) and
the remaining MySQL, live cross-service and rollback limits are recorded in
[the verification record](../../../specs/2026-12-16-public-group-bot-usage/verification.md).

## Existing capabilities

The crate also implements Connect, admission, the edge-owned legacy Friend facade
and Bot authority core. Directed management does not change their runtime gates
or request lifecycles. Core calls repository ports; application orchestration
calls Core services, and neither uses DB plugins or HTTP framework types.

Legacy Bot-authenticated friend creation carries its explicit ingress context
through the same Connect lifecycle. Only a newly committed pending request
selects `notify_legacy_bot_request`; auto-approvals, duplicate pending requests
and other callers retain existing behavior. The notification adapter owns
work-order credentials and the optional applicant Owner read, not the Connect
service. Notification failure never rolls back the friend request.

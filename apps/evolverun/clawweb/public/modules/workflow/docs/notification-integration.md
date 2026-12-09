# Notification host and schema integration

This is the integration boundary for the [independent notification executor](notification-node.md),
not approval/HITL, a human wait, or the existing lifecycle notification scheduler.
The module provides author validation, durable snapshot/delivery persistence and
read-only browser views. A host supplies identity, permission adapters, signed
internal API assembly and an execution runtime that implements the executor.
The repository's module tests do not prove external host/runtime deployment.

## Composition and trust

Construct `NotificationRepository` with the host's shared `IDatabase` and mount:

| Module surface | Host mounting responsibility |
| --- | --- |
| `server/routes/notifications.ts` → `createNotificationsRouter` | Under `/api`, behind the existing authenticated application boundary. Inject a verified `resolvePrincipal` and the existing run-view `resolveViewScope`. |
| `server/routes/internal/notifications.ts` → `createInternalNotificationsRouter` | Under `/api/internal/notifications`, behind the host's required engine signature and existing request/body/rate-limit policy. The router does not authenticate a signature itself. |
| `web/pages/NotificationDetail.tsx` | `/notifications/:id` in the existing application shell. The public app route/static navigation is registered; this is not a new recipient-only public link. |

The generic public bootstrap does not mount the new notification persistence/read
routers automatically. A consuming host must assemble them explicitly and test
its real identity adapters before enabling the UI/runtime. An absent route is an
integration gap, not an empty notification history. Never mount the internal
router as an unsigned browser API. Query parameters, arbitrary identity headers,
Bot IDs or recipient membership alone are not verified user identity.

Browser reads are `GET /api/runs/:flowId/notifications` and
`GET /api/notifications/:id`, returning `{ notifications }` / `{ notification }`.
The read router checks exact run workflow metadata and existing origin-Bot owner
scope before loading business content; unauthorized/missing runs are masked as
404. Host authentication may also return401/403, which the UI displays as errors.
All notification responses are `Cache-Control: no-store`.

The signed persistence wire contract provides GET `/:id`, POST `/` with
`notification_id`, `flow_id`, `node_id`, `workflow_id`, `snapshot`, POST
`/:id/claim` with `target_key`, `attempt_id`, and POST `/:id/receipt` with
`target_key`, `attempt_id`, `status`, `receipt`. Responses use camelCase DTOs.
Only `claimed: true` authorizes the initial send. A replayed claim, including the
same attempt, must not send again. Snapshots are immutable; receipts are
whitelisted terminal evidence. Unknown transport outcomes are not retried here.
This module owns no credentials, sender, retry worker or browser send action.

## Additive schema and ledger ordering

- The Web registration is `shared/server/schema-workflow-notifications.ts`,
  collected by `shared/server/db/migrations-registry.ts` at **version170**.
  The pinned dev registry previously ended at169. Published snapshot147/148 and
  reserved146/149 remain untouched. Registration rejects a collision involving
  notification170; it does not renumber existing migrations.
- Runtime notification schema46 has a separate ledger. Its numbering is not the
  Web version. Hosts must verify the physical cross-runtime schema, not infer
  compatibility from matching or differing ledger numbers.
- The tables are `workflow_notifications` (64-character hash primary key) and
  `notification_deliveries` (notification/target hash composite primary key).
  Opaque business identifiers/names remain255 characters. `created_at` and
  `updated_at` are milliseconds; `gmt_*` retain existing database semantics.
- SQLite uses TEXT/INTEGER and the canonical modification triggers. MySQL/ZDAS
  retain MEDIUMTEXT snapshots, nullable attempt/receipt columns, BIGINT
  milliseconds, TIMESTAMP defaults/updates, a flow lookup prefix index and
  InnoDB. Existing unrelated dialect behavior is unchanged.

Managed accounts without DDL permissions must provision the additive schema with
DBA review, using the existing artifact convention:

- [MySQL/ZDAS SQL](../../../shared/scripts/sql/migrate_v170_workflow_notifications_mysql.sql)
- [SQLite SQL](../../../shared/scripts/sql/migrate_v170_workflow_notifications_sqlite.sql)

The migration runner's normal permission/deferred-write policy remains intact.
The SQL artifacts do not write the ledger. `CREATE TABLE IF NOT EXISTS` does not
verify an existing table's columns, PKs, defaults, nullability, triggers or engine;
compare those first. A pre-release installation that used the old notification147
proposal must keep its data/claims, verify the same physical shape and advance
through170 normally. Do not rewrite snapshot147/148 or clear a ledger to force
DDL. Incompatible existing tables require an explicit migration plan; the new
migration does not silently repair them. On rollback, retain both notification
tables and claims to prevent duplicate sends; do not drop tables or reset claims.

## Acceptance and verification boundaries

Before host activation, verify schema compatibility and real signed create →
claim → receipt → authenticated GET behavior, forged-identity rejection, no
second send on claim replay, and allowed/denied run scopes. Confirm both existing
DingTalk transport records and lifecycle query/resend evidence remain isolated by
`recordKey`/`notificationIdentity`, while business records stay GET-only. Ordinary
run logs and their cache invalidation remain the existing source of log evidence.

Local suites exercise real in-memory SQLite repository operations, loopback HTTP
routers with injected identity, dialect/artifact equivalence, migration gating
through169→170, shared grammar/pathological inputs, and real React source views.
They do not certify live MySQL/ZDAS servers, external runtime schema46, production
authentication, actual delivery/reading, browser host assembly or remote CodeQL.
The [visual fixture](../e2e/notification-preview/README.md) is synthetic and GET-only.

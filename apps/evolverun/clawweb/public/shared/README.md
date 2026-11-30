# ClawWeb Shared

This package provides cross-business ClawWeb capabilities and the existing
SQLite/MySQL/ZDAS database abstraction. Business modules consume package exports;
internal adapters and private configuration remain in the host.

## Callback compensation and managed migrations

The managed migration registry ends at approval consumption v159. Terminal
callback compensation adds no schema or migration: it reuses the existing
`http_callback_logs` audit path and keeps progress page-local. See the
[workflow contract](../modules/workflow/docs/callback-compensation.md).

The rejected compensation v160 registration and provisioning SQL are removed,
without replacement or cleanup DDL. If an installation already recorded v160
or created `workflow_callback_compensation_*` tables, normal startup leaves
those ledger rows, table definitions and data untouched; it never automatically
drops them. Shared migration regressions cover fresh databases, v158/v159
upgrades, and pre-existing compensation tables with and without a v160 row.

## Distributed database leases

`server/services/distributed-lock.ts` provides `DistributedLockService.withLease`
over `server/repositories/distributed-lock-repository.ts`. The callback runs only
after a successful durable claim. Busy returns `{ acquired: false }`; persistence
errors reject and never fall back to unlocked work. The callback receives
`assertHeld()` and the immutable acquisition `version` for log correlation.
This is coordination, not an exactly-once guarantee for external side effects.

### Scope and storage

The scope is `(environment, scene, tenantId, resourceKey)`, encoded as a JSON
array and hashed with SHA-256. `clawweb_distributed_locks.id` is an auto-increment
primary key; `lock_id` has a separate full-column unique index. Original scope
columns remain readable. This avoids oversized or prefix-only unique indexes
on managed databases. The tenant identifier comes from the caller; global
background scans explicitly use `__global__`, never a newly generated tenant.

Each row also stores a fresh `owner_token`, the acquisition's `lease_ms`,
`expires_at_ms`, optional cooldown `next_acquire_at_ms`, increasing `version`,
and database-clock `gmt_create` / `gmt_modified` audit timestamps (MySQL
`TIMESTAMP`, SQLite epoch seconds). Rows are retained on
release: clear ownership/expiry but preserve cooldown and version.

### Ownership and time

An initial unique insert creates a free record. Acquisition uses conditional
UPDATE on the observed version, expired/free lease, and elapsed cooldown.
Reads are advisory; successful atomic writes decide ownership. Renewal requires
the exact token/version and an unexpired lease, uses the persisted `lease_ms`,
and advances the version. Release also checks token/version/expiry in SQL.
Lease lifecycle operations use the existing database facade without spanning business work.
A caller that must protect database writes can additionally call `lease.lockInTransaction(tx)`: it locks
the lease record, checks its token and database-clock expiry, and retains the row lock through
that caller's transaction. Renewals may change version but not the ownership token. Keep this
transaction short; remote I/O remains outside. MySQL supports per-transaction READ COMMITTED
and a best-effort connection-acquisition timing callback without changing the session default.

Deadline/cooldown decisions use the database clock via `Dialect.nowMsSql`,
not application wall-clock time. The service uses a conservative local monotonic
budget beginning before database I/O, so slow responses cannot extend ownership.
A delayed renewal cannot revive a callback already marked lost. Renewals are
serialized and drained before release. Database errors and release errors
propagate; simultaneous work/release errors are retained in an AggregateError.

`leaseMs` and `renewEveryMs` must be positive integer milliseconds, with renewal
shorter than the lease. `minIntervalMs` defaults to zero; when present, successful
acquisition records the earliest next acquisition from that acquisition's start.
This prevents quick release and staggered replica timers from duplicating a
periodic scan. A callback must call `assertHeld()` at meaningful work boundaries.
Lost ownership cannot cancel a request already sent, so task-level versions,
claims and idempotency remain necessary.

### Provisioning and compatibility

Migration v158 registers through the existing database migration registry.
Provision managed databases using
[`distributed-locks-v158.mysql.sql`](../../scripts/sql/distributed-locks-v158.mysql.sql)
before enabling consumers. The schema guard verifies the auto-increment primary
key, required column definitions and full unique lock key. Request paths only
validate and never create/repair schema. Missing/incompatible schema fails closed.
SQLite, MySQL and ZDAS use the existing dialect and package boundary; there are
no new middleware dependencies, runtime credentials, or environment settings.

Session recovery maintenance uses the control-plane environment,
`session_recovery_maintenance`, `__global__`, `scan`. New task admission uses a separate
`shared`, `session_recovery_quota`, `__global__`, `admission` scope so pre/prod share task capacity.
The shared minimum scan interval and lease are 120 seconds; renewal is every 20 seconds. Original maintenance SQL,
selection, task protections, reporting and execution-monitor timers are retained.
Workflow planning remains on its existing implementation and journal.

### Verification

Shared tests cover independent SQLite connections, simultaneous first claims,
scope isolation, per-acquisition TTL, start cooldown, database-clock decisions,
stale-holder fencing, renewal/release races and storage failures. The explicit
opt-in MySQL suite uses `CLAWWEB_LOCK_TEST_MYSQL_SOCKET` for a disposable local
server only; it does not load application DB configuration or credentials.
Run the focused suites from `shared` with the workspace Vitest binary.

## Bot runtime HTTP observation

`withBotRuntimeHttpObserver(observer, run)` scopes optional metadata observation to one caller.
Actual BaaS and proxy exits emit one started and one finished event per HTTP attempt; consumers
use the started event for counts. The callback consumes the original response before finishing,
and observer failures do not alter results, retries or errors. Requests outside the scope emit
nothing. Sources are extensible strings and operation labels contain normalized routes only.
The shared package does not depend on a business logger; session recovery supplies its existing logger.

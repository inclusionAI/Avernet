# Approval-ready operator runbook

**Operational fallback:** Keep **应用配置 → 使用审批待办清单** off if the
schema, verifier privileges or catalog plan cannot be verified. If it is on,
turn it off, confirm every serving instance has refreshed, and stop backfill
at a batch boundary. A slow verifier can still return `captureVerified:true`;
do not wait for automatic fallback or keep polling `status` against a known
broad plan. Invalidation only makes still-ON instances return 503; it cannot
select legacy reads. Do not grant `TRIGGER` to runtime users or bypass the gate.

Run from `apps/evolverun/clawweb`. Use the same release of the CLI, compiled
workflow and shared DB adapters. After installing the locked workspace
dependencies, build before invoking the command:

```sh
npm run build -w @avernet/clawweb-shared
npm run build -w @avernet/clawevolve
npm run build -w @avernet/workflow
node scripts/approval-ready/cli.mjs --help
```

There is **no create-table, migration, install, drop, or force-ready command**.
The deployment must already have compatible `approval_cards`, `flow_runs`,
`approval_ready_index` and the protected `schema_version` ledger. On SQLite,
the ready path requires **both** `approval_cards` and `approval_ready_index`
to already be `STRICT`, with `id` / `card_id` respectively as the sole
`INTEGER PRIMARY KEY` and nullable `INTEGER resolved_at` in both. If either
table is non-STRICT, use baseline polling; this runbook does **not** require
converting tables or migrating existing data to use the product.

On MySQL use
transactional InnoDB tables, a signed ledger PK, a unique parent `flow_id`,
a leading card `flow_id` index, and `card_id` as the ready table's sole unique
key. Check bot ID collation/length and timestamp compatibility. Have the DBA
check the order/scope indexes and actual plans on the deployment. A missing or
incompatible schema is a prerequisite failure, not a reason to create tables.
MySQL 5.7 fixture success does **not** certify ZDAS/OceanBase. On a disposable
pre-production tenant with **the same OceanBase version, compatibility mode and
privileges** (including 4.2.5 if that is the target), verify the exact
`ACTION_STATEMENT` round trip for all six triggers, definer/JSON/view behavior
as the restricted users, locking reads, stored-program cursors, rollback and
concurrent writers before seeding or enabling ready reads. The `zdas` CLI alias
against local MySQL is not an OceanBase test. No header removal or SQL
normalization is allowed: an unfamiliar catalog representation is unverified.
If any capability is absent or unproven, leave the marker absent and keep
baseline polling.

### Connection

Set connection details through the operator's process environment (for example
from a secret manager). No command accepts credentials, a DSN or a target path
on its command line. There is no config-file discovery or default database.

| Target | Required environment |
| --- | --- |
| Existing local SQLite file | `DATABASE_MODE=sqlite`, `SQLITE_PATH` (absolute path) |
| Local Unix MySQL socket | `DATABASE_MODE=mysql` or `zdas`, absolute `ZDAS_SOCKET`, `ZDAS_USER`, `ZDAS_DATABASE`, `ZDAS_PASSWORD` when required |
| MySQL-compatible TCP endpoint | Same mode/user/database/password, explicit `ZDAS_HOST` (certificate-matching DNS name), `ZDAS_PORT`; no `ZDAS_SOCKET` |

TCP requires TLS 1.2+ with chain **and hostname** verification; set
`ZDAS_TLS_CA_FILE` for an operator-provisioned CA or use Node's normal trust
roots. No plaintext TCP, IP literal, insecure TLS switch, or retry without TLS.
Don't paste secrets in shell history or use driver/protocol debugging or shell
tracing. No application server is started.

### MySQL identities and evidence boundary

| Identity | Required access for this feature |
| --- | --- |
| DBA | Review installation in the selected schema, own grants and initial ledger INSERT. Run the generated SQL under a dedicated, schema-scoped installation/definer identity, not the serving or worker account. |
| Installation/definer | For install: `CREATE ROUTINE`, `CREATE VIEW` in this database. For live capture: `SELECT, TRIGGER` on the two sources, `SELECT, INSERT, UPDATE, DELETE` on `approval_ready_index`. Retain `EXECUTE` on **its own** `ar_v1_capture_definitions` function for the view; no ledger grant. Remove install-only DDL/`ALTER ROUTINE` privileges and lock interactive login after installation. Do not drop the definer. |
| Serving | `SELECT` on the two sources, ready index, ledger and **only the verifier view** for catalog evidence. If this identity also handles ACK, it needs its normal `UPDATE(processed_at)` on `approval_cards`. No ledger/index writes. |
| Backfill worker | Same reads (including locking reads), target `INSERT, UPDATE, DELETE`; ledger `UPDATE(description), DELETE` for checkpoint/invalidation. The worker is trusted: these grants are not row-level. No ledger INSERT, source writes or DDL. |

For example, with the intended schema selected, the DBA grants verifier access
**after** creating the objects (substitute the actual account/host names):

```sql
GRANT SELECT ON ar_v1_capture_catalog TO 'serving'@'localhost', 'backfill'@'localhost';
```

Neither runtime identity needs `TRIGGER`, `SHOW VIEW`, direct routine `EXECUTE`,
`CREATE TEMPORARY TABLES` or rights to create/replace objects. Do not grant
schema-wide DDL or reuse the installer login. On MySQL 5.7.24 a bare definer
view over `information_schema.TRIGGERS` did **not** expose the definitions to
the SELECT-only reader. The emitted view calls one fixed, zero-argument,
`SQL SECURITY DEFINER` function. It reads live metadata only from its own
schema, for the two source tables and six constant names; it takes no schema,
identifier, SQL text or session variable from the caller. It requires
`JSON_ARRAYAGG` and `JSON_OBJECT`. The application compares all six complete
bodies, names, tables, events, timings and the generation in the locked marker.
A restored table with old view output is not accepted. There is no raw catalog
fallback or cached readiness assertion.

If the managed service disallows routines/views/definers or cannot preserve
these exact semantics, stop. Do not relax binlog/server security settings,
replace the helper with a table, accept names alone or grant `TRIGGER` to the
application. Keep baseline enabled.

### Verifier plan gate (before seeding or rollout)

On a matching, isolated pre-production instance, have the DBA inspect the
**installed** `ar_v1_capture_definitions` function. In that database and under
its definer identity, `EXPLAIN` the complete inner `SELECT` from its `RETURN`
expression, including the `UNION ALL`. Do this during installation before
locking the login; do not unlock a production definer or widen application
grants for diagnosis. `EXPLAIN SELECT ... FROM ar_v1_capture_catalog` alone
does not show the function's catalog work.

On MySQL 5.7.24 expect **two** `TRIGGERS` plan rows (one lookup per source),
**each** with `Scanned 0 databases` in `Extra`. An all-databases scan, a
broader plan, or no equivalent lookup evidence on the target blocks rollout.
A new CLI binary does not replace an already-installed broad verifier. Use the
operational fallback above, then follow the fenced DBA rebuild below; retest
with the target version and grants before resuming backfill or canaries.

### Install or rebuild

1. Keep the deployment on its baseline polling mode. Coordinate with the DBA:
   serialize maintenance, and stop old backfill workers. Before **any** capture
   gap or change (including rebuild, restore, truncate, disabled triggers,
   edits that bypass capture, or partial previous install), run:

   ```sh
   node scripts/approval-ready/cli.mjs invalidate
   node scripts/approval-ready/cli.mjs status
   ```

   **Wait for success and `caughtUp:false` before touching the index, verifier or
   triggers.** Invalidation commits removal of only the recognized readiness
   marker; it does not touch source, index, or triggers. A collision with an
   unrelated ledger entry is an error: stop and investigate. Never truncate
   the ledger, update `MAX(version)` or synthesize a completed marker.
   If the verifier is known to scan all databases, **skip `status`**. On first
   installation or if the verifier is unreadable, `status` may exit nonzero;
   that is **not** proof of invalidation. In either case, keep serving off;
   after a successful committed `invalidate`, have the DBA confirm zero rows
   with `SELECT id FROM schema_version WHERE id=-17001` before proceeding.

2. Generate **one new** six-trigger installation for this operation (use
   `sqlite` or `zdas` instead of `mysql` as appropriate):

   ```sh
   node scripts/approval-ready/cli.mjs print-ddl mysql > capture.sql
   ```

   This command is **offline**. All six triggers share a fresh generation.
   The DBA reviews the SQL and applies it unchanged to the intended schema
   after removing old canonical triggers if necessary. MySQL also emits the
   verifier function and view (8 CREATE statements total); on rebuild after
   invalidation, remove the old view first, then its function. Verify no
   external dependencies before removal; re-check definer identity, grants
   and locked login after reinstallation. The MySQL output is a
   `mysql` client script using `DELIMITER`; send complete CREATE statements
   separately if using a different DBA tool. Do not use a client that ignores
   errors, mix outputs, replay old files or rewrite trigger bodies. A partial
   install is **not ready**; leave the marker absent while fixing it. Object
   name collisions are not authorization to overwrite unrelated objects.

3. Against that exact database, confirm `captureVerified:true` and
   `caughtUp:false`. Then obtain the protected seed SQL:

   ```sh
   # Verify status under both serving and worker credentials, not just as DBA.
   node scripts/approval-ready/cli.mjs status
   node scripts/approval-ready/cli.mjs print-seed > seed.sql
   ```

   `print-seed` is read-only: it checks the six installed definitions and
   binds the seed to their generation. Have the DBA review, apply and **commit**
   the single printed INSERT once (`schema_version.id=-17001`, `version=0`).
   No upsert or replacement. Never reuse a seed after a capture gap. Keep
   ledger write access out of user-facing generic configuration APIs.

4. Run automatic, bounded backfill to completion:

   ```sh
   node scripts/approval-ready/cli.mjs backfill --batch-size 50 --delay-ms 250
   node scripts/approval-ready/cli.mjs status
   ```

   Each JSON line reports a committed batch (`examined` is **keys examined**,
   not writes). The default is at most 50 keys, then a 250 ms pause outside
   the transaction. Bounds are 1–200 keys and 25–60000 ms. On contention,
   reduce the batch or increase the delay. SIGINT/SIGTERM stop new batches,
   allow an in-flight batch to finish, and wake a sleeping worker. Exit 130/143
   means interrupted. A database or capture error exits nonzero; after fixing
   it, rerun the same command. Progress is in the database, not the process:
   no cursor argument, local file, or manual rewind. Re-running after success
   verifies the fence and examines zero keys.

5. Both status fields must be true before the separate rollout. `status` is a
   snapshot, not a certificate to cache. `captureVerified` alone does not mean
   history is complete. With the global switch still off, compare complete
   ordered results in an isolated environment, including unscoped polls.
   Validate the same build against the target staging database, including
   catch-up, new reads, error/retry behavior and return to legacy reads, before
   enabling production. In ClawWeb **应用配置**, turn on **使用审批待办清单** to
   select the new reader for all polls; there is no per-Bot rollout setting.
   While on, unavailable or unverified ready reads return 503, not legacy
   results. Timings from a small local fixture are **not** deployment evidence.

**Rollback:** turn off the application switch and confirm all target instances
have refreshed before disabling capture. Stop workers; commit `invalidate` and
confirm `caughtUp:false` before any DBA rollback. Invalidation alone makes
still-enabled instances return 503; it does not send them to the legacy query.
Leaving correct triggers in place is different from authorizing ready reads.
Rebuilds always use a fresh installation generation and fresh committed seed,
then repeat backfill. Never set a marker to done to bypass a failed check.

### Isolated verification

```sh
node --test scripts/approval-ready/tests/cli.test.mjs
MYSQL57_BASEDIR=/path/to/mysql-5.7 node --test scripts/approval-ready/tests/mysql57.e2e.mjs
```

The second command requires real local 5.7 server **and client** binaries. It
creates a private temporary data directory, initializes and starts its own
`--no-defaults --skip-networking` server, applies the CLI's printed SQL as the
fixture DBA, then terminates the daemon and removes its data. It does not accept
an existing socket or deployment target. It exercises the compiled backfill,
capture, shadow/ready polling, durable consumption and invalidation under
separate installer, serving and backfill identities. It checks denied direct
routine/catalog access, revoked view access and replacement generations with a
still-complete ledger marker. It asserts the installed verifier plan under its
definer account, then reports that plan alongside fixture timings and EXPLAIN
for the actual bound ready-reader queries.

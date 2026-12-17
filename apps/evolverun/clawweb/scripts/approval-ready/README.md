# Approval-ready offline reconciliation

Application writers maintain `approval_ready_index` in the same transaction as
approval decisions, durable consumption and relevant flow changes. Use this CLI
for existing history or after out-of-band changes. It does not start the server,
change application configuration, create database objects or run migrations.

## Run

From `apps/evolverun/clawweb`, use the same release of the CLI, workflow package
and shared DB adapters. After installing the locked workspace dependencies:

```sh
npm run build -w @avernet/clawweb-shared
npm run build -w @avernet/clawevolve
npm run build -w @avernet/workflow
node scripts/approval-ready/cli.mjs --help
```

Confirm that all writers maintain the index, or pause incompatible writers.
Keep reads on the existing path until reconciliation and validation succeed.
Set the [connection environment](#connection) for the intended database and
run one job at a time:

1. **Inspect** with a read-only account. Exit 2 means the scan found differences.
   ```sh
   node scripts/approval-ready/cli.mjs check
   ```
2. **Repair** with the backfill account. Only the index is written. Correct rows
   are left alone; the source cards, runs and consumption timestamps are not edited.
   ```sh
   node scripts/approval-ready/cli.mjs backfill --batch-size 50 --delay-ms 250
   ```
3. **Verify** by running `check` again with the read-only account. Require exit 0
   and a complete scan with zero differences. Each batch has its own snapshot;
   this is not a single snapshot of the entire database. If differences persist,
   check for old writers, direct SQL or a restore before repeating the repair.

Both commands scan the union of card and index keys in descending order. Each
batch examines at most **50** keys by default (range 1–200). Between batches the
CLI waits **250 ms** (range 25–60000), outside the transaction. Reduce the batch
size or increase the delay to lower load. SIGINT and SIGTERM wake the delay or
let the current batch finish, then stop scheduling work. Rerun the same command
after interruption or failure: every invocation starts at the highest key, with
no stored cursor. Previously committed repairs remain in place.

## Output and exit codes

Each stdout line is a **cumulative** JSON summary. Use the last line, not the sum
of the lines. No card details, identifiers or cursors are printed.

```json
{"command":"check","batches":3,"examined":129,"missing":7,"stale":1,"changed":1,"done":true}
```

`examined` counts distinct keys visited, not writes. `missing` counts eligible
cards without index rows, `stale` counts rows that no longer belong, and `changed`
counts rows with a different owner or resolution time. `backfill` reports the
differences it repaired. `done` means the scan ended, not that it was clean.

| Exit | Meaning |
| --- | --- |
| 0 | Completed backfill, clean check, or help. |
| 2 | Completed check with at least one difference; no changes applied. |
| 1 | Invalid invocation, build, connection, privileges, schema or database failure. Do not treat partial counts as success. |
| 130 / 143 | Interrupted by SIGINT / SIGTERM. The final scan summary has `interrupted: true` and `done: false`. |

## Database prerequisites

Use existing `approval_cards`, `flow_runs` and `approval_ready_index` tables.
The first batch verifies column types, uniqueness and comparison rules. The two
`flow_id` columns must have matching collations, as must both `origin_bot_id`
columns. `flow_runs.flow_id`, `approval_cards.id` and `approval_ready_index.card_id`
each need a single-column unique key. Avoid schema changes during the scan.

- **SQLite:** use `TEXT` for flow and owner IDs, `INTEGER PRIMARY KEY` for each
  card key, and nullable `INTEGER` for both `resolved_at` columns. When the run
  owner is nullable, the index owner must also accept NULL. Ordinary and
  `STRICT` tables are supported. The scan also checks stored integer values.
- **MySQL:** use transactional InnoDB tables, signed `BIGINT` card keys and
  nullable signed `BIGINT` resolution times. Do not auto-generate index keys.
  Use `VARCHAR` for flow IDs, owner IDs, statuses and delivery mode. Match the
  character sets of each ID pair; the index owner must accommodate the source
  length and nullability. Keep a leading `flow_id` index on cards and check the
  actual polling plans for the time and owner indexes.

`check` needs only `SELECT` on the three tables. On MySQL the account must see
these tables' metadata in `information_schema.COLUMNS` and `STATISTICS`.
`backfill` additionally needs `INSERT`, `UPDATE` and `DELETE` on the index.
Neither command needs DDL or source-table write grants. Application writers
need index write access in addition to their normal source permissions.

## Connection

Supply credentials through the process environment, not command arguments or
shell history. There is no config-file discovery or default database.

| Target | Required environment |
| --- | --- |
| Existing SQLite file | `DATABASE_MODE=sqlite`, absolute `SQLITE_PATH` |
| Local MySQL socket | `DATABASE_MODE=mysql` or `zdas`, absolute `ZDAS_SOCKET`, `ZDAS_USER`, `ZDAS_DATABASE`, `ZDAS_PASSWORD` when required |
| MySQL-compatible TCP | Same mode/user/database/password, certificate-matching DNS `ZDAS_HOST`, explicit `ZDAS_PORT`; no `ZDAS_SOCKET` |

TCP requires TLS 1.2+ with chain and hostname verification. Use Node's trust
roots or set `ZDAS_TLS_CA_FILE` for an operator-provided CA. IP literals,
plaintext fallback and mixed socket/TCP settings are rejected. Avoid shell
tracing and driver debugging; these may expose credentials or SQL.

## Isolated verification

```sh
node --test scripts/approval-ready/tests/cli.test.mjs
MYSQL57_BASEDIR=/path/to/mysql-5.7 node --test scripts/approval-ready/tests/mysql57.e2e.mjs
```

The second command requires local MySQL 5.7 server and client binaries. It
initializes a private temporary data directory, runs its own socket-only server
with `--no-defaults --skip-networking`, then stops it and removes the data.
It never uses an existing socket or deployment target. It exercises separate
read-only, repair and application accounts, interruption and rerun, transaction
rollback, scoped and unscoped polling, owner changes, consumption and cancellation.
It reports local timings and `EXPLAIN` for actual polling statements. Neither
those measurements nor the `zdas` alias against MySQL validate OceanBase.

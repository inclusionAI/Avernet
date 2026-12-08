# Database initialization

`initDatabase(configPath?, options?)` connects once per process and returns the shared database. Existing callers default to `schema: "migrate"`: migrations, self-healing repairs, SQLite triggers and the existing NoOp fallback remain unchanged.

A composition root that provisions the complete schema externally may pass `{ schema: "external" }`. This connects without calling the migration runner or accessing its ledger, including its self-healing callbacks. Connection failures reject instead of returning a NoOp database. The caller owns schema compatibility and readiness checks before serving traffic. This option does not disable other modules or their initialization.

Repeated initialization with the same strategy reuses the connection. Switching strategies requires `closeDatabase()` first and otherwise rejects; an existing connection cannot silently satisfy a different initialization contract. No runtime environment variable selects this behavior in the public database library.

The default public bootstrap continues to use migrations. Consumers must opt in explicitly; this addition does not change public startup defaults or CI commands.

## Batch run recovery

SQLite applies v165 and v166 through the standard migration runner. On managed
MySQL where the runtime account cannot run DDL, have the schema owner apply
both scripts before enabling batch recovery:

- [v165](../scripts/sql/migrate_v165_run_recovery_batch_mysql.sql) creates
  `workflow_run_recovery_batches` if it does not exist. It does not alter
  `flow_runs`.
- [v166](../scripts/sql/migrate_v166_run_recovery_launch_origin_mysql.sql) adds
  nullable `flow_runs.launch_origin_json`. Apply the script only if the column
  is absent, ideally before rolling out the ClawWeb registration writer so new
  launches are not missed. Neither script updates the migration ledger or
  backfills runs.

The read-only readiness probe requires the v165 batch columns, a full unique
key on nullable `active_scope`, and the v166 column. If any is missing, batch
recovery is unavailable. The probe never runs DDL; unrelated run and callback
operations do not depend on it.

Eligible new runs capture only the original Bot ID, session ID, and session
key. The snapshot does not contain credentials, checkpoints, or workflow
inputs. Both the trusted ClawWeb engine API and TaskGuard's direct run
repository write this snapshot on insert. TaskGuard's standalone SQLite
migration v38 provisions the column and any missing fields already used by
its registration INSERT; it does not provision the rest of the ClawWeb schema.
Direct MySQL adapters using that repository need the owner-provisioned v166
column; the public TaskGuard distribution does not ship a direct MySQL adapter.

Prior rows are not backfilled from mutable origin columns: a retry or a batch
rerun observation without independent evidence of the original session remains
unsupported. On an otherwise compatible schema without the new column,
ordinary engine registration can still proceed without the snapshot, and a
single rerun can still use legacy evidence if it passes the original-Bot and
launch-input checks. See the
[workflow recovery contract](../../modules/workflow/docs/run-recovery.md) for
operation-specific eligibility and rollout requirements.

The v165 table retains previews and activated batch state, including stopped
and completed batches. Preview expiry is only an activation deadline; it does
not expire active work. Stored JSON projects run/workflow references, bounded
recovery options, and attempt/observation metadata; it does not contain raw
parameters, credentials, or callback bodies. Maintenance deletes at most 200
expired previews per call and does not delete confirmed history.

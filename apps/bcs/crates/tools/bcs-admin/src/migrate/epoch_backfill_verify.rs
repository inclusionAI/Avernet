//! Cut-over gate for the 056 (MySQL/OceanBase) / 052 (SQLite) event-scope
//! epoch backfill, exposed as its own `db` subcommand:
//! `bcs-admin db verify-epoch-backfill`.
//!
//! The group message append path fail-closes (`DbError::QueryRowsMissing`)
//! on a `bcs_groups` row that has no matching `bcs_event_scope_epochs`
//! (scope_type='group') row, so the backfill migration must insert one for
//! every existing group before a binary that makes the append path fail-closed
//! is cut over. MySQL/OceanBase is NOT auto-migrated at service startup, so the
//! release step is operator-driven: this gate runs the documented straggler
//! query against the configured database and exits non-zero when any
//! straggler remains, refusing to start in a state where an existing group's
//! first append would fail closed in production.
//!
//! The straggler query is shared by the operator CLI and the tests so the
//! detection stays a single source of truth.

use super::*;

/// CLI arguments for the `bcs-admin db verify-epoch-backfill` cut-over gate.
///
/// The gate is its own `db` subcommand (not a `db migrate` mode) so it cannot
/// share a `--apply` flag family with migration apply and stays a single,
/// side-effect-free read against the configured database.
#[derive(Debug, Args)]
pub(crate) struct EpochBackfillVerifyArgs {
    /// Migration dialect. When omitted, infer it from the BCS config the same
    /// way `db migrate --check-db` does.
    #[arg(long, value_enum)]
    pub(crate) dialect: Option<MigrationDialect>,

    /// SQLite database file. Defaults to `[database.sqlite].path` from config.
    /// Forces the SQLite dialect when set.
    #[arg(long)]
    pub(crate) sqlite_path: Option<PathBuf>,
}

/// Resolve the target dialect for the verify gate, mirroring the `db migrate`
/// dialect resolution but from the verify-only argument shape.
fn resolve_dialect(
    args: &EpochBackfillVerifyArgs,
    global: &MigrateGlobalArgs,
) -> Result<MigrationDialect> {
    if let Some(dialect) = args.dialect {
        return Ok(dialect);
    }
    if args.sqlite_path.is_some() {
        return Ok(MigrationDialect::Sqlite);
    }
    let config = load_bcs_config(global)?;
    Ok(match config.database.database_type {
        DatabaseType::Sqlite => MigrationDialect::Sqlite,
        DatabaseType::Mysql => MigrationDialect::Mysql,
        DatabaseType::Other(provider) => bail!(
            "configured database type '{}' is not supported by bcs-admin verify-epoch-backfill",
            provider
        ),
    })
}

/// Resolve the SQLite file path for the verify gate, mirroring the `db migrate`
/// sqlite-path resolution.
fn resolve_sqlite_path(
    args: &EpochBackfillVerifyArgs,
    global: &MigrateGlobalArgs,
) -> Result<PathBuf> {
    if let Some(path) = args.sqlite_path.as_ref() {
        return Ok(path.clone());
    }
    let config = load_bcs_config(global)?;
    Ok(PathBuf::from(config.database.sqlite.path))
}

/// Entry point for `bcs-admin db verify-epoch-backfill`. Resolves the
/// configured database and delegates to the dialect-specific verifier; applies
/// no migration.
pub(crate) async fn run(args: &EpochBackfillVerifyArgs, global: &MigrateGlobalArgs) -> Result<()> {
    match resolve_dialect(args, global)? {
        MigrationDialect::Mysql => {
            let summary = verify_mysql_epoch_backfill(global).await?;
            println!("{summary}");
            Ok(())
        }
        MigrationDialect::Sqlite => {
            let sqlite_path = resolve_sqlite_path(args, global)?;
            let summary = verify_sqlite_epoch_backfill(&sqlite_path).await?;
            println!("{summary}");
            Ok(())
        }
    }
}

/// Straggler query for the 056 (MySQL/OceanBase) and 052 (SQLite) event-scope
/// epoch backfill. A `bcs_groups` row without a matching
/// `bcs_event_scope_epochs` (scope_type='group') row is a group whose first
/// event append fail-closes (`QueryRowsMissing`) instead of taking the shared
/// linearization lock; this must read zero before a binary that makes the
/// append path fail-closed is cut over. The same text runs on both dialects:
/// no backticks, unqualified column aliases (`env`, `group_id`) so the row
/// decoder below works unchanged against MySQL and SQLite.
const EPOCH_BACKFILL_STRAGGLER_SQL: &str = concat!(
    "SELECT g.env AS env, g.group_id AS group_id ",
    "FROM bcs_groups g ",
    "WHERE NOT EXISTS (",
    "SELECT 1 FROM bcs_event_scope_epochs e ",
    "WHERE e.env = g.env AND e.scope_type = 'group' AND e.scope_id = g.group_id",
    ")",
);

/// A `bcs_groups` row still missing its scope epoch row after the backfill.
pub(crate) struct EpochBackfillStraggler {
    pub(crate) env: String,
    pub(crate) group_id: String,
}

/// Query the live database for groups that would fail-closed on append because
/// the 056/052 backfill has not inserted their scope epoch row yet. Shared by
/// the MySQL/OceanBase and SQLite verify paths and by the tests, so the
/// straggler detection stays a single source of truth.
pub(crate) async fn query_epoch_backfill_stragglers(
    db: &dyn DbPlugin,
) -> Result<Vec<EpochBackfillStraggler>> {
    let rows = db
        .query(DbStatement::new(EPOCH_BACKFILL_STRAGGLER_SQL.to_string()))
        .await
        .map_err(|err| anyhow!("query event scope epoch backfill stragglers: {}", err))?;
    rows.into_iter()
        .map(|row| {
            Ok(EpochBackfillStraggler {
                env: db_get_column::<String>(&row, "env")?,
                group_id: db_get_column::<String>(&row, "group_id")?,
            })
        })
        .collect()
}

/// Format the straggler list for a failure report, capped so an oversized gap
/// cannot drown the operator message. The total count is always printed so a
/// cap never reads as "fixed" when it is not.
fn format_epoch_backfill_stragglers(stragglers: &[EpochBackfillStraggler]) -> String {
    const MAX_LISTED: usize = 100;
    let mut output = String::new();
    for (idx, straggler) in stragglers.iter().take(MAX_LISTED).enumerate() {
        output.push_str(&format!(
            "- [{}/{}] env={} group_id={}\n",
            idx + 1,
            stragglers.len(),
            straggler.env,
            straggler.group_id,
        ));
    }
    let remaining = stragglers.len().saturating_sub(MAX_LISTED);
    if remaining > 0 {
        output.push_str(&format!(
            "- ... and {remaining} more group(s) missing the scope epoch row\n"
        ));
    }
    output
}

/// Verify the 056 event-scope epoch backfill against the configured
/// MySQL/OceanBase datasource. Returns `Ok` with a zero-straggler report when
/// the cut-over invariant holds, or `Err` naming the stragglers so the release
/// gate fails fast. Only the global config drives the connection.
pub(crate) async fn verify_mysql_epoch_backfill(global: &MigrateGlobalArgs) -> Result<String> {
    let mysql_db = open_configured_mysql_db(global).await?;
    let result = async {
        let stragglers = query_epoch_backfill_stragglers(&mysql_db.plugin).await?;
        Ok(if stragglers.is_empty() {
            format!(
                "MySQL/OceanBase event scope epoch backfill verified\ndatasource={}\nstragglers=0\nevery bcs_groups row has its scope epoch row; the append shared lock will not fail close on a pre-existing group.",
                mysql_db.datasource_name,
            )
        } else {
            let mut message = format!(
                "MySQL/OceanBase event scope epoch backfill INCOMPLETE: {} group(s) missing the scope epoch row (first event append would fail closed as QueryRowsMissing)\ndatasource={}\nstragglers={}\nfollow the 056_event_scope_epoch_backfill.sql cut-over order: stop writes from the prior binary, re-run the 056 `INSERT IGNORE ... SELECT` backfill directly against this database (it is idempotent; `bcs-admin db migrate --apply` does not re-run an already-applied 056), then re-run this gate until stragglers=0; the creation-time epoch write covers only groups the new binary creates after cut-over, so a group the prior binary created during the backfill window keeps no epoch row and fails closed as QueryRowsMissing on its first append unless that INSERT backfills it.\n",
                stragglers.len(),
                mysql_db.datasource_name,
                stragglers.len(),
            );
            message.push_str(&format_epoch_backfill_stragglers(&stragglers));
            bail!("{}", message.trim_end());
        })
    }
    .await;
    mysql_db.manager.close().await;
    result
}

/// Verify the 052 event-scope epoch backfill against a SQLite database file.
/// SQLite auto-applies versioned migrations at startup before serving, so the
/// gate is best-effort here; it still surfaces a half-applied or hand-edited
/// database where the invariant is violated.
pub(crate) async fn verify_sqlite_epoch_backfill(sqlite_path: &Path) -> Result<String> {
    let db = open_sqlite_db(sqlite_path)?;
    let stragglers = query_epoch_backfill_stragglers(&db).await?;
    if stragglers.is_empty() {
        Ok(format!(
            "SQLite event scope epoch backfill verified\ndatabase={}\nstragglers=0\nevery bcs_groups row has its scope epoch row.",
            sqlite_path.display(),
        ))
    } else {
        let mut message = format!(
            "SQLite event scope epoch backfill INCOMPLETE: {} group(s) missing the scope epoch row (first event append would fail closed as QueryRowsMissing)\ndatabase={}\nstragglers={}\nfollow the 052_event_scope_epoch_backfill.sql cut-over order: re-run the 052 `INSERT OR IGNORE ... SELECT` backfill directly against this database (it is idempotent; the SQLite chain auto-applies 052 once at startup and `bcs-admin db migrate --apply` does not re-run an already-applied 052), then re-run this gate until stragglers=0.\n",
            stragglers.len(),
            sqlite_path.display(),
            stragglers.len(),
        );
        message.push_str(&format_epoch_backfill_stragglers(&stragglers));
        bail!("{}", message.trim_end());
    }
}

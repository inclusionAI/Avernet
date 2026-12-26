//! SQLite schema initialization and local upgrade runner.
//!
//! The runner first creates missing tables, then applies versioned SQLite
//! migrations, then creates indexes. Version 1 is the open-source baseline
//! record; later schema changes should be added as new versions.

use bcs_db_api::{
    DbError, DbPlugin, DbResult, DbStatement, DbTransactionStep, DbValue, db_get_column,
};
use sha2::{Digest, Sha256};

// Integration tests also load this module via #[path] under a different name.
#[path = "migrations/baseline.rs"]
mod baseline;
#[path = "migrations/retired_bootstrap_objects.rs"]
mod retired_bootstrap_objects;
#[path = "migrations/schema.rs"]
mod schema;
use baseline::SQLITE_DDL_STATEMENTS;
use retired_bootstrap_objects::is_retired_bootstrap_ddl;
use schema::*;

#[derive(Debug, Clone, Copy)]
struct SqliteMigration {
    version: i64,
    name: &'static str,
}

const SQLITE_VERSIONED_MIGRATIONS: &[SqliteMigration] = &[
    SqliteMigration {
        version: 1,
        name: "init_schema",
    },
    SqliteMigration {
        version: 2,
        name: "channel_binding_audit_timestamps",
    },
    SqliteMigration {
        version: 3,
        name: "add_organizations",
    },
    SqliteMigration {
        version: 4,
        name: "add_session_collection",
    },
    SqliteMigration {
        version: 5,
        name: "add_session_collection_timestamp",
    },
    SqliteMigration {
        version: 6,
        name: "session_files",
    },
    SqliteMigration {
        version: 7,
        name: "human_input_output_metadata",
    },
    SqliteMigration {
        version: 8,
        name: "human_input_im_requests",
    },
    SqliteMigration {
        version: 9,
        name: "eventing",
    },
    SqliteMigration {
        version: 10,
        name: "eventing_plaintext_endpoint",
    },
    SqliteMigration {
        version: 11,
        name: "group_opening_message",
    },
    SqliteMigration {
        version: 12,
        name: "add_bot_task_modes",
    },
    SqliteMigration {
        version: 13,
        name: "edge_permission",
    },
    SqliteMigration {
        version: 14,
        name: "add_bot_internal_attributes",
    },
    SqliteMigration {
        version: 15,
        name: "group_participant_tags",
    },
    SqliteMigration {
        version: 16,
        name: "expand_session_ids",
    },
    SqliteMigration {
        version: 17,
        name: "session_callback_lease",
    },
    SqliteMigration {
        version: 18,
        name: "state_machine_rerun_lineage",
    },
    SqliteMigration {
        version: 19,
        name: "one_shot_opening_message_override",
    },
    SqliteMigration {
        version: 20,
        name: "invite_code_id",
    },
    SqliteMigration {
        version: 21,
        name: "human_participant_message_visibility",
    },
    SqliteMigration {
        version: 22,
        name: "message_deliveries",
    },
    SqliteMigration {
        version: 23,
        name: "message_delivery_policy",
    },
    SqliteMigration {
        version: 24,
        name: "delivery_worker_queries",
    },
    SqliteMigration {
        version: 25,
        name: "delivery_context_selection",
    },
    SqliteMigration {
        version: 26,
        name: "delivery_pending_abort",
    },
    SqliteMigration {
        version: 27,
        name: "run_reply_segments",
    },
    SqliteMigration {
        version: 28,
        name: "provider_bot_webhook",
    },
    SqliteMigration {
        version: 29,
        name: "fixed_loop_runtime",
    },
    SqliteMigration {
        version: 30,
        name: "bot_provider_storage",
    },
    SqliteMigration {
        version: 31,
        name: "group_human_mention_notify_mode",
    },
    SqliteMigration { version: 32, name: "session_registry" },
    SqliteMigration { version: 33, name: "provider_slug" },
    SqliteMigration { version: 34, name: "group_context" },
    SqliteMigration { version: 35, name: "group_context_owners" },
    SqliteMigration { version: 36, name: "collaboration_drafts" },
    SqliteMigration { version: 37, name: "bot_authority" },
    SqliteMigration { version: 38, name: "task_handle_lookup" },
    SqliteMigration { version: 39, name: "bot_a2a" },
    SqliteMigration { version: 40, name: "bot_avatar" },
    SqliteMigration { version: 41, name: "group_agent_cards" },
    SqliteMigration { version: 42, name: "auth_session_version" },
    SqliteMigration { version: 43, name: "delivery_session_lookup" },
    SqliteMigration { version: 44, name: "group_context_preset" },
    SqliteMigration { version: 45, name: "message_activity_indexes" },
    SqliteMigration { version: 46, name: "configured_catalog_labels" },
    SqliteMigration { version: 47, name: "dist_immutable_objects" },
    SqliteMigration {
        version: 48,
        name: "retire_legacy_friendship",
    },
    SqliteMigration {
        version: 49,
        name: "collaboration_checkpoint_progress_version",
    },
    SqliteMigration { version: 50, name: "chat_dist_sessions" },
    SqliteMigration {
        version: 51,
        name: "bot_policy_profile",
    },
    // CR fix (1205 rework, blocker): idempotent backfill of the group scope
    // epoch rows for existing groups; the append shared lock is fail-closed
    // since this change, so every bcs_groups row needs its epoch row.
    SqliteMigration {
        version: 52,
        name: "event_scope_epoch_backfill",
    },
];

pub fn sqlite_target_version() -> i64 {
    SQLITE_VERSIONED_MIGRATIONS
        .last()
        .map(|migration| migration.version)
        .unwrap_or(0)
}

#[allow(dead_code)]
pub fn sqlite_migration_count() -> usize {
    SQLITE_VERSIONED_MIGRATIONS.len()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SqliteMigrationReport {
    pub current_version: Option<i64>,
    pub target_version: i64,
    pub pending_versions: Vec<SqliteMigrationPlan>,
    pub applied_versions: Vec<SqliteMigrationPlan>,
    pub repaired_columns: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SqliteMigrationPlan {
    pub version: i64,
    pub name: String,
    pub checksum: String,
    pub statements: Vec<String>,
    pub repairs: Vec<String>,
}

/// Execute all SQLite schema work against the given DB plugin.
pub async fn run_sqlite_migrations(db: &dyn DbPlugin) -> DbResult<()> {
    run_sqlite_migrations_with_report(db).await?;
    Ok(())
}

/// Execute all SQLite schema work and return a summary report.
pub async fn run_sqlite_migrations_with_report(
    db: &dyn DbPlugin,
) -> DbResult<SqliteMigrationReport> {
    let before = check_sqlite_migrations(db).await?;
    run_sqlite_bootstrap_tables(db).await?;
    run_sqlite_versioned_migrations(db).await?;
    run_sqlite_bootstrap_indexes(db).await?;
    let mut after = check_sqlite_migrations(db).await?;
    after.applied_versions = before.pending_versions;
    after.repaired_columns = after
        .applied_versions
        .iter()
        .flat_map(|migration| migration.repairs.iter().cloned())
        .collect();
    Ok(after)
}

/// Inspect the current SQLite migration state without mutating the database.
pub async fn check_sqlite_migrations(db: &dyn DbPlugin) -> DbResult<SqliteMigrationReport> {
    let schema_table_exists = table_exists(db, "bcs_schema_migrations").await?;
    let current_version = current_sqlite_version(db, schema_table_exists).await?;
    let mut pending_versions = Vec::new();

    for migration in SQLITE_VERSIONED_MIGRATIONS {
        let checksum = sqlite_migration_checksum(migration);
        if schema_table_exists
            && let Some(applied) = applied_sqlite_migration(db, migration.version).await?
        {
            validate_applied_sqlite_migration(migration, &applied)?;
            continue;
        }

        pending_versions.push(sqlite_migration_plan(migration, checksum));
    }

    Ok(SqliteMigrationReport {
        current_version,
        target_version: sqlite_target_version(),
        pending_versions,
        applied_versions: Vec::new(),
        repaired_columns: Vec::new(),
    })
}

/// Create missing SQLite tables for fresh local databases.
///
/// This intentionally skips indexes so versioned migrations can run before the
/// current indexes are created.
pub async fn run_sqlite_bootstrap_tables(db: &dyn DbPlugin) -> DbResult<()> {
    for ddl in SQLITE_DDL_STATEMENTS {
        if is_create_table(ddl) && !is_retired_bootstrap_ddl(ddl) {
            db.execute(DbStatement::new(*ddl)).await?;
        }
    }
    ensure_sqlite_message_owner_bot_id(db).await?;
    ensure_sqlite_session_collected_column(db).await?;
    ensure_bcs_session_files(db).await?;
    ensure_sqlite_bot_task_modes(db).await?;
    ensure_sqlite_bot_internal_attributes(db).await?;
    ensure_sqlite_group_context_supersede_columns(db).await?;
    Ok(())
}

/// Create missing SQLite indexes after versioned migrations have run.
pub async fn run_sqlite_bootstrap_indexes(db: &dyn DbPlugin) -> DbResult<()> {
    for ddl in SQLITE_DDL_STATEMENTS {
        if is_create_index(ddl) && !is_retired_bootstrap_ddl(ddl) {
            db.execute(DbStatement::new(*ddl)).await?;
        }
    }
    Ok(())
}

/// Apply versioned SQLite migrations and record successful versions.
pub async fn run_sqlite_versioned_migrations(db: &dyn DbPlugin) -> DbResult<()> {
    for migration in SQLITE_VERSIONED_MIGRATIONS {
        apply_sqlite_migration(db, migration).await?;
    }
    Ok(())
}

async fn apply_sqlite_migration(db: &dyn DbPlugin, migration: &SqliteMigration) -> DbResult<()> {
    let checksum = sqlite_migration_checksum(migration);
    if let Some(applied) = applied_sqlite_migration(db, migration.version).await? {
        validate_applied_sqlite_migration(migration, &applied)?;
        return Ok(());
    }

    apply_sqlite_migration_body(db, migration).await?;

    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_schema_migrations (version, name, dialect, checksum) VALUES (?, ?, ?, ?)",
        vec![
            DbValue::from(migration.version),
            DbValue::from(migration.name),
            DbValue::from("sqlite"),
            DbValue::from(checksum.as_str()),
        ],
    ))
    .await?;
    Ok(())
}

async fn apply_sqlite_migration_body(
    db: &dyn DbPlugin,
    migration: &SqliteMigration,
) -> DbResult<()> {
    match migration.version {
        2 => repair_sqlite_channel_bindings_audit_schema(db).await,
        // Startup creates any missing organization tables before recording version 3.
        3 => Ok(()),
        // collected column is added by ensure_sqlite_session_collected_column in
        // run_sqlite_bootstrap_tables; version 4 only records progress.
        4 => Ok(()),
        // collected_at column is added by ensure_sqlite_session_collected_column
        // in run_sqlite_bootstrap_tables; version 5 only records progress.
        5 => Ok(()),
        // session_files table is created by run_sqlite_bootstrap_tables via
        // SQLITE_DDL_STATEMENTS; version 6 only records progress.
        6 => Ok(()),
        7 => add_sqlite_human_input_output_metadata_schema(db).await,
        // Startup DDL creates the HumanInput request table and indexes before
        // versioned migrations are recorded.
        8 => Ok(()),
        // Startup DDL creates the additive Eventing tables and indexes before
        // versioned migrations are recorded.
        9 => Ok(()),
        // Eventing was still under development when per-Subscription HMAC and
        // encrypted endpoint storage were removed. Repair empty local schemas
        // without discarding any persisted Subscription configuration.
        10 => migrate_sqlite_eventing_plaintext_endpoint(db).await,
        11 => ensure_sqlite_group_opening_message_column(db).await,
        // task_claim_mode / task_dream_mode columns are added by
        // ensure_sqlite_bot_task_modes in run_sqlite_bootstrap_tables;
        // version 12 only records progress.
        12 => Ok(()),
        // Edge-permission tables (friend unification) + bcs_bots config columns.
        13 => add_sqlite_edge_permission_schema(db).await,
        // Internal Bot attribute columns are added by
        // ensure_sqlite_bot_internal_attributes in run_sqlite_bootstrap_tables;
        // version 14 only records progress.
        14 => Ok(()),
        15 => add_sqlite_group_participant_tags_schema(db).await,
        // SQLite stores session identifiers as unbounded TEXT, so version 16
        // records dialect parity with the MySQL/OceanBase VARCHAR expansion.
        16 => Ok(()),
        17 => add_sqlite_session_callback_lease_schema(db).await,
        18 => add_sqlite_state_machine_rerun_lineage_schema(db).await,
        19 => add_sqlite_one_shot_opening_message_override_schema(db).await,
        20 => add_sqlite_invite_code_id_schema(db).await,
        21 => add_sqlite_human_participant_message_visibility_schema(db).await,
        22 => {
            // This migration contains only simple DDL statements, no routines
            // or string literals containing semicolons.
            for sql in
                include_str!("../../../../migrations/sqlite/022_message_deliveries.sql").split(';')
            {
                if !sql.trim().is_empty() {
                    db.execute(DbStatement::new(sql.trim())).await?;
                }
            }
            Ok(())
        }
        23 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/023_message_delivery_policy.sql"
            )))
            .await?;
            Ok(())
        }
        24 => {
            for sql in include_str!("../../../../migrations/sqlite/024_delivery_worker_queries.sql")
                .split(';')
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        25 => {
            for sql in
                include_str!("../../../../migrations/sqlite/025_delivery_context_selection.sql")
                    .split(';')
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
            {
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        26 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/026_delivery_pending_abort.sql"
            )))
            .await?;
            Ok(())
        }
        27 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/027_run_reply_segments.sql"
            )))
            .await?;
            Ok(())
        }
        28 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/028_provider_bot_webhook.sql"
            )))
            .await?;
            Ok(())
        }
        29 => add_sqlite_fixed_loop_runtime_schema(db).await,
        30 => {
            let columns = db
                .query(DbStatement::new("PRAGMA table_info(bcs_bots)"))
                .await?
                .iter()
                .map(|row| db_get_column::<String>(row, "name"))
                .collect::<DbResult<Vec<_>>>()?;
            let indexes = db
                .query(DbStatement::new("PRAGMA index_list(bcs_bots)"))
                .await?;
            let mut index_present = false;
            for row in indexes {
                if db_get_column::<String>(&row, "name")? == "uk_bcs_bots_provider_ref_env" {
                    if !db_get_column::<bool>(&row, "unique")? {
                        return Err(DbError::Conversion(
                            "Bot Provider/ref index must be unique".into(),
                        ));
                    }
                    index_present = true;
                }
            }
            let added = [
                "provider_id",
                "provider_bot_ref",
                "connection_mode",
                "webhook_url",
            ];
            for (index, sql) in
                include_str!("../../../../migrations/sqlite/030_bot_provider_storage.sql")
                    .split(';')
                    .map(str::trim)
                    .filter(|sql| !sql.is_empty())
                    .enumerate()
            {
                if index < added.len() && columns.iter().any(|column| column == added[index]) {
                    continue;
                }
                if index == added.len() && index_present {
                    continue;
                }
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        31 => {
            // Single additive DDL statement; kept verbatim from
            // migrations/sqlite/031_group_human_mention_notify_mode.sql.
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/031_group_human_mention_notify_mode.sql"
            )))
            .await?;
            Ok(())
        }
        32 => {
            let steps = include_str!("../../../../migrations/sqlite/032_session_registry.sql")
                .split(';')
                .map(str::trim)
                .filter(|sql| !sql.is_empty())
                .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql)))
                .collect();
            db.transaction(steps).await?;
            Ok(())
        }
        33 => {
            let steps = include_str!("../../../../migrations/sqlite/033_provider_slug.sql")
                .split(';')
                .map(str::trim)
                .filter(|sql| !sql.is_empty())
                .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql)))
                .collect();
            db.transaction(steps).await?;
            Ok(())
        }
        34 => {
            for sql in include_str!("../../../../migrations/sqlite/034_group_context.sql")
                .split(';')
                .map(str::trim)
                .filter(|sql| !sql.is_empty())
            {
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        35 => {
            let columns = sqlite_table_columns(db, "bcs_group_contexts").await?;
            for (index, sql) in include_str!(
                "../../../../migrations/sqlite/035_group_context_owners.sql"
            )
            .split(';')
            .map(str::trim)
            .filter(|sql| !sql.is_empty())
            .enumerate()
            {
                if index == 0 && columns.iter().any(|column| column == "owners_json") {
                    continue;
                }
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        36 => {
            let steps = include_str!("../../../../migrations/sqlite/036_collaboration_drafts.sql")
                .split(';').map(str::trim).filter(|sql| !sql.is_empty())
                .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql))).collect();
            db.transaction(steps).await?;
            Ok(())
        }
        // Bot authority (spec §4): bcs_bots.ownership_version,
        // edge_grants unique-key swap + approved-owner partial
        // unique index, and the two authority tables/indexes.
        37 => add_sqlite_bot_authority_schema(db).await,
        38 => Ok(()), // Retain the published history slot without changing delivery storage.
        39 => {
            let steps = bcs_db_api::split_sql_statements(include_str!("../../../../migrations/sqlite/039_bot_a2a.sql"))
                .into_iter()
                .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql))).collect();
            db.transaction(steps).await?;
            Ok(())
        }
        40 => {
            // Single additive DDL statement; kept verbatim from
            // migrations/sqlite/040_bot_avatar.sql.
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/040_bot_avatar.sql"
            )))
            .await?;
            Ok(())
        }
        41 => {
            let steps = bcs_db_api::split_sql_statements(include_str!("../../../../migrations/sqlite/041_group_agent_cards.sql"))
                .into_iter()
                .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql))).collect();
            db.transaction(steps).await?;
            Ok(())
        }
        // Versioned login sessions on the shared identity row (spec §8.5/§9):
        // `session_id` / `session_revision` / `session_expires_at` columns plus
        // the one-time historical token/expiry clear.
        42 => add_sqlite_auth_session_version_schema(db).await,
        // Session-scoped lookup of unfinished deliveries (Session deletion).
        43 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/043_delivery_session_lookup.sql"
            )))
            .await?;
            Ok(())
        }
        44 => {
            let columns = sqlite_table_columns(db, "bcs_group_contexts").await?;
            for (index, sql) in include_str!(
                "../../../../migrations/sqlite/044_group_context_preset.sql"
            )
            .split(';')
            .map(str::trim)
            .filter(|sql| !sql.is_empty())
            .enumerate()
            {
                if index == 0 && columns.iter().any(|column| column == "created_from_preset") {
                    continue;
                }
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        // Read-time conversation-activity aggregates (design D2 gate): the
        // covering keys behind `sort=last_activity` on both list endpoints.
        45 => {
            let steps = bcs_db_api::split_sql_statements(include_str!(
                "../../../../migrations/sqlite/045_message_activity_indexes.sql"
            ))
            .into_iter()
            .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql)))
            .collect();
            db.transaction(steps).await?;
            Ok(())
        }
        46 => {
            let steps = bcs_db_api::split_sql_statements(include_str!(
                "../../../../migrations/sqlite/046_configured_catalog_labels.sql"
            )).into_iter().map(|sql| DbTransactionStep::Execute(DbStatement::new(sql))).collect();
            db.transaction(steps).await?;
            Ok(())
        }
        47 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/047_dist_immutable_objects.sql"
            ))).await?;
            Ok(())
        }
        // Retire the two legacy friendship tables. Every non-empty statement
        // executes before the version is recorded; DROP IF EXISTS makes an
        // interrupted apply converge on retry.
        48 => {
            for sql in include_str!("../../../../migrations/sqlite/048_retire_legacy_friendship.sql")
                .split(';')
                .map(str::trim)
                .filter(|sql| !sql.is_empty())
            {
                db.execute(DbStatement::new(sql)).await?;
            }
            Ok(())
        }
        // Version CAS for terminal IM progress. Existing rows keep their
        // progress and start at version 0; no backfill.
        49 => {
            db.execute(DbStatement::new(include_str!(
                "../../../../migrations/sqlite/049_collaboration_checkpoint_progress_version.sql"
            )))
            .await?;
            Ok(())
        }
        50 => {
            let steps = bcs_db_api::split_sql_statements(include_str!("../../../../migrations/sqlite/050_chat_dist_sessions.sql"))
                .into_iter().map(|sql| DbTransactionStep::Execute(DbStatement::new(sql))).collect();
            db.transaction(steps).await?;
            Ok(())
        }
        // Refuse a reserved-name collision before DDL. Creating the new
        // name-based key also fails atomically on duplicate legacy names.
        51 => {
            let mut steps = vec![DbTransactionStep::Query(
                DbStatement::new(
                    "SELECT CASE WHEN EXISTS (SELECT 1 FROM permission_profiles WHERE name='bot_policy') THEN NULL ELSE 1 END AS ok",
                )
                .with_transaction_u64_columns(["ok"]),
            )];
            steps.extend(
                bcs_db_api::split_sql_statements(include_str!(
                    "../../../../migrations/sqlite/051_bot_policy_profile.sql"
                ))
                .into_iter()
                .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql))),
            );
            db.transaction(steps).await?;
            Ok(())
        }
        // CR fix (1205 rework, blocker): backfill the group scope epoch rows
        // so the fail-closed append shared lock keeps serving existing
        // groups. Plain Execute steps; re-runs are no-ops by NOT EXISTS.
        52 => {
            let steps = bcs_db_api::split_sql_statements(include_str!(
                "../../../../migrations/sqlite/052_event_scope_epoch_backfill.sql"
            ))
            .into_iter()
            .map(|sql| DbTransactionStep::Execute(DbStatement::new(sql)))
            .collect::<Vec<_>>();
            db.transaction(steps).await?;
            Ok(())
        }
        _ => Ok(()),
    }
}

#[derive(Debug)]
struct AppliedMigration {
    name: String,
    dialect: String,
    checksum: String,
}

fn validate_applied_sqlite_migration(
    migration: &SqliteMigration,
    applied: &AppliedMigration,
) -> DbResult<()> {
    let checksum = sqlite_migration_checksum(migration);
    if applied.name == migration.name && applied.dialect == "sqlite" && applied.checksum == checksum
    {
        return Ok(());
    }
    Err(DbError::InvalidInput(format!(
        "sqlite migration checksum mismatch for version {} ({}): applied={}, current={} (expected name={}, dialect=sqlite; applied dialect={})",
        migration.version,
        applied.name,
        applied.checksum,
        checksum,
        migration.name,
        applied.dialect
    )))
}

async fn applied_sqlite_migration(
    db: &dyn DbPlugin,
    version: i64,
) -> DbResult<Option<AppliedMigration>> {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT name, dialect, checksum FROM bcs_schema_migrations WHERE version = ?",
            vec![DbValue::from(version)],
        ))
        .await?;
    rows.into_iter()
        .next()
        .map(|row| {
            Ok(AppliedMigration {
                name: db_get_column(&row, "name")?,
                dialect: db_get_column(&row, "dialect")?,
                checksum: db_get_column(&row, "checksum")?,
            })
        })
        .transpose()
}

async fn current_sqlite_version(
    db: &dyn DbPlugin,
    schema_table_exists: bool,
) -> DbResult<Option<i64>> {
    if !schema_table_exists {
        return Ok(None);
    }
    let rows = db
        .query(DbStatement::new(
            "SELECT version FROM bcs_schema_migrations ORDER BY version DESC LIMIT 1",
        ))
        .await?;
    rows.into_iter()
        .next()
        .map(|row| db_get_column(&row, "version"))
        .transpose()
}

fn sqlite_migration_plan(migration: &SqliteMigration, checksum: String) -> SqliteMigrationPlan {
    SqliteMigrationPlan {
        version: migration.version,
        name: migration.name.to_string(),
        checksum,
        statements: Vec::new(),
        repairs: Vec::new(),
    }
}

async fn table_exists(db: &dyn DbPlugin, table: &str) -> DbResult<bool> {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
            vec![DbValue::from(table)],
        ))
        .await?;
    Ok(!rows.is_empty())
}

async fn sqlite_table_columns(db: &dyn DbPlugin, table: &str) -> DbResult<Vec<String>> {
    let rows = db
        .query(DbStatement::new(format!("PRAGMA table_info({table})")))
        .await?;
    rows.into_iter()
        .map(|row| db_get_column(&row, "name"))
        .collect()
}

fn sqlite_migration_checksum(migration: &SqliteMigration) -> String {
    let mut hasher = Sha256::new();
    hasher.update(migration.version.to_string().as_bytes());
    hasher.update(b"\n");
    hasher.update(migration.name.as_bytes());
    hasher.update(b"\n");
    if migration.version == 47 {
        hasher.update(include_bytes!("../../../../migrations/sqlite/047_dist_immutable_objects.sql"));
    }
    if migration.version == 48 {
        hasher.update(include_bytes!("../../../../migrations/sqlite/048_retire_legacy_friendship.sql"));
    }
    if migration.version == 49 {
        hasher.update(include_bytes!("../../../../migrations/sqlite/049_collaboration_checkpoint_progress_version.sql"));
    }
    if migration.version == 50 {
        hasher.update(include_bytes!("../../../../migrations/sqlite/050_chat_dist_sessions.sql"));
    }
    if migration.version == 51 {
        hasher.update(include_bytes!("../../../../migrations/sqlite/051_bot_policy_profile.sql"));
    }
    if migration.version == 52 {
        hasher.update(include_bytes!(
            "../../../../migrations/sqlite/052_event_scope_epoch_backfill.sql"
        ));
    }
    hex::encode(hasher.finalize())
}

fn is_create_table(sql: &str) -> bool {
    sql.trim_start()
        .to_ascii_uppercase()
        .starts_with("CREATE TABLE")
}

fn is_create_index(sql: &str) -> bool {
    let sql = sql.trim_start().to_ascii_uppercase();
    sql.starts_with("CREATE INDEX") || sql.starts_with("CREATE UNIQUE INDEX")
}

#[cfg(test)]
#[path = "migrations/tests.rs"]
mod tests;

#[cfg(test)]
#[path = "migrations/auth_session_version_migration_tests.rs"]
mod auth_session_version_migration_tests;

#[cfg(test)]
#[path = "migrations/collection_migration_tests.rs"]
mod collection_migration_tests;

#[cfg(test)]
#[path = "migrations/eventing_migration_tests.rs"]
mod eventing_migration_tests;

#[cfg(test)]
#[path = "migrations/a2a_tests.rs"]
mod a2a_tests;

#[cfg(test)]
#[path = "migrations/group_card_tests.rs"]
mod group_card_tests;

#[cfg(test)]
#[path = "migrations/retire_legacy_friendship_tests.rs"]
mod retire_legacy_friendship_tests;

#[cfg(test)]
#[path = "migrations/catalog_labels_tests.rs"]
mod catalog_labels_tests;

#[cfg(test)]
#[path = "migrations/dist_archive_tests.rs"]
mod dist_archive_tests;

#[cfg(test)]
#[path = "migrations/collaboration_checkpoint_tests.rs"]
mod collaboration_checkpoint_tests;

#[cfg(test)]
#[path = "migrations/bot_policy_tests.rs"]
mod bot_policy_tests;

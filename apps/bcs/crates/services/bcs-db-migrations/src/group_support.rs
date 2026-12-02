//! SQLite upgrades from dev or either retained preview. No retired DDL runs.
use super::*;

const RETAINED: &[(i64, &str, &str)] = &[
    (
        48,
        "fsm_node_history",
        "30044e1b1b49feccbf92eeb841c69d4e22f6f89ec6a4ea9e45408a2d74fadef7",
    ),
    (
        49,
        "fsm_workflow_revision",
        "8e7e9893a1fae814794c8d0cff0a3d6ba0bb5030bb486de1492c9700f3d51598",
    ),
    (
        50,
        "fsm_task_artifacts",
        "0cd3d28d3412a879b3a18f0fcd32730647a528b37f6b5cea73a27d8b568fe764",
    ),
    (
        51,
        "fsm_task_artifact_pins",
        "ba46346e851c17338d29437b2d06edfcfad5a3a2910ccd8c7d40bf1885cb69b4",
    ),
    (
        52,
        "group_a2a_publication",
        "dc10297630c086e8f0b81db164c02426c182a648c8201c863eee08a20df4fb3e",
    ),
];

// The first 053 also backfilled groups. Preserve that completed record rather
// than replaying it or replacing its checksum. Pin both revisions.
pub(super) fn is_previous_revision(
    migration: &SqliteMigration, current: &str, recorded: &str,
) -> bool {
    migration.version == 53
        && migration.name == "group_support_a2a"
        && current == "eba583769a44d1d97ee57371ac13136fbbbb04ac4606123d3b7aa1c61a72b1a2"
        && recorded == "694f6f20bc69ab257bc4e52335d8c06e9ec6374bc5430752b1b7830dfa262525"
}

// A retained preview row may occupy the same number as a different dev migration.
// Only exact known preview identities use schema inspection instead of rewriting history.
pub(super) fn preview_uses_dev_slot(migration: &SqliteMigration, row: &AppliedMigration) -> bool {
    matches!((migration.version, migration.name),
        (48, "retire_legacy_friendship") | (49, "collaboration_checkpoint_progress_version"))
        && row.dialect == "sqlite"
        && RETAINED.contains(&(migration.version, row.name.as_str(), row.checksum.as_str()))
}

pub(super) async fn dev_slot_pending(db: &dyn DbPlugin, version: i64) -> DbResult<bool> {
    if version == 48 {
        return Ok(!db.query(DbStatement::new("SELECT 1 FROM sqlite_master WHERE type='table' AND name IN ('bcs_friendships','bcs_friend_requests') LIMIT 1")).await?.is_empty());
    }
    debug_assert_eq!(version, 49);
    let columns = db.query(DbStatement::new("SELECT upper(type) AS kind, [notnull] AS required, dflt_value AS default_value FROM pragma_table_info('bcs_collaboration_delivery_checkpoints') WHERE name='progress_version'")).await?;
    let Some(column) = columns.first() else { return Ok(true); };
    if db_get_column::<String>(column, "kind")? == "INTEGER" && db_get_column::<i64>(column, "required")? == 1
        && db_get_column::<String>(column, "default_value")? == "0" { return Ok(false); }
    Err(DbError::InvalidInput("incompatible checkpoint progress_version".into()))
}

async fn retained_switch_initialized(db: &dyn DbPlugin) -> DbResult<bool> {
    let mut initialized = false;
    for &(version, name, checksum) in RETAINED {
        if let Some(old) = applied_sqlite_migration(db, version).await? {
            if let Some(migration) = SQLITE_VERSIONED_MIGRATIONS.iter().find(|m| m.version == version && m.name == old.name) {
                validate_applied_sqlite_migration(migration, &old)?;
                continue;
            }
            if old.dialect != "sqlite" || old.name != name || old.checksum != checksum {
                return Err(DbError::InvalidInput(format!(
                    "unrecognized retained SQLite migration {version}"
                )));
            }
            initialized |= version == 52;
        }
    }
    Ok(initialized)
}

pub(super) async fn apply(db: &dyn DbPlugin, record: DbStatement) -> DbResult<()> {
    // Fresh and #4285 databases need only the switch. A completed #4682
    // preview already initialized it: preserve subsequent administrator edits.
    let mut steps = Vec::new();
    if retained_switch_initialized(db).await? {
        db.query(DbStatement::new(
            "SELECT support_a2a FROM bcs_groups LIMIT 0",
        ))
        .await?;
    } else {
        steps.push(DbTransactionStep::Execute(DbStatement::new(
            GROUP_SUPPORT_SQL,
        )));
    }
    steps.push(DbTransactionStep::Execute(record));
    db.transaction(steps).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_db_local::LocalSqliteDbPlugin;

    const BACKFILL: &str = include_str!("../../../../scripts/backfill_group_support_a2a.sql");

    async fn manual_backfill(db: &dyn DbPlugin) -> DbResult<u64> {
        let statement = DbStatement::with_params(BACKFILL, vec!["local".into()]);
        Ok(db.execute(statement).await?.affected_rows)
    }

    async fn before_switch() -> DbResult<LocalSqliteDbPlugin> {
        let db = LocalSqliteDbPlugin::new()?;
        run_sqlite_bootstrap_tables(&db).await?;
        for migration in SQLITE_VERSIONED_MIGRATIONS
            .iter()
            .filter(|migration| migration.version <= 47)
        {
            apply_sqlite_migration(&db, migration).await?;
        }
        db.execute(DbStatement::new("INSERT INTO bcs_groups (env, group_id, status, driver_bot, visibility) VALUES ('local','old','active','driver','public')")).await?;
        Ok(db)
    }

    #[tokio::test]
    async fn migration_defaults_off_and_only_the_manual_script_enables_historical_groups() -> DbResult<()> {
        let db = before_switch().await?;
        db.execute(DbStatement::new("INSERT INTO bcs_groups (env, group_id, status, driver_bot, visibility, group_kind) VALUES ('local','private','active','driver','private','normal'), ('local','dm','active','driver','public','dm'), ('other','another-env','active','driver','public','normal')")).await?;
        let tables = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name";
        let before = db.query(DbStatement::new(tables)).await?;
        run_sqlite_migrations(&db).await?;
        assert_eq!(before, db.query(DbStatement::new(tables)).await?);
        let flag = "SELECT support_a2a FROM bcs_groups WHERE group_id='old'";
        let enabled = "SELECT group_id FROM bcs_groups WHERE support_a2a = 1";
        assert!(db.query(DbStatement::new(enabled)).await?.is_empty());
        assert_eq!(manual_backfill(&db).await?, 1);
        assert_eq!(db.query(DbStatement::new(enabled)).await?.len(), 1);
        assert!(db_get_column::<bool>(
            &db.query(DbStatement::new(flag)).await?[0],
            "support_a2a"
        )?);
        db.execute(DbStatement::new("UPDATE bcs_groups SET support_a2a=0"))
            .await?;
        run_sqlite_migrations(&db).await?;
        assert!(!db_get_column::<bool>(
            &db.query(DbStatement::new(flag)).await?[0],
            "support_a2a"
        )?);
        Ok(())
    }

    #[tokio::test]
    async fn execution_preview_history_is_not_replayed_or_renumbered() -> DbResult<()> {
        let db = before_switch().await?;
        for &(version, name, checksum) in &RETAINED[..4] {
            db.execute(DbStatement::with_params("INSERT INTO bcs_schema_migrations(version,name,dialect,checksum) VALUES (?,?,'sqlite',?)", vec![version.into(), name.into(), checksum.into()])).await?;
        }
        // A stopped preview can still contain dev's retired tables. Its 048
        // ledger row is not proof the retirement has happened.
        db.execute(DbStatement::new("CREATE TABLE bcs_friendships (id INTEGER)")).await?;
        let before = applied_sqlite_migration(&db, 48).await?.unwrap();
        assert!(check_sqlite_migrations(&db).await?.pending_versions.iter().any(|p| p.version == 48));
        run_sqlite_migrations(&db).await?;
        assert!(!dev_slot_pending(&db, 48).await?);
        assert!(!dev_slot_pending(&db, 49).await?);
        assert_eq!(applied_sqlite_migration(&db, 49).await?.unwrap().checksum, RETAINED[1].2);
        assert_eq!(applied_sqlite_migration(&db, 48).await?.unwrap().checksum, before.checksum);
        assert!(check_sqlite_migrations(&db).await?.pending_versions.is_empty());
        let row = db
            .query(DbStatement::new(
                "SELECT support_a2a FROM bcs_groups WHERE group_id='old'",
            ))
            .await?;
        assert!(!db_get_column::<bool>(&row[0], "support_a2a")?);
        assert_eq!(manual_backfill(&db).await?, 1);
        assert!(
            db.query(DbStatement::new(
                "SELECT name FROM sqlite_master WHERE name GLOB 'bcs_fsm_*'"
            ))
            .await?
            .is_empty()
        );
        Ok(())
    }

    #[tokio::test]
    async fn inline_backfill_053_is_recognized_but_never_replayed_or_rewritten() -> DbResult<()> {
        let db = before_switch().await?;
        db.execute(DbStatement::new(GROUP_SUPPORT_SQL)).await?;
        // Model a database that ran 053 before this change and where the admin closed 'old'.
        db.execute(DbStatement::new("INSERT INTO bcs_schema_migrations(version,name,dialect,checksum) VALUES (53,'group_support_a2a','sqlite','694f6f20bc69ab257bc4e52335d8c06e9ec6374bc5430752b1b7830dfa262525')")).await?;
        let history = "SELECT * FROM bcs_schema_migrations WHERE version=53";
        let recorded = db.query(DbStatement::new(history)).await?;
        run_sqlite_migrations(&db).await?;
        assert_eq!(db.query(DbStatement::new(history)).await?, recorded);
        assert_eq!(manual_backfill(&db).await?, 0);
        let enabled = db.query(DbStatement::new("SELECT group_id FROM bcs_groups WHERE support_a2a=1")).await?;
        assert!(enabled.is_empty());
        db.execute(DbStatement::new("UPDATE bcs_schema_migrations SET checksum='unknown' WHERE version=53")).await?;
        assert!(check_sqlite_migrations(&db).await.is_err());
        Ok(())
    }

    #[tokio::test]
    async fn completed_preview_keeps_disabled_public_rows_and_its_history() -> DbResult<()> {
        let db = before_switch().await?;
        db.execute(DbStatement::new(
            "ALTER TABLE bcs_groups ADD COLUMN support_a2a BOOLEAN NOT NULL DEFAULT FALSE",
        ))
        .await?;
        for &(v, name, sum) in RETAINED {
            db.execute(DbStatement::with_params("INSERT INTO bcs_schema_migrations(version,name,dialect,checksum) VALUES (?,?,'sqlite',?)", vec![v.into(),name.into(),sum.into()])).await?;
        }
        let history = "SELECT * FROM bcs_schema_migrations WHERE version < 53 ORDER BY version";
        let before = db.query(DbStatement::new(history)).await?;
        run_sqlite_migrations(&db).await?;
        assert_eq!(db.query(DbStatement::new(history)).await?, before);
        assert_eq!(manual_backfill(&db).await?, 0);
        let row = db
            .query(DbStatement::new(
                "SELECT support_a2a FROM bcs_groups WHERE group_id='old'",
            ))
            .await?;
        assert!(!db_get_column::<bool>(&row[0], "support_a2a")?);
        Ok(())
    }
}

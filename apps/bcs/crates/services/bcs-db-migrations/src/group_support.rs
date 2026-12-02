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

async fn retained_switch_initialized(db: &dyn DbPlugin) -> DbResult<bool> {
    let mut initialized = false;
    for &(version, name, checksum) in RETAINED {
        if let Some(old) = applied_sqlite_migration(db, version).await? {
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
        for sql in bcs_db_api::split_sql_statements(GROUP_SUPPORT_SQL) {
            steps.push(DbTransactionStep::Execute(DbStatement::new(sql)));
        }
    }
    steps.push(DbTransactionStep::Execute(record));
    db.transaction(steps).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_db_local::LocalSqliteDbPlugin;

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
    async fn backfills_only_once_and_creates_no_execution_or_publisher_tables() -> DbResult<()> {
        let db = before_switch().await?;
        let tables = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name";
        let before = db.query(DbStatement::new(tables)).await?;
        run_sqlite_migrations(&db).await?;
        assert_eq!(before, db.query(DbStatement::new(tables)).await?);
        let flag = "SELECT support_a2a FROM bcs_groups WHERE group_id='old'";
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
        run_sqlite_migrations(&db).await?;
        let row = db
            .query(DbStatement::new(
                "SELECT support_a2a FROM bcs_groups WHERE group_id='old'",
            ))
            .await?;
        assert!(db_get_column::<bool>(&row[0], "support_a2a")?);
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
        let row = db
            .query(DbStatement::new(
                "SELECT support_a2a FROM bcs_groups WHERE group_id='old'",
            ))
            .await?;
        assert!(!db_get_column::<bool>(&row[0], "support_a2a")?);
        Ok(())
    }
}

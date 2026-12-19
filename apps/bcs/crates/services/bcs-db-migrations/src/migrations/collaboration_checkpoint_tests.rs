use super::*;
use bcs_db_api::db_get_column_opt;
use bcs_db_local::LocalSqliteDbPlugin;

#[tokio::test]
async fn progress_version_upgrade_preserves_existing_terminal_checkpoints() -> DbResult<()> {
    let db = LocalSqliteDbPlugin::new()?;
    run_sqlite_bootstrap_tables(&db).await?;
    for migration in SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .filter(|migration| migration.version <= 48)
    {
        apply_sqlite_migration(&db, migration).await?;
    }
    run_sqlite_bootstrap_indexes(&db).await?;
    let query = "SELECT progress_json, status, deadline_ms, lease_owner, lease_token, lease_until_ms FROM bcs_collaboration_delivery_checkpoints WHERE env = 'test' AND operation_key = 'legacy-im'";
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_collaboration_delivery_checkpoints \
         (env, operation_key, aggregate_kind, aggregate_id, operation_kind, payload_json, progress_json, status, created_at_ms, deadline_ms, lease_owner, lease_token, lease_until_ms) \
         VALUES (?, ?, 'state_machine_run', 'legacy-run', 'im_terminal', ?, ?, 'pending', ?, ?, ?, ?, ?)",
        vec![
            DbValue::from("test"),
            DbValue::from("legacy-im"),
            DbValue::from("{\"legacy\":true}"),
            DbValue::from("{\"cleanup_completed\":false,\"deliveries\":[]}"),
            DbValue::from(100_i64),
            DbValue::from(1_000_i64),
            DbValue::from("legacy-owner"),
            DbValue::from(7_i64),
            DbValue::from(900_i64),
        ],
    ))
    .await?;
    let before = db.query(DbStatement::new(query)).await?.remove(0);

    run_sqlite_migrations(&db).await?;
    run_sqlite_migrations(&db).await?;

    let after = db.query(DbStatement::new(query)).await?.remove(0);
    assert_eq!(
        db_get_column::<String>(&after, "progress_json")?,
        db_get_column::<String>(&before, "progress_json")?
    );
    assert_eq!(
        db_get_column::<String>(&after, "status")?,
        db_get_column::<String>(&before, "status")?
    );
    assert_eq!(
        db_get_column::<i64>(&after, "deadline_ms")?,
        db_get_column::<i64>(&before, "deadline_ms")?
    );
    assert_eq!(
        db_get_column_opt::<String>(&after, "lease_owner")?,
        db_get_column_opt::<String>(&before, "lease_owner")?
    );
    assert_eq!(
        db_get_column::<i64>(&after, "lease_token")?,
        db_get_column::<i64>(&before, "lease_token")?
    );
    assert_eq!(
        db_get_column_opt::<i64>(&after, "lease_until_ms")?,
        db_get_column_opt::<i64>(&before, "lease_until_ms")?
    );
    let version = db
        .query(DbStatement::new(
            "SELECT progress_version FROM bcs_collaboration_delivery_checkpoints WHERE env = 'test' AND operation_key = 'legacy-im'",
        ))
        .await?;
    assert_eq!(db_get_column::<i64>(&version[0], "progress_version")?, 0);
    assert_eq!(current_sqlite_version(&db, true).await?, Some(sqlite_target_version()));
    Ok(())
}

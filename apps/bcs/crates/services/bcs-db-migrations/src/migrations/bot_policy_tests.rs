use super::*;

const BOT_POLICY_PROFILE_VERSION: i64 = 51;

fn profile_insert(name: &str, default: i64) -> DbStatement {
    DbStatement::with_params(
        "INSERT INTO permission_profiles(bot_id,env,name,rules_template,digest,is_default,created_by) VALUES('b','dev',?,'{}','d',?,'test')",
        vec![name.into(), default.into()],
    )
}

async fn profile_index_columns(db: &dyn DbPlugin) -> DbResult<Vec<String>> {
    let rows = db
        .query(DbStatement::new(
            "PRAGMA index_info(uk_profile_bot_env_default)",
        ))
        .await?;
    rows.iter()
        .map(|row| db_get_column(row, "name"))
        .collect()
}

async fn has_version(db: &dyn DbPlugin, version: i64) -> DbResult<bool> {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT version FROM bcs_schema_migrations WHERE version = ?",
            vec![DbValue::from(version)],
        ))
        .await?;
    Ok(!rows.is_empty())
}

async fn history_through(db: &dyn DbPlugin, version: i64) -> DbResult<Vec<bcs_db_api::DbRow>> {
    db.query(DbStatement::with_params(
        "SELECT version, name, dialect, checksum FROM bcs_schema_migrations WHERE version <= ? ORDER BY version",
        vec![DbValue::from(version)],
    ))
    .await
}

#[tokio::test]
async fn upgrade_preserves_profiles_and_allows_distinct_names() -> DbResult<()> {
    let db = bcs_db_local::LocalSqliteDbPlugin::new()?;
    run_sqlite_bootstrap_tables(&db).await?;
    for m in SQLITE_VERSIONED_MIGRATIONS.iter().filter(|m| m.version <= 50) {
        apply_sqlite_migration(&db, m).await?;
    }
    run_sqlite_bootstrap_indexes(&db).await?;
    db.execute(profile_insert("default", 1)).await?;
    db.execute(profile_insert("reader", 0)).await?;
    assert!(db.execute(profile_insert("writer", 0)).await.is_err());
    run_sqlite_migrations(&db).await?;
    db.execute(profile_insert("bot_policy", 0)).await?;
    db.execute(profile_insert("writer", 0)).await?;
    run_sqlite_migrations(&db).await?;
    for (name, flag) in [("default", 0), ("reader", 1), ("writer", 0), ("bot_policy", 0)] {
        assert!(db.execute(profile_insert(name, flag)).await.unwrap_err().is_duplicate_key());
    }
    Ok(())
}

#[tokio::test]
async fn fresh_database_keys_profiles_by_bot_env_name_and_status() -> DbResult<()> {
    let db = bcs_db_local::LocalSqliteDbPlugin::new()?;
    run_sqlite_migrations(&db).await?;

    assert_eq!(profile_index_columns(&db).await?, ["bot_id", "env", "name", "status"]);

    db.execute(profile_insert("default", 1)).await?;
    // No CHECK on is_default: it is not part of the key.
    db.execute(profile_insert("other", 1)).await?;
    let deleted = || DbStatement::new(
        "INSERT INTO permission_profiles(bot_id,env,name,status,rules_template,digest,is_default,created_by) \
         VALUES('b','dev','default','deleted','{}','d',1,'test')",
    );
    db.execute(deleted()).await?;
    assert!(db.execute(deleted()).await.unwrap_err().is_duplicate_key());
    assert!(has_version(&db, BOT_POLICY_PROFILE_VERSION).await?);
    Ok(())
}

#[tokio::test]
async fn duplicate_legacy_names_roll_back_the_swap_without_dropping_rows() -> DbResult<()> {
    let db = bcs_db_local::LocalSqliteDbPlugin::new()?;
    run_sqlite_bootstrap_tables(&db).await?;
    for m in SQLITE_VERSIONED_MIGRATIONS.iter().filter(|m| m.version < BOT_POLICY_PROFILE_VERSION) {
        apply_sqlite_migration(&db, m).await?;
    }
    run_sqlite_bootstrap_indexes(&db).await?;
    // The old key allows the same name with two different flags.
    db.execute(profile_insert("default", 1)).await?;
    db.execute(profile_insert("default", 0)).await?;
    let snapshot = || DbStatement::new("SELECT * FROM permission_profiles ORDER BY id");
    let before = db.query(snapshot()).await?;
    assert!(run_sqlite_migrations(&db).await.is_err());
    assert_eq!(db.query(snapshot()).await?, before);
    assert_eq!(profile_index_columns(&db).await?, ["bot_id", "env", "is_default"]);
    assert!(!has_version(&db, BOT_POLICY_PROFILE_VERSION).await?);
    Ok(())
}

#[tokio::test]
async fn reserved_bot_policy_name_refuses_the_migration_and_keeps_the_old_shape() -> DbResult<()> {
    let db = bcs_db_local::LocalSqliteDbPlugin::new()?;
    run_sqlite_bootstrap_tables(&db).await?;
    for migration in SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .filter(|migration| migration.version <= 49)
    {
        apply_sqlite_migration(&db, migration).await?;
    }
    // The old index admits one default plus one non-default row, including a
    // profile already named `bot_policy`.
    db.execute(profile_insert("default", 1)).await?;
    db.execute(profile_insert("bot_policy", 0)).await?;
    let before_history = history_through(&db, 49).await?;

    assert!(
        run_sqlite_migrations(&db).await.is_err(),
        "a pre-existing bot_policy profile must refuse migration 051"
    );
    assert!(!has_version(&db, BOT_POLICY_PROFILE_VERSION).await?);
    assert_eq!(
        profile_index_columns(&db).await?,
        ["bot_id", "env", "is_default"],
        "the failed transaction must leave the old index in place"
    );
    assert_eq!(
        db.query(DbStatement::new("SELECT id FROM permission_profiles"))
            .await?
            .len(),
        2
    );
    assert_eq!(history_through(&db, 49).await?, before_history);

    // Resolving the reserved name lets a retry converge.
    db.execute(DbStatement::new(
        "DELETE FROM permission_profiles WHERE name = 'bot_policy'",
    ))
    .await?;
    run_sqlite_migrations(&db).await?;
    assert!(has_version(&db, BOT_POLICY_PROFILE_VERSION).await?);
    assert_eq!(profile_index_columns(&db).await?, ["bot_id", "env", "name", "status"]);
    Ok(())
}

#[tokio::test]
async fn profile_name_migration_is_idempotent_and_preserves_history() -> DbResult<()> {
    let db = bcs_db_local::LocalSqliteDbPlugin::new()?;
    run_sqlite_bootstrap_tables(&db).await?;
    for migration in SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .filter(|migration| migration.version <= 49)
    {
        apply_sqlite_migration(&db, migration).await?;
    }
    let before_history = history_through(&db, 49).await?;

    run_sqlite_migrations(&db).await?;
    let first = history_through(&db, 49).await?;
    assert_eq!(first, before_history, "versions <= 49 stay byte-identical");
    let migration = SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .find(|migration| migration.version == BOT_POLICY_PROFILE_VERSION)
        .expect("version 51 registered");
    assert_eq!(migration.name, "bot_policy_profile");
    let applied = applied_sqlite_migration(&db, BOT_POLICY_PROFILE_VERSION)
        .await?
        .expect("version 51 recorded");
    validate_applied_sqlite_migration(migration, &applied)?;
    let recorded_checksum = applied.checksum.clone();

    run_sqlite_migrations(&db).await?;
    assert_eq!(history_through(&db, 49).await?, before_history);
    assert_eq!(
        applied_sqlite_migration(&db, BOT_POLICY_PROFILE_VERSION)
            .await?
            .expect("version 51 remains recorded")
            .checksum,
        recorded_checksum
    );
    assert_eq!(profile_index_columns(&db).await?, ["bot_id", "env", "name", "status"]);
    Ok(())
}

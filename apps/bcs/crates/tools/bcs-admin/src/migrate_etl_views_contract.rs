//! MySQL-only retirement of persistent views left by the retired one-off ETL.

use super::*;
use bcs_db_api::DbSqlFlavor;

const VIEWS: [&str; 3] = [
    "v_ac_bot_map",
    "v_ac_bot_friend_latest",
    "v_bcs_friend_requests_latest",
];

#[test]
fn mysql_etl_view_cleanup_is_a_separate_idempotent_tail() -> Result<()> {
    let migrations = load_selected_migrations(&chain_args())?;
    let cleanup = migrations.iter().find(|migration| migration.number == 51)
        .context("MySQL 051 must clean up retired ETL views without rewriting 050")?;
    assert_eq!(cleanup.name, "retire_legacy_friendship_etl_views");
    let expected = VIEWS.iter().map(|name| format!("DROP VIEW IF EXISTS `{name}`"))
        .collect::<Vec<_>>();
    assert_eq!(split_sql_statements(&cleanup.sql), expected);
    let retirement = migrations.iter().find(|migration| migration.number == 50).unwrap();
    assert_eq!(split_sql_statements(&retirement.sql), vec![
        "DROP TABLE IF EXISTS bcs_friendships",
        "DROP TABLE IF EXISTS bcs_friend_requests",
    ]);
    Ok(())
}

// Keep the actual retired-table dependency; System A's two valid view shapes
// are irrelevant to DROP VIEW semantics and need no copied source schema.
pub async fn seed_views(db: &dyn DbPlugin) -> Result<()> {
    for sql in [
        "CREATE VIEW v_ac_bot_map AS SELECT bot_id FROM permission_profiles",
        "CREATE VIEW v_ac_bot_friend_latest AS SELECT request_id FROM permission_requests",
        "CREATE VIEW v_bcs_friend_requests_latest AS SELECT request_id FROM bcs_friend_requests",
        "CREATE VIEW unrelated_backup_view AS SELECT bot_id FROM permission_profiles",
    ] { db.execute(DbStatement::new(sql)).await?; }
    Ok(())
}

pub async fn verify_no_etl_views(db: &dyn DbPlugin, flavor: DbSqlFlavor) -> Result<()> {
    let names = match flavor {
        DbSqlFlavor::Mysql => chain_table_names(db).await?,
        DbSqlFlavor::Sqlite => db.query(DbStatement::new("SELECT name FROM sqlite_master WHERE type='view'"))
            .await?.iter().map(|row| db_get_column::<String>(row, "name")).collect::<bcs_db_api::DbResult<Vec<_>>>()?,
    };
    for name in VIEWS {
        anyhow::ensure!(!names.iter().any(|actual| actual == name), "retired ETL view {name} remains");
    }
    Ok(())
}

async fn retained_rows(db: &dyn DbPlugin, before_mysql_054: bool) -> Result<Vec<Vec<bcs_db_api::DbRow>>> {
    let mut rows = Vec::new();
    for table in ["edge_grants", "permission_profiles", "permission_requests", "bcs_actor_relations", "unrelated_backup_view"] {
        // The MySQL tail also applies 054. All retained profiles must have
        // slot zero. Compare every original column AND the new generated value.
        let projection = if before_mysql_054 && table == "permission_profiles" {
            "*, 0 AS bot_policy_slot"
        } else {
            "*"
        };
        rows.push(db.query(DbStatement::new(format!("SELECT {projection} FROM `{table}` ORDER BY 1"))).await?);
    }
    Ok(rows)
}

async fn interrupt_cleanup(db: &dyn DbPlugin, flavor: DbSqlFlavor) -> Result<Vec<Vec<bcs_db_api::DbRow>>> {
    assert!(db.query(DbStatement::new("SELECT * FROM v_bcs_friend_requests_latest")).await.is_err());
    for view in ["v_ac_bot_map", "v_ac_bot_friend_latest"] {
        db.query(DbStatement::new(format!("SELECT * FROM `{view}`"))).await?;
    }
    let retained = retained_rows(db, flavor == DbSqlFlavor::Mysql).await?;
    db.execute(DbStatement::new(cleanup_sql()[0].clone())).await?;
    Ok(retained)
}

fn cleanup_sql() -> Vec<String> {
    split_sql_statements(include_str!("../../../../migrations/mysql/051_retire_legacy_friendship_etl_views.sql"))
}

async fn verify_replay(db: &dyn DbPlugin, retained: Vec<Vec<bcs_db_api::DbRow>>) -> Result<()> {
    for _ in 0..2 {
        for sql in cleanup_sql() { db.execute(DbStatement::new(sql)).await?; }
        for name in VIEWS {
            assert!(db.query(DbStatement::new(format!("SELECT * FROM `{name}`"))).await.is_err());
        }
        assert_eq!(retained_rows(db, false).await?, retained);
    }
    db.execute(DbStatement::new("DROP VIEW unrelated_backup_view")).await?;
    Ok(())
}

async fn history(db: &dyn DbPlugin) -> Result<Vec<bcs_db_api::DbRow>> {
    Ok(db.query(DbStatement::new("SELECT version,name,dialect,checksum,applied_at FROM bcs_schema_migrations ORDER BY version")).await?)
}

pub async fn verify_cleanup(
    db: &dyn DbPlugin, flavor: DbSqlFlavor, appended_records: usize,
    apply: impl Future<Output = Result<()>>,
) -> Result<()> {
    let before = history(db).await?;
    let retained = interrupt_cleanup(db, flavor).await?;
    assert_eq!(history(db).await?, before, "an interrupted DROP must not record success");
    apply.await?;
    verify_no_etl_views(db, flavor).await?;
    let applied = history(db).await?;
    assert_eq!(&applied[..before.len()], &before);
    assert_eq!(applied.len(), before.len() + appended_records);
    verify_replay(db, retained).await?;
    assert_eq!(history(db).await?, applied);
    Ok(())
}

#[tokio::test]
async fn etl_view_cleanup_contract_runs_in_the_ordinary_sqlite_suite() -> Result<()> {
    let db = LocalSqliteDbPlugin::new()?;
    migration_chain_migrations::run_sqlite_migrations(&db).await?;
    db.execute(DbStatement::new("INSERT INTO bcs_actor_relations (from_id,to_id,env,kinds) VALUES ('a','b','etl',2)")).await?;
    db.execute(DbStatement::new("CREATE TABLE bcs_friend_requests (request_id TEXT)")).await?;
    seed_views(&db).await?;
    db.execute(DbStatement::new("DROP TABLE bcs_friend_requests")).await?;
    verify_cleanup(&db, DbSqlFlavor::Sqlite, 0, async {
        for sql in cleanup_sql() { db.execute(DbStatement::new(sql)).await?; }
        Ok(())
    }).await
}

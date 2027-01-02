use bcs_db_api::{DbError, DbPlugin, DbResult, DbStatement, DbTransactionStep};
use bcs_db_local::LocalSqliteDbPlugin;

#[tokio::test]
async fn early_success_propagates_commit_failure_and_rolls_back() -> DbResult<()> {
    let db = LocalSqliteDbPlugin::new()?;
    db.execute(DbStatement::new("PRAGMA foreign_keys = ON")).await?;
    db.execute(DbStatement::new("CREATE TABLE parent (id INTEGER PRIMARY KEY)")).await?;
    db.execute(DbStatement::new(
        "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)",
    )).await?;
    let result = db.transaction(vec![
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO child VALUES (1)")),
        DbTransactionStep::Execute(DbStatement::new(
            "UPDATE parent SET id = id + 1 WHERE id = 99",
        ).with_transaction_stop_on_no_rows()),
    ]).await;
    assert!(matches!(result, Err(DbError::Backend(message)) if message.starts_with("commit sqlite transaction:")),
        "the deferred foreign key fails at commit, not at INSERT");
    assert!(db.query(DbStatement::new("SELECT parent_id FROM child")).await?.is_empty());
    Ok(())
}


#[tokio::test]
async fn second_row_u64_decode_failure_rolls_back_prior_writes() -> DbResult<()> {
    let db = LocalSqliteDbPlugin::new()?;
    db.execute(DbStatement::new("CREATE TABLE decode_ids (id TEXT)")).await?;
    db.execute(DbStatement::new("INSERT INTO decode_ids VALUES ('1'), ('not-an-id')")).await?;
    db.execute(DbStatement::new("CREATE TABLE audit (event TEXT)")).await?;
    let result = db.transaction(vec![
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO audit VALUES ('before-read')")),
        DbTransactionStep::Query(DbStatement::new("SELECT id FROM decode_ids ORDER BY rowid")
            .with_transaction_u64_columns(["id"])),
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO audit VALUES ('after-read')")),
    ]).await;
    assert!(matches!(result, Err(DbError::Conversion(_))), "unexpected decode result: {result:?}");
    assert!(db.query(DbStatement::new("SELECT event FROM audit")).await?.is_empty());
    Ok(())
}

#[tokio::test]
async fn query_required_zero_rows_rolls_back_earlier_writes_and_never_reaches_commit() -> DbResult<()> {
    // CR fix (1205 rework, blocker): locking reads whose contract needs the
    // row to exist (SELECT ... LOCK IN SHARE MODE on the scope epoch) must
    // fail closed instead of silently skipping the lock.
    let db = LocalSqliteDbPlugin::new()?;
    db.execute(DbStatement::new("CREATE TABLE guard_rows (id TEXT PRIMARY KEY)")).await?;
    db.execute(DbStatement::new("CREATE TABLE audit (event TEXT)")).await?;
    let result = db.transaction(vec![
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO audit VALUES ('before-lock')")),
        DbTransactionStep::QueryRequired {
            statement: DbStatement::new("SELECT id FROM guard_rows"),
            min_rows: 1,
        },
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO audit VALUES ('after-lock')")),
    ]).await;
    match result {
        Err(DbError::QueryRowsMissing { min_rows, actual, sql }) => {
            assert_eq!((min_rows, actual), (1, 0));
            assert!(sql.contains("guard_rows"), "the error names the locking SQL: {sql}");
        }
        other => panic!("unexpected result: {other:?}"),
    }
    assert!(db.query(DbStatement::new("SELECT event FROM audit")).await?.is_empty(),
        "the earlier write must be rolled back, commit is never reached");

    // With the row present the same transaction commits and keeps going.
    db.execute(DbStatement::new("INSERT INTO guard_rows VALUES ('scope')")).await?;
    db.transaction(vec![
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO audit VALUES ('before-lock')")),
        DbTransactionStep::QueryRequired {
            statement: DbStatement::new("SELECT id FROM guard_rows"),
            min_rows: 1,
        },
        DbTransactionStep::Execute(DbStatement::new("INSERT INTO audit VALUES ('after-lock')")),
    ]).await?;
    let events = db.query(DbStatement::new("SELECT event FROM audit")).await?;
    assert_eq!(events.len(), 2);
    Ok(())
}

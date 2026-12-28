//! Real BEGIN-busy regression for the lock-wait rollback-confirmed marker.
//!
//! SQLite's `BEGIN` is an ordinary statement: a second connection holding the
//! database write lock makes the plugin's `BEGIN IMMEDIATE` fail with
//! `database is locked` — the transaction never started, which is the
//! replay-safe not-started case for lock-wait retries. This exercises the
//! REAL plugin path that mints `DbError::LockWaitTimeoutRolledBack`, not a
//! mock: classification, the trusted `begin sqlite transaction: ` prefix and
//! the marker mint happen inside `LocalSqliteDbPlugin` itself.

use bcs_db_api::{DbPlugin, DbStatement, DbTransactionStep};
use bcs_db_local::LocalSqliteDbPlugin;

#[tokio::test]
async fn busy_begin_is_classified_replay_safe_by_the_real_plugin() {
    let dir = tempfile::tempdir().expect("temp dir");
    let file = dir.path().join("begin_busy_regression.db");
    let plugin = LocalSqliteDbPlugin::new_file(&file).expect("file sqlite plugin");
    plugin
        .execute(DbStatement::new(
            "CREATE TABLE begin_busy_probe (id INTEGER PRIMARY KEY, body TEXT)",
        ))
        .await
        .expect("create probe table");

    // The "second connection" of the reviewer's scenario, at SQLite's only
    // available granularity: hold the database write lock with an open
    // BEGIN IMMEDIATE transaction.
    let holder = rusqlite::Connection::open(&file).expect("holder connection");
    holder
        .execute_batch("BEGIN IMMEDIATE;")
        .expect("holder begins");
    holder
        .execute("INSERT INTO begin_busy_probe (id, body) VALUES (1, 'holder')", [])
        .expect("holder writes inside its transaction");

    let result = plugin
        .transaction(vec![DbTransactionStep::Execute(DbStatement::with_params(
            "INSERT INTO begin_busy_probe (id, body) VALUES (2, 'ours')",
            vec![],
        ))])
        .await;

    let error = result.expect_err("a held write lock must fail the BEGIN");
    assert!(
        error.is_lock_wait_timeout(),
        "the real begin-busy error must classify as a lock wait: {error}"
    );
    assert!(
        error.is_lock_wait_timeout_rollback_confirmed(),
        "the plugin must mark its not-started BEGIN as rollback-confirmed: {error}"
    );

    // Release the hold after the first failed begin, mirroring the
    // reviewer's released-lock case: the same transaction now commits.
    holder
        .execute_batch("ROLLBACK;")
        .expect("holder rolls back");
    drop(holder);

    plugin
        .transaction(vec![DbTransactionStep::Execute(DbStatement::with_params(
            "INSERT INTO begin_busy_probe (id, body) VALUES (2, 'ours')",
            vec![],
        ))])
        .await
        .expect("the transaction commits after the lock is released");

    let rows = plugin
        .query(DbStatement::new(
            "SELECT COUNT(*) AS c FROM begin_busy_probe WHERE body = 'ours'",
        ))
        .await
        .expect("probe count");
    assert_eq!(
        rows[0].get_i64("c").expect("count column"),
        Some(1),
        "exactly one row lands after the released lock"
    );
}

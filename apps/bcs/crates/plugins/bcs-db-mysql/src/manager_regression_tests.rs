use super::*;

#[test]
fn coverage_mysql_placeholder_scanner_preserves_quoted_and_commented_question_marks() {
    let sql = r#"SELECT ?, 'it''s ?; \'quoted', "a""?\\b", `a``?`, -- ?
        ? # ?
        /* ? */ , ?"#;
    let expected = r#"SELECT 7, 'it''s ?; \'quoted', "a""?\\b", `a``?`, -- ?
        NULL # ?
        /* ? */ , 'last'"#;
    assert_eq!(render_sql(sql, &[Value::Int(7), Value::NULL, Value::from("last")]).unwrap(), expected);
    assert!(matches!(render_sql("SELECT ?, ?", &[Value::Int(1)]), Err(DbError::InvalidInput(_))));
    assert!(matches!(render_sql("SELECT '?'", &[Value::Int(1)]), Err(DbError::InvalidInput(_))));
    assert_eq!(render_sql("SELECT '?'", &[]).unwrap(), "SELECT '?'");
}

#[path = "../../../test-support/legacy_log_capture.rs"]
mod legacy;

#[test]
fn coverage_mysql_diagnostic_levels_use_exact_latency_boundaries() {
    legacy::isolated(|| {
        for duration in [100, 101, 1000, 1001] { log_sql_ok("fixture", "query", "SELECT 1", duration, 1, 0); }
        log_sql_error("fixture", "execute", "invalid SQL", 1, "syntax error");
        log_tx_ok("fixture", 200, 2); log_tx_ok("fixture", 201, 3);
        let rows = legacy::rows("bcs_db_mysql::manager");
        assert_eq!(rows.len(), 7);
        assert_eq!(rows.iter().map(|r| r.level).collect::<Vec<_>>(), [
            tracing::log::Level::Info, tracing::log::Level::Warn, tracing::log::Level::Warn,
            tracing::log::Level::Error, tracing::log::Level::Error, tracing::log::Level::Info, tracing::log::Level::Warn,
        ]);
        for row in &rows { row.assert_field("db", "fixture"); }
        rows[4].assert_field("error", "syntax error");
        rows[5].assert_field("statements", "2"); rows[6].assert_field("statements", "3");
    });
}

#[tokio::test]
async fn coverage_mysql_disabled_and_missing_datasources_fail_before_running_sql() {
    let mut manager = MysqlDbManager { pools: Arc::new(HashMap::new()),
        statement_executors: Arc::new(HashMap::new()), config: MysqlDbConfig::new(), enabled: false };
    let error = manager.query("absent", "SELECT 1").await.unwrap_err();
    assert!(error.to_string().contains("disabled"));
    assert!(manager.execute("absent", "SELECT 1").await.is_err());
    assert!(manager.query_with("absent", "SELECT ?", vec![Value::Int(1)]).await.is_err());
    assert!(manager.execute_with("absent", "SELECT ?", vec![Value::Int(1)]).await.is_err());
    assert!(manager.with_transaction::<_, ()>("absent", |_| Box::pin(async { panic!("disabled datasource cannot execute work") })).await.is_err());
    manager.enabled = true;
    assert!(manager.query("absent", "SELECT 1").await.unwrap_err().to_string().contains("not found"));
    assert!(manager.statement_executor("absent").err().unwrap().to_string().contains("not found"));
    assert!(!manager.has_database("absent"));
    assert!(manager.database_names().is_empty());
    manager.close().await;
}

/// `ServerError` is the shape mysql_async 0.34 surfaces through `Error::Server`
/// (CR verification: the `pub` fields stay public on this version).
fn server_error(code: u16, message: &str, state: &str) -> mysql_async::Error {
    mysql_async::Error::Server(mysql_async::ServerError {
        code,
        message: message.to_string(),
        state: state.to_string(),
    })
}

#[test]
fn coverage_mysql_statement_error_classifies_1205_and_1213_structurally() {
    // 1205 lock wait timeout and 1213 deadlock victim both become the
    // retryable `DbError::LockWaitTimeout` variant at the plugin boundary,
    // classified by server error code (not message text), so the shared
    // retry predicate and the rollback-fail fail-closed guard both see one
    // structural variant regardless of the statement protocol.
    assert!(matches!(
        mysql_statement_error("mysql transaction execute failed", &server_error(1205, "Lock wait timeout exceeded", "HY000")),
        DbError::LockWaitTimeout(_)
    ));
    assert!(matches!(
        mysql_statement_error("mysql transaction execute failed", &server_error(1213, "Deadlock found when trying to get lock", "40001")),
        DbError::LockWaitTimeout(_)
    ));
    // Any other server error stays a plain Backend, so it is never replayed.
    assert!(matches!(
        mysql_statement_error("mysql transaction execute failed", &server_error(1062, "Duplicate entry", "23000")),
        DbError::Backend(_)
    ));
    // Driver errors that are not `Error::Server` are never retryable here.
    let other_err: mysql_async::Error =
        mysql_async::Error::Other(Box::new(std::io::Error::other("connection reset")));
    assert!(matches!(
        mysql_statement_error("mysql transaction execute failed", &other_err),
        DbError::Backend(_)
    ));
}

#[test]
fn coverage_mysql_rollback_failure_outcome_is_never_retryable_and_preserves_non_retryables() {
    // When a transaction also fails to roll back, the end state is unknown and
    // the surfaced error must never be classified as a retryable lock wait,
    // regardless of how the original statement error was shaped. The raw
    // 1205/1213 wording from either the original error or the rollback error
    // is NOT embedded into the surfaced message, so an embedded code cannot
    // flip it back to retryable. This pins the fail-closed invariant for both
    // the bundled plugin's structured `LockWaitTimeout` and a foreign access
    // layer's text-shaped lock conflict that previously passed through the
    // `other` arm unchanged.
    assert!(!DbError::Backend(ROLLBACK_FAILURE_OUTCOME_MSG.to_string()).is_lock_wait_timeout());
    assert!(!DbError::Backend(ROLLBACK_FAILURE_OUTCOME_MSG.to_string()).is_duplicate_key());

    // Structured statement-phase lock conflict → stable, non-retryable Backend.
    let outcome = rollback_failure_outcome(DbError::LockWaitTimeout(
        "ERROR 1205 (HY000): Lock wait timeout exceeded".to_string(),
    ));
    assert!(!outcome.is_lock_wait_timeout());
    assert!(matches!(
        &outcome,
        DbError::Backend(msg) if msg == ROLLBACK_FAILURE_OUTCOME_MSG
    ));

    // A foreign access layer's text-shaped lock conflict that reached the
    // rollback-also-failed arm (the previously-open `other` pass-through) is
    // degraded identically rather than replayed.
    let foreign_lock_wait = DbError::Backend(
        "ERROR HY000 (1205): Lock wait timeout exceeded; try restarting transaction"
            .to_string(),
    );
    assert!(foreign_lock_wait.is_lock_wait_timeout());
    let degraded = rollback_failure_outcome(foreign_lock_wait);
    assert!(!degraded.is_lock_wait_timeout());
    assert!(matches!(
        &degraded,
        DbError::Backend(msg) if msg == ROLLBACK_FAILURE_OUTCOME_MSG
    ));

    // Non-retryable originals keep their variant so caller match arms still
    // see them, even when the transaction also failed to roll back.
    let condition = DbError::ConditionFailed { expected: 1, actual: 0 };
    assert!(matches!(
        rollback_failure_outcome(condition),
        DbError::ConditionFailed { expected: 1, actual: 0 }
    ));
    let missing = DbError::QueryRowsMissing {
        min_rows: 1,
        actual: 0,
        sql: "SELECT 1".to_string(),
    };
    assert!(matches!(
        rollback_failure_outcome(missing),
        DbError::QueryRowsMissing { .. }
    ));
    let backend = DbError::Backend("mysql io error: connection reset".to_string());
    assert!(matches!(
        rollback_failure_outcome(backend),
        DbError::Backend(msg) if msg == "mysql io error: connection reset"
    ));
}


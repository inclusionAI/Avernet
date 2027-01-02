#![cfg(test)]

use super::*;
use std::sync::Arc;

fn must<T>(result: DbResult<T>) -> T {
    match result {
        Ok(value) => value,
        Err(err) => panic!("expected Ok, got {}", err),
    }
}

#[test]
fn db_plugin_is_object_safe() {
    fn _assert<T: DbPlugin>() {}
    fn _assert_dyn(_: Arc<dyn DbPlugin>) {}
}

#[test]
fn db_row_typed_getters_are_predictable() {
    let row = DbRow::new(BTreeMap::from([
        ("name".to_string(), DbValue::from("alice")),
        ("count".to_string(), DbValue::from(3_i64)),
        ("big".to_string(), DbValue::from(i64::from(i32::MAX) + 1)),
        ("enabled".to_string(), DbValue::from(true)),
        ("payload".to_string(), DbValue::from(b"blob".to_vec())),
    ]));

    assert_eq!(must(row.get_string("name")), Some("alice".to_string()));
    assert_eq!(must(row.get_i64("count")), Some(3));
    assert_eq!(must(row.get_bool("enabled")), Some(true));
    assert_eq!(must(row.get_bytes("payload")), Some(b"blob".to_vec()));
    assert_eq!(must(row.get_string("missing")), None);
    assert_eq!(must(db_get_column::<String>(&row, "name")), "alice");
    assert_eq!(must(db_get_column_opt::<i64>(&row, "count")), Some(3));
    assert_eq!(must(db_get_column::<i32>(&row, "count")), 3);
    assert_eq!(must(db_get_column::<u64>(&row, "count")), 3);
    assert_eq!(must(db_get_column::<u32>(&row, "count")), 3);
    assert!(must(db_get_column::<bool>(&row, "enabled")));
    assert_eq!(must(db_get_column::<Vec<u8>>(&row, "payload")), b"blob");
    assert!(matches!(
        db_get_column::<i32>(&row, "big"),
        Err(DbError::Conversion(_))
    ));
}

#[test]
fn transaction_params_resolve_only_prior_query_results() {
    let statement = DbStatement::with_transaction_params(
        "INSERT INTO target (name, payload, marker) VALUES (?, ?, ?)",
        vec![
            DbTransactionParam::query_result(0, 0, "name"),
            DbTransactionParam::query_result(0, 0, "payload"),
            DbTransactionParam::value("literal"),
        ],
    );
    let completed = vec![DbTransactionStepResult::Rows(vec![DbRow::new(
        BTreeMap::from([
            ("name".to_string(), DbValue::from("alpha")),
            ("payload".to_string(), DbValue::from(b"bytes".to_vec())),
        ]),
    )])];

    assert_eq!(
        must(statement.resolve_transaction_params(&completed, 1)),
        vec![
            DbValue::from("alpha"),
            DbValue::from(b"bytes".to_vec()),
            DbValue::from("literal"),
        ]
    );
    assert!(matches!(
        statement.standalone_params(),
        Err(DbError::InvalidInput(_))
    ));
    assert!(matches!(
        statement.resolve_transaction_params(&completed, 0),
        Err(DbError::InvalidInput(_))
    ));
}

#[test]
fn transaction_id_validation_accepts_the_full_unsigned_range() {
    let check = |value| {
        let row = DbRow::new(BTreeMap::from([("id".to_string(), value)]));
        DbStatement::new("SELECT id").with_transaction_u64_columns(["id"])
            .validate_transaction_u64_columns(&[row])
    };
    for value in [DbValue::I64(0), DbValue::U64(i64::MAX as u64 + 1), DbValue::U64(u64::MAX)] {
        must(check(value));
    }
    for value in [DbValue::I64(-1), DbValue::Null, DbValue::from("1")] {
        assert!(matches!(check(value), Err(DbError::Conversion(_))));
    }
}

#[test]
fn transaction_params_default_only_an_absent_optional_query_row() {
    let statement = DbStatement::new("UPDATE target SET selected = ? WHERE id = ?")
        .bind_optional_query_result(0, 0, "id", 0_u64)
        .bind_optional_query_result(0, 1, "id", 0_u64);
    let completed = vec![DbTransactionStepResult::Rows(vec![DbRow::new(
        BTreeMap::from([("id".to_string(), DbValue::from(17_u64))]),
    )])];

    assert_eq!(
        must(statement.resolve_transaction_params(&completed, 1)),
        vec![DbValue::from(17_u64), DbValue::from(0_u64)]
    );
    let missing_column = [DbTransactionStepResult::Rows(vec![DbRow::empty()])];
    assert!(statement.resolve_transaction_params(&missing_column, 1).is_err());
    assert!(statement.resolve_transaction_params(&[], 1).is_err());
    assert!(statement.standalone_params().is_err());
}

#[test]
fn transaction_params_reject_execute_results() {
    let statement = DbStatement::with_transaction_params(
        "UPDATE target SET name = ?",
        vec![DbTransactionParam::query_result(0, 0, "name")],
    );
    let completed = vec![DbTransactionStepResult::Executed(DbExecuteResult {
        affected_rows: 1,
        last_insert_id: None,
    })];

    assert!(matches!(
        statement.resolve_transaction_params(&completed, 1),
        Err(DbError::InvalidInput(_))
    ));
}

#[test]
fn db_sql_flavor_now() {
    assert_eq!(DbSqlFlavor::Mysql.now(), "NOW()");
    assert_eq!(DbSqlFlavor::Sqlite.now(), "CURRENT_TIMESTAMP");
}

#[test]
fn db_sql_flavor_insert_or_ignore() {
    assert_eq!(DbSqlFlavor::Mysql.insert_or_ignore(), "INSERT IGNORE");
    assert_eq!(DbSqlFlavor::Sqlite.insert_or_ignore(), "INSERT OR IGNORE");
}

#[test]
fn db_sql_flavor_on_conflict_update_mysql() {
    let sql = DbSqlFlavor::Mysql.on_conflict_update(
        &["group_id", "env"],
        &["status", "driver_bot"],
        &[("gmt_modified", "NOW()")],
    );
    assert_eq!(
        sql,
        "ON DUPLICATE KEY UPDATE status=VALUES(status), driver_bot=VALUES(driver_bot), gmt_modified=NOW()"
    );
}

#[test]
fn db_sql_flavor_on_conflict_update_sqlite() {
    let sql = DbSqlFlavor::Sqlite.on_conflict_update(
        &["group_id", "env"],
        &["status", "driver_bot"],
        &[("gmt_modified", "CURRENT_TIMESTAMP")],
    );
    assert_eq!(
        sql,
        "ON CONFLICT(group_id, env) DO UPDATE SET status=excluded.status, driver_bot=excluded.driver_bot, gmt_modified=CURRENT_TIMESTAMP"
    );
}

#[test]
fn db_sql_flavor_on_conflict_nothing() {
    assert_eq!(
        DbSqlFlavor::Mysql.on_conflict_nothing(&["group_id", "env"]),
        "ON DUPLICATE KEY UPDATE group_id=group_id"
    );
    assert_eq!(
        DbSqlFlavor::Sqlite.on_conflict_nothing(&["group_id", "env"]),
        "ON CONFLICT(group_id, env) DO NOTHING"
    );
}

#[test]
fn db_sql_flavor_iif() {
    assert_eq!(DbSqlFlavor::Mysql.iif("a", "b", "c"), "IF(a, b, c)");
    assert_eq!(DbSqlFlavor::Sqlite.iif("a", "b", "c"), "IIF(a, b, c)");
}

#[test]
fn db_sql_flavor_unix_ts() {
    assert_eq!(DbSqlFlavor::Mysql.unix_ts("gmt_create"), "UNIX_TIMESTAMP(gmt_create)");
    assert_eq!(
        DbSqlFlavor::Sqlite.unix_ts("gmt_create"),
        "CAST(strftime('%s',gmt_create) AS INTEGER)"
    );
}

#[test]
fn db_sql_flavor_from_unix_param() {
    assert_eq!(DbSqlFlavor::Mysql.from_unix_param(), "FROM_UNIXTIME(?)");
    assert_eq!(DbSqlFlavor::Sqlite.from_unix_param(), "datetime(?,'unixepoch')");
}

#[test]
fn db_sql_flavor_set_modified_now() {
    assert_eq!(DbSqlFlavor::Mysql.set_modified_now(), "gmt_modified = NOW()");
    assert_eq!(DbSqlFlavor::Sqlite.set_modified_now(), "gmt_modified = CURRENT_TIMESTAMP");
}

#[test]
fn db_error_is_duplicate_key_mysql() {
    let err = DbError::Backend("Error 1062: Duplicate entry".to_string());
    assert!(err.is_duplicate_key());
}

#[test]
fn db_error_is_duplicate_key_sqlite() {
    let err = DbError::Backend("UNIQUE constraint failed: bcs_bots.uk_bot_env".to_string());
    assert!(err.is_duplicate_key());
}

#[test]
fn db_error_is_duplicate_key_false() {
    let err = DbError::Backend("connection refused".to_string());
    assert!(!err.is_duplicate_key());
}

#[test]
fn db_error_lock_wait_keys_on_driver_error_headers() {
    // mysql_async ServerError Display: `ERROR <sqlstate> (<code>): `.
    let err = DbError::Backend(
        "mysql transaction execute failed: Server error: `ERROR HY000 (1205): \
         Lock wait timeout exceeded; try restarting transaction'"
            .to_string(),
    );
    assert!(err.is_lock_wait_timeout());
    // mysql CLI order.
    let err = DbError::Backend(
        "ERROR 1205 (HY000): Lock wait timeout exceeded; try restarting transaction"
            .to_string(),
    );
    assert!(err.is_lock_wait_timeout());
    // A private backend may prefix the driver header further.
    let err = DbError::Backend(
        "ZDAS error: Transaction execute failed: Server error: \
         `ERROR HY000 (1205): Lock wait timeout exceeded; try restarting transaction'"
            .to_string(),
    );
    assert!(err.is_lock_wait_timeout());
}

#[test]
fn db_error_lock_wait_ignores_digits_inside_duplicate_key_values() {
    // The reviewer's collision: business values polluted with `1204`/`1205`
    // inside a 1062 duplicate-entry message must not classify as a lock
    // wait, no matter how the digits are embedded.
    for key_value in ["…:56ac1204", "…:56ac1205", "56ac1205"] {
        let err = DbError::Backend(format!(
            "mysql transaction execute failed: Server error: \
             `ERROR 23000 (1062): Duplicate entry '{key_value}' for key 'PRIMARY'"
        ));
        assert!(
            !err.is_lock_wait_timeout(),
            "duplicate key value '{key_value}' must not look like a lock wait"
        );
        assert!(err.is_duplicate_key());
    }
    // Bare digits without a driver header never classify.
    assert!(!DbError::Backend(
        "session store reported 1205 rows were locked by the writer".to_string()
    )
    .is_lock_wait_timeout());
}

#[test]
fn db_error_lock_wait_sqlite_busy_requires_trusted_prefix() {
    assert!(DbError::Backend(
        "begin sqlite transaction: database is locked".to_string()
    )
    .is_lock_wait_timeout());
    assert!(DbError::Backend(
        "execute sqlite statement: database is locked".to_string()
    )
    .is_lock_wait_timeout());
    // Every trusted statement prefix the local plugin mints accepts the
    // fixed driver phrase; rewording a prefix must fail these asserts.
    assert!(DbError::Backend(
        "run sqlite query: database is locked".to_string()
    )
    .is_lock_wait_timeout());
    assert!(DbError::Backend(
        "read sqlite row: database is locked".to_string()
    )
    .is_lock_wait_timeout());
    assert!(DbError::Backend(
        "commit sqlite transaction: database is locked".to_string()
    )
    .is_lock_wait_timeout());
    // A business value spelling the phrase must not spoof the driver.
    assert!(!DbError::Backend(
        "duplicate entry 'database is locked' for key 'PRIMARY'".to_string()
    )
    .is_lock_wait_timeout());
}

#[test]
fn db_error_lock_wait_skips_decoy_error_markers_in_business_values() {
    // An "ERROR " token inside a business value must not shadow the real
    // driver header appearing later in the message.
    let err = DbError::Backend(
        "mysql transaction execute failed: Server error: \
         `ERROR 23000 (1062): Duplicate entry 'ERROR HY000 (1205)' for key 'PRIMARY'`"
            .to_string(),
    );
    assert!(
        !err.is_lock_wait_timeout(),
        "a decoy header inside a duplicate-entry value must not classify"
    );
    assert!(err.is_duplicate_key());
    // The same message with a real 1205 header after a decoy still
    // classifies through the first well-formed header.
    let err = DbError::Backend(
        "mysql transaction execute failed: entry 'ERROR 9999 (9999)' rejected; \
         Server error: `ERROR HY000 (1205): Lock wait timeout exceeded; \
         try restarting transaction`"
            .to_string(),
    );
    assert!(
        err.is_lock_wait_timeout(),
        "the real header must be found after skipping a decoy marker"
    );
}

#[test]
fn db_error_lock_wait_marker_delegates_duplicate_key_classification() {
    // Only lock-wait-classified errors can be marked, so a marker wrapping
    // a lock wait never reports a duplicate key ...
    let lock_wait = DbError::Backend(
        "mysql transaction execute failed: Server error: `ERROR HY000 (1205): \
         Lock wait timeout exceeded; try restarting transaction'"
            .to_string(),
    );
    let marked = lock_wait.into_lock_wait_rollback_confirmed();
    assert!(marked.is_lock_wait_timeout());
    assert!(!marked.is_duplicate_key());
    // ... but the delegation arm keeps the predicate usable on wrapped
    // errors, asserted through a hand-built marker around a duplicate.
    let marked_duplicate = DbError::LockWaitTimeoutRolledBack(Box::new(DbError::Backend(
        "mysql transaction execute failed: Server error: \
         `ERROR 23000 (1062): Duplicate entry 'x' for key 'PRIMARY'"
            .to_string(),
    )));
    assert!(marked_duplicate.is_duplicate_key());
    assert!(
        !marked_duplicate.is_lock_wait_timeout(),
        "a wrapper around a duplicate key must not classify as a lock wait"
    );
}

#[test]
fn db_error_lock_wait_rollback_confirmed_marker_semantics() {
    let lock_wait = DbError::Backend(
        "mysql transaction execute failed: Server error: `ERROR HY000 (1205): \
         Lock wait timeout exceeded; try restarting transaction'"
            .to_string(),
    );
    // Unmarked classification is NOT replay-safe: nothing proved a rollback.
    assert!(lock_wait.is_lock_wait_timeout());
    assert!(!lock_wait.is_lock_wait_timeout_rollback_confirmed());

    let confirmed = lock_wait.into_lock_wait_rollback_confirmed();
    assert!(confirmed.is_lock_wait_timeout_rollback_confirmed());
    // Display passes through so error reporting keeps the original cause.
    assert!(confirmed.to_string().contains("1205"));

    // Non lock-wait errors pass through the marker helper unchanged.
    let duplicate = DbError::Backend(
        "mysql transaction execute failed: Server error: \
         `ERROR 23000 (1062): Duplicate entry '…:56ac1205' for key 'PRIMARY'"
            .to_string(),
    );
    assert!(matches!(
        duplicate.into_lock_wait_rollback_confirmed(),
        DbError::Backend(_)
    ));
    assert!(matches!(
        DbError::Timeout.into_lock_wait_rollback_confirmed(),
        DbError::Timeout
    ));
}

#[test]
fn db_error_lock_wait_ignores_malformed_driver_headers() {
    // Header parsing must fail closed: nothing beyond the exact well-formed
    // driver header shapes classifies, and no malformed candidate may panic
    // or be misread as a code through partial matches.
    for malformed in [
        // sqlstate-first: the code digits run to the end without a paren.
        "ERROR HY000 (123456789012345",
        // sqlstate-first: more than five code digits before the paren.
        "ERROR HY000 (1205123456789123): x",
        // sqlstate-first: the colon after the paren is missing.
        "ERROR HY000 (1205) not a header",
        // code-first: the code never ends in a non-digit.
        "ERROR 12345",
        // code-first: the code exceeds five digits.
        "ERROR 1234567 (HY000): x",
        // sqlstate-first: the code slot is empty before the bracket.
        "ERROR HY000 (): not a header",
    ] {
        let err = DbError::Backend(malformed.to_string());
        assert!(
            !err.is_lock_wait_timeout(),
            "malformed header '{malformed}' must not classify as a lock wait"
        );
        assert!(
            !err.is_duplicate_key(),
            "malformed header '{malformed}' must not classify as a duplicate"
        );
    }
}

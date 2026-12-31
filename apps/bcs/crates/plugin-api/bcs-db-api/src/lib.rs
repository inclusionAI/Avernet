//! BCS database plugin contract.
//!
//! This crate defines the infrastructure-facing database extension point used
//! by BCS services. Version 1 is intentionally a SQL-compatible plugin API:
//! it abstracts driver, connection, transaction, health, and row conversion
//! concerns, but it does not promise cross-database query portability. Table
//! names, SQL text, row-to-domain mapping, and persistence semantics remain
//! owned by services.
//!
//! This is a deliberate tradeoff for the current BCS migration because the
//! existing storage code uses MySQL-compatible tables, joins, and upserts.
//! A non-SQL backend or query-id based persistence port should be introduced
//! above this driver-level API, for example as service repositories, a query
//! builder, or an ORM-style layer. Dialect portability should live there, not
//! as decorative metadata on a raw SQL statement.
//!
//! Services that want the same store implementation to run on both local SQLite
//! and MySQL-compatible backends must choose SQL supported by both targets. The shared
//! `db_plugin_contract_tests` in `bcs-test-support` show the small common subset
//! this contract itself relies on: positional `?` parameters, basic
//! `CREATE TABLE`, `INSERT`, `DELETE`, and `SELECT` statements. Transaction
//! statements may additionally bind a parameter from an earlier query step;
//! those bindings are resolved by the plugin on the same transaction
//! connection. Backend-specific UPSERTs, joins, and DDL belong in service-owned
//! stores or repository code.

use std::collections::BTreeMap;
use async_trait::async_trait;
use thiserror::Error;

mod sql_script;
pub use sql_script::split_sql_statements;

mod transaction;
pub use transaction::{
    DbExecuteResult, DbStatement, DbTransactionOptions, DbTransactionParam, DbTransactionStep,
    DbTransactionStepResult, LockWaitRetryBudget, transaction_with_lock_wait_retry,
};

/// Result type for database plugin operations.
pub type DbResult<T> = Result<T, DbError>;

/// Database plugin failures.
#[derive(Debug, Error)]
#[non_exhaustive]
pub enum DbError {
    /// A transactional conditional write did not match its required row count.
    /// This error must be returned before committing, with all steps rolled back.
    #[error("transaction condition failed: expected {expected} affected rows, got {actual}")]
    ConditionFailed { expected: u64, actual: u64 },
    /// A transactional [`DbTransactionStep::QueryRequired`] returned fewer
    /// rows than its contract requires. The step failed before any later
    /// step ran and the whole transaction was rolled back; commit was never
    /// reached. The SQL is included verbatim so the missing row's scope is
    /// directly readable from logs.
    #[error("transaction query returned {actual} rows, required at least {min_rows}: {sql}")]
    QueryRowsMissing { min_rows: usize, actual: usize, sql: String },
    /// A statement phase MySQL/InnoDB/OceanBase transaction lock conflict that
    /// is safe to boundedly replay: a lock wait timeout (server code 1205) or
    /// a deadlock victim (server code 1213). In both cases the failing
    /// statement was aborted before it took effect and the whole transaction
    /// rolled back (for 1213 InnoDB chooses a victim and rolls it back before
    /// surfacing). Bounded replay of byte-identical idempotent steps is safe
    /// after a confirmed rollback
    /// (see [`crate::transaction_with_lock_wait_retry`]); commit phase
    /// failures never use this variant.
    #[error("database lock wait timeout: {0}")]
    LockWaitTimeout(String),
    /// A transaction failed while committing. The commit outcome is unknown
    /// and the transaction must never be auto-replayed; callers must
    /// surface the failure for manual reconciliation.
    #[error("database commit failed: {0}")]
    CommitFailed(String),
    /// The caller provided invalid SQL, parameters, or transaction steps.
    #[error("invalid database input: {0}")]
    InvalidInput(String),

    /// The operation is valid for the contract but unsupported by this backend.
    #[error("unsupported database operation: {0}")]
    Unsupported(String),

    /// A returned column could not be converted to the requested type.
    #[error("database value conversion failed: {0}")]
    Conversion(String),

    /// Backend-specific failure.
    #[error("database backend error: {0}")]
    Backend(String),

    /// A deadline set via
    /// [`DbPlugin::transaction_with_options`] elapsed between
    /// two transaction steps (Task-0 方案 A). The whole
    /// transaction is rolled back through the existing
    /// `Err` → rollback path before this error is returned;
    /// callers must treat the outcome as a terminal failure
    /// and never auto-retry it. The deadline cannot interrupt a
    /// single oversized statement that is still running —
    /// statement sizes stay the caller's responsibility.
    #[error("database transaction exceeded its deadline")]
    Timeout,
}

impl DbError {
    /// Returns true if this error represents a unique constraint violation.
    /// Checks MySQL error code 1062 and SQLite "UNIQUE constraint failed".
    pub fn is_duplicate_key(&self) -> bool {
        match self {
            Self::Backend(msg) => {
                msg.contains("1062") || msg.contains("UNIQUE constraint failed")
            }
            _ => false,
        }
    }

    /// Returns true if this error represents an InnoDB/OceanBase transaction
    /// phase lock conflict that is safe to boundedly replay: a lock wait
    /// timeout (MySQL error 1205, surfaced through ZDAS as
    /// `ERROR HY000 (1205): Lock wait timeout exceeded`) **or** a deadlock
    /// victim (MySQL error 1213, `ERROR 1213 (40001): Deadlock found when
    /// trying to get lock`). Both abort the failing statement before it
    /// takes effect and roll the whole transaction back — for 1213 InnoDB
    /// picks a victim and fully rolls it back before surfacing the error — so
    /// bounded replay of the same idempotent steps is safe after a *confirmed*
    /// rollback; every other failure (including ambiguous commit outcomes,
    /// and any error whose own rollback also failed leaving the end state
    /// unknown) must not be auto-retried.
    ///
    /// The bundled MySQL plugin reports statement phase 1205/1213
    /// structurally as [`Self::LockWaitTimeout`]; the string fallback below
    /// still covers foreign access layers that pass the raw backend text
    /// through as [`Self::Backend`]. Commit phase failures are excluded on
    /// purpose in both shapes: a failure while committing leaves the outcome
    /// unknown ([`Self::CommitFailed`]) and must never be replayed.
    pub fn is_lock_wait_timeout(&self) -> bool {
        match self {
            Self::LockWaitTimeout(_) => true,
            Self::CommitFailed(_) => false,
            Self::Backend(msg) => {
                if msg.contains("1062") || msg.contains("UNIQUE constraint failed") {
                    return false;
                }
                // Matches both the driver-shaped `ERROR 1205 (HY000): ...`
                // and access-layer-shaped `ERROR HY000 (1205): ...` forms for
                // lock wait timeout, plus the 1213 deadlock form. Commit-path
                // failures are excluded on purpose: a failure while committing
                // leaves the outcome unknown and must never be replayed.
                let is_lock_wait = (msg.contains("1205") || msg.contains("(1205)"))
                    && (msg.contains("Lock wait timeout") || msg.contains("lock wait timeout"));
                let is_deadlock =
                    (msg.contains("1213") || msg.contains("(1213)"))
                        && (msg.contains("Deadlock") || msg.contains("deadlock"));
                (is_lock_wait || is_deadlock)
                    && !msg.contains("commit mysql transaction")
                    && !msg.contains("commit transaction failed")
                    && !msg.contains("Failed to commit transaction")
                    && !msg.contains("rollback")
            }
            _ => false,
        }
    }
}

#[cfg(test)]
mod lock_wait_tests {
    use super::DbError;

    #[test]
    fn matches_both_driver_and_access_layer_timeout_forms() {
        assert!(
            DbError::Backend(
                "tx.error: ERROR HY000 (1205): Lock wait timeout exceeded;                  try restarting transaction"
                    .to_string()
            )
            .is_lock_wait_timeout()
        );
        assert!(
            DbError::Backend(
                "mysql transaction query failed: ERROR 1205 (HY000):                  Lock wait timeout exceeded; try restarting transaction"
                    .to_string()
            )
            .is_lock_wait_timeout()
        );
    }

    #[test]
    fn never_matches_other_timeouts_duplicate_keys_or_commit_failures() {
        assert!(!DbError::Backend(
            "ERROR 1205 (HY000): Some unrelated wait timeout wording".to_string()
        )
        .is_lock_wait_timeout());
        assert!(!DbError::Backend(
            "ERROR 1062 (23000): Duplicate entry for key 'PRIMARY'".to_string()
        )
        .is_lock_wait_timeout());
        assert!(!DbError::Backend(
            "commit mysql transaction failed: ERROR 1205 (HY000):              Lock wait timeout exceeded"
                .to_string()
        )
        .is_lock_wait_timeout());
    }

    #[test]
    fn structured_lock_wait_timeout_variant_matches() {
        assert!(
            DbError::LockWaitTimeout(
                "mysql transaction execute failed: ERROR HY000 (1205): Lock wait timeout exceeded"
                    .to_string()
            )
            .is_lock_wait_timeout()
        );
    }

    #[test]
    fn matches_1213_deadlock_text_from_foreign_access_layers() {
        // The shared-scope-lock append plan upgrades S locks to X locks on the
        // event stream row; InnoDB picks a 1213 deadlock victim under
        // concurrent multi-event appends. Foreign access layers pass the raw
        // driver text through as Backend, so the predicate must classify the
        // 1213 form (the bundled MySQL plugin classifies it structurally).
        assert!(
            DbError::Backend(
                "tx.error: ERROR 1213 (40001): Deadlock found when trying to get lock; try restarting transaction".to_string()
            )
            .is_lock_wait_timeout()
        );
        assert!(
            DbError::Backend(
                "mysql prepared transaction execute failed: ERROR HY000 (1213): Deadlock found when trying to get lock"
                    .to_string()
            )
            .is_lock_wait_timeout()
        );
    }

    #[test]
    fn never_matches_1213_unrelated_wording_or_commit_deadlock() {
        assert!(!DbError::Backend(
            "ERROR 1213 (40001): some unrelated retryable wording".to_string()
        )
        .is_lock_wait_timeout());
        assert!(!DbError::Backend(
            "commit mysql transaction failed: ERROR 1213 (40001): Deadlock found when trying to get lock"
                .to_string()
        )
        .is_lock_wait_timeout());
    }

    #[test]
    fn commit_failed_variant_is_never_retried_even_with_timeout_text() {
        assert!(!DbError::CommitFailed(
            "commit mysql transaction: ERROR HY000 (1205): Lock wait timeout exceeded"
                .to_string()
        )
        .is_lock_wait_timeout());
    }

    #[test]
    fn query_rows_missing_is_not_a_lock_wait_timeout() {
        assert!(!DbError::QueryRowsMissing {
            min_rows: 1,
            actual: 0,
            sql: "SELECT epoch FROM bcs_event_scope_epochs".to_string(),
        }
        .is_lock_wait_timeout());
    }
}

/// Database scalar value used for SQL parameters and row columns.
#[derive(Debug, Clone, PartialEq)]
pub enum DbValue {
    Null,
    Bool(bool),
    I64(i64),
    U64(u64),
    F64(f64),
    String(String),
    Bytes(Vec<u8>),
}

/// SQL syntax flavor selected by service-owned stores.
/// This is not a backend capability negotiation mechanism. `DbPlugin` still
/// receives raw SQL as-is; services use this enum only to choose their own SQL
/// branch when they intentionally support both MySQL-compatible backends and local SQLite.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DbSqlFlavor {
    Mysql,
    Sqlite,
}

impl DbSqlFlavor {
    /// "NOW()" or "CURRENT_TIMESTAMP"
    pub fn now(&self) -> &'static str {
        match self {
            Self::Mysql => "NOW()",
            Self::Sqlite => "CURRENT_TIMESTAMP",
        }
    }

    /// "UNIX_TIMESTAMP({col})" or "CAST(strftime('%s',{col}) AS INTEGER)"
    pub fn unix_ts(&self, col: &str) -> String {
        match self {
            Self::Mysql => format!("UNIX_TIMESTAMP({})", col),
            Self::Sqlite => format!("CAST(strftime('%s',{}) AS INTEGER)", col),
        }
    }

    /// "FROM_UNIXTIME(?)" or "datetime(?,'unixepoch')"
    pub fn from_unix_param(&self) -> &'static str {
        match self {
            Self::Mysql => "FROM_UNIXTIME(?)",
            Self::Sqlite => "datetime(?,'unixepoch')",
        }
    }

    /// "INSERT IGNORE" or "INSERT OR IGNORE"
    pub fn insert_or_ignore(&self) -> &'static str {
        match self {
            Self::Mysql => "INSERT IGNORE",
            Self::Sqlite => "INSERT OR IGNORE",
        }
    }

    /// MySQL: "ON DUPLICATE KEY UPDATE col=VALUES(col), extra=val, ..."
    /// SQLite: "ON CONFLICT(keys) DO UPDATE SET col=excluded.col, extra=val, ..."
    pub fn on_conflict_update(
        &self,
        conflict_keys: &[&str],
        update_cols: &[&str],
        extras: &[(&str, &str)],
    ) -> String {
        match self {
            Self::Mysql => {
                let mut parts: Vec<String> = update_cols
                    .iter()
                    .map(|col| format!("{}=VALUES({})", col, col))
                    .collect();
                for (col, val) in extras {
                    parts.push(format!("{}={}", col, val));
                }
                format!("ON DUPLICATE KEY UPDATE {}", parts.join(", "))
            }
            Self::Sqlite => {
                let mut parts: Vec<String> = update_cols
                    .iter()
                    .map(|col| format!("{}=excluded.{}", col, col))
                    .collect();
                for (col, val) in extras {
                    parts.push(format!("{}={}", col, val));
                }
                format!(
                    "ON CONFLICT({}) DO UPDATE SET {}",
                    conflict_keys.join(", "),
                    parts.join(", ")
                )
            }
        }
    }

    /// MySQL: "ON DUPLICATE KEY UPDATE <first_key>=<first_key>" (no-op)
    /// SQLite: "ON CONFLICT(keys) DO NOTHING"
    pub fn on_conflict_nothing(&self, conflict_keys: &[&str]) -> String {
        match self {
            Self::Mysql => {
                let col = conflict_keys.first().copied().unwrap_or("id");
                format!("ON DUPLICATE KEY UPDATE {}={}", col, col)
            }
            Self::Sqlite => format!("ON CONFLICT({}) DO NOTHING", conflict_keys.join(", ")),
        }
    }

    /// MySQL: "IF(cond, t, f)"  SQLite: "IIF(cond, t, f)"
    pub fn iif(&self, cond: &str, t: &str, f: &str) -> String {
        match self {
            Self::Mysql => format!("IF({}, {}, {})", cond, t, f),
            Self::Sqlite => format!("IIF({}, {}, {})", cond, t, f),
        }
    }

    /// "gmt_modified = NOW()" or "gmt_modified = CURRENT_TIMESTAMP"
    pub fn set_modified_now(&self) -> &'static str {
        match self {
            Self::Mysql => "gmt_modified = NOW()",
            Self::Sqlite => "gmt_modified = CURRENT_TIMESTAMP",
        }
    }
}

impl DbValue {
    pub fn as_str(&self) -> Option<&str> {
        match self {
            Self::String(value) => Some(value),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Self::I64(value) => Some(*value),
            Self::U64(value) => i64::try_from(*value).ok(),
            _ => None,
        }
    }

    pub fn as_u64(&self) -> Option<u64> {
        match self {
            Self::U64(value) => Some(*value),
            Self::I64(value) => u64::try_from(*value).ok(),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Self::Bool(value) => Some(*value),
            // SQL backends commonly expose boolean columns as integer values,
            // e.g. MySQL TINYINT(1). Treat zero as false and non-zero as true.
            Self::I64(value) => Some(*value != 0),
            Self::U64(value) => Some(*value != 0),
            _ => None,
        }
    }
}

impl From<&str> for DbValue {
    fn from(value: &str) -> Self {
        Self::String(value.to_string())
    }
}

impl From<String> for DbValue {
    fn from(value: String) -> Self {
        Self::String(value)
    }
}

impl From<bool> for DbValue {
    fn from(value: bool) -> Self {
        Self::Bool(value)
    }
}

impl From<i64> for DbValue {
    fn from(value: i64) -> Self {
        Self::I64(value)
    }
}

impl From<i32> for DbValue {
    fn from(value: i32) -> Self {
        Self::I64(i64::from(value))
    }
}

impl From<u64> for DbValue {
    fn from(value: u64) -> Self {
        Self::U64(value)
    }
}

impl From<u32> for DbValue {
    fn from(value: u32) -> Self {
        Self::U64(u64::from(value))
    }
}

impl From<f64> for DbValue {
    fn from(value: f64) -> Self {
        Self::F64(value)
    }
}

impl From<Vec<u8>> for DbValue {
    fn from(value: Vec<u8>) -> Self {
        Self::Bytes(value)
    }
}

impl From<Option<&str>> for DbValue {
    fn from(value: Option<&str>) -> Self {
        value.map(Self::from).unwrap_or(Self::Null)
    }
}

impl From<Option<String>> for DbValue {
    fn from(value: Option<String>) -> Self {
        value.map(Self::from).unwrap_or(Self::Null)
    }
}

/// One database row keyed by column name.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct DbRow {
    columns: BTreeMap<String, DbValue>,
}

impl DbRow {
    pub fn new(columns: BTreeMap<String, DbValue>) -> Self {
        Self { columns }
    }

    pub fn empty() -> Self {
        Self::default()
    }

    pub fn columns(&self) -> &BTreeMap<String, DbValue> {
        &self.columns
    }

    pub fn get(&self, column: &str) -> Option<&DbValue> {
        self.columns.get(column)
    }

    pub fn get_string(&self, column: &str) -> DbResult<Option<String>> {
        self.get(column)
            .map(|value| match value {
                DbValue::Null => Ok(None),
                DbValue::String(value) => Ok(Some(value.clone())),
                other => Err(DbError::Conversion(format!(
                    "column '{}' is not a string: {:?}",
                    column, other
                ))),
            })
            .unwrap_or(Ok(None))
    }

    pub fn get_i64(&self, column: &str) -> DbResult<Option<i64>> {
        self.get(column)
            .map(|value| {
                if matches!(value, DbValue::Null) {
                    Ok(None)
                } else {
                    value.as_i64().map(Some).ok_or_else(|| {
                        DbError::Conversion(format!(
                            "column '{}' is not an i64: {:?}",
                            column, value
                        ))
                    })
                }
            })
            .unwrap_or(Ok(None))
    }

    pub fn get_bool(&self, column: &str) -> DbResult<Option<bool>> {
        self.get(column)
            .map(|value| {
                if matches!(value, DbValue::Null) {
                    Ok(None)
                } else {
                    value.as_bool().map(Some).ok_or_else(|| {
                        DbError::Conversion(format!(
                            "column '{}' is not a bool: {:?}",
                            column, value
                        ))
                    })
                }
            })
            .unwrap_or(Ok(None))
    }

    pub fn get_bytes(&self, column: &str) -> DbResult<Option<Vec<u8>>> {
        self.get(column)
            .map(|value| match value {
                DbValue::Null => Ok(None),
                DbValue::Bytes(value) => Ok(Some(value.clone())),
                other => Err(DbError::Conversion(format!(
                    "column '{}' is not bytes: {:?}",
                    column, other
                ))),
            })
            .unwrap_or(Ok(None))
    }
}

/// Database health status.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DbHealth {
    pub healthy: bool,
    pub message: Option<String>,
}

impl DbHealth {
    pub fn healthy() -> Self {
        Self {
            healthy: true,
            message: None,
        }
    }

    pub fn unhealthy(message: impl Into<String>) -> Self {
        Self {
            healthy: false,
            message: Some(message.into()),
        }
    }
}

/// Database plugin contract.
///
/// A `DbPlugin` instance is expected to be bound to one configured logical
/// datasource by the composition root. Services should not know concrete
/// provider-specific backend names or datasource IDs.
#[async_trait]
pub trait DbPlugin: Send + Sync + 'static {
    /// Run a SELECT-like statement and return named rows.
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>>;

    /// Run an INSERT/UPDATE/DELETE-like statement.
    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult>;

    /// Run execute statements in order without transaction semantics.
    ///
    /// Implementations must stop at the first failed statement and return that
    /// error. Statements already executed are not rolled back; callers needing
    /// all-or-nothing behavior must use [`Self::transaction`].
    async fn execute_batch(&self, statements: Vec<DbStatement>) -> DbResult<Vec<DbExecuteResult>> {
        let mut results = Vec::with_capacity(statements.len());
        for statement in statements {
            results.push(self.execute(statement).await?);
        }
        Ok(results)
    }

    /// Run steps inside one backend transaction.
    ///
    /// Validate step options before starting. Commit when every reached step
    /// succeeds, or a plain Execute with `with_transaction_stop_on_no_rows`
    /// affects zero rows. That explicit early success commits the prefix and
    /// returns only reached results, including the zero-row Execute result.
    /// Otherwise results correspond one-to-one to steps. Any execution or
    /// commit failure is an error; execution failures roll back earlier writes.
    /// An ordinary zero-row query or Execute continues to the next step.
    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>>;

    /// Run the same steps inside one transaction with execution
    /// options (Task-0 方案 A: bounded-work escape).
    ///
    /// All [`Self::transaction`] semantics hold unchanged. With
    /// `options.deadline` set, the executor checks the elapsed
    /// transaction time BETWEEN two steps (and before commit); once
    /// the deadline is exceeded it stops and returns
    /// [`DbError::Timeout`], and the `Err` path rolls the whole
    /// transaction back. A deadline therefore never produces a
    /// partial commit.
    ///
    /// ## Residual risk (contractual)
    ///
    /// A single oversized statement that is still running is NOT
    /// interruptible by this deadline (残余风险 = 单条语句执行期内
    /// 不可打断): the running statement finishes first, and only the
    /// following between-step / pre-commit check observes the
    /// overrun. Callers must still bound statement sizes.
    ///
    /// On `Timeout` the outcome is deterministically rolled back by
    /// this contract; callers must not auto-retry it.
    ///
    /// The default implementation delegates to [`Self::transaction`]
    /// and deliberately ignores the options: only implementations
    /// that override this method enforce the deadline. Callers that
    /// require bounded work must select a plugin that does (both
    /// bundled SQL plugins do).
    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        let _ = options;
        self.transaction(steps).await
    }

    /// Return whether this plugin can reach its backend.
    async fn health_check(&self) -> DbResult<DbHealth>;
}

pub fn db_get_column<T: FromDbColumn>(row: &DbRow, column: &str) -> DbResult<T> {
    db_get_column_opt(row, column)?
        .ok_or_else(|| DbError::Conversion(format!("column '{}' is missing or NULL", column)))
}

pub fn db_get_column_opt<T: FromDbColumn>(row: &DbRow, column: &str) -> DbResult<Option<T>> {
    row.get(column)
        .map(|value| {
            if matches!(value, DbValue::Null) {
                Ok(None)
            } else {
                T::from_db_value(column, value).map(Some)
            }
        })
        .unwrap_or(Ok(None))
}

pub trait FromDbColumn: Sized {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self>;
}

impl FromDbColumn for String {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        match value {
            DbValue::String(value) => Ok(value.clone()),
            DbValue::Bytes(value) => String::from_utf8(value.clone()).map_err(|err| {
                DbError::Conversion(format!("column '{}' is not valid UTF-8: {}", column, err))
            }),
            other => Err(DbError::Conversion(format!(
                "column '{}' is not a string: {:?}",
                column, other
            ))),
        }
    }
}

impl FromDbColumn for i64 {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        value.as_i64().ok_or_else(|| {
            DbError::Conversion(format!("column '{}' is not an i64: {:?}", column, value))
        })
    }
}

impl FromDbColumn for i32 {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        let value = value.as_i64().ok_or_else(|| {
            DbError::Conversion(format!("column '{}' is not an i32: {:?}", column, value))
        })?;
        i32::try_from(value).map_err(|err| {
            DbError::Conversion(format!("column '{}' is out of i32 range: {}", column, err))
        })
    }
}

impl FromDbColumn for u64 {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        value.as_u64().ok_or_else(|| {
            DbError::Conversion(format!("column '{}' is not a u64: {:?}", column, value))
        })
    }
}

impl FromDbColumn for u32 {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        let value = value.as_u64().ok_or_else(|| {
            DbError::Conversion(format!("column '{}' is not a u32: {:?}", column, value))
        })?;
        u32::try_from(value).map_err(|error| {
            DbError::Conversion(format!(
                "column '{}' is out of u32 range: {}",
                column, error
            ))
        })
    }
}

impl FromDbColumn for bool {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        value.as_bool().ok_or_else(|| {
            DbError::Conversion(format!("column '{}' is not a bool: {:?}", column, value))
        })
    }
}

impl FromDbColumn for Vec<u8> {
    fn from_db_value(column: &str, value: &DbValue) -> DbResult<Self> {
        match value {
            DbValue::Bytes(value) => Ok(value.clone()),
            other => Err(DbError::Conversion(format!(
                "column '{}' is not bytes: {:?}",
                column, other
            ))),
        }
    }
}

#[cfg(test)]
mod tests {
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
}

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
    DbExecuteResult, DbStatement, DbTransactionOptions, DbTransactionParam,
    DbTransactionStep, DbTransactionStepResult,
};

/// Result type for database plugin operations.
pub type DbResult<T> = Result<T, DbError>;

/// Database plugin failures.
///
/// Marked `#[non_exhaustive]` so that downstream crates which match on this
/// error type must include a catch-all arm: adding a new variant (for a new
/// backend recovery class) then never breaks a downstream exhaustive match
/// with an E0004 at a submodule bump. A catch-all that preserves the most
/// appropriate existing behavior should be chosen — new, unrecognized
/// recovery variants are backend-class failures and are handled like the
/// existing backend variants.
#[derive(Debug, Error)]
#[non_exhaustive]
pub enum DbError {
    /// A transactional conditional write did not match its required row count.
    /// This error must be returned before committing, with all steps rolled back.
    #[error("transaction condition failed: expected {expected} affected rows, got {actual}")]
    ConditionFailed { expected: u64, actual: u64 },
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

    /// A lock-wait-classified [`DbError::Backend`] failure whose transaction
    /// the backend wrapper CONFIRMED to have left no committed state: either
    /// the transaction never started (SQLite `BEGIN` was busy — BEGIN is an
    /// ordinary statement there), or the wrapper's explicit recovery
    /// rollback succeeded after a statement-phase lock wait (MySQL 1205).
    /// Transaction wrappers mint this marker only after checking their
    /// rollback result; every other failure — commit result unknown,
    /// rollback itself failed, other backends that did not confirm — stays
    /// unmarked, and the marker's absence never proves a rollback. Callers
    /// re-running a transaction must gate on
    /// [`Self::is_lock_wait_timeout_rollback_confirmed`], not on
    /// [`Self::is_lock_wait_timeout`] alone.
    #[error("{0}")]
    LockWaitTimeoutRolledBack(Box<Self>),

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
            Self::LockWaitTimeoutRolledBack(inner) => inner.is_duplicate_key(),
            _ => false,
        }
    }

    /// Returns true if this error represents a transient lock contention
    /// failure: MySQL lock wait timeout (server error code 1205) or SQLite
    /// `database is locked`.
    ///
    /// Classification keys on the ERROR CODE: MySQL's code is read only from
    /// the trusted driver error header (`ERROR <sqlstate> (<code>): `, or the
    /// mysql CLI's `ERROR <code> (<sqlstate>): `), never from digits that
    /// happen to appear inside error text — a duplicate key value ending in
    /// `1205` must not classify as a lock wait. SQLite reports busy through
    /// the fixed driver phrase `database is locked`, accepted only behind
    /// this workspace's own trusted plugin statement prefixes.
    ///
    /// This predicate says NOTHING about what happened to the transaction
    /// the statement ran in: a failed rollback, an unknown commit result, or
    /// a confirmed rollback are all classified the same. Callers that would
    /// re-run a transaction must instead gate on
    /// [`Self::is_lock_wait_timeout_rollback_confirmed`].
    pub fn is_lock_wait_timeout(&self) -> bool {
        match self {
            Self::Backend(msg) => {
                mysql_server_error_code(msg) == Some(1205) || sqlite_busy(msg)
            }
            Self::LockWaitTimeoutRolledBack(inner) => inner.is_lock_wait_timeout(),
            _ => false,
        }
    }

    /// Returns true for a lock-wait failure whose transaction recovery the
    /// backend wrapper CONFIRMED: the transaction never started, or the
    /// explicit recovery rollback succeeded (see
    /// [`DbError::LockWaitTimeoutRolledBack`]). Re-running the operation
    /// cannot replay committed state. Unknown recovery (commit result
    /// ambiguous, rollback failed, backend without confirmed rollback) is
    /// never reported through this predicate, so retriers keep the original
    /// error and stay single-attempt.
    pub fn is_lock_wait_timeout_rollback_confirmed(&self) -> bool {
        match self {
            Self::LockWaitTimeoutRolledBack(inner) => inner.is_lock_wait_timeout(),
            _ => false,
        }
    }

    /// Marks a lock-wait-classified `Backend` failure as confirmed rolled
    /// back. Transaction wrappers call this only after their recovery
    /// rollback succeeded, or after a busy `BEGIN` proved the transaction
    /// never started. Every other error is returned unchanged, so error
    /// identities for conditions, deadlines, and non-lock-wait backend
    /// failures are untouched.
    pub fn into_lock_wait_rollback_confirmed(self) -> Self {
        if self.is_lock_wait_timeout() && matches!(self, Self::Backend(_)) {
            Self::LockWaitTimeoutRolledBack(Box::new(self))
        } else {
            self
        }
    }
}

/// Read the MySQL server error code out of a backend error message, trusting
/// only the driver-produced header shapes:
///
/// - mysql_async `ServerError` Display: `ERROR <sqlstate> (<code>): <message>`
///   (for example `ERROR HY000 (1205): Lock wait timeout exceeded; ...`).
/// - mysql CLI form: `ERROR <code> (<sqlstate>): <message>`.
///
/// The code is never searched for as loose digits: a business value embedded
/// in the message (e.g. `Duplicate entry '...:56ac1205'`) cannot match, because
/// only a full, well-formed header contributes a code. The first well-formed
/// header wins; drivers emit exactly one.
fn mysql_server_error_code(message: &str) -> Option<u16> {
    let mut search_from = 0;
    while let Some(offset) = message[search_from..].find("ERROR ") {
        let after_marker = &message[search_from + offset + "ERROR ".len()..];
        if let Some(code) = mysql_error_code_sqlstate_first(after_marker) {
            return Some(code);
        }
        if let Some(code) = mysql_error_code_code_first(after_marker) {
            return Some(code);
        }
        // Skip past this occurrence; an unmatched "ERROR " inside a business
        // value must not shadow a later real header.
        search_from += offset + 1;
    }
    None
}

/// A five-character SQLSTATE: uppercase alphanumeric, exactly `HY000`-shaped.
fn is_sqlstate(bytes: &[u8]) -> bool {
    bytes.len() == 5 && bytes.iter().all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
}

/// `HY000 (1205): ` → 1205. Requires a five-character SQLSTATE, ` (`, then
/// 1..=5 code digits closed by `):`.
fn mysql_error_code_sqlstate_first(text: &str) -> Option<u16> {
    let bytes = text.as_bytes();
    // "HY000 (0): " is the shortest well-formed header.
    if bytes.len() < 10 || !is_sqlstate(&bytes[..5]) || bytes[5] != b' ' || bytes[6] != b'(' {
        return None;
    }
    let Some(digits_end) = (7..bytes.len()).find(|&i| !bytes[i].is_ascii_digit()) else {
        return None;
    };
    if digits_end <= 7 || digits_end > 12 || bytes.get(digits_end) != Some(&b')') {
        return None;
    }
    if bytes.get(digits_end + 1) != Some(&b':') {
        return None;
    }
    std::str::from_utf8(&bytes[7..digits_end])
        .ok()?
        .parse::<u16>()
        .ok()
}

/// `1205 (HY000): ` → 1205 (mysql CLI order). Requires 1..=5 code digits,
/// then ` (`, a five-character SQLSTATE, and `):`.
fn mysql_error_code_code_first(text: &str) -> Option<u16> {
    let bytes = text.as_bytes();
    let Some(digits_end) = (0..bytes.len()).find(|&i| !bytes[i].is_ascii_digit()) else {
        return None;
    };
    if digits_end == 0
        || digits_end > 5
        || bytes.get(digits_end) != Some(&b' ')
        || bytes.get(digits_end + 1) != Some(&b'(')
    {
        return None;
    }
    let state_start = digits_end + 2;
    if bytes.len() < state_start + 7
        || !is_sqlstate(&bytes[state_start..state_start + 5])
        || bytes[state_start + 5] != b')'
        || bytes[state_start + 6] != b':'
    {
        return None;
    }
    std::str::from_utf8(&bytes[..digits_end])
        .ok()?
        .parse::<u16>()
        .ok()
}

/// Trusted statement prefixes the local SQLite plugin mints around driver
/// errors. A busy SQLite is only believed behind one of these, so a business
/// value reading "database is locked" cannot spoof the classification.
const SQLITE_BUSY_PREFIXES: [&str; 5] = [
    "begin sqlite transaction: ",
    "execute sqlite statement: ",
    "run sqlite query: ",
    "read sqlite row: ",
    "commit sqlite transaction: ",
];

fn sqlite_busy(message: &str) -> bool {
    SQLITE_BUSY_PREFIXES.iter().any(|prefix| {
        message
            .strip_prefix(prefix)
            .is_some_and(|rest| rest == "database is locked")
    })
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
///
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
mod error_tests;

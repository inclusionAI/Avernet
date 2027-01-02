//! SQL statements and transaction execution controls.

use crate::{DbError, DbPlugin, DbResult, DbRow, DbValue};
use std::time::{Duration, Instant};

/// Bounded replay budget for one idempotent transaction after a statement
/// phase lock wait timeout (MySQL/OceanBase 1205).
///
/// A 1205 aborts the failing statement before it takes effect and the runner
/// rolls the whole transaction back, so replaying byte-identical steps is
/// safe when the plan's writes are keyed/idempotent. Every other failure —
/// including any commit outcome — fails closed with no retry.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LockWaitRetryBudget {
    /// Total attempts, including the first (never retried) execution.
    pub max_attempts: usize,
    /// Backoff before each retry, indexed by attempt (0 = after the first
    /// failure). Entries beyond this list are not attempted.
    pub backoff_ms: &'static [u64],
    /// Optional total wall-clock budget across all attempts, measured from
    /// the first attempt's start and including the time the backend spends
    /// inside `DbPlugin::transaction` on each failed attempt plus every
    /// backoff sleep. When set, the loop fails closed with the last
    /// lock-wait error as soon as the elapsed time reaches this deadline,
    /// even if [`max_attempts`](Self.max_attempts) would otherwise allow
    /// another retry; this keeps a burst of contention from pushing the
    /// whole replay past an upstream caller's own timeout and leaving the
    /// outcome ambiguous. `None` bounds the replay by `max_attempts` alone
    /// (the historical behavior).
    ///
    /// Because the check lives in the caller-side retry helper — not in any
    /// single `DbPlugin` — the budget is honored regardless of which backend
    /// is plugged in, so a foreign access-layer adapter benefits from the
    /// same total cap as the bundled MySQL plugin. In addition to the hard
    /// ceiling, the loop measures each failed attempt's own duration: a
    /// single attempt that already consumed at least half the deadline is
    /// not retried, because a second like-for-like attempt could only blow
    /// past the ceiling (a ~10 s 1205 cannot be followed by another ~10 s
    /// attempt under a 12 s budget). Brief lock waits stay well under half
    /// and still use the full `max_attempts` budget.
    pub deadline: Option<Duration>,
}

impl LockWaitRetryBudget {
    /// Shared default: 3 total attempts with a 100/400 ms backoff that stays
    /// well under one second, so upstream caller timeouts are not
    /// meaningfully extended on top of the already-consumed lock waits. A
    /// total wall-clock deadline of 12 s is imposed on top of `max_attempts`:
    /// short lock waits (e.g. a brief deadlock) still spend the full
    /// three-attempt budget, but a burst of ~10 s lock waits (the 1205
    /// lock-wait-timeout that motivates this whole path) cannot push the
    /// replay much past the first retry before the loop fails closed with the
    /// last lock-wait error. The cap engages only on lock-wait retries
    /// (`is_lock_wait_timeout`), so a successful or non-lock-wait attempt is
    /// never shortened by it. Callers that need a tighter or looser ceiling
    /// can still override [`Self::deadline`] at the call site.
    pub const DEFAULT_GROUP_APPEND: Self = Self {
        max_attempts: 3,
        backoff_ms: &[100, 400],
        deadline: Some(Duration::from_secs(12)),
    };

    /// Decide whether the just-finished (rolled-back) lock-wait attempt can be
    /// replayed. Consolidates the `max_attempts` budget, the hard total-deadline
    /// ceiling, and the per-attempt remaining-budget guard so every replay loop
    /// (the shared helper and the append hot path's manual loop) apply one
    /// identical fail-closed discipline. `attempt` is the count of attempts
    /// already run (0 after the first failure); `attempt_elapsed` / `total_elapsed`
    /// are the just-finished attempt's and the whole replay's elapsed time.
    /// Returns `Ok(backoff)` to replay after sleeping, or `Err(())` to fail closed
    /// with the last lock-wait error. Callers gate on
    /// [`DbError::is_lock_wait_timeout`] first — only those are replayable.
    pub fn next_retry(
        &self,
        attempt: usize,
        attempt_elapsed: Duration,
        total_elapsed: Duration,
    ) -> Result<Duration, ()> {
        // No attempts left under the max_attempts budget.
        if attempt + 1 >= self.max_attempts {
            return Err(());
        }
        if let Some(deadline) = self.deadline {
            // Hard ceiling: the whole budget is already spent.
            if total_elapsed >= deadline {
                return Err(());
            }
            // A single attempt that already consumed at least half the deadline
            // cannot be followed by a like-for-like attempt without exceeding
            // the ceiling (a ~10 s 1205 under a 12 s budget). Brief lock waits
            // (a fast 1213) stay well under half and still use the full budget.
            if attempt_elapsed >= deadline / 2 {
                return Err(());
            }
        }
        let backoff = self.backoff_ms.get(attempt).copied().unwrap_or(0);
        Ok(Duration::from_millis(backoff))
    }
}

/// Run `steps` in one transaction, replaying the identical steps after a
/// statement phase lock wait timeout as long as `budget` allows.
///
/// ## Callers must qualify all three properties before using this helper
///
/// 1. **Stable transaction identity** — every write is keyed (unique keys,
///    CAS-style conditional updates), so a fresh attempt after a confirmed
///    rollback can never double-write or double-count.
/// 2. **Lock wait timeout only** — replay happens solely for
///    [`DbError::is_lock_wait_timeout`] failures, which by contract are
///    statement phase errors on a fully rolled back transaction; commit
///    phase failures ([`DbError::CommitFailed`]) and every other error fail
///    closed with no retry.
/// 3. **Bounded budget** — attempts never exceed `budget.max_attempts`;
///    when `budget.deadline` is set the loop additionally fails closed with
///    the last lock-wait error the moment the total elapsed time (every
///    failed attempt plus every backoff) reaches that deadline, so a burst
///    of contention cannot push the replay past an upstream caller's own
///    timeout. It also fails closed when a single failed attempt already
///    consumed at least half the deadline, since a second like-for-like
///    attempt could only exceed the ceiling — keeping a ~10 s 1205 from
///    being followed by another ~10 s attempt under a 12 s budget. Setting
///    the deadline is the recommended way to enforce a total latency ceiling
///    at call sites that have one; without it the replay is bounded by
///    `max_attempts` alone.
///
/// Plans that cannot promise (1) must call [`DbPlugin::transaction`] directly
/// and document their fail-fast tradeoff at the call site.
pub async fn transaction_with_lock_wait_retry(
    db: &dyn DbPlugin,
    steps: Vec<DbTransactionStep>,
    budget: LockWaitRetryBudget,
) -> DbResult<Vec<DbTransactionStepResult>> {
    let started = Instant::now();
    let mut attempt = 0_usize;
    loop {
        // Time each attempt from its own start so the remaining-budget
        // guard inside `next_retry` can reason about a single attempt's
        // lock-wait cost.
        let attempt_started = Instant::now();
        match db.transaction(steps.clone()).await {
            Ok(results) => return Ok(results),
            Err(error) => {
                if error.is_lock_wait_timeout() {
                    match budget.next_retry(
                        attempt,
                        attempt_started.elapsed(),
                        started.elapsed(),
                    ) {
                        Ok(backoff) => {
                            if !backoff.is_zero() {
                                tokio::time::sleep(backoff).await;
                            }
                            attempt += 1;
                            continue;
                        }
                        // Both the hard-deadline ceiling and the per-attempt
                        // remaining-budget guard fail closed here, surfacing
                        // the last lock-wait error unchanged.
                        Err(()) => return Err(error),
                    }
                }
                return Err(error);
            }
        }
    }
}

/// Execution options for [`crate::DbPlugin::transaction_with_options`].
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct DbTransactionOptions {
    /// Whole-transaction soft deadline (Task-0 方案 A).
    /// When set, the executor checks elapsed time BETWEEN two
    /// steps (and before commit); on overrun it returns
    /// [`DbError::Timeout`] and rolls the transaction back.
    /// A single statement that is still running is not
    /// interruptible — statement sizes stay the caller's
    /// responsibility.
    pub deadline: Option<Duration>,
}

impl DbTransactionOptions {
    /// Options with no deadline (behaves like
    /// [`crate::DbPlugin::transaction`]).
    pub fn unbounded() -> Self {
        Self::default()
    }

    /// Options that stop the transaction once `deadline` of
    /// elapsed between-step time is exceeded.
    pub fn with_deadline(deadline: Duration) -> Self {
        Self {
            deadline: Some(deadline),
        }
    }

    /// Whether a between-step deadline must be enforced.
    pub fn deadline(&self) -> Option<Duration> {
        self.deadline
    }
}

/// A positional parameter used only inside [`crate::DbPlugin::transaction`].
///
/// Keeping result references separate from [`DbValue`] prevents unresolved
/// transaction state from leaking into normal query and execute calls.
#[derive(Debug, Clone, PartialEq)]
pub enum DbTransactionParam {
    Value(DbValue),
    QueryResult {
        step_index: usize,
        row_index: usize,
        column: String,
    },
}

impl DbTransactionParam {
    pub fn value(value: impl Into<DbValue>) -> Self {
        Self::Value(value.into())
    }

    /// Reference one column from a query step that precedes the current step.
    pub fn query_result(step_index: usize, row_index: usize, column: impl Into<String>) -> Self {
        Self::QueryResult {
            step_index,
            row_index,
            column: column.into(),
        }
    }
}

impl From<DbValue> for DbTransactionParam {
    fn from(value: DbValue) -> Self {
        Self::Value(value)
    }
}

#[derive(Debug, Clone, PartialEq)]
struct DbTransactionBinding {
    parameter_index: usize,
    step_index: usize,
    row_index: usize,
    column: String,
    default: Option<DbValue>,
}

/// SQL statement plus positional parameters.
#[derive(Debug, Clone, PartialEq)]
pub struct DbStatement {
    sql: String,
    params: Vec<DbValue>,
    transaction_bindings: Vec<DbTransactionBinding>,
    stop_transaction_on_no_rows: bool,
    transaction_u64_columns: Vec<String>,
}

impl DbStatement {
    /// Create a SQL statement without positional parameters.
    ///
    /// The SQL text is passed to the selected backend as-is. Callers are
    /// responsible for using syntax supported by that backend. If the same
    /// caller must run against both local SQLite and MySQL-compatible backends, keep the SQL
    /// to the documented common subset or isolate dialect-specific SQL in a
    /// service-owned store/repository.
    pub fn new(sql: impl Into<String>) -> Self {
        Self {
            sql: sql.into(),
            params: Vec::new(),
            transaction_bindings: Vec::new(),
            stop_transaction_on_no_rows: false,
            transaction_u64_columns: Vec::new(),
        }
    }

    /// Create a SQL statement with positional parameters.
    ///
    /// The SQL text is passed to the selected backend as-is. Callers are
    /// responsible for using syntax supported by that backend. If the same
    /// caller must run against both local SQLite and MySQL-compatible backends, keep the SQL
    /// to the documented common subset or isolate dialect-specific SQL in a
    /// service-owned store/repository.
    pub fn with_params(sql: impl Into<String>, params: Vec<DbValue>) -> Self {
        Self {
            sql: sql.into(),
            params,
            transaction_bindings: Vec::new(),
            stop_transaction_on_no_rows: false,
            transaction_u64_columns: Vec::new(),
        }
    }

    /// Create a statement whose positional parameters may reference earlier
    /// query results in the same transaction.
    ///
    /// Passing this statement to [`crate::DbPlugin::query`] or [`crate::DbPlugin::execute`]
    /// is invalid. Query-result references must point to a strictly earlier
    /// query step; missing steps, rows, or columns fail the whole transaction.
    pub fn with_transaction_params(
        sql: impl Into<String>,
        params: Vec<DbTransactionParam>,
    ) -> Self {
        let mut values = Vec::with_capacity(params.len());
        let mut transaction_bindings = Vec::new();
        for (parameter_index, parameter) in params.into_iter().enumerate() {
            match parameter {
                DbTransactionParam::Value(value) => values.push(value),
                DbTransactionParam::QueryResult {
                    step_index,
                    row_index,
                    column,
                } => {
                    // Keep positional arity stable. This placeholder is never
                    // sent to a backend because standalone calls reject bound
                    // statements and transaction calls resolve it first.
                    values.push(DbValue::Null);
                    transaction_bindings.push(DbTransactionBinding {
                        parameter_index,
                        step_index,
                        row_index,
                        column,
                        default: None,
                    });
                }
            }
        }
        Self {
            sql: sql.into(),
            params: values,
            transaction_bindings,
            stop_transaction_on_no_rows: false,
            transaction_u64_columns: Vec::new(),
        }
    }

    /// Append one positional parameter from an earlier Query. Only a missing row
    /// uses `default`; a missing step or column is still a binding error.
    pub fn bind_optional_query_result(
        mut self,
        step_index: usize,
        row_index: usize,
        column: impl Into<String>,
        default: impl Into<DbValue>,
    ) -> Self {
        self.transaction_bindings.push(DbTransactionBinding {
            parameter_index: self.params.len(),
            step_index,
            row_index,
            column: column.into(),
            default: Some(default.into()),
        });
        self.params.push(DbValue::Null);
        self
    }

    /// End a transaction successfully when this Execute step affects zero rows.
    ///
    /// The plugin commits the executed prefix, including earlier writes, and
    /// returns only its results. Later SQL and result bindings are not executed
    /// or resolved. Any execution or commit failure remains an error.
    /// Only plain Execute steps support this option; standalone operations,
    /// Query and ExecuteChecked reject it. Callers must use changing writes
    /// so MySQL and SQLite agree on whether rows were affected.
    pub fn with_transaction_stop_on_no_rows(mut self) -> Self {
        self.stop_transaction_on_no_rows = true;
        self
    }

    pub fn stops_transaction_on_no_rows(&self) -> bool {
        self.stop_transaction_on_no_rows
    }

    /// Require every returned row of a transaction Query to expose these
    /// columns as existing, non-null unsigned 64-bit integer values. Both SQL
    /// drivers enforce this before commit and before a later step may bind the
    /// values, so a row-decoding failure rolls back preceding writes.
    pub fn with_transaction_u64_columns<I, S>(mut self, columns: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        self.transaction_u64_columns = columns.into_iter().map(Into::into).collect();
        self
    }

    /// Check the declared unsigned-ID columns. Drivers call this while the
    /// transaction is still open; conversion errors are rollback conditions.
    pub fn validate_transaction_u64_columns(&self, rows: &[DbRow]) -> DbResult<()> {
        for row in rows {
            for column in &self.transaction_u64_columns {
                crate::db_get_column::<u64>(row, column)?;
            }
        }
        Ok(())
    }

    pub fn sql(&self) -> &str {
        &self.sql
    }

    /// Return the statement's literal parameter storage.
    ///
    /// Transaction result references occupy `DbValue::Null` placeholders
    /// until [`Self::resolve_transaction_params`] is called. Plugin
    /// implementations must use [`Self::standalone_params`] for standalone
    /// execution and `resolve_transaction_params` inside a transaction.
    pub fn params(&self) -> &[DbValue] {
        &self.params
    }

    /// Return literal parameters for a standalone query or execute call.
    pub fn standalone_params(&self) -> DbResult<&[DbValue]> {
        if self.stop_transaction_on_no_rows || !self.transaction_u64_columns.is_empty() {
            return Err(DbError::InvalidInput(
                "u64 result validation requires DbPlugin::transaction".to_string(),
            ));
        }
        if self.transaction_bindings.is_empty() {
            Ok(&self.params)
        } else {
            Err(DbError::InvalidInput(
                "transaction result bindings require DbPlugin::transaction".to_string(),
            ))
        }
    }

    /// Resolve all transaction-only bindings against already completed steps.
    pub fn resolve_transaction_params(
        &self,
        completed_steps: &[DbTransactionStepResult],
        current_step_index: usize,
    ) -> DbResult<Vec<DbValue>> {
        let mut params = self.params.clone();
        for binding in &self.transaction_bindings {
            if binding.step_index >= current_step_index {
                return Err(DbError::InvalidInput(format!(
                    "transaction parameter {} references non-previous step {} from step {}",
                    binding.parameter_index, binding.step_index, current_step_index
                )));
            }
            let result = completed_steps.get(binding.step_index).ok_or_else(|| {
                DbError::InvalidInput(format!(
                    "transaction parameter {} references unavailable step {}",
                    binding.parameter_index, binding.step_index
                ))
            })?;
            let rows = match result {
                DbTransactionStepResult::Rows(rows) => rows,
                DbTransactionStepResult::Executed(_) => {
                    return Err(DbError::InvalidInput(format!(
                        "transaction parameter {} references execute step {} instead of a query",
                        binding.parameter_index, binding.step_index
                    )));
                }
            };
            let value = match rows.get(binding.row_index) {
                Some(row) => row.get(&binding.column).ok_or_else(|| {
                    DbError::InvalidInput(format!(
                        "transaction parameter {} references missing column '{}' from step {} row {}",
                        binding.parameter_index, binding.column, binding.step_index, binding.row_index
                    ))
                })?.clone(),
                None => match &binding.default {
                    Some(default) => default.clone(),
                    None => return Err(DbError::InvalidInput(format!(
                        "transaction parameter {} references missing row {} from step {}",
                        binding.parameter_index, binding.row_index, binding.step_index
                    ))),
                },
            };
            params[binding.parameter_index] = value;
        }
        Ok(params)
    }

    /// Consume the statement and return its literal parameter storage.
    ///
    /// Like [`Self::params`], unresolved transaction bindings are represented
    /// by `DbValue::Null` placeholders.
    pub fn into_params(self) -> Vec<DbValue> {
        self.params
    }
}

/// Result of an INSERT/UPDATE/DELETE statement.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DbExecuteResult {
    /// Number of rows affected using the backend's native semantics.
    ///
    /// MySQL-compatible backends preserve `INSERT ... ON DUPLICATE KEY UPDATE`
    /// affected-row behavior (`1` inserted, `2` updated, `0` no change unless
    /// the connection is configured with found-rows semantics).
    pub affected_rows: u64,
    /// Last auto-increment id when the backend can report it for this
    /// statement. Backends that only expose connection-scoped stale values
    /// should return `None`.
    pub last_insert_id: Option<u64>,
}

/// A single transaction step.
///
/// `#[non_exhaustive]` keeps out-of-tree `DbPlugin` adapters (the production
/// database access layer is built as a separate crate from this one) compiling
/// when a new step variant is added here: their exhaustive `match` is forced
/// to grow a wildcard arm rather than fail to compile, and a wildcard that
/// simply surfaces an unsupported step (instead of silently downgrading) is
/// the expected adapter behavior. The in-repo backends (`bcs-db-mysql`,
/// `bcs-db-local`) and the test doubles below stay explicit about every
/// current variant and route an unknown variant to a terminal
/// [`crate::DbError::Unsupported`].
#[derive(Debug, Clone, PartialEq)]
#[non_exhaustive]
pub enum DbTransactionStep {
    /// Query within a transaction. Returning zero rows is still success.
    ///
    /// This supports read-before-write and `SELECT ... FOR UPDATE` style flows.
    /// Callers must validate cardinality themselves when "no rows" is a
    /// business failure.
    Query(DbStatement),
    /// Query within a transaction that must return at least `min_rows` row(s)
    /// before any later step may run. Fewer rows fail the step with
    /// [`DbError::QueryRowsMissing`] and roll back the entire transaction,
    /// including earlier writes; commit is never reached.
    ///
    /// Use this for locking reads (`SELECT ... LOCK IN SHARE MODE`,
    /// `SELECT ... FOR UPDATE`) where a zero-row result would silently skip
    /// the lock and violate a linearization contract.
    QueryRequired { statement: DbStatement, min_rows: usize },
    Execute(DbStatement),
    /// Execute and require exactly this many affected rows before proceeding.
    /// Mismatch rolls back the entire transaction, including earlier writes.
    /// Callers must use genuinely changing CAS updates (e.g. increment version)
    /// to avoid backend differences for no-op UPDATEs.
    ExecuteChecked { statement: DbStatement, expected_affected_rows: u64 },
}

impl DbTransactionStep {
    /// Validate execution options before starting the transaction. SQL and
    /// parameter bindings are evaluated only when a step is reached.
    pub fn validate(&self) -> DbResult<()> {
        match self {
            Self::Execute(statement) | Self::ExecuteChecked { statement, .. }
                if !statement.transaction_u64_columns.is_empty() =>
            {
                Err(DbError::InvalidInput(
                    "u64 result validation requires a transaction Query step".to_string(),
                ))
            }
            Self::ExecuteChecked { statement, .. } if statement.stops_transaction_on_no_rows() => {
                Err(DbError::InvalidInput(
                    "stop-on-no-rows requires a transaction Execute step".to_string(),
                ))
            }
            Self::Query(statement) | Self::QueryRequired { statement, .. }
                if statement.stops_transaction_on_no_rows() =>
            {
                Err(DbError::InvalidInput(
                    "stop-on-no-rows requires a transaction Execute step".to_string(),
                ))
            }
            Self::QueryRequired { min_rows, .. } if *min_rows == 0 => Err(DbError::InvalidInput(
                "QueryRequired needs at least one row; use a plain transaction Query step"
                    .to_string(),
            )),
            _ => Ok(()),
        }
    }
}

/// Result for a single transaction step.
#[derive(Debug, Clone, PartialEq)]
pub enum DbTransactionStepResult {
    Rows(Vec<DbRow>),
    Executed(DbExecuteResult),
}

#[cfg(test)]
mod lock_wait_retry_tests {
    use super::*;
    use crate::{DbExecuteResult, DbError, DbPlugin, DbStatement};
    use async_trait::async_trait;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;

    /// Counts attempts and replays a configured error until the attempt count
    /// allows success; used to pin the shared replay budget directly.
    struct FlakyDb {
        lock_wait_failures: usize,
        attempts: AtomicUsize,
    }

    #[async_trait]
    impl DbPlugin for FlakyDb {
        async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
            Ok(Vec::new())
        }
        async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
            Ok(DbExecuteResult::default())
        }
        async fn transaction(
            &self,
            _steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            let attempt = self.attempts.fetch_add(1, Ordering::SeqCst);
            if attempt < self.lock_wait_failures {
                return Err(DbError::LockWaitTimeout(
                    "mysql transaction execute failed: ERROR HY000 (1205)".to_string(),
                ));
            }
            Ok(vec![DbTransactionStepResult::Executed(
                DbExecuteResult::default(),
            )])
        }
        async fn health_check(&self) -> DbResult<crate::DbHealth> {
            Ok(crate::DbHealth::healthy())
        }
    }

    fn steps() -> Vec<DbTransactionStep> {
        vec![DbTransactionStep::Execute(DbStatement::new(
            "INSERT INTO probe VALUES (1)",
        ))]
    }

    #[tokio::test]
    async fn replays_structured_lock_wait_timeouts_until_success_within_budget() {
        let db = FlakyDb {
            lock_wait_failures: 2,
            attempts: AtomicUsize::new(0),
        };
        let result = transaction_with_lock_wait_retry(
            &db,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[0, 0],
                deadline: None,
            },
        )
        .await;
        assert!(result.is_ok(), "two timeouts fit the 3-attempt budget");
        assert_eq!(db.attempts.load(Ordering::SeqCst), 3);
    }

    #[tokio::test]
    async fn fails_closed_once_the_budget_is_exhausted() {
        let db = FlakyDb {
            lock_wait_failures: 3,
            attempts: AtomicUsize::new(0),
        };
        let err = transaction_with_lock_wait_retry(
            &db,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[0, 0],
                deadline: None,
            },
        )
        .await
        .expect_err("budget must bound the replay");
        assert!(matches!(err, DbError::LockWaitTimeout(_)));
        assert_eq!(db.attempts.load(Ordering::SeqCst), 3);
    }

    #[tokio::test]
    async fn never_replays_commit_ambiguous_or_other_variants() {
        // Construct each case text first so the moved error can still be
        // compared after the single failing attempt.
        let commit_ambiguous = DbError::CommitFailed(
            "commit mysql transaction: ERROR HY000 (1205): Lock wait timeout exceeded".to_string(),
        )
        .to_string();
        let duplicate_key =
            DbError::Backend("ERROR 1062 (23000): Duplicate entry".to_string()).to_string();
        let deadline = DbError::Timeout.to_string();
        for (expected, error) in [
            (
                commit_ambiguous,
                DbError::CommitFailed(
                    "commit mysql transaction: ERROR HY000 (1205): Lock wait timeout exceeded"
                        .to_string(),
                ),
            ),
            (
                duplicate_key,
                DbError::Backend("ERROR 1062 (23000): Duplicate entry".to_string()),
            ),
            (deadline, DbError::Timeout),
        ] {
            struct SingleShotDb(std::sync::Mutex<Option<DbError>>);
            #[async_trait]
            impl DbPlugin for SingleShotDb {
                async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
                    Ok(Vec::new())
                }
                async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
                    Ok(DbExecuteResult::default())
                }
                async fn transaction(
                    &self,
                    _steps: Vec<DbTransactionStep>,
                ) -> DbResult<Vec<DbTransactionStepResult>> {
                    Err(self
                        .0
                        .lock()
                        .expect("single shot lock")
                        .take()
                        .expect("only one attempt happens for non-timeouts"))
                }
                async fn health_check(&self) -> DbResult<crate::DbHealth> {
                    Ok(crate::DbHealth::healthy())
                }
            }
            let db = SingleShotDb(std::sync::Mutex::new(Some(error)));
            let err = transaction_with_lock_wait_retry(
                &db,
                steps(),
                LockWaitRetryBudget {
                    max_attempts: 3,
                    backoff_ms: &[0, 0],
                    deadline: None,
                },
            )
            .await
            .expect_err("non-timeout failures are returned immediately");
            assert_eq!(err.to_string(), expected);
        }
    }

    #[tokio::test]
    async fn replays_deadlock_text_failures_within_the_same_budget() {
        // The shared scope-epoch lock upgrade to an exclusive stream-row lock
        // surfaces a 1213 deadlock under concurrent multi-event appends. A
        // foreign access layer passes the raw 1213 text through as Backend, so
        // the shared retry helper must classify and replay it like a 1205.
        struct DeadlockDb {
            failures: usize,
            attempts: AtomicUsize,
        }
        #[async_trait]
        impl DbPlugin for DeadlockDb {
            async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
                Ok(Vec::new())
            }
            async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
                Ok(DbExecuteResult::default())
            }
            async fn transaction(
                &self,
                _steps: Vec<DbTransactionStep>,
            ) -> DbResult<Vec<DbTransactionStepResult>> {
                let attempt = self.attempts.fetch_add(1, Ordering::SeqCst);
                if attempt < self.failures {
                    return Err(DbError::Backend(
                        "tx.error: ERROR 1213 (40001): Deadlock found when trying to get lock; try restarting transaction".to_string(),
                    ));
                }
                Ok(vec![DbTransactionStepResult::Executed(DbExecuteResult::default())])
            }
            async fn health_check(&self) -> DbResult<crate::DbHealth> {
                Ok(crate::DbHealth::healthy())
            }
        }
        let within_budget = DeadlockDb {
            failures: 1,
            attempts: AtomicUsize::new(0),
        };
        let result = transaction_with_lock_wait_retry(
            &within_budget,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[0, 0],
                deadline: None,
            },
        )
        .await;
        assert!(result.is_ok(), "one deadlock fits the 3-attempt budget");
        assert_eq!(within_budget.attempts.load(Ordering::SeqCst), 2);

        let exhausted = DeadlockDb {
            failures: 3,
            attempts: AtomicUsize::new(0),
        };
        let err = transaction_with_lock_wait_retry(
            &exhausted,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[0, 0],
                deadline: None,
            },
        )
        .await
        .expect_err("budget must bound the deadlock replay");
        // The original 1213 Backend text is preserved for operator
        // reconciliation when the budget runs out.
        assert!(err.to_string().contains("1213"));
        assert_eq!(exhausted.attempts.load(Ordering::SeqCst), 3);
    }

    #[tokio::test]
    async fn fails_closed_once_the_total_deadline_is_reached() {
        // Every lock wait already consumes the backend's own lock-wait time
        // before surfacing, so a burst of contention can push the whole replay
        // past an upstream caller's own timeout. With a total wall-clock
        // budget set, the loop must stop the moment the elapsed time crosses
        // the deadline and fail closed with the last lock-wait error — even
        // though `max_attempts` would otherwise still allow more retries.
        //
        // The mock fails instantly with a structured 1205; the budget's first
        // backoff (200 ms) is the time consumer. After the first failed
        // attempt the elapsed time is still ~0 so the loop sleeps and tries a
        // second time; after that second failure the 200 ms backoff has pushed
        // elapsed time well past the 50 ms deadline, so the loop stops before
        // a third attempt would run (2 attempts instead of the 3 max).
        let always_timeout = FlakyDb {
            lock_wait_failures: usize::MAX,
            attempts: AtomicUsize::new(0),
        };
        let err = transaction_with_lock_wait_retry(
            &always_timeout,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[200, 400],
                deadline: Some(Duration::from_millis(50)),
            },
        )
        .await
        .expect_err("the total deadline must cap the replay early");
        assert!(
            matches!(err, DbError::LockWaitTimeout(_)),
            "the last lock-wait error is surfaced unchanged, not retried further"
        );
        // Two attempts ran; the deadline stopped the loop before the third
        // attempt because the 200 ms backoff crossed the 50 ms budget.
        assert_eq!(always_timeout.attempts.load(Ordering::SeqCst), 2);
    }

    #[tokio::test]
    async fn fails_closed_when_one_attempt_already_consumed_most_of_the_budget() {
        // The hard deadline alone is not enough to honor the total latency
        // ceiling: a 1205 lock wait surfaces only after the backend's own
        // ~10 s lock-wait-timeout, so a single failed attempt can already
        // spend most of the total deadline inside the backend. Without the
        // remaining-budget guard the loop would start a second like-for-like
        // attempt and only fail closed after that second ~10 s wait pushes
        // the total well past the ceiling. The guard measures the
        // just-finished attempt's duration and refuses to retry when a
        // single attempt already consumed at least half the deadline, so
        // the 12 s budget cannot be turned into a ~20 s one by two ~10 s
        // lock waits.
        //
        // The mock spends 30 ms per attempt (a scaled stand-in for the ~10 s
        // 1205 wait) and never succeeds. With a 50 ms deadline the first
        // attempt's 30 ms already crosses half the budget (25 ms) but not
        // the hard ceiling (50 ms), so the loop must fail closed after that
        // single attempt instead of starting a second one. (The real-sleep
        // duration is robust to jitter: anything >= 25 ms trips the guard,
        // and anything >= 50 ms trips the hard ceiling — both stop after one
        // attempt.)
        struct SlowLockWaitDb {
            attempts: AtomicUsize,
        }
        #[async_trait]
        impl DbPlugin for SlowLockWaitDb {
            async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
                Ok(Vec::new())
            }
            async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
                Ok(DbExecuteResult::default())
            }
            async fn transaction(
                &self,
                _steps: Vec<DbTransactionStep>,
            ) -> DbResult<Vec<DbTransactionStepResult>> {
                self.attempts.fetch_add(1, Ordering::SeqCst);
                tokio::time::sleep(Duration::from_millis(30)).await;
                Err(DbError::LockWaitTimeout(
                    "mysql transaction execute failed: ERROR HY000 (1205)".to_string(),
                ))
            }
            async fn health_check(&self) -> DbResult<crate::DbHealth> {
                Ok(crate::DbHealth::healthy())
            }
        }
        let db = SlowLockWaitDb {
            attempts: AtomicUsize::new(0),
        };
        let err = transaction_with_lock_wait_retry(
            &db,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[0, 0],
                deadline: Some(Duration::from_millis(50)),
            },
        )
        .await
        .expect_err("a single attempt past half the budget must not be retried");
        assert!(
            matches!(err, DbError::LockWaitTimeout(_)),
            "the last lock-wait error is surfaced unchanged"
        );
        assert_eq!(
            db.attempts.load(Ordering::SeqCst),
            1,
            "the remaining-budget guard stops the replay after one slow attempt"
        );
    }

    #[tokio::test]
    async fn deadline_none_uses_the_attempt_budget_alone() {
        // With no total deadline the replay is bounded only by `max_attempts`,
        // reproducing the historical behavior even when each lock wait
        // returns instantly.
        let within_budget = FlakyDb {
            lock_wait_failures: 2,
            attempts: AtomicUsize::new(0),
        };
        let result = transaction_with_lock_wait_retry(
            &within_budget,
            steps(),
            LockWaitRetryBudget {
                max_attempts: 3,
                backoff_ms: &[0, 0],
                deadline: None,
            },
        )
        .await;
        assert!(result.is_ok(), "two timeouts fit the 3-attempt budget");
        assert_eq!(within_budget.attempts.load(Ordering::SeqCst), 3);
    }

    #[test]
    fn default_group_append_budget_is_bounded_by_a_total_wall_clock_deadline() {
        // The shared `DEFAULT_GROUP_APPEND` budget is what every append /
        // session-create / group-write / collaboration lock-wait replay
        // site uses, so it must carry a real total wall-clock deadline:
        // without one a burst of ~10 s 1205 lock waits could push the
        // replay to roughly 3 × 10 s before `max_attempts` alone stops it.
        // A `None` deadline here would regress the latency ceiling that the
        // append hot path relies on, so fail the build rather than silently
        // reverting to the historical unbounded behavior.
        let budget = LockWaitRetryBudget::DEFAULT_GROUP_APPEND;
        let deadline = budget
            .deadline
            .expect("DEFAULT_GROUP_APPEND must set a total wall-clock deadline");
        // Cap the whole lock-wait replay well under a typical upstream
        // caller timeout while still leaving room for one retry on a
        // ~10 s 1205 lock wait (the root-cause contention burst).
        assert!(
            deadline <= Duration::from_secs(15),
            "the total deadline must stay tight: got {deadline:?}"
        );
        assert!(
            deadline >= Duration::from_secs(10),
            "the total deadline must still allow at least one retry on a ~10 s 1205: got {deadline:?}"
        );
    }

    #[test]
    fn query_required_rejects_zero_min_rows_and_stop_on_no_rows() {
        let statement = DbStatement::new("SELECT epoch FROM probe");
        assert!(matches!(
            DbTransactionStep::QueryRequired {
                statement: statement.clone(),
                min_rows: 0,
            }
            .validate(),
            Err(DbError::InvalidInput(_))
        ));
        let stop_configured = statement.clone().with_transaction_stop_on_no_rows();
        assert!(matches!(
            DbTransactionStep::QueryRequired {
                statement: stop_configured,
                min_rows: 1,
            }
            .validate(),
            Err(DbError::InvalidInput(_))
        ));
        assert!(
            DbTransactionStep::QueryRequired {
                statement,
                min_rows: 1,
            }
            .validate()
            .is_ok()
        );
    }

    // Keep Arc in scope for the import lint used by the harness shapes above.
    #[allow(dead_code)]
    fn _arc_is_used(_: Arc<()>) {}
}

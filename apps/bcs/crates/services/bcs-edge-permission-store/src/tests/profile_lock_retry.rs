//! `ensure_default_profile` resilience against transient row-lock waits.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult, DbValue,
};

use super::*;

fn lock_wait_error() -> DbError {
    DbError::Backend(
        "ZDAS error: Execute failed: Server error: `ERROR HY000 (1205): \
         Lock wait timeout exceeded; try restarting transaction`"
            .to_string(),
    )
}

fn default_profile_row(id: u64, bot_id: &str, env: &str) -> DbRow {
    let mut columns = BTreeMap::new();
    columns.insert("id".to_string(), DbValue::from(id as i64));
    columns.insert("bot_id".to_string(), DbValue::from(bot_id));
    columns.insert("env".to_string(), DbValue::from(env));
    columns.insert("name".to_string(), DbValue::from("default"));
    columns.insert("description".to_string(), DbValue::Null);
    columns.insert("rules_template".to_string(), DbValue::from("{}"));
    columns.insert("revision".to_string(), DbValue::from(1_i64));
    columns.insert("digest".to_string(), DbValue::from("digest"));
    columns.insert("is_default".to_string(), DbValue::from(1_i64));
    columns.insert("status".to_string(), DbValue::from("active"));
    columns.insert("created_by".to_string(), DbValue::from("system"));
    columns.insert("updated_by".to_string(), DbValue::Null);
    DbRow::new(columns)
}

type ExecuteBehavior = Box<dyn Fn(usize) -> DbResult<DbExecuteResult> + Send + Sync>;
type QueryBehavior = Box<dyn Fn(usize) -> Vec<DbRow> + Send + Sync>;

struct FakeDb {
    execute_calls: AtomicUsize,
    query_calls: AtomicUsize,
    execute_behavior: ExecuteBehavior,
    query_behavior: QueryBehavior,
}

impl FakeDb {
    fn new(execute_behavior: ExecuteBehavior, query_behavior: QueryBehavior) -> Self {
        Self {
            execute_calls: AtomicUsize::new(0),
            query_calls: AtomicUsize::new(0),
            execute_behavior,
            query_behavior,
        }
    }
}

#[async_trait]
impl DbPlugin for FakeDb {
    async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
        let call = self.query_calls.fetch_add(1, Ordering::SeqCst);
        Ok((self.query_behavior)(call))
    }

    async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
        let call = self.execute_calls.fetch_add(1, Ordering::SeqCst);
        (self.execute_behavior)(call)
    }

    async fn transaction(
        &self,
        _steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        Err(DbError::Unsupported("unused by these tests".to_string()))
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        Ok(DbHealth::healthy())
    }
}

fn store(execute_behavior: ExecuteBehavior, query_behavior: QueryBehavior) -> Arc<FakeDb> {
    Arc::new(FakeDb::new(execute_behavior, query_behavior))
}

fn no_rows(_call: usize) -> Vec<DbRow> {
    Vec::new()
}

#[tokio::test]
async fn existing_default_skips_the_insert() {
    let db = store(
        Box::new(|_| Ok(DbExecuteResult { affected_rows: 1, last_insert_id: Some(9) })),
        Box::new(|_| vec![default_profile_row(7, "bot-1", "dev")]),
    );
    let profiles = DbPermissionProfileStore::mysql(db.clone());

    assert_eq!(profiles.ensure_default_profile("bot-1", "dev").await.unwrap(), 7);
    assert_eq!(db.execute_calls.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn lock_wait_retries_then_reads_the_committed_row() {
    let db = store(
        Box::new(|_| Err(lock_wait_error())),
        Box::new(|call| {
            if call == 0 {
                Vec::new()
            } else {
                vec![default_profile_row(11, "bot-1", "dev")]
            }
        }),
    );
    let profiles = DbPermissionProfileStore::mysql(db.clone());

    assert_eq!(profiles.ensure_default_profile("bot-1", "dev").await.unwrap(), 11);
    assert_eq!(db.execute_calls.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn lock_wait_second_insert_attempt_succeeds() {
    let db = store(
        Box::new(|call| {
            if call == 0 {
                Err(lock_wait_error())
            } else {
                Ok(DbExecuteResult { affected_rows: 1, last_insert_id: Some(42) })
            }
        }),
        Box::new(no_rows),
    );
    let profiles = DbPermissionProfileStore::mysql(db.clone());

    assert_eq!(profiles.ensure_default_profile("bot-1", "dev").await.unwrap(), 42);
    assert_eq!(db.execute_calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn lock_wait_exhaustion_surfaces_the_error() {
    let db = store(Box::new(|_| Err(lock_wait_error())), Box::new(no_rows));
    let profiles = DbPermissionProfileStore::mysql(db.clone());

    let error = profiles
        .ensure_default_profile("bot-1", "dev")
        .await
        .expect_err("lock wait should surface after the bounded retry");
    assert!(error.to_string().contains("1205"), "actual: {error}");
    assert_eq!(db.execute_calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn non_lock_wait_errors_are_not_retried() {
    let db = store(
        Box::new(|_| Err(DbError::Backend("Error 1062: Duplicate entry".to_string()))),
        Box::new(no_rows),
    );
    let profiles = DbPermissionProfileStore::mysql(db.clone());

    profiles
        .ensure_default_profile("bot-1", "dev")
        .await
        .expect_err("duplicate-key error should surface");
    assert_eq!(db.execute_calls.load(Ordering::SeqCst), 1);
}

//! `BotPolicyCoreService` conformance driver for [`BotPolicyCore`] over the
//! SQLite-backed `DbBotPolicyStore`.
//!
//! Besides the shared T1 harness this pins the read-only contract: facts and
//! blocking never initialize a policy, deduplicate/sort ids and read in
//! batches of at most 100; the first authenticated read initializes, while an
//! explicit close before any read is preserved.

#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use bcs_db_api::{
    DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbSqlFlavor, DbStatement,
    DbTransactionOptions, DbTransactionStep, DbTransactionStepResult, DbValue,
};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission::BotPolicyCore;
use bcs_edge_permission_store::DbBotPolicyStore;
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::types::bot_policy::{PolicyChange, PolicyWrite, POLICY_BATCH};
use bcs_test_support::contract::core::bot_policy_core_service_contract_tests;

const ENV: &str = "core-policy-env";

/// Delegating plugin that counts standalone queries so batch boundaries are
/// asserted at the store boundary.
struct CountingDb {
    inner: Arc<dyn DbPlugin>,
    queries: AtomicUsize,
}

impl CountingDb {
    fn new(inner: Arc<dyn DbPlugin>) -> Self {
        Self {
            inner,
            queries: AtomicUsize::new(0),
        }
    }

    fn reset(&self) {
        self.queries.store(0, Ordering::SeqCst);
    }

    fn queries(&self) -> usize {
        self.queries.load(Ordering::SeqCst)
    }
}

#[async_trait]
impl DbPlugin for CountingDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.queries.fetch_add(1, Ordering::SeqCst);
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn execute_batch(
        &self,
        statements: Vec<DbStatement>,
    ) -> DbResult<Vec<DbExecuteResult>> {
        self.inner.execute_batch(statements).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

async fn migrated_db() -> Arc<LocalSqliteDbPlugin> {
    let db = Arc::new(LocalSqliteDbPlugin::new().expect("local sqlite"));
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .expect("migrations");
    db
}

async fn seed_bot(db: &dyn DbPlugin, id: &str, visibility: &str) {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots(bot_uuid,env,name,visibility) VALUES(?,?,?,?)",
        vec![
            DbValue::from(id),
            DbValue::from(ENV),
            DbValue::from(id),
            DbValue::from(visibility),
        ],
    ))
    .await
    .expect("seed bot");
}

fn core_over(db: Arc<dyn DbPlugin>) -> BotPolicyCore {
    let store = DbBotPolicyStore::new(db, DbSqlFlavor::Sqlite, ENV.into());
    BotPolicyCore::new(Arc::new(store))
}

#[tokio::test]
async fn bot_policy_core_service_contract_sqlite() {
    let db = migrated_db().await;
    seed_bot(db.as_ref(), "core-bot", "protected").await;
    let core = core_over(db);
    bot_policy_core_service_contract_tests(&core, "core-bot").await;
}

#[tokio::test]
async fn uninitialized_subject_first_read_and_direct_close() {
    let db = migrated_db().await;
    seed_bot(db.as_ref(), "first-get", "public").await;
    seed_bot(db.as_ref(), "direct-close", "public").await;
    let core = core_over(db.clone());

    assert_eq!(
        core.ensure("first-get").await.unwrap(),
        PolicyWrite::Saved(true)
    );
    assert_eq!(
        core.ensure("direct-close").await.unwrap(),
        PolicyWrite::Saved(true)
    );
    assert_eq!(
        core.save(&PolicyChange {
            id: "direct-close".into(),
            actor: "alice".into(),
            value: false,
        })
        .await
        .unwrap(),
        PolicyWrite::Saved(false)
    );
    assert_eq!(
        core.ensure("direct-close").await.unwrap(),
        PolicyWrite::Saved(false)
    );
    let rows = db
        .query(DbStatement::new(
            "SELECT bot_id, rules_template FROM permission_profiles \
             WHERE name='bot_policy' ORDER BY bot_id",
        ))
        .await
        .unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(
        rows[0].get_string("rules_template").unwrap().as_deref(),
        Some("{\"allow_public_workflow_usage\":false}")
    );
    assert_eq!(
        rows[1].get_string("rules_template").unwrap().as_deref(),
        Some("{\"allow_public_workflow_usage\":true}")
    );
}

#[tokio::test]
async fn facts_batch_reads_are_bounded_and_never_initialize() {
    let inner = migrated_db().await;
    let mut ids = Vec::new();
    for index in 0..256 {
        let id = format!("bot-{index:03}");
        seed_bot(inner.as_ref(), &id, "public").await;
        ids.push(id);
    }
    let counting = Arc::new(CountingDb::new(inner.clone()));
    let core = core_over(counting.clone());

    for (count, expected_queries) in [(0usize, 0usize), (1, 1), (100, 1), (101, 2), (256, 3)] {
        counting.reset();
        let facts = core.facts(&ids[..count]).await.unwrap();
        assert!(facts.is_empty(), "facts must not initialize policies");
        assert_eq!(
            counting.queries(),
            expected_queries,
            "batch reads for {count} ids"
        );
    }

    // Duplicates collapse before batching: 101 raw inputs with one duplicate
    // still need one batch.
    counting.reset();
    let mut with_duplicate = ids[..POLICY_BATCH].to_vec();
    with_duplicate.push(ids[0].clone());
    assert!(core.facts(&with_duplicate).await.unwrap().is_empty());
    assert_eq!(counting.queries(), 1);
    assert_eq!(
        core.blocking(&ids[..1]).await.unwrap(),
        vec![ids[0].clone()]
    );
    let policies = inner
        .query(DbStatement::new(
            "SELECT id FROM permission_profiles WHERE name='bot_policy'",
        ))
        .await
        .unwrap();
    assert!(policies.is_empty());
}

#[tokio::test]
async fn facts_rejects_a_corrupt_row_for_the_whole_batch() {
    let db = migrated_db().await;
    seed_bot(db.as_ref(), "ok", "public").await;
    seed_bot(db.as_ref(), "bad", "public").await;
    db.execute(DbStatement::new(
        "INSERT INTO permission_profiles \
         (bot_id,env,name,is_default,status,rules_template,revision,digest,\
          created_by,updated_by) \
         VALUES('ok','core-policy-env','bot_policy',0,'active',\
                '{\"allow_public_workflow_usage\":true}',1,'d','system','system'),\
               ('bad','core-policy-env','bot_policy',0,'active','[true]',1,'d',\
                'system','system')",
    ))
    .await
    .unwrap();
    let core = core_over(db);
    assert!(
        core.facts(&["ok".into(), "bad".into()])
            .await
            .is_err()
    );
}

#[tokio::test]
async fn core_delegates_missing_bots_without_writing() {
    let db = migrated_db().await;
    let core = core_over(db.clone());
    assert_eq!(core.ensure("absent").await.unwrap(), PolicyWrite::Missing);
    assert_eq!(core.blocking(&["absent".into()]).await.unwrap(), vec!["absent"]);
    let rows: Vec<DbRow> = db
        .query(DbStatement::new(
            "SELECT id FROM permission_profiles WHERE name='bot_policy'",
        ))
        .await
        .unwrap();
    assert!(rows.is_empty());
}

/// Fails the second standalone query, modelling a lost read on the last batch.
struct FailingSecondQueryDb {
    inner: Arc<dyn DbPlugin>,
    calls: AtomicUsize,
}

#[async_trait]
impl DbPlugin for FailingSecondQueryDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        if self.calls.fetch_add(1, Ordering::SeqCst) == 1 {
            return Err(bcs_db_api::DbError::Backend("injected last-batch fault".into()));
        }
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn execute_batch(
        &self,
        statements: Vec<DbStatement>,
    ) -> DbResult<Vec<DbExecuteResult>> {
        self.inner.execute_batch(statements).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

#[tokio::test]
async fn a_failure_in_the_last_batch_fails_the_whole_read() {
    let inner = migrated_db().await;
    let mut ids = Vec::new();
    for index in 0..101 {
        let id = format!("fault-{index:03}");
        seed_bot(inner.as_ref(), &id, "public").await;
        ids.push(id);
    }
    let failing = Arc::new(FailingSecondQueryDb {
        inner: inner.clone(),
        calls: AtomicUsize::new(0),
    });
    let core = core_over(failing);
    assert!(core.facts(&ids).await.is_err());
    // No partial success leaked into a policy write either.
    let policies = inner
        .query(DbStatement::new(
            "SELECT id FROM permission_profiles WHERE name='bot_policy'",
        ))
        .await
        .unwrap();
    assert!(policies.is_empty());
}

use std::sync::Arc;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_test_support::contract::chat_gateway::initial;
use bcs_chat_run_store::{ChatRunRepoPort, MemoryChatRunRepo, SqlChatRunRepo};
use bcs_service_api::port::repo::chat_run::ChatGatewayRepoPort;

use bcs_test_support::contract::chat_gateway as gateway;

struct CountedDb {
    inner:Arc<LocalSqliteDbPlugin>,
    calls:std::sync::Mutex<Vec<String>>,
}

async fn gateway_store() -> (Arc<CountedDb>, SqlChatRunRepo) {
    let inner = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    let db = Arc::new(CountedDb { inner, calls: Default::default() });
    let repo = SqlChatRunRepo::new(db.clone(), DbSqlFlavor::Sqlite,
        Arc::new(bcs_cache_local::InMemoryCachePlugin::new()), "test:".into(), 60_000, "test".into());
    repo.create(gateway::chat(&gateway::direct(initial(), "bootstrap"))).await.unwrap();
    db.inner.execute(DbStatement::new("DELETE FROM bcs_chat_runs")).await.unwrap();
    for sql in bcs_db_api::split_sql_statements(include_str!("../../../../migrations/sqlite/050_chat_dist_sessions.sql")) {
        db.inner.execute(DbStatement::new(sql)).await.unwrap();
    }
    db.calls.lock().unwrap().clear();
    (db, repo)
}

#[tokio::test]
async fn gateway_rounds_without_execution_tables_or_duplicate_session_writes() {
    let (db, repo) = gateway_store().await;
    gateway::chat_gateway_repo_port_contract_tests(&repo, initial()).await;
    let calls = std::mem::take(&mut *db.calls.lock().unwrap());
    assert_eq!(calls.iter().filter(|sql| sql.contains("bcs_a2a_")).count(), 0);
    assert_eq!(calls.iter().filter(|sql| sql.contains("INTO bcs_chat_dist_sessions")).count(), 1);
    assert_eq!(calls.iter().filter(|sql| sql.contains("SET dist_task_id=")).count(), 100);
    let columns = db.inner.query(DbStatement::new("SELECT name FROM pragma_table_info('bcs_chat_runs') WHERE name LIKE 'dist_%'")).await.unwrap();
    assert_eq!(columns.len(), 1);
    assert_eq!(columns[0].get_string("name").unwrap().as_deref(), Some("dist_task_id"));
    let counts = db.inner.query(DbStatement::new(
        "SELECT COUNT(*) AS runs, COUNT(DISTINCT dist_task_id) AS tasks, \
         (SELECT COUNT(*) FROM bcs_chat_dist_sessions) AS sessions FROM bcs_chat_runs")).await.unwrap();
    for (column, expected) in [("runs", 100), ("tasks", 100), ("sessions", 1)] {
        assert_eq!(counts[0].get_i64(column).unwrap(), Some(expected));
    }
    db.inner.execute(DbStatement::new("DELETE FROM bcs_chat_runs")).await.unwrap();
    assert_eq!(repo.dist_session("bcs-cli:Same", "bot").await.unwrap().as_deref(), Some("S1"));
    let other = SqlChatRunRepo::new(db.clone(), DbSqlFlavor::Sqlite,
        Arc::new(bcs_cache_local::InMemoryCachePlugin::new()), "test:".into(), 60_000, "other".into());
    assert!(other.dist_session("bcs-cli:Same", "bot").await.unwrap().is_none());
    gateway::conflicts(&repo, initial()).await;
    assert!(db.calls.lock().unwrap().iter().all(|sql| !sql.contains("bcs_a2a_")));
}

#[tokio::test]
async fn gateway_memory_retains_session_after_chat_history_cleanup() {
    let repo = MemoryChatRunRepo::new();
    gateway::chat_gateway_repo_port_contract_tests(&repo, initial()).await;
    assert_eq!(repo.delete_expired_terminal(u64::MAX, 1).await.unwrap().len(), 100);
    assert!(repo.gateway_run("gateway-0").await.unwrap().is_none());
    assert_eq!(repo.dist_session("bcs-cli:Same", "bot").await.unwrap().as_deref(), Some("S1"));
    gateway::conflicts(&repo, initial()).await;
}

#[tokio::test]
async fn first_session_claim_is_shared_across_instances_and_scoped_to_the_environment_and_bot() {
    let (db, _) = gateway_store().await;
    let cache = Arc::new(bcs_cache_local::InMemoryCachePlugin::new());
    let instance = |env: &str| SqlChatRunRepo::new(db.clone(), DbSqlFlavor::Sqlite, cache.clone(),
        "shared:".into(), 60_000, env.into());
    let first = instance("test");
    let second = instance("test");
    let owner = gateway::direct(initial(), "first");
    let mut contender = gateway::direct(initial(), "second");
    assert!(first.claim_first_session(&owner).await.unwrap());
    assert!(!second.claim_first_session(&contender).await.unwrap());
    assert!(instance("other").claim_first_session(&contender).await.unwrap());
    first.release_first_session(&owner).await.unwrap();
    assert!(second.claim_first_session(&contender).await.unwrap());
    contender.scope.bot_id = "other-bot".into();
    assert!(first.claim_first_session(&contender).await.unwrap());
}

#[tokio::test]
async fn first_task_failure_rolls_back_session_and_concurrent_mapping_cannot_overwrite() {
    let (db, repo) = gateway_store().await;
    let mut first = gateway::direct(initial(), "first");
    let mut second = gateway::direct(initial(), "second");
    for run in [&mut first, &mut second] {
        let mut row = gateway::chat(run);
        row.delivery_id = Some(run.run_id.clone());
        repo.create(row).await.unwrap();
        run.remote_task_id = Some(format!("task-{}", run.run_id));
        run.context_id = Some(format!("session-{}", run.run_id));
    }
    db.inner.execute(DbStatement::new("CREATE TRIGGER reject_task BEFORE UPDATE OF dist_task_id ON bcs_chat_runs \
        BEGIN SELECT RAISE(ABORT, 'task unavailable'); END")).await.unwrap();
    assert!(repo.bind_gateway(&first, true).await.is_err());
    assert!(repo.dist_session("bcs-cli:Same", "bot").await.unwrap().is_none());
    db.inner.execute(DbStatement::new("DROP TRIGGER reject_task")).await.unwrap();
    let (left, right) = tokio::join!(repo.bind_gateway(&first, true), repo.bind_gateway(&second, true));
    assert_ne!(left.is_ok(), right.is_ok());
    let (winner, mut other) = if left.is_ok() { (first, second) } else { (second, first) };
    assert_eq!(repo.dist_session("bcs-cli:Same", "bot").await.unwrap(), winner.context_id);
    assert!(repo.gateway_run(&other.run_id).await.unwrap().unwrap().remote_task_id.is_none());
    other.context_id = winner.context_id;
    repo.bind_gateway(&other, true).await.unwrap();
}
#[async_trait::async_trait]
impl DbPlugin for CountedDb {
    async fn query(&self, statement:DbStatement)->bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        self.calls.lock().unwrap().push(statement.sql().into());self.inner.query(statement).await
    }
    async fn execute(&self, statement:DbStatement)->bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        self.calls.lock().unwrap().push(statement.sql().into());self.inner.execute(statement).await
    }
    async fn transaction(&self, steps:Vec<bcs_db_api::DbTransactionStep>)->bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        for step in &steps {
            let statement=match step {bcs_db_api::DbTransactionStep::Query(s)|bcs_db_api::DbTransactionStep::Execute(s)=>s,
                bcs_db_api::DbTransactionStep::ExecuteChecked {statement,..}=>statement};
            self.calls.lock().unwrap().push(statement.sql().into());
        }
        self.inner.transaction(steps).await
    }
    async fn health_check(&self)->bcs_db_api::DbResult<bcs_db_api::DbHealth> {self.inner.health_check().await}
}

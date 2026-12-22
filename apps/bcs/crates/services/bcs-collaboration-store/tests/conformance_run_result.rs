use std::sync::Arc;

use bcs_collaboration_store::{MemoryCollaborationStore, MySqlCollaborationStore};
use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_service_api::StateMachineRunRepoPort;
use bcs_test_support::contract::run_result::{
    run_result_repo_port_contract_tests, state_machine_run_repo_port_contract_tests,
};

#[path = "../../../bootstrap/bcs/src/migrations/baseline.rs"]
mod baseline;

#[tokio::test]
async fn conformance_memory_run_result_repo() -> Result<(), Box<dyn std::error::Error>> {
    let store = MemoryCollaborationStore::new();
    run_result_repo_port_contract_tests(&store).await?;
    state_machine_run_repo_port_contract_tests(&store).await
}

#[tokio::test]
async fn conformance_sqlite_run_result_repo() -> Result<(), Box<dyn std::error::Error>> {
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    for &sql in baseline::SQLITE_DDL_STATEMENTS {
        db.execute(DbStatement::new(sql)).await?;
    }
    for sql in include_str!("../../../../migrations/sqlite/029_fixed_loop_runtime.sql")
        .split(';').map(str::trim).filter(|sql| !sql.is_empty())
    {
        db.execute(DbStatement::new(sql)).await?;
    }
    let store = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
    run_result_repo_port_contract_tests(&store).await?;
    state_machine_run_repo_port_contract_tests(&store).await?;
    let other = MySqlCollaborationStore::sqlite(db.clone(), "other".into());
    assert!(other.get_run("result-c").await?.is_none());
    assert!(other.run_results().ok_or("missing result repo")?.get_result("result-c").await?.is_none());
    let restarted = MySqlCollaborationStore::sqlite(db, "test".into());
    assert!(restarted.run_results().ok_or("missing result repo")?.get_result("result-c").await?.is_some());
    assert!(restarted.get_node_attempt_failure("terminal-human", "human", 0).await?.ok_or("missing failed attempt")?.human_timeout);
    Ok(())
}

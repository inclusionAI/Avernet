use bcs_bot_store::MemoryProviderStore;
use bcs_chat_run_store::a2a::DbA2aRunStore;
use bcs_db_api::DbSqlFlavor;
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_message_flow::a2a_delivery::A2aDeliveryCoreServiceImpl;
use std::sync::Arc;

#[tokio::test]
async fn conformance_a2a_delivery_core() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .unwrap();
    let runs = Arc::new(DbA2aRunStore::new(db, "test".into(), DbSqlFlavor::Sqlite));
    let core = A2aDeliveryCoreServiceImpl::new(runs, Arc::new(MemoryProviderStore::new()));
    bcs_test_support::contract::core::a2a_delivery::a2a_delivery_core_service_contract_tests(&core)
        .await;
}

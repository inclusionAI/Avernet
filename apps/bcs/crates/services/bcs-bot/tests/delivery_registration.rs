use std::sync::Arc;
#[tokio::test]
async fn registry_read_failure_is_not_a_missing_delivery_target() {
    use bcs_service_api::{BotRegistryCoreService, BotRepoPort, ServiceError};
    let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    let repo = Arc::new(bcs_bot_store::PersistentBotRepo::with_sql_flavor(
        db,
        bcs_db_api::DbSqlFlavor::Sqlite,
    ));
    assert!(repo.try_get("cold-bot").await.is_err()); // missing schema simulates registry read failure
    let error = bcs_bot::BotCore::with_repo(repo)
        .resolve_delivery_target("cold-bot")
        .await
        .unwrap_err();
    assert!(matches!(error, ServiceError::InternalError(_)), "{error}");
}

#[tokio::test]
async fn offline_local_registration_still_resolves_for_delivery() {
    use bcs_service_api::{BotDeliveryTarget, BotRegistryCoreService, BotRepoPort};
    let dir = tempfile::tempdir().unwrap();
    let first = bcs_bot_store::MemoryBotRepo::with_base_dir(dir.path().into());
    first
        .register_with_owner_and_token("offline".into(), Default::default(), "owner", "test-token")
        .await
        .unwrap();
    drop(first);
    let restarted = bcs_bot_store::MemoryBotRepo::with_base_dir(dir.path().into());
    let core = bcs_bot::BotCore::with_repo(Arc::new(restarted));
    assert!(
        matches!(core.resolve_delivery_target("offline").await.unwrap(), BotDeliveryTarget::WebSocket { bot_id } if bot_id == "offline")
    );
}

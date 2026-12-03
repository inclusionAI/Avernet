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

#[tokio::test]
async fn missing_local_gateway_binding_never_selects_websocket() {
    use bcs_bot_store::{
        MemoryBotRepo, MemoryProviderStore,
        provider::{MemoryBotProviderStore, ProviderBindingProjection},
    };
    use bcs_service_api::{
        BotDeliveryTarget, BotRegistryCoreService, ServiceError,
        bot_provider::{BotConnectionMode, BotProviderRecord},
        port::repo::bot_provider::BotProviderRepoPort,
    };
    let dir = tempfile::tempdir().unwrap();
    let make_core = || {
        let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
        let providers = Arc::new(MemoryProviderStore::new());
        let metadata = Arc::new(MemoryBotProviderStore::new(bots.clone(), providers.clone()));
        let binding = Arc::new(ProviderBindingProjection::new(
            providers.clone(),
            metadata.clone(),
            Default::default(),
        ));
        let core =
            bcs_bot::BotCore::with_provider_repos(bots, providers.clone(), providers, binding)
                .with_bot_provider_repo(metadata.clone());
        (core, metadata)
    };
    let (core, metadata) = make_core();
    for (id, mode) in [
        ("gateway", BotConnectionMode::Gateway),
        ("plugin", BotConnectionMode::Plugin),
    ] {
        metadata
            .create_provider_bot(
                BotProviderRecord {
                    bot_uuid: id.into(),
                    provider_id: "provider".into(),
                    provider_bot_ref: id.into(),
                    connection_mode: mode,
                    webhook_url: None,
                    is_deleted: false,
                },
                Default::default(),
                "owner",
                id,
            )
            .await
            .unwrap();
    }
    use bcs_service_api::types::bot_authority::{
        AuthorityActor, AuthorityMutation, OwnershipInitialization,
    };
    let scoped_gateway = BotProviderRecord {
        bot_uuid: "scoped-gateway".into(),
        provider_id: "provider".into(),
        provider_bot_ref: "scoped".into(),
        connection_mode: BotConnectionMode::Gateway,
        webhook_url: None,
        is_deleted: false,
    };
    metadata
        .create_provider_bot_with_ownership(
            scoped_gateway,
            Default::default(),
            "owner",
            "scoped",
            OwnershipInitialization {
                owner_user_id: "owner".into(),
                initial_manager_user_ids: Vec::new(),
                mutation: AuthorityMutation {
                    mutation_id: "scoped-create".into(),
                    actor: AuthorityActor::Human {
                        user_id: "owner".into(),
                    },
                },
            },
        )
        .await
        .unwrap();
    assert!(matches!(
        core.resolve_delivery_target("plugin").await.unwrap(),
        BotDeliveryTarget::WebSocket { .. }
    ));
    drop((core, metadata));
    let (restarted, _) = make_core();
    for gateway in ["gateway", "scoped-gateway"] {
        assert!(matches!(
            restarted.resolve_delivery_target(gateway).await,
            Err(ServiceError::InvalidOperation { .. })
        ));
    }
    assert!(matches!(
        restarted.resolve_abort_target("gateway").await,
        Err(ServiceError::InvalidOperation { .. })
    ));
}

#[tokio::test]
async fn rejected_provider_creation_preserves_existing_standalone_route() {
    use bcs_bot_store::{MemoryBotRepo, MemoryProviderStore, provider::MemoryBotProviderStore};
    use bcs_service_api::{
        BotDeliveryTarget, BotRegistryCoreService, BotRepoPort,
        bot_provider::{BotConnectionMode, BotProviderRecord},
        port::repo::bot_provider::BotProviderRepoPort,
    };
    let dir = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    bots.register_with_owner_and_token("ordinary".into(), Default::default(), "owner", "token")
        .await
        .unwrap();
    drop(bots);
    let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let metadata = MemoryBotProviderStore::new(bots.clone(), Arc::new(MemoryProviderStore::new()));
    assert!(
        metadata
            .create_provider_bot(
                BotProviderRecord {
                    bot_uuid: "ordinary".into(),
                    provider_id: "provider".into(),
                    provider_bot_ref: "ref".into(),
                    connection_mode: BotConnectionMode::Gateway,
                    webhook_url: None,
                    is_deleted: false
                },
                Default::default(),
                "owner",
                "other"
            )
            .await
            .is_err()
    );
    let core = bcs_bot::BotCore::with_repo(bots);
    assert!(matches!(
        core.resolve_delivery_target("ordinary").await.unwrap(),
        BotDeliveryTarget::WebSocket { .. }
    ));
}

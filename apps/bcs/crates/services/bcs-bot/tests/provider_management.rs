use std::sync::Arc;

use async_trait::async_trait;
use bcs_bot::application::ProviderManagement;
use bcs_bot::core::{BotCore, ProviderCore};
use bcs_bot_store::MemoryBotRepo;
use bcs_bot_store::provider::{MemoryBotProviderStore, MemoryProviderStore};
use bcs_service_api::{
    BotCapabilities, BotCatalogCleanupPort, BotRegistryCoreService, ChannelBindingCleanupPort,
    DeleteProviderBotChannelBindingsCommand, DeleteProviderBotCommand,
    ProviderAuthMode, ProviderBotBindingRepoPort, ProviderBotCoreService,
    ProviderCredentialRepoPort, ProviderManagementService, ProviderRepoPort,
    RegisterProviderBotCommand, RegisterProviderCommand, ServiceError, ServiceResult,
};
use bcs_test_support::NoopRelationCoreService;
use tokio::sync::Mutex;

struct TestContext {
    management: ProviderManagement,
    registry: Arc<dyn BotRegistryCoreService>,
    cleanup: Arc<RecordingCleanup>,
    catalog_cleanup: Arc<RecordingCatalogCleanup>,
    _temp_dir: tempfile::TempDir,
}

#[derive(Default)]
struct RecordingCatalogCleanup {
    deleted_bot_ids: Mutex<Vec<String>>,
    fail: Mutex<bool>,
}

#[async_trait]
impl BotCatalogCleanupPort for RecordingCatalogCleanup {
    async fn delete_bot(&self, bot_id: &str) -> ServiceResult<()> {
        if *self.fail.lock().await {
            return Err(ServiceError::InternalError(
                "catalog cleanup failure injected by test".to_string(),
            ));
        }
        self.deleted_bot_ids.lock().await.push(bot_id.to_string());
        Ok(())
    }
}

#[derive(Default)]
struct RecordingCleanup {
    deleted_bot_ids: Mutex<Vec<String>>,
    fail: Mutex<bool>,
}

#[async_trait]
impl ChannelBindingCleanupPort for RecordingCleanup {
    async fn delete_bindings_for_group(&self, _group_id: &str) -> ServiceResult<u64> {
        Ok(0)
    }

    async fn delete_bindings_for_bot(&self, bot_id: &str) -> ServiceResult<u64> {
        if *self.fail.lock().await {
            return Err(ServiceError::InternalError(
                "cleanup failure injected by test".to_string(),
            ));
        }
        self.deleted_bot_ids.lock().await.push(bot_id.to_string());
        Ok(1)
    }
}

fn test_context() -> TestContext {
    let temp_dir = tempfile::tempdir().expect("temp dir");
    let provider_store = Arc::new(MemoryProviderStore::new());
    let provider_repo: Arc<dyn ProviderRepoPort> = provider_store.clone();
    let provider_credentials: Arc<dyn ProviderCredentialRepoPort> = provider_store.clone();
    let provider_bindings: Arc<dyn ProviderBotBindingRepoPort> = provider_store.clone();
    let bot_repo = Arc::new(MemoryBotRepo::with_base_dir(temp_dir.path().to_path_buf()));
    // The production composition ALWAYS wires the Bot
    // Provider metadata (the same atomic state); the
    // retirement contract tests accordingly run on the
    // real wiring.
    let bot_providers = Arc::new(MemoryBotProviderStore::new(
        bot_repo.clone(),
        provider_store.clone(),
    ));
    let registry: Arc<dyn BotRegistryCoreService> = Arc::new(BotCore::with_provider_repos(
        bot_repo,
        provider_repo.clone(),
        provider_credentials.clone(),
        provider_bindings.clone(),
    ));
    let provider_core = Arc::new(ProviderCore::new(
        provider_repo,
        provider_credentials,
        provider_bindings,
        registry.clone(),
    )
    .with_bot_provider_repo(bot_providers));
    let provider_bot_core: Arc<dyn ProviderBotCoreService> = provider_core.clone();
    let cleanup = Arc::new(RecordingCleanup::default());
    let catalog_cleanup = Arc::new(RecordingCatalogCleanup::default());
    let management = ProviderManagement::new(
        provider_core.clone(),
        provider_bot_core,
        registry.clone(),
        Arc::new(NoopRelationCoreService),
    )
    .with_channel_binding_cleanup(cleanup.clone())
    .with_bot_catalog_cleanup(catalog_cleanup.clone());
    TestContext {
        management,
        registry,
        cleanup,
        catalog_cleanup,
        _temp_dir: temp_dir,
    }
}

#[tokio::test]
async fn unbound_legacy_delete_retries_catalog_cleanup_after_transient_failure() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    let bot_uuid = "legacy:11111111";
    ctx.registry
        .register_with_owner_and_token(
            bot_uuid.to_string(),
            BotCapabilities::default(),
            "11111111",
            "test-runtime-token",
        )
        .await
        .expect("register legacy bot without provider binding");
    *ctx.catalog_cleanup.fail.lock().await = true;
    let command = DeleteProviderBotCommand {
        allow_unbound_owner_suffixed_bot: true,
        ..delete_command(&provider_id, &admin_token, bot_uuid)
    };

    // The retirement commit precedes the cleanup: a cleanup
    // failure is the pinned `retirement_cleanup_pending` — the
    // tombstone is durable and the runtime caches are
    // invalidated (no stale-cache resurrection).
    let first = ctx.management.delete_provider_bot(command.clone()).await;
    let error = first.expect_err("cleanup failure is the pending error");
    assert!(
        format!("{error:?}").contains("retirement_cleanup_pending"),
        "the stable cleanup-pending code must surface"
    );
    assert!(ctx.registry.get(bot_uuid).await.is_none(),
        "the tombstone committed; no cache resurrection");
    assert_eq!(ctx.catalog_cleanup.deleted_bot_ids.lock().await.len(), 0);

    *ctx.catalog_cleanup.fail.lock().await = false;
    let retried = ctx
        .management
        .delete_provider_bot(command)
        .await
        .expect("retry re-derives the identity from the tombstone");

    // Idempotent: changed = false, no resurrected Bot, and the
    // cleanup ran exactly once.
    assert_eq!(retried.bot_uuid, bot_uuid);
    assert!(!retried.deleted);
    assert_eq!(
        ctx.catalog_cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[bot_uuid.to_string()]
    );
}

async fn register_provider(ctx: &TestContext) -> (String, String) {
    let registered = ctx
        .management
        .register_provider(RegisterProviderCommand { a2a: None,
                collaboration_scope: None,
            slug: None,
            name: "Provider".to_string(),
            webhook_url: Some("https://provider.example.com/bcs/webhook".to_string()),
            admin_callback_url: None,
            auth_mode: ProviderAuthMode::StaticBearer,
            created_by: "11111111".to_string(),
            protocol_version: None,
            coordination: None,
            caller_capabilities: None,
        })
        .await
        .expect("register provider");
    (registered.provider_id, registered.provider_admin_token)
}

async fn register_provider_bot(
    ctx: &TestContext,
    provider_id: &str,
    admin_token: &str,
    provider_bot_ref: &str,
) -> String {
    let outcome = ctx
        .management
        .register_provider_bot(RegisterProviderBotCommand { a2a_supported: false,
            webhook_url: None,
            provider_id: provider_id.to_string(),
            provider_admin_token: admin_token.to_string(),
            name: "Bot".to_string(),
            summary: None,
            owners: vec!["11111111".to_string()],
            provider_bot_ref: provider_bot_ref.to_string(),
            domains: Vec::new(),
            skills: Vec::new(),
            scopes: Vec::new(),
            bot_uuid: None,
            reject_existing_bot_uuid: false,
            connection_mode: bcs_service_api::ProviderBotConnectionMode::Gateway,
            avatar: bcs_service_api::types::bot_profile::AvatarChange::Keep,
        })
        .await
        .expect("register provider bot");
    outcome.bot_uuid
}

fn delete_command(provider_id: &str, admin_token: &str, provider_bot_ref: &str) -> DeleteProviderBotCommand {
    DeleteProviderBotCommand {
        provider_id: provider_id.to_string(),
        provider_admin_token: admin_token.to_string(),
        provider_bot_ref: provider_bot_ref.to_string(),
        allow_unbound_owner_suffixed_bot: false,
    }
}

#[tokio::test]
async fn delete_provider_bot_cleans_channel_bindings_for_deleted_bot() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    let bot_uuid = register_provider_bot(&ctx, &provider_id, &admin_token, "bot-ref-1").await;

    let outcome = ctx
        .management
        .delete_provider_bot(delete_command(&provider_id, &admin_token, "bot-ref-1"))
        .await
        .expect("delete provider bot");

    assert!(outcome.deleted);
    assert_eq!(outcome.bot_uuid, bot_uuid);
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[bot_uuid.clone()]
    );
    assert_eq!(
        ctx.catalog_cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[bot_uuid]
    );
}

#[tokio::test]
async fn delete_provider_bot_returns_error_when_catalog_cleanup_fails() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    register_provider_bot(&ctx, &provider_id, &admin_token, "bot-ref-1").await;
    *ctx.catalog_cleanup.fail.lock().await = true;

    let result = ctx
        .management
        .delete_provider_bot(delete_command(&provider_id, &admin_token, "bot-ref-1"))
        .await;

    assert!(result.is_err());
}

#[tokio::test]
async fn delete_provider_bot_returns_error_when_channel_binding_cleanup_fails() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    register_provider_bot(&ctx, &provider_id, &admin_token, "bot-ref-1").await;
    *ctx.cleanup.fail.lock().await = true;

    let result = ctx
        .management
        .delete_provider_bot(delete_command(&provider_id, &admin_token, "bot-ref-1"))
        .await;

    assert!(result.is_err());
}

#[tokio::test]
async fn delete_provider_bot_keeps_bindings_for_other_bots() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    let bot_uuid_1 = register_provider_bot(&ctx, &provider_id, &admin_token, "bot-ref-1").await;
    let bot_uuid_2 = register_provider_bot(&ctx, &provider_id, &admin_token, "bot-ref-2").await;
    assert_ne!(bot_uuid_1, bot_uuid_2);

    ctx.management
        .delete_provider_bot(delete_command(&provider_id, &admin_token, "bot-ref-1"))
        .await
        .expect("delete provider bot");

    let cleaned = ctx.cleanup.deleted_bot_ids.lock().await.clone();
    assert_eq!(cleaned, vec![bot_uuid_1]);
    assert!(!cleaned.contains(&bot_uuid_2));
    assert!(!cleaned.contains(&"bot-ref-1".to_string()));
    assert!(!cleaned.contains(&"bot-ref-2".to_string()));
}

#[tokio::test]
async fn delete_provider_bot_deduplicates_when_bot_uuid_equals_provider_bot_ref() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    let bot_ref = "bot_same:owner1";
    let outcome = ctx
        .management
        .register_provider_bot(RegisterProviderBotCommand {
            a2a_supported: false,
            webhook_url: None,
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            name: "Same Id Bot".to_string(),
            summary: Some("same id".to_string()),
            owners: vec!["owner1".to_string()],
            provider_bot_ref: bot_ref.to_string(),
            domains: vec![],
            skills: vec![],
            scopes: vec![],
            bot_uuid: Some(bot_ref.to_string()),
            reject_existing_bot_uuid: false,
            connection_mode: Default::default(),
            avatar: bcs_service_api::types::bot_profile::AvatarChange::Keep,
        })
        .await
        .expect("register provider bot with explicit uuid");
    assert_eq!(outcome.bot_uuid, bot_ref);

    ctx.management
        .delete_provider_bot(DeleteProviderBotCommand {
            provider_id,
            provider_admin_token: admin_token,
            provider_bot_ref: bot_ref.to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("delete provider bot");

    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[bot_ref.to_string()]
    );
}

#[tokio::test]
async fn delete_provider_bot_does_not_clean_active_foreign_bot_matching_provider_ref() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    let victim_id = "victim_bot:alice";
    ctx.registry
        .register_with_owner_and_token(
            victim_id.to_string(),
            BotCapabilities::default(),
            "alice",
            "victim-token",
        )
        .await
        .expect("seed active foreign bot");

    // Non-allowlisted provider registers a bot with a ref colliding with victim_id,
    // receiving its own random bot_uuid.
    let bot_uuid = register_provider_bot(&ctx, &provider_id, &admin_token, victim_id).await;
    assert_ne!(bot_uuid, victim_id);

    ctx.management
        .delete_provider_bot(delete_command(&provider_id, &admin_token, victim_id))
        .await
        .expect("delete provider bot");

    // Must clean only its own bot_uuid, never the active foreign bot's bindings.
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[bot_uuid]
    );
}

#[tokio::test]
async fn delete_provider_bot_cleans_unregistered_allowlisted_owner_suffixed_target_only() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;

    // Non-allowlisted provider: unregistered bot must NOT trigger channel cleanup.
    let err = ctx
        .management
        .delete_provider_bot(DeleteProviderBotCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: "unregistered:owner1".to_string(),
            allow_unbound_owner_suffixed_bot: false,
        })
        .await
        .expect_err("unregistered bot returns BotNotFound");
    assert!(matches!(err, ServiceError::BotNotFound(_)));
    assert!(ctx.cleanup.deleted_bot_ids.lock().await.is_empty());

    // Allowlisted provider with bare non-owner-suffixed ref: must NOT trigger cleanup.
    let err = ctx
        .management
        .delete_provider_bot(DeleteProviderBotCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: "default".to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect_err("unregistered bare bot returns BotNotFound");
    assert!(matches!(err, ServiceError::BotNotFound(_)));
    assert!(ctx.cleanup.deleted_bot_ids.lock().await.is_empty());

    // Allowlisted provider with owner-suffixed ref: cleans orphaned bindings and returns BotNotFound.
    let err = ctx
        .management
        .delete_provider_bot(DeleteProviderBotCommand {
            provider_id,
            provider_admin_token: admin_token,
            provider_bot_ref: "unregistered:owner1".to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect_err("unregistered bot still returns BotNotFound");
    assert!(matches!(err, ServiceError::BotNotFound(_)));
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &["unregistered:owner1".to_string()]
    );
}

#[tokio::test]
async fn delete_provider_bot_channel_bindings_enforces_scope_and_is_idempotent() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;
    let (other_provider_id, other_token) = register_provider(&ctx).await;

    // 1. Registered bot on non-allowlisted provider cleans ONLY its resolved bot_uuid
    // (never an arbitrary self-chosen provider_bot_ref).
    let bot_uuid = register_provider_bot(&ctx, &provider_id, &admin_token, "bot_a:u1").await;
    let outcome = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: "bot_a:u1".to_string(),
            allow_unbound_owner_suffixed_bot: false,
        })
        .await
        .expect("clean registered bot bindings");
    assert_eq!(outcome.deleted_count, 1);
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[bot_uuid.clone()]
    );

    // 2. Non-allowlisted provider cannot clean an unregistered bot target.
    let err = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: "missing:u1".to_string(),
            allow_unbound_owner_suffixed_bot: false,
        })
        .await
        .expect_err("non-allowlisted unregistered target rejected");
    assert!(matches!(err, ServiceError::Forbidden(_)));

    // 3. Allowlisted provider cannot clean a bare (non-owner-suffixed) unregistered target.
    let err = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: "bare_bot".to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect_err("bare bot_id rejected");
    assert!(matches!(err, ServiceError::InvalidOperation { .. }));

    // 4. Cross-provider guard: another allowlisted provider cannot clean a gateway or
    // plugin-mode bot owned by provider_id (even with an owner-suffixed bot_uuid).
    let gateway_owned_ref = "owned_gw:u1";
    ctx.management
        .register_provider_bot(RegisterProviderBotCommand {
            a2a_supported: false,
            webhook_url: None,
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            name: "Owned Gateway Bot".to_string(),
            summary: None,
            owners: vec!["u1".to_string()],
            provider_bot_ref: gateway_owned_ref.to_string(),
            domains: vec![],
            skills: vec![],
            scopes: vec![],
            bot_uuid: Some(gateway_owned_ref.to_string()),
            reject_existing_bot_uuid: false,
            connection_mode: Default::default(),
            avatar: bcs_service_api::types::bot_profile::AvatarChange::Keep,
        })
        .await
        .expect("register gateway bot with owner-suffixed uuid");
    let plugin_owned_ref = "owned_plugin:u1";
    ctx.management
        .register_provider_bot(RegisterProviderBotCommand {
            a2a_supported: false,
            webhook_url: None,
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            name: "Owned Plugin Bot".to_string(),
            summary: None,
            owners: vec!["u1".to_string()],
            provider_bot_ref: plugin_owned_ref.to_string(),
            domains: vec![],
            skills: vec![],
            scopes: vec![],
            bot_uuid: Some(plugin_owned_ref.to_string()),
            reject_existing_bot_uuid: false,
            connection_mode: bcs_service_api::bot_provider::BotConnectionMode::Plugin,
            avatar: bcs_service_api::types::bot_profile::AvatarChange::Keep,
        })
        .await
        .expect("register plugin bot with owner-suffixed uuid");

    ctx.cleanup.deleted_bot_ids.lock().await.clear();
    for foreign_ref in [gateway_owned_ref, plugin_owned_ref] {
        let err = ctx
            .management
            .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
                provider_id: other_provider_id.clone(),
                provider_admin_token: other_token.clone(),
                provider_bot_ref: foreign_ref.to_string(),
                allow_unbound_owner_suffixed_bot: true,
            })
            .await
            .expect_err("cross-provider channel-bindings cleanup rejected");
        assert!(matches!(err, ServiceError::Forbidden(_)));

        let del_err = ctx
            .management
            .delete_provider_bot(DeleteProviderBotCommand {
                provider_id: other_provider_id.clone(),
                provider_admin_token: other_token.clone(),
                provider_bot_ref: foreign_ref.to_string(),
                allow_unbound_owner_suffixed_bot: true,
            })
            .await
            .expect_err("cross-provider delete_provider_bot rejected");
        assert!(matches!(
            del_err,
            ServiceError::Forbidden(_) | ServiceError::BotNotFound(_)
        ));
    }
    assert!(ctx.cleanup.deleted_bot_ids.lock().await.is_empty());

    // 4b. Same provider can clean its own plugin-mode bot's channel bindings.
    let plugin_outcome = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: plugin_owned_ref.to_string(),
            allow_unbound_owner_suffixed_bot: false,
        })
        .await
        .expect("same provider cleans own plugin-mode bot");
    assert_eq!(plugin_outcome.deleted_count, 1);
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[plugin_owned_ref.to_string()]
    );

    // 4c. Malformed provider_bot_ref (including semicolons, spaces, traversal, overlong)
    // is rejected with InvalidOperation.
    let overlong = format!("bot:{}", "a".repeat(260));
    for bad_ref in [
        "",
        "bot_a:u1/../../x",
        "bot_a:u1 bad",
        "bot_a:u1?q=1",
        "bot_a:u1;admin=1",
        overlong.as_str(),
    ] {
        let err = ctx
            .management
            .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
                provider_id: provider_id.clone(),
                provider_admin_token: admin_token.clone(),
                provider_bot_ref: bad_ref.to_string(),
                allow_unbound_owner_suffixed_bot: true,
            })
            .await
            .expect_err("malformed provider_bot_ref rejected");
        assert!(matches!(err, ServiceError::InvalidOperation { .. }));
    }

    // 5. Allowlisted provider cleans unregistered owner-suffixed target idempotently.
    ctx.cleanup.deleted_bot_ids.lock().await.clear();
    let first = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: "unregistered:u1".to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("first cleanup");
    assert_eq!(first.deleted_count, 1);
    let second = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id,
            provider_admin_token: admin_token,
            provider_bot_ref: "unregistered:u1".to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("second idempotent cleanup");
    assert_eq!(second.deleted_count, 1);
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &["unregistered:u1".to_string(), "unregistered:u1".to_string()]
    );
}

#[tokio::test]
async fn non_allowlisted_provider_cannot_spoof_external_target_via_provider_bot_ref() {
    let ctx = test_context();
    let (attacker_provider_id, attacker_token) = register_provider(&ctx).await;

    // Non-allowlisted provider registers self-chosen provider_bot_refs colliding with
    // external unregistered owner-suffixed and bare targets (receiving random bot_uuids).
    for spoofed_ref in ["victim_unregistered:alice", "default"] {
        ctx.cleanup.deleted_bot_ids.lock().await.clear();
        let attacker_bot_uuid =
            register_provider_bot(&ctx, &attacker_provider_id, &attacker_token, spoofed_ref).await;
        assert_ne!(attacker_bot_uuid, spoofed_ref);

        let cb_outcome = ctx
            .management
            .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
                provider_id: attacker_provider_id.clone(),
                provider_admin_token: attacker_token.clone(),
                provider_bot_ref: spoofed_ref.to_string(),
                allow_unbound_owner_suffixed_bot: false,
            })
            .await
            .expect("clean own registered bot_uuid");
        assert_eq!(cb_outcome.deleted_count, 1);
        assert_eq!(
            ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
            &[attacker_bot_uuid.clone()]
        );

        ctx.cleanup.deleted_bot_ids.lock().await.clear();
        ctx.management
            .delete_provider_bot(DeleteProviderBotCommand {
                provider_id: attacker_provider_id.clone(),
                provider_admin_token: attacker_token.clone(),
                provider_bot_ref: spoofed_ref.to_string(),
                allow_unbound_owner_suffixed_bot: false,
            })
            .await
            .expect("delete own registered bot");
        assert_eq!(
            ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
            &[attacker_bot_uuid]
        );
    }
}

#[tokio::test]
async fn allowlisted_provider_extra_ref_cleanup_protects_active_independent_bot() {
    let ctx = test_context();
    let (provider_id, admin_token) = register_provider(&ctx).await;

    // Case 1: Active independent (non-provider) bot occupies `independent_victim:alice`,
    // while allowlisted provider has a distinct bot_uuid bound to that same provider_bot_ref.
    let independent_id = "independent_victim:alice";
    ctx.registry
        .register_with_owner_and_token(
            independent_id.to_string(),
            BotCapabilities::default(),
            "alice",
            "independent-token",
        )
        .await
        .expect("seed active independent bot");

    let provider_bot_uuid =
        register_provider_bot(&ctx, &provider_id, &admin_token, independent_id).await;
    assert_ne!(provider_bot_uuid, independent_id);

    ctx.cleanup.deleted_bot_ids.lock().await.clear();
    let cb_outcome = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: independent_id.to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("clean only provider bot_uuid");
    assert_eq!(cb_outcome.deleted_count, 1);
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[provider_bot_uuid.clone()]
    );

    ctx.cleanup.deleted_bot_ids.lock().await.clear();
    ctx.management
        .delete_provider_bot(DeleteProviderBotCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: independent_id.to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("delete provider bot without touching independent bot");
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[provider_bot_uuid]
    );

    // Case 2: Allowlisted provider with distinct bot_uuid and no active independent/foreign
    // bot at the owner-suffixed ref cleans both bot_uuid and provider_bot_ref.
    let alias_ref = "legacy_alias:bob";
    let alias_bot_uuid = register_provider_bot(&ctx, &provider_id, &admin_token, alias_ref).await;
    assert_ne!(alias_bot_uuid, alias_ref);

    ctx.cleanup.deleted_bot_ids.lock().await.clear();
    let alias_outcome = ctx
        .management
        .delete_provider_bot_channel_bindings(DeleteProviderBotChannelBindingsCommand {
            provider_id: provider_id.clone(),
            provider_admin_token: admin_token.clone(),
            provider_bot_ref: alias_ref.to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("allowlisted provider cleans both bot_uuid and free owner-suffixed ref");
    assert_eq!(alias_outcome.deleted_count, 2);
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[alias_bot_uuid.clone(), alias_ref.to_string()]
    );

    ctx.cleanup.deleted_bot_ids.lock().await.clear();
    ctx.management
        .delete_provider_bot(DeleteProviderBotCommand {
            provider_id,
            provider_admin_token: admin_token,
            provider_bot_ref: alias_ref.to_string(),
            allow_unbound_owner_suffixed_bot: true,
        })
        .await
        .expect("allowlisted provider delete cleans both targets");
    assert_eq!(
        ctx.cleanup.deleted_bot_ids.lock().await.as_slice(),
        &[alias_bot_uuid, alias_ref.to_string()]
    );
}

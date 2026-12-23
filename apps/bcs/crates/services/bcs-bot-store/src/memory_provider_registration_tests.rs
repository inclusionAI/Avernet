//! Controlled projection-lock ordering during ordinary multi-user admission.
#![allow(clippy::unwrap_used)]
use super::*;
use bcs_service_api::types::bot_authority::{AuthorityActor, AuthorityMutation, OwnershipInitialization};

/// Every accepted Provider registration seeds its policy in the SAME
/// registration publication, so the first eligibility read already sees it.
#[tokio::test]
async fn provider_registration_seeds_policy_before_the_first_read() {
    use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
    use bcs_service_api::types::bot_policy::BotPolicyFact;

    let dir = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let bindings = Arc::new(MemoryProviderStore::new());
    let repo = MemoryBotProviderStore::new(bots.clone(), bindings);

    // Ordinary Provider creation: public -> true.
    repo.create_provider_bot(
        BotProviderRecord {
            bot_uuid: "ordinary-policy".into(),
            provider_id: "provider".into(),
            provider_bot_ref: "ordinary-policy".into(),
            connection_mode: BotConnectionMode::Plugin,
            webhook_url: None,
            is_deleted: false,
        },
        BotCapabilities {
            name: Some("ordinary-policy".into()),
            visibility: "public".into(),
            ..Default::default()
        },
        "alice",
        "ordinary-token",
    )
    .await
    .unwrap();
    assert_eq!(
        bots.facts(&["ordinary-policy".into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: "ordinary-policy".into(),
            granted: true,
        }],
    );

    // Provider admin composite: protected -> false.
    repo.create_provider_admin_bot_with_ownership(
        BotProviderRecord {
            bot_uuid: "admin-policy".into(),
            provider_id: "provider".into(),
            provider_bot_ref: "admin-policy".into(),
            connection_mode: BotConnectionMode::Gateway,
            webhook_url: None,
            is_deleted: false,
        },
        BotCapabilities {
            name: Some("admin-policy".into()),
            visibility: "protected".into(),
            ..Default::default()
        },
        "alice",
        "admin-token",
        OwnershipInitialization {
            owner_user_id: "alice".into(),
            initial_manager_user_ids: Vec::new(),
            mutation: AuthorityMutation {
                mutation_id: "admin-policy-init".into(),
                actor: AuthorityActor::Provider {
                    provider_id: "provider".into(),
                },
            },
        },
    )
    .await
    .unwrap();
    assert_eq!(
        bots.facts(&["admin-policy".into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: "admin-policy".into(),
            granted: false,
        }],
    );
}

#[tokio::test]
async fn owned_registration_waits_for_binding_before_taking_ref_index() {
    let dir = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let bindings = Arc::new(MemoryProviderStore::new());
    let repo = MemoryBotProviderStore::new(bots, bindings.clone());
    // A single-owner insert_binding already owns this lock, and next needs refs.
    let binding_guard = bindings.bindings_by_bot.write().await;
    let record = BotProviderRecord {bot_uuid: "fresh".into(), provider_id: "provider".into(),
        provider_bot_ref: "ref".into(), connection_mode: BotConnectionMode::Gateway, webhook_url: None, is_deleted: false};
    let initialization = OwnershipInitialization {owner_user_id: "alice".into(), initial_manager_user_ids: vec!["bob".into()],
        mutation: AuthorityMutation {mutation_id: "init".into(), actor: AuthorityActor::Provider {provider_id: "provider".into()}}};
    let mut registration = Box::pin(repo.create_provider_admin_bot_with_ownership(record, BotCapabilities::default(),
        "alice", "token", initialization));
    std::future::poll_fn(|cx| {
        assert!(registration.as_mut().poll(cx).is_pending());
        std::task::Poll::Ready(())
    }).await;
    assert!(bindings.binding_ref_index.try_write().is_ok(), "registration must not pin refs before bindings");
    drop(binding_guard);
    registration.await.unwrap();
}

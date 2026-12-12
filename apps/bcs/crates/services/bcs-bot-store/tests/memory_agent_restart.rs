use bcs_bot_store::MemoryBotRepo;
use bcs_service_api::{BotCapabilities, BotRepoPort, types::agent_registration::AgentBotQuery};

#[tokio::test]
async fn offline_parent_lookup_survives_restart() {
    let dir = tempfile::tempdir().unwrap();
    let first = MemoryBotRepo::with_base_dir(dir.path().into());
    first.register_with_owner_and_token("bot-a".into(), BotCapabilities { agent_code: Some("parent".into()), ..Default::default() }, "owner", "static").await.unwrap();
    let restarted = MemoryBotRepo::with_base_dir(dir.path().into());
    let bots = restarted.query_agent_bots(&AgentBotQuery { agent_code:"parent".into(),
        bot_uuid:None, provider_id:None, cursor:None, limit:2, implicit_only:false }).await.unwrap();
    assert_eq!(bots.len(), 1);
    assert_eq!(bots[0].bot.bot_id, "bot-a");
}

#[tokio::test]
async fn provider_affiliation_cannot_become_an_implicit_bot_after_restart() {
    use std::sync::Arc;
    use bcs_bot_store::MemoryProviderStore;
    use bcs_bot_store::provider::MemoryBotProviderStore;
    use bcs_service_api::port::repo::bot_provider::BotProviderRepoPort;
    use bcs_service_api::bot_provider::{BotProviderRecord, BotConnectionMode};
    let dir = tempfile::tempdir().unwrap();
    let first = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let metadata = MemoryBotProviderStore::new(first, Arc::new(MemoryProviderStore::new()));
    metadata.create_provider_bot(BotProviderRecord {
        bot_uuid:"child".into(), provider_id:"p".into(), provider_bot_ref:"parent:a".into(),
        connection_mode:BotConnectionMode::Plugin, webhook_url:None, is_deleted:false,
    }, BotCapabilities {agent_code:Some("parent".into()),..Default::default()}, "owner","static").await.unwrap();
    let restarted = MemoryBotRepo::with_base_dir(dir.path().into());
    let snapshot = restarted.query_agent_bots(&AgentBotQuery {
        agent_code:"parent".into(),bot_uuid:None,provider_id:None,cursor:None,limit:2,implicit_only:true,
    }).await.unwrap();
    assert_eq!(snapshot[0].bot.provider_id.as_deref(),Some("p"));
    assert!(snapshot[0].provider_auth_mode.is_none());
}

#[tokio::test]
async fn launch_registration_survives_restart_but_not_retirement() {
    let dir = tempfile::tempdir().unwrap();
    let first = MemoryBotRepo::with_base_dir(dir.path().into());
    first
        .register_with_owner_and_token(
            "bot-a".into(),
            BotCapabilities {
                agent_code: Some("parent".into()),
                ..Default::default()
            },
            "owner",
            "static",
        )
        .await
        .unwrap();
    drop(first);
    let restarted = MemoryBotRepo::with_base_dir(dir.path().into());
    let matches = restarted
        .query_agent_bots(&AgentBotQuery {
            agent_code: "parent".into(),
            bot_uuid: None,
            provider_id: None,
            cursor: None,
            limit: 2,
            implicit_only: false,
        })
        .await
        .unwrap();
    let admitted = restarted
        .registered_bot_ids(&["bot-a".into()])
        .await
        .unwrap();

    assert_eq!(matches.len(), 1);
    assert!(admitted.contains("bot-a"));
    assert!(restarted.soft_delete("bot-a").await);
    drop(restarted);
    let restarted = MemoryBotRepo::with_base_dir(dir.path().into());
    assert!(
        restarted
            .registered_bot_ids(&["bot-a".into()])
            .await
            .unwrap()
            .is_empty()
    );
}

#[tokio::test]
async fn cold_registration_needs_positive_current_environment_evidence() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    let ids = ["cold".to_owned()];
    repo.register_with_owner_and_token(ids[0].clone(), Default::default(), "owner", "test-token")
        .await
        .unwrap();
    drop(repo);
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    let path = dir.path().join("cold/bot.json");
    let mut profile: serde_json::Value =
        serde_json::from_slice(&tokio::fs::read(&path).await.unwrap()).unwrap();
    profile["registration_env"] = "not-this-environment".into();
    tokio::fs::write(&path, profile.to_string()).await.unwrap();
    assert!(repo.try_get_for_delivery("cold").await.unwrap().is_none());
    profile.as_object_mut().unwrap().remove("registration_env");
    tokio::fs::write(&path, profile.to_string()).await.unwrap();
    assert!(repo.registered_bot_ids(&ids).await.unwrap().is_empty());
    tokio::fs::write(&path, b"malformed").await.unwrap();
    assert!(repo.registered_bot_ids(&ids).await.is_err());
}

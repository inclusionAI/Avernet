use bcs_channel_store::{
    MemoryChannelBindingRepo, MemoryConversationSessionRepo, MemoryImParticipantRepo,
};
use bcs_domain::{
    BindingStatus, BindingTarget, ChannelBinding, ConversationSessionMap, GroupChatScope,
    ImParticipantMap, SessionScope, Visibility,
};
use bcs_service_api::ServiceResult;
use bcs_service_api::port::repo::{
    ChannelBindingRepoPort, ConversationSessionRepoPort, ImParticipantRepoPort,
};

#[tokio::test]
async fn conversation_repo_round_trips_and_reverse_lookups_session() -> ServiceResult<()> {
    let repo = MemoryConversationSessionRepo::new();

    repo.upsert(conversation_map(
        "binding_1",
        "conv_1",
        SessionScope::Conversation,
        None,
        "session_old",
        1,
    ))
    .await?;
    repo.upsert(conversation_map(
        "binding_1",
        "conv_1",
        SessionScope::Conversation,
        None,
        "session_new",
        2,
    ))
    .await?;

    let by_key = repo
        .get("binding_1", "conv_1", SessionScope::Conversation, None)
        .await?;
    assert_eq!(
        by_key.as_ref().map(|map| map.bcs_session_id.as_str()),
        Some("session_new")
    );
    assert_eq!(by_key.as_ref().map(|map| map.last_active_at), Some(2));

    let by_session = repo.find_by_session("binding_1", "session_new").await?;
    assert_eq!(
        by_session
            .as_ref()
            .map(|map| map.im_conversation_id.as_str()),
        Some("conv_1")
    );
    let by_bcs_session = repo.list_by_bcs_session("session_new").await?;
    assert_eq!(by_bcs_session.len(), 1);
    assert_eq!(by_bcs_session[0].binding_id, "binding_1");
    assert_eq!(by_bcs_session[0].im_conversation_id, "conv_1");

    Ok(())
}

#[tokio::test]
async fn conversation_repo_lists_and_deletes_only_requested_binding() -> ServiceResult<()> {
    let repo = MemoryConversationSessionRepo::new();

    repo.upsert(conversation_map(
        "binding_1",
        "conv_1",
        SessionScope::Conversation,
        None,
        "session_1",
        1,
    ))
    .await?;
    repo.upsert(conversation_map(
        "binding_1",
        "conv_2",
        SessionScope::PerSender,
        Some("staff_a"),
        "session_2",
        2,
    ))
    .await?;
    repo.upsert(conversation_map(
        "binding_2",
        "conv_3",
        SessionScope::Conversation,
        None,
        "session_3",
        3,
    ))
    .await?;

    let binding_1 = repo.list_by_binding("binding_1").await?;
    assert_eq!(binding_1.len(), 2);

    assert_eq!(repo.delete_by_binding("binding_1").await?, 2);
    assert!(repo.list_by_binding("binding_1").await?.is_empty());
    assert_eq!(repo.list_by_binding("binding_2").await?.len(), 1);

    Ok(())
}

#[tokio::test]
async fn conversation_repo_isolates_per_sender_scope_for_same_im_conversation() -> ServiceResult<()>
{
    let repo = MemoryConversationSessionRepo::new();

    repo.upsert(conversation_map(
        "binding_1",
        "conv_group",
        SessionScope::PerSender,
        Some("staff_a"),
        "session_a",
        1,
    ))
    .await?;
    repo.upsert(conversation_map(
        "binding_1",
        "conv_group",
        SessionScope::PerSender,
        Some("staff_b"),
        "session_b",
        1,
    ))
    .await?;
    repo.upsert(conversation_map(
        "binding_1",
        "conv_group",
        SessionScope::Conversation,
        None,
        "session_shared",
        1,
    ))
    .await?;

    let staff_a = repo
        .get(
            "binding_1",
            "conv_group",
            SessionScope::PerSender,
            Some("staff_a"),
        )
        .await?;
    let staff_b = repo
        .get(
            "binding_1",
            "conv_group",
            SessionScope::PerSender,
            Some("staff_b"),
        )
        .await?;
    let shared = repo
        .get("binding_1", "conv_group", SessionScope::Conversation, None)
        .await?;

    assert_eq!(
        staff_a.as_ref().map(|map| map.bcs_session_id.as_str()),
        Some("session_a")
    );
    assert_eq!(
        staff_b.as_ref().map(|map| map.bcs_session_id.as_str()),
        Some("session_b")
    );
    assert_eq!(
        shared.as_ref().map(|map| map.bcs_session_id.as_str()),
        Some("session_shared")
    );

    Ok(())
}

#[tokio::test]
async fn conversation_repo_cleanup_only_deletes_expected_session() -> ServiceResult<()> {
    let repo = MemoryConversationSessionRepo::new();
    repo.upsert(conversation_map(
        "binding_1",
        "conv_1",
        SessionScope::Conversation,
        None,
        "session_new",
        2,
    ))
    .await?;

    assert!(
        !repo
            .delete_if_session(
                "binding_1",
                "conv_1",
                SessionScope::Conversation,
                None,
                "session_old",
            )
            .await?
    );
    assert!(
        repo.get("binding_1", "conv_1", SessionScope::Conversation, None)
            .await?
            .is_some()
    );
    assert!(
        repo.delete_if_session(
            "binding_1",
            "conv_1",
            SessionScope::Conversation,
            None,
            "session_new",
        )
        .await?
    );
    assert!(
        repo.get("binding_1", "conv_1", SessionScope::Conversation, None)
            .await?
            .is_none()
    );

    Ok(())
}

#[tokio::test]
async fn im_participant_repo_round_trips_and_replaces_external_identity() -> ServiceResult<()> {
    let repo = MemoryImParticipantRepo::new();

    repo.upsert(participant("staff_1", "human_old", Some("Old Name")))
        .await?;
    repo.upsert(participant("staff_1", "human_new", Some("New Name")))
        .await?;
    repo.upsert(participant("staff_2", "human_2", None)).await?;

    let staff_1 = repo
        .get("dingtalk".to_string(), "robot_1", "staff_1")
        .await?;
    let staff_2 = repo
        .get("dingtalk".to_string(), "robot_1", "staff_2")
        .await?;

    assert_eq!(
        staff_1.as_ref().map(|map| map.actor_id.as_str()),
        Some("human_new")
    );
    assert_eq!(
        staff_1.as_ref().and_then(|map| map.display_name.as_deref()),
        Some("New Name")
    );
    assert_eq!(
        staff_2.as_ref().map(|map| map.actor_id.as_str()),
        Some("human_2")
    );

    Ok(())
}

#[tokio::test]
async fn binding_repo_lifecycle_filters_active_bindings() -> ServiceResult<()> {
    let repo = MemoryChannelBindingRepo::new("dev");

    repo.create(binding("binding_1", "robot_1", BindingStatus::Active))
        .await?;
    repo.create(binding("binding_2", "robot_2", BindingStatus::Disabled))
        .await?;

    let created = repo.get("binding_1").await?;
    assert_eq!(
        created.as_ref().map(|binding| binding.account_ref.as_str()),
        Some("robot_1")
    );
    assert_eq!(repo.list().await?.len(), 2);

    let active = repo
        .find_active_by_account("dingtalk".to_string(), "robot_1")
        .await?;
    assert_eq!(
        active.as_ref().map(|binding| binding.id.as_str()),
        Some("binding_1")
    );

    let disabled = repo
        .find_active_by_account("dingtalk".to_string(), "robot_2")
        .await?;
    assert_eq!(disabled, None);

    repo.set_status("binding_1", false).await?;
    let inactive = repo
        .find_active_by_account("dingtalk".to_string(), "robot_1")
        .await?;
    assert_eq!(inactive, None);

    let updated_config = serde_json::json!({
        "robot_code": "robot_1",
        "client_id": "client_id",
        "client_secret": "secret",
        "send_mode": {
            "mode": "streaming_card",
            "card_template_id": "card_tpl_123",
            "fallback_message_type": "markdown"
        }
    });
    repo.set_config("binding_1", updated_config).await?;
    let updated = repo.get("binding_1").await?.expect("binding exists");
    assert_eq!(updated.config["send_mode"]["mode"], "streaming_card");
    assert_eq!(
        updated.config["send_mode"]["card_template_id"],
        "card_tpl_123"
    );

    repo.set_status("binding_2", true).await?;
    let enabled = repo
        .find_active_by_account("dingtalk".to_string(), "robot_2")
        .await?;
    assert_eq!(
        enabled.as_ref().map(|binding| binding.id.as_str()),
        Some("binding_2")
    );

    repo.delete("binding_2").await?;
    assert_eq!(repo.get("binding_2").await?, None);

    Ok(())
}

#[tokio::test]
async fn binding_repo_rejects_cross_environment_writes() -> ServiceResult<()> {
    let repo = MemoryChannelBindingRepo::new("pre");
    let mut prod_binding = binding("binding_prod", "robot_1", BindingStatus::Active);
    prod_binding.env = "prod".to_string();

    let error = repo
        .create(prod_binding)
        .await
        .expect_err("repository must reject a binding from another environment");

    assert!(error.to_string().contains("does not match repository env"));
    assert!(repo.list().await?.is_empty());

    Ok(())
}

#[tokio::test]
async fn binding_repo_lists_only_requested_target_and_optional_channel() -> ServiceResult<()> {
    let repo = MemoryChannelBindingRepo::new("dev");

    let mut group_dingtalk = binding("group_dingtalk", "robot_1", BindingStatus::Active);
    group_dingtalk.target = BindingTarget::Group {
        group_id: "group_1".to_string(),
    };
    repo.create(group_dingtalk).await?;

    let mut group_other_channel = binding(
        "group_other_channel",
        "account_2",
        BindingStatus::Active,
    );
    group_other_channel.target = BindingTarget::Group {
        group_id: "group_1".to_string(),
    };
    group_other_channel.channel_type = "test_im".to_string();
    repo.create(group_other_channel).await?;

    let mut other_group = binding("other_group", "robot_2", BindingStatus::Active);
    other_group.target = BindingTarget::Group {
        group_id: "group_2".to_string(),
    };
    repo.create(other_group).await?;

    let mut bot_binding = binding("bot_binding", "robot_3", BindingStatus::Active);
    bot_binding.target = BindingTarget::Bot {
        bot_id: "bot_1:user_1".to_string(),
    };
    repo.create(bot_binding).await?;

    let group_target = BindingTarget::Group {
        group_id: "group_1".to_string(),
    };
    let group_all_channels = repo.list_by_target(&group_target, None).await?;
    assert_eq!(group_all_channels.len(), 2);

    let group_dingtalk = repo
        .list_by_target(&group_target, Some("dingtalk"))
        .await?;
    assert_eq!(group_dingtalk.len(), 1);
    assert_eq!(group_dingtalk[0].id, "group_dingtalk");

    let bot_target = BindingTarget::Bot {
        bot_id: "bot_1:user_1".to_string(),
    };
    let bot_bindings = repo
        .list_by_target(&bot_target, Some("dingtalk"))
        .await?;
    assert_eq!(bot_bindings.len(), 1);
    assert_eq!(bot_bindings[0].id, "bot_binding");

    assert_eq!(repo.delete_by_target(&group_target).await?, 2);
    let remaining_group_bindings = repo.list_by_target(&group_target, None).await?;
    assert!(remaining_group_bindings.is_empty());
    assert_eq!(repo.list_by_target(&bot_target, None).await?.len(), 1);
    assert_eq!(
        repo.list_by_target(
            &BindingTarget::Group {
                group_id: "group_2".to_string(),
            },
            None,
        )
        .await?
        .len(),
        1
    );

    Ok(())
}

#[tokio::test]
async fn binding_repo_preserves_generic_channel_type_and_config() -> ServiceResult<()> {
    let repo = MemoryChannelBindingRepo::new("dev");
    let mut binding = binding("binding_generic", "account_1", BindingStatus::Active);
    binding.channel_type = "test_im".to_string();
    binding.config = serde_json::json!({
        "nested": {
            "secret": "raw"
        },
        "mode": "normal"
    });

    repo.create(binding).await?;
    let active = repo
        .find_active_by_account("test_im".to_string(), "account_1")
        .await?
        .expect("active binding");

    assert_eq!(active.channel_type, "test_im");
    assert_eq!(active.config["nested"]["secret"], "raw");
    assert_eq!(active.config["mode"], "normal");

    Ok(())
}

fn conversation_map(
    binding_id: &str,
    im_conversation_id: &str,
    session_scope: SessionScope,
    im_user_id: Option<&str>,
    bcs_session_id: &str,
    last_active_at: u64,
) -> ConversationSessionMap {
    ConversationSessionMap {
        binding_id: binding_id.to_string(),
        im_conversation_id: im_conversation_id.to_string(),
        im_conversation_type: "2".to_string(),
        session_scope,
        im_user_id: im_user_id.map(str::to_string),
        bcs_session_id: bcs_session_id.to_string(),
        last_active_at,
    }
}

fn participant(im_user_id: &str, actor_id: &str, display_name: Option<&str>) -> ImParticipantMap {
    ImParticipantMap {
        channel_type: "dingtalk".to_string(),
        account_ref: "robot_1".to_string(),
        im_user_id: im_user_id.to_string(),
        actor_id: actor_id.to_string(),
        display_name: display_name.map(str::to_string),
    }
}

fn binding(id: &str, account_ref: &str, status: BindingStatus) -> ChannelBinding {
    ChannelBinding {
        id: id.to_string(),
        channel_type: "dingtalk".to_string(),
        account_ref: account_ref.to_string(),
        target: BindingTarget::Group {
            group_id: "group_1".to_string(),
        },
        group_chat_scope: Some(GroupChatScope::ConversationShared),
        outbound_visibility: Visibility::FullTranscript,
        env: "dev".to_string(),
        status,
        created_by: Some("creator".to_string()),
        config: serde_json::json!({
            "robot_code": account_ref,
            "client_id": "client_id",
            "client_secret": "secret",
            "send_mode": {
                "mode": "normal",
                "message_type": "markdown"
            }
        }),
    }
}

#[tokio::test]
async fn explicit_route_survives_restart_but_never_owns_the_session() -> ServiceResult<()> {
    let dir = tempfile::tempdir()?;
    let key = conversation_map("binding", "conv", SessionScope::PerSender, Some("u"), "owned", 1);
    let repo = MemoryConversationSessionRepo::with_data_dir(dir.path().into());
    assert!(repo.switch_route(&key, None, Some("borrowed")).await?);
    let reopened = MemoryConversationSessionRepo::with_data_dir(dir.path().into());
    reopened.load_from_disk().await?;
    assert_eq!(reopened.route(&key).await?.unwrap().bcs_session_id, "borrowed");
    assert!(reopened.list_by_binding("binding").await?.is_empty());
    assert!(!reopened.switch_route(&key, Some("stale"), None).await?);
    assert!(reopened.switch_route(&key, Some("borrowed"), None).await?);
    repo.load_from_disk().await?;
    assert!(repo.route_for_session("borrowed").await?.is_none());
    Ok(())
}

#[tokio::test]
#[ignore = "requires BCS_TEST_MYSQL_URL pointing to a disposable MySQL database"]
async fn real_mysql_route_cas() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_channel_store::DbConversationSessionStore;
    use bcs_config_api::{MysqlDbConfig, StatementProtocol, mysql::MysqlConnectionConfig};
    use bcs_db_api::{DbPlugin, DbStatement};
    use bcs_db_mysql::{MysqlDbManager, MysqlDbPlugin};
    use std::sync::Arc;

    let opts = mysql_async::Opts::from_url(&std::env::var("BCS_TEST_MYSQL_URL")?)?;
    for protocol in [StatementProtocol::Text, StatementProtocol::Prepared] {
        let config = MysqlDbConfig::new().with_database(opts.db_name().unwrap())
            .with_connection(MysqlConnectionConfig {
                connection_type: "direct".into(), host: Some(opts.ip_or_hostname().to_string()),
                port: Some(opts.tcp_port()), user: opts.user().map(str::to_string),
                password: opts.pass().map(str::to_string), extra: Default::default(),
            }).with_statement_protocol(protocol);
        let manager = MysqlDbManager::new(config).await?;
        let db = Arc::new(MysqlDbPlugin::new(manager.clone(), "bcs"));
        db.execute(DbStatement::new(include_str!("../../../../migrations/mysql/056_channel_routes.sql"))).await?;
        let repo = DbConversationSessionStore::mysql(db.clone());
        let key = conversation_map("binding", "conv", SessionScope::Conversation, None, "original", 1);
        let other = conversation_map("binding", "other", SessionScope::Conversation, None, "other", 2);
        assert!(repo.switch_route(&key, None, Some("one")).await?);
        assert!(!repo.switch_route(&other, None, Some("one")).await?);
        assert!(repo.switch_route(&key, Some("one"), Some("two")).await?);
        assert!(!repo.switch_route(&key, Some("one"), None).await?);
        assert_eq!(repo.route_for_session("two").await?.unwrap().im_conversation_id, "conv");
        assert!(repo.switch_route(&key, Some("two"), None).await?);
        assert!(repo.route(&key).await?.is_none());
        db.execute(DbStatement::new("DROP TABLE bcs_channel_routes")).await?;
        manager.close().await;
    }
    Ok(())
}

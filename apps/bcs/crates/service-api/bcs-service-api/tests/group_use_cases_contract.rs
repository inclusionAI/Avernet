use bcs_domain::MessageViewScope;
use bcs_service_api::{
    CallerContext, DefaultDelivery, DmCreateCommand, DmCreateResult, GroupAddMemberCommand,
    GroupAddMemberResult, GroupCreateCommand, GroupCreateParticipantCommand, GroupDeleteCommand,
    GroupDetailResult, GroupHistoryCommand, GroupHistoryResult, GroupManagementService,
    GroupMessageHistoryService, GroupParticipantModeCommand, GroupParticipantView,
    GroupRoutingPolicyCommand, GroupStatus, GroupStatusCommand, GroupTerminateCommand,
    GroupUpdateLabelCommand, GroupUseCaseError, ParticipantMode,
    RoutingMode, RoutingPolicy, ServiceError,
};
use bcs_test_support::{NoopGroupManagementService, NoopGroupMessageHistoryService};

#[test]
fn group_create_command_carries_caller_and_members() {
    let cmd = GroupCreateCommand { catalog_labels:Default::default(),
        human_mention_notify_mode: Default::default(),
        create_initial_session: true,
        group_id: Some("group-explicit".to_string()),
        caller_actor_id: Some("human_123".to_string()),
        driver_bot_id: "driver".to_string(),
        originator: None,
        label: Some("Incident Room".to_string()),
        topic: Some("debug incident".to_string()),
        context: Some("prod checkout outage".to_string()),
        opening_message: None,
        routing_policy: Some(RoutingPolicy {
            mode: RoutingMode::Hybrid,
            default_bot_final_delivery: DefaultDelivery::SendToDriver,
            ..Default::default()
        }),
        participants: vec![
            GroupCreateParticipantCommand {
                bot_id: "driver".to_string(),
                role: Some("driver".to_string()),
                tags: Vec::new(),
                message_view_scope: None,
            },
            GroupCreateParticipantCommand {
                bot_id: "bot-a".to_string(),
                role: Some("consultant".to_string()),
                tags: Vec::new(),
                message_view_scope: None,
            },
        ],
        member_bot_ids: vec!["bot-a".to_string(), "bot-b".to_string()],
        group_kind: None,
        group_strategy: None,
        visibility: None,
        support_a2a: false,
        provisioning: false,
    };

    assert_eq!(cmd.group_id.as_deref(), Some("group-explicit"));
    assert_eq!(cmd.caller_actor_id.as_deref(), Some("human_123"));
    assert_eq!(cmd.driver_bot_id, "driver");
    assert_eq!(cmd.label.as_deref(), Some("Incident Room"));
    assert_eq!(cmd.topic.as_deref(), Some("debug incident"));
    assert_eq!(cmd.context.as_deref(), Some("prod checkout outage"));
    let routing_policy = cmd.routing_policy.as_ref().expect("typed routing policy");
    assert_eq!(routing_policy.mode, RoutingMode::Hybrid);
    assert_eq!(
        routing_policy.default_bot_final_delivery,
        DefaultDelivery::SendToDriver
    );
    assert_eq!(cmd.participants.len(), 2);
    assert_eq!(cmd.participants[1].bot_id, "bot-a");
    assert_eq!(cmd.participants[1].role.as_deref(), Some("consultant"));
    assert_eq!(cmd.member_bot_ids.len(), 2);
}

#[test]
fn dm_create_command_and_result_carry_create_or_reuse_semantics() {
    let cmd = DmCreateCommand {
        group_id: Some("dm-explicit".to_string()),
        caller_actor_id: Some("human_123".to_string()),
        driver_bot: Some("assistant".to_string()),
        target_actor_id: "assistant".to_string(),
        label: Some("Alice / Assistant".to_string()),
        topic: Some("debug incident".to_string()),
        context: Some("prod checkout outage".to_string()),
        provisioning: false,
    };
    assert_eq!(cmd.group_id.as_deref(), Some("dm-explicit"));
    assert_eq!(cmd.caller_actor_id.as_deref(), Some("human_123"));
    assert_eq!(cmd.driver_bot.as_deref(), Some("assistant"));
    assert_eq!(cmd.target_actor_id, "assistant");
    assert_eq!(cmd.topic.as_deref(), Some("debug incident"));

    let result = DmCreateResult {
        group: GroupDetailResult { catalog_labels:Default::default(),
            group_id: "dm-explicit".to_string(),
            label: cmd.label.clone(),
            status: GroupStatus::Active,
            driver_bot_id: "assistant".to_string(),
            context: cmd.context.clone(),
            opening_message: None,
            participants: Vec::new(),
            message_count: 0,
            service_group_uuid: None,
            service_mode: None,
            group_kind: bcs_service_api::GroupKind::Dm,
            dm_pair_key: Some("assistant|human_123".to_string()),
            group_strategy: Default::default(),
            created_at: 10,
            updated_at: 10,
            chat_url: None,
            context_injected: 0,
            latest_running_session_id: None,
            initial_run: None,
            originator: None,
            visibility: "private".to_string(),
            support_a2a: false,
            human_mention_notify_mode: bcs_service_api::HumanMentionNotifyMode::All,
        },
        created: false,
    };

    assert!(!result.created);
    assert_eq!(result.group.group_kind, bcs_service_api::GroupKind::Dm);
    assert_eq!(
        result.group.dm_pair_key.as_deref(),
        Some("assistant|human_123")
    );
}

#[test]
fn group_status_and_history_commands_carry_route_inputs() {
    let status = GroupStatusCommand {
        caller_actor_id: Some("driver".to_string()),
        group_id: "group-1".to_string(),
        status: "completed".to_string(),
    };
    let add_member = GroupAddMemberCommand {
        caller_actor_id: Some("driver".to_string()),
        human_actor_id: Some("human_alice".to_string()),
        group_id: "group-1".to_string(),
        bot_id: "bot-a".to_string(),
        message_view_scope: None,
    };
    let history = GroupHistoryCommand {
        caller: CallerContext::Public,
        group_id: "group-1".to_string(),
        view_bot_id: Some("bot-a".to_string()),
        limit: 50,
        before: Some(1234),
    };

    assert_eq!(status.group_id, "group-1");
    assert_eq!(status.status, "completed");
    assert_eq!(add_member.caller_actor_id.as_deref(), Some("driver"));
    assert_eq!(add_member.group_id, "group-1");
    assert_eq!(add_member.bot_id, "bot-a");
    assert_eq!(history.group_id, "group-1");
    assert_eq!(history.view_bot_id.as_deref(), Some("bot-a"));
    assert_eq!(history.limit, 50);
    assert_eq!(history.before, Some(1234));
}

#[test]
fn group_result_dtos_are_route_friendly_views() {
    let participant = GroupParticipantView {
        bot_uuid: "driver".to_string(),
        bot_name: Some("Driver Bot".to_string()),
        kind: Some(bcs_service_api::ParticipantKind::Bot),
        role: "driver".to_string(),
        actor_kind: bcs_service_api::ActorKind::Bot,
        mode: None,
        tags: Vec::new(),
        message_view_scope: MessageViewScope::Full,
    };
    let detail = GroupDetailResult { catalog_labels:Default::default(),
        group_id: "group-1".to_string(),
        label: Some("Group: debug incident".to_string()),
        status: GroupStatus::Active,
        driver_bot_id: "driver".to_string(),
        context: Some("debug incident".to_string()),
        opening_message: None,
        participants: vec![participant],
        message_count: 1,
        service_group_uuid: Some("service-group-1".to_string()),
        service_mode: Some("master_slave".to_string()),
        group_kind: bcs_service_api::GroupKind::Normal,
        dm_pair_key: None,
        group_strategy: Default::default(),
        created_at: 100,
        updated_at: 200,
        chat_url: Some("https://chat.example/group-1".to_string()),
        context_injected: 1,
        latest_running_session_id: None,
        initial_run: None,
        originator: None,
        visibility: "private".to_string(),
        support_a2a: false,
        human_mention_notify_mode: bcs_service_api::HumanMentionNotifyMode::All,
    };
    let add_member = GroupAddMemberResult {
        group_id: "group-1".to_string(),
        member: GroupParticipantView {
            bot_uuid: "bot-a".to_string(),
            bot_name: Some("Bot A".to_string()),
            kind: Some(bcs_service_api::ParticipantKind::Bot),
            role: "consultant".to_string(),
            actor_kind: bcs_service_api::ActorKind::Bot,
            mode: None,
            tags: Vec::new(),
            message_view_scope: MessageViewScope::Full,
        },
    };
    let history = GroupHistoryResult {
        group_id: "group-1".to_string(),
        messages: Vec::new(),
        limit: 50,
        before: None,
        next_before: None,
    };
    let legacy_participant = serde_json::to_value(GroupParticipantView {
        bot_uuid: "legacy-bot".to_string(),
        bot_name: None,
        kind: None,
        role: "observer".to_string(),
        actor_kind: bcs_service_api::ActorKind::Bot,
        mode: None,
        tags: Vec::new(),
        message_view_scope: MessageViewScope::Full,
    })
    .unwrap();

    assert_eq!(
        detail.participants[0].bot_name.as_deref(),
        Some("Driver Bot")
    );
    assert_eq!(detail.context_injected, 1);
    assert_eq!(add_member.member.role, "consultant");
    assert_eq!(history.messages.len(), 0);
    assert!(legacy_participant.get("bot_name").is_none());
    assert!(legacy_participant.get("type").is_none());
    assert!(legacy_participant.get("mode").is_none());
}

#[test]
fn group_use_case_errors_are_typed() {
    let invalid_status = GroupUseCaseError::InvalidGroupStatus("paused".to_string());
    let invalid_limit = GroupUseCaseError::InvalidHistoryLimit(0);

    assert!(matches!(
        invalid_status,
        GroupUseCaseError::InvalidGroupStatus(status) if status == "paused"
    ));
    assert!(matches!(
        invalid_limit,
        GroupUseCaseError::InvalidHistoryLimit(limit) if limit == 0
    ));
}

#[tokio::test]
async fn noop_group_management_service_fails_closed() {
    let service = NoopGroupManagementService;

    let created = service
        .create_group(GroupCreateCommand { catalog_labels:Default::default(),
            human_mention_notify_mode: Default::default(),
            create_initial_session: true,
            group_id: None,
            caller_actor_id: None,
            driver_bot_id: "driver".to_string(),
            originator: None,
            label: None,
            topic: Some("debug incident".to_string()),
            context: None,
            opening_message: None,
            routing_policy: None,
            participants: vec![GroupCreateParticipantCommand {
                bot_id: "bot-a".to_string(),
                role: Some("consultant".to_string()),
                tags: Vec::new(),
                message_view_scope: None,
            }],
            member_bot_ids: vec!["bot-a".to_string()],
            group_kind: None,
            group_strategy: None,
            visibility: None,
            support_a2a: false,
            provisioning: false,
        })
        .await;
    assert_not_configured(created, "group management service is not configured");

    let dm = service
        .create_dm(DmCreateCommand {
            group_id: None,
            caller_actor_id: Some("human_123".to_string()),
            driver_bot: Some("assistant".to_string()),
            target_actor_id: "assistant".to_string(),
            label: None,
            topic: None,
            context: None,
            provisioning: false,
        })
        .await;
    assert_not_configured(dm, "group management service is not configured");

    let status = service
        .update_status(GroupStatusCommand {
            caller_actor_id: None,
            group_id: "group-1".to_string(),
            status: "completed".to_string(),
        })
        .await;
    assert_not_configured(status, "group management service is not configured");

    let added = service
        .add_member(GroupAddMemberCommand {
            caller_actor_id: None,
            human_actor_id: None,
            group_id: "group-1".to_string(),
            bot_id: "bot-a".to_string(),
            message_view_scope: None,
        })
        .await;
    assert_not_configured(added, "group management service is not configured");

    let deleted = service
        .delete_group(GroupDeleteCommand {
            caller_actor_id: "driver".to_string(),
            group_id: "group-1".to_string(),
        })
        .await;
    assert_not_configured(deleted, "group management service is not configured");

    let terminated = service
        .terminate_group(GroupTerminateCommand {
            caller_actor_id: "driver".to_string(),
            group_id: "group-1".to_string(),
        })
        .await;
    assert_not_configured(terminated, "group management service is not configured");

    let label = service
        .update_label(GroupUpdateLabelCommand {
            caller_actor_id: "driver".to_string(),
            group_id: "group-1".to_string(),
            label: Some("Renamed".to_string()),
        })
        .await;
    assert_not_configured(label, "group management service is not configured");

    let routing = service
        .update_routing_policy(GroupRoutingPolicyCommand {
            caller_actor_id: Some("driver".to_string()),
            group_id: "group-1".to_string(),
            mode: Some(RoutingMode::Structured),
            default_bot_final_delivery: None,
            sender_routes: None,
        })
        .await;
    assert_not_configured(routing, "group management service is not configured");

    let mode = service
        .update_participant_mode(GroupParticipantModeCommand {
            caller_actor_id: "driver".to_string(),
            group_id: "group-1".to_string(),
            actor_id: "driver".to_string(),
            mode: ParticipantMode::Muted,
            message_view_scope: None,
        })
        .await;
    assert_not_configured(mode, "group management service is not configured");
}

#[tokio::test]
async fn noop_group_message_history_service_fails_closed() {
    let service = NoopGroupMessageHistoryService;

    let result = service
        .get_history(GroupHistoryCommand {
            caller: CallerContext::Public,
            group_id: "group-1".to_string(),
            view_bot_id: None,
            limit: 10,
            before: None,
        })
        .await;
    assert_not_configured(result, "group message history service is not configured");
}

fn assert_not_configured<T>(result: Result<T, GroupUseCaseError>, expected_message: &str) {
    assert!(matches!(
        result,
        Err(GroupUseCaseError::Service(ServiceError::InvalidOperation {
            message,
            request_id: None,
        })) if message == expected_message
    ));
}


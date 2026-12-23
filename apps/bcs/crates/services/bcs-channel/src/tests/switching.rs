use super::*;

#[tokio::test]
async fn caller_member_blocks_collaboration_before_switch_and_on_later_sends() -> TestResult {
    let h = fixture(GroupChatScope::PerSender).await?;
    *h.message_flow.caller_bot.lock().await = Some("consultant_bot".into());
    h.service.handle_inbound(verified_message("conv", "u1", "reject", "/switch target")).await?;
    assert!(h.conversation_repo.route_for_session("target").await?.is_none());
    h.service.handle_inbound(verified_message("conv", "u1", "default", "hello")).await?;
    assert_ne!(h.message_flow.web_sends.lock().await[0].session_id.as_deref(), Some("target"));

    *h.message_flow.caller_bot.lock().await = None;
    h.service.handle_inbound(verified_message("conv", "u1", "select", "/switch target")).await?;
    assert!(h.conversation_repo.route_for_session("target").await?.is_some());
    *h.message_flow.caller_bot.lock().await = Some("driver_bot".into());
    h.service.handle_inbound(verified_message("conv", "u1", "blocked", "secret")).await?;
    assert_eq!(h.message_flow.web_sends.lock().await.len(), 1);
    h.service.handle_inbound(verified_message("conv", "u1", "restore", "/switch default")).await?;
    assert!(h.conversation_repo.route_for_session("target").await?.is_none());
    Ok(())
}

fn verified_message(conv: &str, user: &str, id: &str, text: &str) -> InboundMessage {
    use bcs_domain::caller_identity_material::{
        AuthenticatedHumanCallerIngress, HumanActor, HumanCallerAuthSource,
    };
    let mut msg = group_command(conv, user, id, text);
    msg.caller_ingress = Some(AuthenticatedHumanCallerIngress::new(
        HumanActor { actor_id: format!("human_{user}"), staff_no: user.into() },
        HumanCallerAuthSource::ChannelIngress, 1000, "pre",
    ).unwrap());
    msg
}

async fn fixture(scope: GroupChatScope) -> Result<TestHarness, Box<dyn std::error::Error + Send + Sync>> {
    let group = chat_group("group_1");
    let mut participants = group.participants.clone();
    let mut human = Participant::human("human_u1", ParticipantRole::Consultant);
    human.mode = Some(ParticipantMode::Present);
    participants.push(human);
    let h = TestHarness::new(group).await?;
    let mut binding = active_binding("binding", "robot_1", BindingTarget::Bot {
        bot_id: "driver_bot".into(),
    }, Visibility::FullTranscript);
    binding.group_chat_scope = Some(scope);
    binding.created_by = Some("u1".into());
    h.binding_repo.create(binding).await?;
    h.session_repo.create("group_1", NewSessionParams {
        id: Some("target".into()), session_kind: SessionKind::Chat,
        created_by: Some("human_u1".into()), caller_principal: Some("human_u1".into()), participants, ..Default::default()
    }).await?;
    Ok(h)
}

#[tokio::test]
async fn switch_routes_and_restores_default_without_closing_target() -> TestResult {
    let h = fixture(GroupChatScope::ConversationShared).await?;
    for (id, text) in [("1", "before"), ("2", "/switch target"), ("3", "/session"), ("4", "during")] {
        h.service.handle_inbound(verified_message("conv", "u1", id, text)).await?;
    }
    let sends = h.message_flow.web_sends.lock().await;
    assert_eq!(sends.len(), 2);
    let original = sends[0].session_id.clone();
    assert_eq!(sends[1].session_id.as_deref(), Some("target"));
    assert_eq!(sends[1].group_id, "group_1");
    drop(sends);
    assert!(delivered_texts(&h).await[1].contains("target"));
    h.service.try_outbound(outbound("target", ParticipantRole::Driver, false)).await?;
    assert_eq!(h.delivery.events.lock().await.len(), 3);
    h.service.handle_inbound(verified_message("conv", "u1", "5", "/switch default")).await?;
    h.service.try_outbound(outbound("target", ParticipantRole::Driver, false)).await?;
    assert_eq!(h.delivery.events.lock().await.len(), 4);
    h.service.handle_inbound(verified_message("conv", "u1", "6", "after")).await?;
    assert_eq!(h.message_flow.web_sends.lock().await[2].session_id, original);
    assert_eq!(h.session_repo.get("target").await.unwrap().status, SessionStatus::Running);
    Ok(())
}

#[tokio::test]
async fn shared_route_requires_creator_and_never_enrolls_or_closes() -> TestResult {
    let h = fixture(GroupChatScope::ConversationShared).await?;
    for msg in [
        group_command("conv", "u1", "no-auth", "/switch target"),
        verified_message("conv", "u1", "unknown", "/switch missing"),
        verified_message("conv", "u2", "other-user", "/switch target"),
        verified_message("conv", "u1", "invalid", "/switch target more"),
        verified_message("conv", "u1", "empty", "/switch"),
    ] {
        h.service.handle_inbound(msg).await?;
        assert!(h.conversation_repo.route_for_session("target").await?.is_none());
    }
    let mut ignored = verified_message("conv", "u1", "ignored", "/switch target");
    ignored.is_at_bot = false;
    h.service.handle_inbound(ignored).await?;
    assert_eq!(delivered_texts(&h).await.len(), 5);
    for (id, user, text) in [
        ("set", "u1", "/switch target"), ("repeat", "u1", "/switch target"),
        ("reset", "u2", "/switch default"), ("unauthorized", "u2", "hello"),
        ("destructive", "u1", "/new"), ("abort", "u1", "/abort"),
    ] {
        h.service.handle_inbound(verified_message("conv", user, id, text)).await?;
        assert!(h.conversation_repo.route_for_session("target").await?.is_some());
    }
    assert!(h.message_flow.web_sends.lock().await.is_empty());
    assert!(h.session_repo.added_participants.lock().await.is_empty());
    h.service.delete_binding("binding").await?;
    assert!(h.conversation_repo.route_for_session("target").await?.is_none());
    assert_eq!(h.session_repo.get("target").await.unwrap().status, SessionStatus::Running);
    Ok(())
}

#[tokio::test]
async fn per_sender_switch_isolated_and_revocation_fails_closed() -> TestResult {
    let h = fixture(GroupChatScope::PerSender).await?;
    h.service.handle_inbound(verified_message("conv", "u1", "set", "/switch target")).await?;
    for (id, conv, user) in [("first", "conv", "u1"), ("second", "conv", "u2"), ("third", "other", "u1")] {
        h.service.handle_inbound(verified_message(conv, user, id, "hello")).await?;
    }
    let sends = h.message_flow.web_sends.lock().await;
    assert_eq!(sends.len(), 3);
    assert_eq!(sends[0].session_id.as_deref(), Some("target"));
    assert_eq!(sends[0].from_actor_id, "human_u1");
    assert!(sends[0].caller_ingress.is_none());
    assert_ne!(sends[1].group_id, "group_1");
    assert_ne!(sends[2].group_id, "group_1");
    drop(sends);
    h.session_repo.sessions.lock().await.get_mut("target").unwrap()
        .participants.retain(|p| p.bot_uuid != "human_u1");
    h.service.handle_inbound(verified_message("conv", "u1", "revoked", "secret")).await?;
    assert_eq!(h.message_flow.web_sends.lock().await.len(), 3);
    let count = delivered_texts(&h).await.len();
    h.service.try_outbound(outbound("target", ParticipantRole::Driver, false)).await?;
    assert_eq!(delivered_texts(&h).await.len(), count);
    Ok(())
}

#[tokio::test]
async fn reject_wrong_target_or_busy_session() -> TestResult {
    let h = fixture(GroupChatScope::PerSender).await?;
    let original = h.session_repo.get("target").await.unwrap();
    for case in ["completed", "other-owner", "wrong-principal", "other-env", "no-bot", "dm", "workflow", "busy"] {
        let mut target = original.clone();
        let mut group = chat_group("group_1");
        match case {
            "completed" => target.status = SessionStatus::Completed,
            "other-owner" => target.created_by = Some("human_u2".into()),
            "wrong-principal" => target.caller_principal = Some("human_u2".into()),
            "other-env" => target.env = Some("prod".into()),
            "no-bot" => target.participants.retain(|p| p.bot_uuid != "driver_bot"),
            "dm" => group.group_kind = GroupKind::Dm,
            "workflow" => group.group_strategy = bcs_domain::GroupStrategy::StateMachine,
            _ => h.service.session_reset_tracker.seed_runs("target", &["busy".into()]).await,
        }
        h.service.groups.upsert(group).await?;
        h.session_repo.sessions.lock().await.insert(target.id.clone(), target);
        h.service.handle_inbound(verified_message("conv", "u1", case, "/switch target")).await?;
        assert!(h.conversation_repo.route_for_session("target").await?.is_none(), "{case}");
    }
    assert!(h.message_flow.web_sends.lock().await.is_empty());
    Ok(())
}

#[tokio::test]
async fn historical_route_suppresses_inactive_metadata_and_preserves_default() -> TestResult {
    let h = fixture(GroupChatScope::PerSender).await?;
    h.service.handle_inbound(verified_message("conv", "u1", "initial", "start")).await?;
    let sends = h.message_flow.web_sends.lock().await;
    let original = sends[0].session_id.clone().unwrap();
    let group_id = sends[0].group_id.clone();
    drop(sends);
    let mut history = h.session_repo.get(&original).await.unwrap();
    history.id = "history".into();
    h.session_repo.sessions.lock().await.insert(history.id.clone(), history);
    h.service.handle_inbound(verified_message("conv", "u1", "set", "/switch history")).await?;
    h.service.handle_inbound(verified_message("conv", "u1", "next", "continue")).await?;
    assert_eq!(h.message_flow.web_sends.lock().await[1].session_id.as_deref(), Some("history"));
    let mut event = outbound(&original, ParticipantRole::Driver, false);
    event.group_id = group_id;
    h.service.try_outbound(event.clone()).await?;
    assert_eq!(delivered_texts(&h).await.len(), 1);
    h.service.handle_inbound(verified_message("conv", "u1", "reset", "/switch default")).await?;
    event.bcs_session_id = "history".into();
    h.service.try_outbound(event).await?;
    assert_eq!(delivered_texts(&h).await.len(), 2);
    Ok(())
}

#[tokio::test]
async fn session_owner_can_switch_personal_but_not_shared_route_without_binding_ownership() -> TestResult {
    for scope in [GroupChatScope::PerSender, GroupChatScope::ConversationShared] {
        let h = fixture(scope).await?;
        let mut target = h.session_repo.get("target").await.unwrap();
        target.created_by = Some("human_u2".into());
        target.caller_principal = Some("human_u2".into());
        let mut owner = Participant::human("human_u2", ParticipantRole::Consultant);
        owner.mode = Some(ParticipantMode::Present);
        target.participants.push(owner);
        h.session_repo.sessions.lock().await.insert(target.id.clone(), target);

        h.service.handle_inbound(verified_message("another-group", "u2", "set", "/switch target")).await?;
        let route = h.conversation_repo.route_for_session("target").await?;
        if scope == GroupChatScope::PerSender {
            let route = route.unwrap();
            assert_eq!(route.im_user_id.as_deref(), Some("u2"));
            assert_eq!(route.im_conversation_id, "another-group");
        } else {
            assert!(route.is_none());
            // The Binding creator is present but does not own this Session.
            h.service.handle_inbound(verified_message("another-group", "u1", "other", "/switch target")).await?;
            assert!(h.conversation_repo.route_for_session("target").await?.is_none());
        }
        assert!(h.message_flow.web_sends.lock().await.is_empty());
    }
    Ok(())
}

#[tokio::test]
async fn shared_route_preserves_sender_and_rechecks_live_bot_membership() -> TestResult {
    let h = fixture(GroupChatScope::ConversationShared).await?;
    let mut member = Participant::human("human_u2", ParticipantRole::Consultant);
    member.mode = Some(ParticipantMode::Present);
    h.session_repo.sessions.lock().await.get_mut("target").unwrap().participants.push(member);
    h.service.handle_inbound(verified_message("conv", "u1", "set", "/switch target")).await?;
    h.service.handle_inbound(verified_message("conv", "u2", "next", "continue")).await?;
    let sends = h.message_flow.web_sends.lock().await;
    assert_eq!(sends[0].from_actor_id, "human_u2");
    assert_eq!(sends[0].session_id.as_deref(), Some("target"));
    drop(sends);

    let mut group = chat_group("group_1");
    group.participants.retain(|p| p.bot_uuid != "driver_bot");
    h.service.groups.upsert(group).await?;
    h.service.handle_inbound(verified_message("conv", "u2", "blocked", "continue")).await?;
    assert_eq!(h.message_flow.web_sends.lock().await.len(), 1);
    let count = delivered_texts(&h).await.len();
    h.service.try_outbound(outbound("target", ParticipantRole::Driver, false)).await?;
    assert_eq!(delivered_texts(&h).await.len(), count);
    h.service.handle_inbound(verified_message("conv", "u1", "restore", "/switch default")).await?;
    assert!(h.conversation_repo.route_for_session("target").await?.is_none());
    Ok(())
}

#[tokio::test]
async fn per_message_reply_survives_disabling_the_flag_before_completion() -> TestResult {
    pending_per_message_reply(false).await
}

#[tokio::test]
async fn per_message_reply_survives_a_subsequent_switch() -> TestResult {
    pending_per_message_reply(true).await
}

async fn pending_per_message_reply(switch: bool) -> TestResult {
    let h = fixture(GroupChatScope::PerSender).await?;
    let mut config = dingtalk_config("robot_1");
    config[GROUP_CHAT_NEW_SESSION_CONFIG] = serde_json::json!(true);
    h.service.update_binding_config("binding", config.clone()).await?;
    for id in ["first", "second"] {
        *h.message_flow.active_run_ids.lock().await = vec![format!("run-{id}")];
        h.service.handle_inbound(verified_message("conv", "u1", id, "question")).await?;
    }
    let sends = h.message_flow.web_sends.lock().await;
    let first = sends[0].session_id.as_deref().unwrap();
    assert_ne!(Some(first), sends[1].session_id.as_deref());
    config[GROUP_CHAT_NEW_SESSION_CONFIG] = serde_json::json!(false);
    h.service.update_binding_config("binding", config).await?;
    let mut event = outbound(first, ParticipantRole::Driver, false);
    event.group_id = sends[0].group_id.clone();
    event.run_id = "run-first".into();
    event.source_im_message_id = Some("first".into());
    let mut latest = outbound(sends[1].session_id.as_deref().unwrap(), ParticipantRole::Driver, false);
    latest.group_id = event.group_id.clone();
    latest.run_id = "run-second".into();
    latest.source_im_message_id = Some("second".into());
    drop(sends);
    h.service.try_outbound(latest).await?;
    if switch {
        h.service.handle_inbound(verified_message("conv", "u1", "switch", "/switch target")).await?;
        assert!(h.conversation_repo.route_for_session("target").await?.is_some());
    }
    let before = h.delivery.events.lock().await.len();
    h.service.try_outbound(event.clone()).await?;
    event.source_im_message_id = Some("unrelated".into());
    h.service.try_outbound(event).await?;
    let events = h.delivery.events.lock().await;
    assert_eq!(events.len(), before + 1);
    assert_eq!(events[before].source_im_message_id.as_deref(), Some("first"));
    assert_eq!(events[before].im_conversation_id, "conv");
    Ok(())
}

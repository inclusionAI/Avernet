use bcs_message_flow::{BcsMessageFlow, MemoryBotRunContextStore};
use bcs_protocol::BcsFrame;
use bcs_service_api::{
    BotEventCommand, BotRunContextPort, CallerContext, ChatAbortCommand, ChatEventState,
    GroupCoreService, HumanActor, MessageFlowService, WebSendCommand,
};
use serde_json::json;
use std::sync::Arc;

#[path = "support/session.rs"]
mod session_support;
#[path = "support/creator_reconnect.rs"]
mod creator_reconnect;
#[path = "../../../test-support/message_flow_contract_support.rs"]
mod support;
use session_support::{StaticSessionManagement, test_session};

#[tokio::test]
async fn cancel_latest_queued_selects_the_calling_humans_latest_im_message() {
    use bcs_domain::{
        DeliveryType, MessageVisibilityDomain, NewMessage, SenderType,
        message_delivery::DeliveryFlowKind,
    };
    use bcs_service_api::{
        CancelLatestQueuedMessageCommand, ManagedMessageDeliveryService,
        port::repo::message_delivery::{AdmitMessageDeliveries, DeliveryAdmissionTarget},
    };

    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = support.group.get("group-1").await.unwrap();
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let service = Arc::new(
        bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()),
    );
    let flow = BcsMessageFlow::new(
        support.group,
        support.routing,
        support.registry,
        support.bot_delivery,
        support.frontend_delivery,
    )
    .with_message_repo(repo)
    .with_managed_deliveries(service.clone())
    .with_session_management(Arc::new(StaticSessionManagement::new(test_session(
        "group-1:cancel-im",
        "group-1",
        group.participants,
    ))));

    for (id, sender, source_im_message_id) in [
        ("own-old", "human_1", Some("im-old")),
        ("own-im", "human_1", Some("im-current")),
        ("other-new", "bot-observer", Some("im-other")),
        ("own-workbench", "human_1", None),
    ] {
        service
            .admit(AdmitMessageDeliveries {
                display_message: None,
                message_id: id.into(),
                flow_kind: DeliveryFlowKind::Group,
                now_ms: 100,
                expire_at_ms: None,
                event: None,
                message: NewMessage {
                    visibility_domain: MessageVisibilityDomain::Chat,
                    audience: None,
                    group_id: "group-1".into(),
                    session_id: "group-1:cancel-im".into(),
                    sender_id: sender.into(),
                    sender_type: SenderType::Human,
                    message_type: "chat".into(),
                    content: json!({"text": id, "source_im_message_id": source_im_message_id}),
                    client_msg_id: None,
                    owner_bot_id: None,
                    created_at: 100,
                    run_id: String::new(),
                },
                targets: vec![DeliveryAdmissionTarget {
                    rejection: None,
                    target_bot_id: "bot-driver".into(),
                    kind: DeliveryType::Send,
                    max_queued: 10,
                    semantic_projection_json: json!({"version": 1}),
                    run_id: None,
                }],
            })
            .await
            .unwrap();
    }

    let outcome = flow
        .cancel_latest_queued_message(CancelLatestQueuedMessageCommand {
            caller: CallerContext::Human(HumanActor {
                actor_id: "human_1".into(),
                staff_no: "1".into(),
            }),
            group_id: "group-1".into(),
            session_id: "group-1:cancel-im".into(),
        })
        .await
        .unwrap();
    assert_eq!(outcome.message_id.as_deref(), Some("own-im"));
    assert_eq!(outcome.cancelled.len(), 1);
    assert_eq!(
        outcome.cancelled[0].status,
        bcs_domain::message_delivery::MessageDeliveryStatus::Cancelled
    );
    let rows = service.snapshot(Some("group-1:cancel-im")).await.unwrap();
    assert!(rows.iter().any(|row| {
        row.source_message_id == "own-old"
            && row.state.status == bcs_domain::message_delivery::MessageDeliveryStatus::Queued
    }));
    assert!(rows.iter().any(|row| {
        row.source_message_id == "other-new"
            && row.state.status == bcs_domain::message_delivery::MessageDeliveryStatus::Queued
    }));
}

#[tokio::test]
async fn queued_relay_enforces_group_turn_limit() {
    use bcs_service_api::ManagedMessageDeliveryService;
    for all_managed in [false, true] {
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    support.group.reset_message_count("group-1").await.unwrap();
    let group = support.group.get("group-1").await.unwrap();
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let service = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    let mut limits = std::collections::BTreeMap::from([("bot-observer".into(), 10)]);
    if all_managed { limits.insert("bot-driver".into(), 10); }
    let flow = BcsMessageFlow::new(support.group.clone(), support.routing.clone(), support.registry.clone(), support.bot_delivery.clone(), support.frontend_delivery.clone())
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_group_delivery_limits(limits)
        .with_bot_relay_turn_limit(1)
        .with_session_management(Arc::new(StaticSessionManagement::new(test_session("group-1:limit", "group-1", group.participants))));
    let mut event = BotEventCommand {
        bot_id: "bot-driver".into(), run_id: "relay-1".into(), group_id: "group-1".into(),
        event_type: "chat".into(), state: ChatEventState::Final, bcs_session_id: Some("group-1:limit".into()),
        event_payload: json!({"message":{"role":"assistant","content":[{"type":"text","text":"@Observer 请检查"}]}}),
    };
    flow.handle_bot_event(event.clone()).await.unwrap();
    assert_eq!(support.group.message_count("group-1").await.unwrap(), 1);
    let count = service.snapshot(None).await.unwrap().len();
    assert!(count > 0);
    assert_eq!(support.bot_delivery.frames().await.is_empty(), all_managed);
    event.run_id = "relay-2".into();
    flow.handle_bot_event(event).await.unwrap();
    assert_eq!(support.group.get("group-1").await.unwrap().status, bcs_domain::GroupStatus::Inactive);
    assert_eq!(service.snapshot(None).await.unwrap().len(), count, "limit prevents another queued relay");
    assert_eq!(support.group.message_count("group-1").await.unwrap(), 1);
    }
}

#[tokio::test]
async fn queue_status_respects_participant_message_audience() {
    use bcs_domain::{DeliveryType, MessageAudience, MessageVisibilityDomain, MessageViewScope, NewMessage, SenderType};
    use bcs_service_api::{DeliveryStatusQuery, ManagedMessageDeliveryService};
    use bcs_service_api::port::repo::message_delivery::{AdmitMessageDeliveries, DeliveryAdmissionTarget};
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let mut group = support.group.get("group-1").await.unwrap();
    group.group_strategy = bcs_domain::GroupStrategy::ManagerWorker;
    for participant in &mut group.participants {
        if participant.bot_uuid == "human_1" { participant.message_view_scope = MessageViewScope::Participant; }
    }
    support.group.upsert(group.clone()).await.unwrap();
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let service = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    let flow = BcsMessageFlow::new(support.group.clone(), support.routing.clone(), support.registry.clone(), support.bot_delivery.clone(), support.frontend_delivery.clone())
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_session_management(Arc::new(StaticSessionManagement::new(test_session("group-1:visibility", "group-1", group.participants))));
    for (id, audience, allowed) in [
        ("hidden", MessageAudience::FullOnly, false),
        ("public", MessageAudience::Public, true),
        ("directed", MessageAudience::directed(["human_1"]).unwrap(), true),
    ] {
        service.admit(AdmitMessageDeliveries {
            display_message: None, message_id: id.into(), flow_kind: bcs_domain::message_delivery::DeliveryFlowKind::Group,
            now_ms: 100, expire_at_ms: None, event: None,
            message: NewMessage { group_id: "group-1".into(), session_id: "group-1:visibility".into(),
                sender_id: "bot-driver".into(), sender_type: SenderType::Bot, message_type: "chat".into(),
                content: json!({"text":id}), client_msg_id: Some(id.into()), owner_bot_id: None,
                created_at: 100, run_id: id.into(), visibility_domain: MessageVisibilityDomain::ManagerWorker, audience: Some(audience) },
            targets: vec![DeliveryAdmissionTarget { rejection: None, target_bot_id: "bot-observer".into(), kind: DeliveryType::Inject,
                max_queued: 10, semantic_projection_json: json!({"version":1}), run_id: None,}],
        }).await.unwrap();
        let result = flow.query_message_deliveries(DeliveryStatusQuery {
            caller: CallerContext::Human(HumanActor { actor_id: "human_1".into(), staff_no: "1".into() }),
            session_id: "group-1:visibility".into(), message_ids: vec![id.into()], client_msg_id: None,
        }).await;
        assert_eq!(result.is_ok(), allowed, "{id}: {result:?}");
    }
}

#[tokio::test]
async fn conformance_live_group_admission_uses_defaults_and_blocks_drain_bypass() {
    use bcs_config_api::message_delivery::{DeliveryPolicy, BotDeliveryMode};
    use bcs_message_flow::{delivery_policy::LiveDeliveryPolicy, managed_delivery::ManagedMessageDelivery};
    use bcs_service_api::{HumanActor, ManagedMessageDeliveryService};
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = support.group.get("group-1").await.unwrap();
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let live = Arc::new(LiveDeliveryPolicy::new(repo.clone(), Default::default()));
    live.scheduler_available.store(true, std::sync::atomic::Ordering::SeqCst);
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()).with_policy(live.clone()));
    let mut flow = BcsMessageFlow::new(support.group.clone(), support.routing.clone(), support.registry.clone(), support.bot_delivery.clone(), support.frontend_delivery.clone())
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_session_management(Arc::new(StaticSessionManagement::new(test_session("group-1:live", "group-1", group.participants.clone()))));
    flow.delivery_policy = Some(live.clone());
    let admin = || CallerContext::Human(HumanActor { actor_id: "human_operator".into(), staff_no: "operator".into() });
    let mut policy = DeliveryPolicy::default();
    policy.flow_enabled.group = true;
    policy.flow_enabled.system = true;
    policy.defaults.mode = BotDeliveryMode::Enforce;
    policy.defaults.max_queued = 1;
    flow.replace_delivery_policy(admin(), 0, policy.clone()).await.unwrap();
    let command = WebSendCommand {
        caller_execution: None,
        caller: CallerContext::Human(HumanActor { actor_id: "human_1".into(), staff_no: "1".into() }),
        group_id: "group-1".into(), session_id: Some("group-1:live".into()), from_actor_id: "human_1".into(),
        from_name: None, message: "live defaults".into(), mentions: vec!["bot-driver".into()], attachments: None,
        thinking: None, idempotency_key: Some("live-1".into()), source_im_message_id: None, channel_sender_identity: None,
        sender_conn_id: None, provider_bypass_headers: vec![],
    };
    let first = flow.handle_web_send(command.clone()).await.unwrap().queue_admission.unwrap();
    assert_eq!(first.deliveries.len(), 2, "defaults cover both unlisted Bots");
    assert!(support.bot_delivery.frames().await.is_empty(), "managed ingress must not send directly");
    policy.flow_enabled.group = false;
    policy.flow_enabled.system = false;
    flow.replace_delivery_policy(admin(), 1, policy).await.unwrap();
    let mut next = command;
    next.idempotency_key = Some("live-2".into());
    assert!(flow.handle_web_send(next.clone()).await.is_err_and(|e| e.to_string().contains("queue_draining")));
    assert_eq!(service.snapshot(None).await.unwrap().len(), 2);
    let legacy_targets = [bcs_service_api::RoutingTarget {
        bot_uuid: "bot-driver".into(), url: String::new(), is_driver: true,
        delivery_type: bcs_domain::DeliveryType::Send,
    }, bcs_service_api::RoutingTarget {
        bot_uuid: "bot-observer".into(), url: String::new(), is_driver: false,
        delivery_type: bcs_domain::DeliveryType::Inject,
    }];
    bcs_message_flow::queued_admission::guard_legacy_targets(&flow, &legacy_targets, Some("group-1:other")).await.unwrap();
    assert!(bcs_message_flow::queued_admission::guard_legacy_targets(&flow, &legacy_targets, None).await.is_err(), "missing canonical session stays conservative");
    assert!(service.snapshot(None).await.unwrap().iter().any(|row|
        row.state.status == bcs_domain::message_delivery::MessageDeliveryStatus::PendingContext), "another lane must not discard this lane's contexts");
    // The unmentioned observer has only an unbound Inject. Once the old Send
    // settles, that context must not permanently block legacy ingress.
    let send = service.snapshot(None).await.unwrap().into_iter()
        .find(|row| row.state.kind == bcs_domain::DeliveryType::Send).unwrap();
    service.transition(bcs_service_api::DeliveryTransitionCommand {
        delivery_id: send.delivery_id, expected_state_version: send.state.state_version,
        event: bcs_service_api::core::message_delivery::DeliveryLifecycleEvent::CancelRequested,
        now_ms: 100, request_id: None, actor_id: None, reply: None, transport_context_json: None, deadline_at_ms: None,
    }).await.unwrap();
    assert!(flow.handle_web_send(next).await.unwrap().queue_admission.is_none());
    assert!(!support.bot_delivery.frames().await.is_empty());
    assert!(service.snapshot(None).await.unwrap().iter().any(|row|
        row.state.status == bcs_domain::message_delivery::MessageDeliveryStatus::PendingContext), "unbound history survives for the observer's next Send");
}

/// Real authority chain for the manual-resolution
/// ownership leg: the fixture regsitry `created_by`
/// ("1") is mirrored as a live owner edge.
fn authority() -> Arc<dyn bcs_service_api::port::bot_authority::BotAuthorityPort> {
    let chain = bcs_test_support::lazy_authority_chain();
    chain.hook.seed_owner("bot-driver", "1");
    chain.hook
}

#[tokio::test]
async fn manual_resolution_checks_human_scope_ownership_and_version() {
    use bcs_service_api::{ManagedMessageDeliveryService, DeliveryTransitionCommand, ResolveMessageDeliveryCommand, DeliveryResolution, ServiceError};
    use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent as Event;
    use bcs_domain::message_delivery::MessageDeliveryStatus as Status;
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = support.group.get("group-1").await.unwrap();
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let service = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    let flow = BcsMessageFlow::new(support.group.clone(), support.routing.clone(), support.registry.clone(), support.bot_delivery.clone(), support.frontend_delivery.clone())
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_group_delivery_limits(std::collections::BTreeMap::from([("bot-driver".into(), 10)]))
        .with_session_management(Arc::new(StaticSessionManagement::new(test_session("group-1:resolve", "group-1", group.participants))))
        .with_bot_authority_hook(Some(authority()));
    let human = CallerContext::Human(HumanActor { actor_id: "human_1".into(), staff_no: "1".into() });
    let admitted = flow.handle_web_send(WebSendCommand {
        caller_execution: None,
        caller: human.clone(), group_id: "group-1".into(), session_id: Some("group-1:resolve".into()), from_actor_id: "human_1".into(),
        from_name: None, message: "resolve test".into(), mentions: vec!["bot-driver".into()], attachments: None,
        thinking: None, idempotency_key: Some("resolve".into()), source_im_message_id: None, channel_sender_identity: None,
        sender_conn_id: None, provider_bypass_headers: vec![],
    }).await.unwrap().queue_admission.unwrap();
    let row = service.snapshot(None).await.unwrap().into_iter().find(|r| r.state.kind == bcs_domain::DeliveryType::Send).unwrap();
    let transition = |row: &bcs_domain::message_delivery::PersistedMessageDelivery, event| DeliveryTransitionCommand {
        delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version, event,
        now_ms: chrono::Utc::now().timestamp_millis(), request_id: None, actor_id: None, reply: None,
        transport_context_json: None, deadline_at_ms: None,
    };
    let row = service.transition(transition(&row, Event::StartSend)).await.unwrap();
    let mut command = ResolveMessageDeliveryCommand {
        caller: human, session_id: row.session_id.clone(), message_id: admitted.message_id,
        delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version,
        resolution: DeliveryResolution::ConfirmedNotSent, reason: "confirmed preflight rejection".into(),
    };
    assert!(matches!(flow.resolve_message_delivery(command.clone()).await, Err(ServiceError::Conflict(_))), "cannot resolve dispatching");
    let row = service.transition(transition(&row, Event::TransportUnknown)).await.unwrap();
    assert!(matches!(flow.resolve_message_delivery(command.clone()).await, Err(ServiceError::Conflict(_))), "stale version");
    command.expected_state_version = row.state.state_version;
    let mut denied = command.clone(); denied.caller = CallerContext::Bot(bcs_service_api::BotActor { bot_uuid: "bot-driver".into() });
    assert!(matches!(flow.resolve_message_delivery(denied).await, Err(ServiceError::Forbidden(_))), "Bot cannot attest manual resolution");
    let mut denied = command.clone(); denied.caller = CallerContext::Human(HumanActor { actor_id: "outsider".into(), staff_no: "outside".into() });
    assert!(matches!(flow.resolve_message_delivery(denied).await, Err(ServiceError::Forbidden(_))));
    let mut denied = command.clone(); denied.caller = CallerContext::Human(HumanActor { actor_id: "bot-observer".into(), staff_no: "unrelated-owner".into() });
    assert!(matches!(flow.resolve_message_delivery(denied).await, Err(ServiceError::Forbidden(_))), "membership alone is insufficient");
    let mut denied = command.clone(); denied.session_id = "group-1:other".into();
    assert!(flow.resolve_message_delivery(denied).await.is_err());
    let mut denied = command.clone(); denied.reason = " ".into();
    assert!(matches!(flow.resolve_message_delivery(denied).await, Err(ServiceError::InvalidOperation { .. })));
    assert_eq!(flow.resolve_message_delivery(command.clone()).await.unwrap().status, Status::Failed);
    assert!(matches!(flow.resolve_message_delivery(command).await, Err(ServiceError::Conflict(_))));
    assert_eq!(service.active_count("bot-driver").await.unwrap(), 0);
}

#[tokio::test]
async fn private_result_reports_a_lost_creator_connection_before_send_start() {
    use bcs_message_flow::queued_group::prepare_queued_group;
    use bcs_service_api::{
        BotDeliveryCommand, BotDeliveryPort, BotDeliveryResult, BotDeliveryTarget,
        ManagedMessageDeliveryService, RunResultCommand, RunResultOutcome, RunResultPath,
        ServiceError, ServiceResult,
    };

    // The scheduler observed an online creator, but no connection can be pinned.
    struct LostConnection;
    #[async_trait::async_trait]
    impl BotDeliveryPort for LostConnection {
        async fn is_available(&self, _: &BotDeliveryTarget) -> bool { true }
        async fn deliver(&self, _: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
            panic!("preparation must not send")
        }
    }

    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = support.group.get("group-1").await.unwrap();
    let session = test_session("group-1:private", "group-1", group.participants);
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let service = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    let flow = BcsMessageFlow::new(support.group, support.routing, support.registry,
        Arc::new(LostConnection), support.frontend_delivery)
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_session_management(Arc::new(StaticSessionManagement::new(session.clone())));
    let notice = RunResultCommand {
        session_id: session.id, group_id: session.group_id, creator_bot_id: "bot-driver".into(),
        run_id: "private".into(), content: "[State Machine Run Result]\n{\"run_id\":\"private\"}".into(),
        created_at_ms: 1,
    };
    assert!(matches!(flow.publish_run_result(notice, RunResultPath::Managed, false).await.unwrap(),
        RunResultOutcome::Queued { .. }));
    let row = service.snapshot(None).await.unwrap().pop().unwrap();
    assert!(matches!(prepare_queued_group(&flow, &row, &[]).await,
        Err(ServiceError::BotNotConnected(bot)) if bot == row.target_bot_id));
}

#[tokio::test]
async fn private_result_resolution_requires_the_exact_bot_and_join_boundary_and_only_one_winner() {
    use bcs_domain::message_delivery::MessageDeliveryStatus as Status;
    use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent as Event;
    use bcs_service_api::{
        DeliveryResolution, DeliveryStatusQuery, DeliveryTransitionCommand, ManagedMessageDeliveryService,
        ResolveMessageDeliveryCommand, RunResultCommand, RunResultOutcome, RunResultPath, ServiceError,
    };

    for (events, status) in [
        (vec![Event::StartSend, Event::TransportUnknown], Status::Unknown),
        (vec![Event::StartSend, Event::CancelRequested, Event::AbortUnconfirmed], Status::CancelUnknown),
    ] {
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        let group = support.group.get("group-1").await.unwrap();
        let mut session = test_session("group-1:private", "group-1", group.participants);
        session.participants.push(bcs_domain::Participant::human("human_4", bcs_domain::ParticipantRole::Observer));
        let hook = bcs_test_support::lazy_authority_chain().hook;
        hook.seed_owner("bot-driver", "2");
        hook.seed_manager("bot-driver", "1");
        hook.seed_owner("bot-observer", "3");
        hook.seed_manager("bot-observer", "2");
        let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
        let service = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
        let mut flow = BcsMessageFlow::new(support.group, support.routing, support.registry,
            support.bot_delivery, support.frontend_delivery)
            .with_message_repo(repo).with_managed_deliveries(service.clone())
            .with_session_management(Arc::new(StaticSessionManagement::new(session.clone())))
            .with_bot_authority_hook(Some(hook));
        let notice = RunResultCommand {
            session_id: session.id.clone(), group_id: session.group_id.clone(), creator_bot_id: "bot-driver".into(),
            run_id: "private".into(), content: "[State Machine Run Result]\n{\"run_id\":\"private\"}".into(),
            created_at_ms: 1,
        };
        assert!(matches!(flow.publish_run_result(notice, RunResultPath::Managed, false).await.unwrap(),
            RunResultOutcome::Queued { .. }));
        let mut row = service.snapshot(None).await.unwrap().pop().unwrap();
        for event in events {
            row = service.transition(DeliveryTransitionCommand {
                delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version, event,
                now_ms: chrono::Utc::now().timestamp_millis(), request_id: None, actor_id: None, reply: None,
                transport_context_json: None, deadline_at_ms: None,
            }).await.unwrap();
        }
        assert_eq!(row.state.status, status);
        let seq = row.source_session_seq;
        let human = |staff: &str| CallerContext::Human(HumanActor {
            actor_id: format!("human_{staff}"), staff_no: staff.into(),
        });
        let query = |staff| DeliveryStatusQuery {
            caller: human(staff), session_id: row.session_id.clone(),
            message_ids: vec![row.source_message_id.clone()], client_msg_id: None,
        };
        let stop = |staff| ResolveMessageDeliveryCommand {
            caller: human(staff), session_id: row.session_id.clone(), message_id: row.source_message_id.clone(),
            delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version,
            resolution: DeliveryResolution::ConfirmedStopped, reason: "verified downstream stop".into(),
        };
        for (staff, joins) in [
            ("4", json!({"human_4": seq - 1})), // Membership without management.
            ("3", json!({"bot-observer": seq - 1})), // Controls only the other Bot.
            ("1", json!({"human_1": seq, "bot-driver": seq - 1})), // Joined immediately after the notice.
            ("2", json!({"bot-driver": seq, "bot-observer": seq - 1})), // Cannot borrow another Bot's join.
            ("1", json!({"human_1": seq + 1, "bot-driver": seq - 1})),
            ("2", json!({"bot-driver": seq + 1, "bot-observer": seq - 1})),
        ] {
            session.participant_join_seq = Some(joins);
            flow = flow.with_session_management(Arc::new(StaticSessionManagement::new(session.clone())));
            assert!(matches!(flow.query_message_deliveries(query(staff)).await, Err(ServiceError::Forbidden(_))));
            assert!(matches!(flow.resolve_message_delivery(stop(staff)).await, Err(ServiceError::Forbidden(_))));
        }
        assert_eq!(service.active_count("bot-driver").await.unwrap(), 1);
        session.participant_join_seq = Some(json!({"human_1": seq - 1, "bot-driver": seq - 1}));
        flow = flow.with_session_management(Arc::new(StaticSessionManagement::new(session)));
        for staff in ["1", "2"] {
            let views = flow.query_message_deliveries(query(staff)).await.unwrap();
            assert_eq!(views.len(), 1);
            assert_eq!(views[0].state_version, row.state.state_version);
            assert!(views[0].run_id.is_none() && views[0].content_preview.is_none());
        }
        let race = tokio::join!(flow.resolve_message_delivery(stop("1")), flow.resolve_message_delivery(stop("2")));
        let (resolved, actor) = match race {
            (Ok(view), Err(ServiceError::Conflict(_))) => (view, "human_1"),
            (Err(ServiceError::Conflict(_)), Ok(view)) => (view, "human_2"),
            other => panic!("expected one successful resolution and one conflict: {other:?}"),
        };
        assert_eq!((resolved.status, resolved.state_version), (Status::Cancelled, row.state.state_version + 1));
        assert!(resolved.run_id.is_none() && resolved.content_preview.is_none());
        assert_eq!(service.active_count("bot-driver").await.unwrap(), 0);
        let saved = service.snapshot(None).await.unwrap().pop().unwrap();
        let metadata = saved.transport_context_json.unwrap();
        assert_eq!(metadata["manual_resolution"]["actor_id"], actor);
        assert_eq!(metadata["manual_resolution"]["previous_state_version"], row.state.state_version);
    }
}

#[tokio::test]
async fn conformance_queued_group_preparation_and_ingress() {
    use bcs_domain::{DeliveryType, NewMessage, SenderType};
    use bcs_message_flow::queued_group::{
        QueuedGroupPreparation, QueuedGroupProjection, queued_inbound_content,
    };
    use bcs_service_api::port::repo::message_delivery::*;
    use bcs_service_api::{
        CancelMessageDeliveryCommand, DeliveryStatusQuery, DeliveryTransitionCommand,
        ManagedDeliveryPreparationService, ManagedMessageDeliveryService,
    };
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = support.group.get("group-1").await.unwrap();
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let service =
        Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    let run_context = Arc::new(MemoryBotRunContextStore::new());
    let mut flow = Arc::new(
        BcsMessageFlow::new(
            support.group.clone(),
            support.routing.clone(),
            support.registry.clone(),
            support.bot_delivery.clone(),
            support.frontend_delivery.clone(),
        )
        .with_message_repo(repo.clone())
        .with_bot_run_context(run_context.clone())
        .with_managed_deliveries(service.clone())
        .with_group_delivery_limits(std::collections::BTreeMap::from([
            ("bot-driver".into(), 10),
            ("bot-observer".into(), 10),
        ]))
        .with_session_management(Arc::new(StaticSessionManagement::new(test_session(
            "group-1:queued",
            "group-1",
            group.participants.clone(),
        )))),
    );
    Arc::get_mut(&mut flow).unwrap().delivery_queue_ttl_ms = Some(60000);
    let command = WebSendCommand {
        caller_execution: None,
        caller: CallerContext::Human(HumanActor {
            actor_id: "human_1".into(),
            staff_no: "1".into(),
        }),
        group_id: "group-1".into(),
        session_id: Some("group-1:queued".into()),
        from_actor_id: "human_1".into(),
        from_name: Some("Human One".into()),
        message: "@bot-driver 请查看文件".into(),
        mentions: vec!["bot-driver".into()],
        attachments: Some(
            serde_json::from_value(json!([{"attachment_id":"file-1", "type":"file",
            "file_name":"f.txt", "url":"https://example.invalid/queued-file", "expires_at":1}]))
            .unwrap(),
        ),
        thinking: None,
        idempotency_key: Some("queued-client".into()),
        source_im_message_id: Some("im-original".into()),
        channel_sender_identity: None,
        sender_conn_id: None,
        provider_bypass_headers: Vec::new(),
    };
    let target = bcs_service_api::RoutingTarget {
        bot_uuid: "bot-driver".into(),
        url: String::new(),
        is_driver: true,
        delivery_type: DeliveryType::Send,
    };
    let decision = bcs_service_api::RoutingDecision {
        targets: vec![target.clone()],
        mentions: vec!["bot-driver".into()],
        cleaned_message: "bot-driver 请查看文件".into(),
        hidden_mentions: Vec::new(),
    };
    let projection = QueuedGroupProjection::capture(
        &flow,
        &group,
        &command,
        &decision,
        &target,
        "Human One".into(),
        None,
    )
    .await
    .unwrap();
    let projection = serde_json::to_value(projection).unwrap();
    assert!(!projection.to_string().contains("queued-file"));
    assert!(!projection.to_string().contains("请查看文件"));
    let row = service
        .admit(AdmitMessageDeliveries {
            display_message: None,
            message_id: "queued-source".into(),
            flow_kind: bcs_domain::message_delivery::DeliveryFlowKind::Group,
            now_ms: 1,
            expire_at_ms: None,
            event: None,
            targets: vec![DeliveryAdmissionTarget { rejection: None,
                target_bot_id: "bot-driver".into(),
                kind: DeliveryType::Send,
                max_queued: 10,
                semantic_projection_json: projection, run_id: None,}],
            message: NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::Chat, audience: None,
                group_id: command.group_id.clone(),
                session_id: command.session_id.clone().unwrap(),
                sender_id: command.from_actor_id.clone(),
                sender_type: SenderType::Human,
                message_type: "chat".into(),
                content: queued_inbound_content(&command),
                client_msg_id: command.idempotency_key.clone(),
                owner_bot_id: None,
                created_at: 1,
                run_id: String::new(),
            },
        })
        .await
        .unwrap()
        .deliveries
        .remove(0);
    let mut incoming = command.clone();
    incoming.idempotency_key = Some("real-ingress-client".into());
    let admitted = flow.handle_web_send(incoming.clone()).await.unwrap();
    assert_eq!(admitted.status, "queued");
    assert!(
        admitted.bot_deliveries.is_empty(),
        "managed ingress must not call legacy transport"
    );
    let view = admitted.queue_admission.unwrap();
    assert!(
        service
            .snapshot(None)
            .await
            .unwrap()
            .iter()
            .filter(|row| row.source_message_id == view.message_id)
            .all(|row| row.expire_at_ms == Some(row.created_at_ms + 60000))
    );
    assert_eq!(view.deliveries.len(), 2);
    assert!(!view.duplicate);
    let repeated = flow
        .handle_web_send(incoming)
        .await
        .unwrap()
        .queue_admission
        .unwrap();
    assert!(repeated.duplicate);
    assert_eq!(repeated.message_id, view.message_id);
    assert_eq!(service.snapshot(None).await.unwrap().len(), 3);
    let preparer = QueuedGroupPreparation {
        flow: Arc::downgrade(&flow),
        deliveries: service.clone(),
    };
    bcs_test_support::contract::application::message_delivery::managed_delivery_preparation_service_contract_tests(&preparer, &row).await.unwrap();
    let mut prepared = preparer.prepare(&row).await.unwrap();
    let wire = serde_json::to_value(&prepared.command.frame)
        .unwrap()
        .to_string();
    assert!(
        wire.contains("https://example.invalid/queued-file"),
        "queue must not drop the original URL, even when expired"
    );
    assert!(wire.contains("请查看文件"));
    assert_eq!(
        prepared.transport_context_json["connection_id"],
        "test-connection-bot-driver"
    );
    let started = service
        .transition(DeliveryTransitionCommand {
            delivery_id: row.delivery_id.clone(),
            expected_state_version: row.state.state_version,
            event: bcs_service_api::core::message_delivery::DeliveryLifecycleEvent::StartSend,
            now_ms: 2,
            request_id: None,
            actor_id: None,
            reply: None,
            transport_context_json: Some(prepared.transport_context_json),
            deadline_at_ms: Some(i64::MAX),
        })
        .await
        .unwrap();
    if let BcsFrame::Request(frame) = &mut prepared.command.frame {
        frame.id = started.request_id.clone().unwrap();
    }
    preparer
        .before_send(&started, &prepared.command)
        .await
        .unwrap();
    let active = run_context
        .find_active_run(started.request_id.as_deref().unwrap())
        .await
        .unwrap()
        .unwrap();
    assert_eq!(active.canonical_run_id, started.run_id.clone().unwrap());
    assert_eq!(
        active.downstream_run_id, active.canonical_run_id,
        "request nonce is not an engine run id"
    );
    let abort = preparer.prepare_abort(&started).await.unwrap();
    assert_eq!(
        Some(abort.session_id.as_str()),
        active.downstream_session_key.as_deref()
    );
    assert_eq!(abort.run_id, started.run_id);
    let final_event = BotEventCommand {
        bot_id: "bot-driver".into(),
        run_id: started.run_id.clone().unwrap(),
        group_id: "group-1".into(),
        event_type: "chat".into(),
        state: ChatEventState::Final,
        bcs_session_id: Some("group-1:queued".into()),
        event_payload: json!({"message":{"role":"assistant","content":[{"type":"text","text":"@Observer 收到，请检查"}]}}),
    };
    let count_before = support.group.message_count("group-1").await.unwrap();
    let terminal = flow.handle_bot_event(final_event.clone()).await.unwrap();
    assert_eq!(support.group.message_count("group-1").await.unwrap(), count_before + 1,
        "queued reply advances the relay limit once");
    assert!(
        terminal.bot_deliveries.is_empty(),
        "reply routing must also avoid legacy sends for queued targets"
    );
    let after_terminal = service.snapshot(None).await.unwrap();
    assert_eq!(
        after_terminal
            .iter()
            .find(|d| d.delivery_id == started.delivery_id)
            .unwrap()
            .state
            .status,
        bcs_domain::message_delivery::MessageDeliveryStatus::Completed
    );
    let reply_delivery = after_terminal
        .iter()
        .find(|d| {
            d.source_message_id != view.message_id
                && d.source_message_id != "queued-source"
                && d.target_bot_id == "bot-observer"
        })
        .unwrap();
    assert_eq!(reply_delivery.state.kind, DeliveryType::Send);
    assert_eq!(
        reply_delivery.state.status,
        bcs_domain::message_delivery::MessageDeliveryStatus::Queued
    );
    let reply_frame = preparer.prepare(reply_delivery).await.unwrap();
    let reply_json = serde_json::to_value(reply_frame.command.frame)
        .unwrap()
        .to_string();
    assert!(reply_json.contains("assistant"));
    assert!(reply_json.contains("请检查"));
    assert!(
        !reply_json.contains("https://example.invalid/queued-file"),
        "inject file permissions must survive context binding"
    );
    flow.handle_bot_event(final_event).await.unwrap();
    assert_eq!(support.group.message_count("group-1").await.unwrap(), count_before + 1,
        "duplicate final must not count the relay twice");
    assert_eq!(
        service.snapshot(None).await.unwrap().len(),
        after_terminal.len(),
        "duplicate final must not readmit reply targets"
    );
    let query = DeliveryStatusQuery {
        caller: command.caller.clone(),
        session_id: "group-1:queued".into(),
        message_ids: Vec::new(),
        client_msg_id: Some("real-ingress-client".into()),
    };
    let statuses = flow.query_message_deliveries(query.clone()).await.unwrap();
    assert_eq!(statuses.len(), 2);
    assert!(
        !serde_json::to_string(&statuses)
            .unwrap()
            .contains("queued-file")
    );
    let mut forbidden = query;
    forbidden.caller = CallerContext::Human(HumanActor {
        actor_id: "outsider".into(),
        staff_no: "outsider".into(),
    });
    assert!(flow.query_message_deliveries(forbidden).await.is_err());
    // Scope abort affects only active work, not the queued user message or
    // its pending/bound context. It uses the durable identity after cache loss.
    let mut reply_frame = preparer.prepare(reply_delivery).await.unwrap();
    let active_reply = service
        .transition(DeliveryTransitionCommand {
            delivery_id: reply_delivery.delivery_id.clone(),
            expected_state_version: reply_delivery.state.state_version,
            event: bcs_service_api::core::message_delivery::DeliveryLifecycleEvent::StartSend,
            now_ms: reply_delivery.available_at_ms,
            request_id: None,
            actor_id: None,
            reply: None,
            transport_context_json: Some(reply_frame.transport_context_json),
            deadline_at_ms: Some(i64::MAX),
        })
        .await
        .unwrap();
    if let BcsFrame::Request(frame) = &mut reply_frame.command.frame {
        frame.id = active_reply.request_id.clone().unwrap();
    }
    preparer
        .before_send(&active_reply, &reply_frame.command)
        .await
        .unwrap();
    let scope_abort = flow
        .handle_chat_abort(ChatAbortCommand {
            caller: command.caller.clone(),
            group_id: "group-1".into(),
            session_id: "group-1:queued".into(),
            bot_id: "bot-observer".into(),
            run_id: None,
        })
        .await
        .unwrap();
    assert_eq!(
        scope_abort.aborted_run_ids,
        vec![active_reply.run_id.clone().unwrap()]
    );
    assert!(scope_abort.failures.is_empty());
    let cancelled = flow
        .cancel_message_deliveries(CancelMessageDeliveryCommand {
            caller: command.caller.clone(),
            session_id: "group-1:queued".into(),
            message_id: view.message_id,
            delivery_id: None,
        })
        .await
        .unwrap();
    assert!(cancelled.iter().any(
        |r| r.delivery.status == bcs_domain::message_delivery::MessageDeliveryStatus::Cancelled
    ));
    assert_eq!(
        support.bot_delivery.aborts().await.len(),
        1,
        "queued cancellation must not issue chat.abort"
    );
}

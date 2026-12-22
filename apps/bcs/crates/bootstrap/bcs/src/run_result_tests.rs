use super::*;
use bcs_service_api::{
    BotActor, CallerContext, DeliveryType, HumanActor, RunResultCommand,
    RunResultOutcome as Outcome, RunResultPath as Path, ServiceError,
    application::message_delivery::DeliveryStatusQuery,
};

fn command() -> RunResultCommand {
    RunResultCommand {
        group_id: "group-1".into(),
        session_id: "group-1:result".into(),
        run_id: "run-1".into(),
        // The current driver differs from the original creator.
        creator_bot_id: "bot-observer".into(),
        content: "[State Machine Run Result]\n{\"run_id\":\"run-1\",\"reason\":\"node_failed\"}".into(),
        created_at_ms: 123,
    }
}

#[tokio::test]
async fn replay_reconciles_one_private_creator_send_and_does_not_leak_previews() {
    let (publisher, messages, managed, delivery, flow) = publication_fixture(true).await;
    let cmd = command();
    let path = publisher.run_result_path(&cmd).await.unwrap();
    assert_eq!(path, Path::Managed);
    assert_eq!(publisher.publish_run_result(cmd.clone(), path, true).await.unwrap(), Outcome::Missing);
    let (a, b) = tokio::join!(
        publisher.publish_run_result(cmd.clone(), path, false),
        publisher.publish_run_result(cmd.clone(), path, false),
    );
    let rows = managed.snapshot(None).await.unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    let accepted = Outcome::Queued { delivery_id: row.delivery_id.clone() };
    assert_eq!(a.unwrap(), accepted);
    assert_eq!(b.unwrap(), accepted);
    assert_eq!(publisher.publish_run_result(cmd.clone(), path, true).await.unwrap(), accepted);
    assert_eq!(publisher.publish_run_result(cmd.clone(), Path::Direct, false).await.unwrap(), Outcome::Conflict);
    assert_eq!(row.source_message_id, "run-result:run-1");
    assert_eq!(row.target_bot_id, cmd.creator_bot_id);
    assert_eq!(row.state.kind, DeliveryType::Send);
    assert_ne!(row.run_id.as_ref(), Some(&cmd.run_id));
    assert!(!row.semantic_projection_json.to_string().contains("node_failed"));
    assert!(delivery.frames().await.is_empty());
    let source = messages.get_message_by_id(&cmd.session_id, &row.source_message_id).await.unwrap().unwrap();
    assert_eq!(source.sender_type, SenderType::System);
    assert_eq!(source.message_type, "run_result");
    assert_eq!(source.audience, Some(MessageAudience::directed(["bot-observer"]).unwrap()));
    assert_eq!(source.visibility_domain, Some(MessageVisibilityDomain::StateMachine));
    assert_eq!(source.content, serde_json::json!({"text":cmd.content}));
    for caller in [
        CallerContext::Human(HumanActor { actor_id: "human_1".into(), staff_no: "1".into() }),
        CallerContext::Bot(BotActor { bot_uuid: "bot-driver".into() }),
        CallerContext::Bot(BotActor { bot_uuid: "bot-observer".into() }),
    ] {
        let result = flow.query_message_deliveries(DeliveryStatusQuery {
            caller, session_id: cmd.session_id.clone(), message_ids: vec![row.source_message_id.clone()],
            client_msg_id: None,
        }).await;
        assert!(matches!(result, Err(ServiceError::Forbidden(_))));
    }
    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
        flow: Arc::downgrade(&flow), deliveries: managed,
    };
    let prepared = preparer.prepare(row).await.unwrap();
    let wire = serde_json::to_value(&prepared.command.frame).unwrap();
    assert_eq!(wire["method"], "chat.send");
    assert!(wire.to_string().contains("node_failed"));
    assert!(delivery.deliver(prepared.command).await.unwrap().delivered);
    assert_eq!(delivery.targets().await[0].bot_id(), cmd.creator_bot_id);
    let mut forged = row.clone();
    forged.target_bot_id = "bot-driver".into();
    assert!(preparer.prepare(&forged).await.is_err());
}

#[tokio::test]
async fn orphan_and_conflicting_results_are_not_acknowledged_or_replaced() {
    let cmd = command();
    for orphan in [true, false] {
        let (publisher, messages, managed, delivery, _) = publication_fixture(true).await;
        if orphan {
            messages.append_message_with_id("run-result:run-1".into(), NewMessage {
                group_id: cmd.group_id.clone(), session_id: cmd.session_id.clone(),
                sender_id: bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER.into(), sender_type: SenderType::System,
                message_type: "chat".into(), content: serde_json::json!({"text":cmd.content}),
                client_msg_id: Some("run-result:run-1".into()), owner_bot_id: Some(cmd.creator_bot_id.clone()),
                visibility_domain: MessageVisibilityDomain::StateMachine,
                audience: Some(MessageAudience::directed([&cmd.creator_bot_id]).unwrap()),
                created_at: cmd.created_at_ms, run_id: cmd.run_id.clone(),
            }).await.unwrap();
        } else {
            publisher.publish_run_result(cmd.clone(), Path::Managed, false).await.unwrap();
        }
        for field in ["content", "target", "timestamp"] {
            let mut changed = cmd.clone();
            if !orphan {
                match field {
                    "content" => changed.content.push('!'),
                    "target" => changed.creator_bot_id = "bot-driver".into(),
                    _ => changed.created_at_ms += 1,
                }
            }
            assert_eq!(publisher.publish_run_result(changed, Path::Managed, false).await.unwrap(), Outcome::Conflict);
        }
        assert_eq!(messages.get_current_seq(&cmd.session_id).await.unwrap(), 1);
        assert_eq!(managed.snapshot(None).await.unwrap().len(), usize::from(!orphan));
        assert!(delivery.frames().await.is_empty());
    }
}

#[tokio::test]
async fn replay_keeps_durable_rejection_failure_and_uncertainty() {
    use bcs_service_api::port::repo::message_delivery::{DeliveryCompareAndSet, MessageDeliveryRepoPort};

    for (status, expected) in [
        (Status::RejectedCapacity, Outcome::Rejected), (Status::Failed, Outcome::Rejected),
        (Status::Expired, Outcome::Rejected), (Status::Unknown, Outcome::Unknown),
        (Status::CancelUnknown, Outcome::Unknown),
    ] {
        let (publisher, messages, queue, delivery, _) = publication_fixture(true).await;
        let cmd = command();
        publisher.publish_run_result(cmd.clone(), Path::Managed, false).await.unwrap();
        let mut row = queue.snapshot(None).await.unwrap().pop().unwrap();
        let expected_state_version = row.state.state_version;
        row.state.status = status;
        row.state.state_version += 1;
        messages.commit_transition(vec![DeliveryCompareAndSet {
            expected_state_version, delivery: row.clone(),
        }], None).await.unwrap();
        for path in [Path::Managed, Path::Direct] {
            assert_eq!(publisher.publish_run_result(cmd.clone(), path, false).await.unwrap(), expected);
        }
        let saved = queue.snapshot(None).await.unwrap();
        assert_eq!(saved.len(), 1);
        assert_eq!(saved[0].delivery_id, row.delivery_id);
        assert_eq!(saved[0].state.status, status);
        assert!(delivery.frames().await.is_empty());
    }
}

#[tokio::test]
async fn either_stable_id_conflict_stops_managed_and_direct_handoff() {
    let cmd = command();
    let key = "run-result:run-1";
    for (id, session, client_id) in [
        (key, "other-session", "unrelated"),
        (key, cmd.session_id.as_str(), "unrelated"),
        ("other-message", cmd.session_id.as_str(), key),
    ] {
        for path in [Path::Direct, Path::Managed] {
            let (publisher, messages, queue, delivery, _) = publication_fixture(path == Path::Managed).await;
            messages.append_message_with_id(id.into(), NewMessage {
                group_id: cmd.group_id.clone(), session_id: session.into(),
                sender_id: bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER.into(), sender_type: SenderType::System,
                message_type: "chat".into(), content: serde_json::json!("unrelated"),
                client_msg_id: Some(client_id.into()), owner_bot_id: None,
                visibility_domain: MessageVisibilityDomain::Chat, audience: Some(MessageAudience::Public),
                created_at: 1, run_id: String::new(),
            }).await.unwrap();
            assert_eq!(publisher.publish_run_result(cmd.clone(), path, false).await.unwrap(), Outcome::Conflict);
            assert!(queue.snapshot(None).await.unwrap().is_empty());
            assert!(delivery.frames().await.is_empty());
        }
    }
}

#[tokio::test]
async fn revoked_membership_is_checked_at_admission_and_again_at_dispatch() {
    let (publisher, _, managed, delivery, flow) = publication_fixture(true).await;
    let cmd = command();
    for id in ["human_1", "unknown"] {
        let invalid = RunResultCommand { creator_bot_id: id.into(), ..cmd.clone() };
        assert_eq!(publisher.publish_run_result(invalid, Path::Managed, false).await.unwrap(), Outcome::Ineligible);
    }
    let accepted = publisher.publish_run_result(cmd.clone(), Path::Managed, false).await.unwrap();
    let row = managed.snapshot(None).await.unwrap().pop().unwrap();
    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
        flow: Arc::downgrade(&flow), deliveries: managed.clone(),
    };
    let mut group = flow.group.get("group-1").await.unwrap();
    let initial = group.participants.clone();
    for closed in [false, true] {
        if closed {
            group.status = bcs_service_api::GroupStatus::Closed;
            group.participants = initial.clone();
        } else {
            group.participants.retain(|p| p.bot_uuid != cmd.creator_bot_id);
        }
        flow.group.upsert(group.clone()).await.unwrap();
        assert!(preparer.prepare(&row).await.is_err());
        assert_eq!(publisher.publish_run_result(cmd.clone(), Path::Managed, false).await.unwrap(), accepted);
        let fresh = RunResultCommand { run_id: "new".into(), ..cmd.clone() };
        for path in [Path::Managed, Path::Direct] {
            assert_eq!(publisher.publish_run_result(fresh.clone(), path, false).await.unwrap(), Outcome::Ineligible);
        }
    }
    assert_eq!(managed.snapshot(None).await.unwrap().len(), 1);
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn private_result_resolution_rejects_a_real_join_after_the_latest_notice() {
    use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent as Event;
    use bcs_service_api::port::repo::{NewSessionParams, SessionRepoPort};
    use bcs_service_api::{
        DeliveryResolution, DeliveryTransitionCommand, ResolveMessageDeliveryCommand, SessionManagementService,
    };

    let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    crate::migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let events = bcs_event_store::EventRecorder::new(
        Arc::new(bcs_event_store::DbEventStore::sqlite(db.clone())), true, "dev", 7, 65536,
    );
    let sessions = Arc::new(bcs_session_store::MySqlSessionStore::sqlite(db.clone(), "dev".into()));
    let repo = Arc::new(bcs_message_store::MySqlMessageStore::sqlite(db, "dev".into()));
    let support = flow_support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = support.group.get("group-1").await.unwrap();
    let session = sessions.create(&group.id, NewSessionParams {
        participants: group.participants.iter().filter(|p| p.is_bot()).cloned().collect(),
        ..Default::default()
    }).await.unwrap();
    let management = Arc::new(bcs_session::SessionManagementServiceImpl::new(
        sessions, Arc::new(bcs_group_store::MemoryGroupRepo::new()),
    ).with_event_record_factory(Arc::new(events)));
    let service = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    let hook = bcs_test_support::lazy_authority_chain().hook;
    hook.seed_owner("bot-observer", "2");
    hook.seed_manager("bot-observer", "1");
    let flow = bcs_message_flow::BcsMessageFlow::new(support.group, support.routing, support.registry,
        support.bot_delivery, support.frontend_delivery)
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_session_management(management.clone()).with_bot_authority_hook(Some(hook));
    let notice = RunResultCommand { session_id: session.id.clone(), ..command() };
    assert!(matches!(flow.publish_run_result(notice, Path::Managed, false).await.unwrap(),
        Outcome::Queued { .. }));
    let mut row = service.snapshot(None).await.unwrap().pop().unwrap();
    for event in [Event::StartSend, Event::TransportUnknown] {
        row = service.transition(DeliveryTransitionCommand {
            delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version, event,
            now_ms: chrono::Utc::now().timestamp_millis(), request_id: None, actor_id: None, reply: None,
            transport_context_json: None, deadline_at_ms: None,
        }).await.unwrap();
    }

    assert_eq!(row.state.status, Status::Unknown);
    // Neither joining nor rejoining inserts another message into the Session.
    for (staff, actor) in [("1", "human_1"), ("2", "bot-observer")] {
        if actor == "bot-observer" {
            management.remove_participant(&session.id, actor).await.unwrap();
        }
        let member = group.participants.iter().find(|p| p.bot_uuid == actor).unwrap().clone();
        management.add_participant(&session.id, member).await.unwrap();
        let saved = management.get(&session.id).await.unwrap().unwrap();
        assert_eq!(saved.participant_join_seq.unwrap()[actor], row.source_session_seq);
        let caller = CallerContext::Human(HumanActor {
            actor_id: format!("human_{staff}"), staff_no: staff.into(),
        });
        let query = DeliveryStatusQuery {
            caller: caller.clone(), session_id: session.id.clone(), message_ids: vec![row.source_message_id.clone()],
            client_msg_id: None,
        };
        let stop = ResolveMessageDeliveryCommand {
            caller, session_id: session.id.clone(), message_id: row.source_message_id.clone(),
            delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version,
            resolution: DeliveryResolution::ConfirmedStopped, reason: "verified downstream stop".into(),
        };
        assert!(matches!(flow.resolve_message_delivery(stop).await, Err(ServiceError::Forbidden(_))));
        assert!(matches!(flow.query_message_deliveries(query).await, Err(ServiceError::Forbidden(_))));
    }
    assert_eq!(service.active_count("bot-observer").await.unwrap(), 1);
}

#[tokio::test]
async fn stale_display_group_cannot_reauthorize_a_removed_creator() {
    let fixture = flow_support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = fixture.group.get("group-1").await.unwrap();
    let cmd = command();
    let messages = Arc::new(MemoryMessageRepo::new());
    let queue = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(messages.clone()));
    let flow = Arc::new(bcs_message_flow::BcsMessageFlow::new(
        fixture.group.clone(), fixture.routing, fixture.registry, fixture.bot_delivery.clone(), fixture.frontend_delivery,
    ).with_message_repo(messages).with_managed_deliveries(queue.clone())
        .with_session_management(Arc::new(session_support::StaticSessionManagement::new(
            session_support::test_session(&cmd.session_id, &cmd.group_id, group.participants),
        ))));
    let accepted = flow.publish_run_result(cmd.clone(), Path::Managed, false).await.unwrap();
    assert!(matches!(accepted, Outcome::Queued { .. }));
    let row = queue.snapshot(None).await.unwrap().pop().unwrap();
    fixture.group.remove_participant_from_master(&cmd.group_id, &cmd.creator_bot_id).await;
    assert!(flow.group.get(&cmd.group_id).await.unwrap().participants.iter()
        .any(|p| p.bot_uuid == cmd.creator_bot_id));
    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
        flow: Arc::downgrade(&flow), deliveries: queue.clone(),
    };
    assert!(preparer.prepare(&row).await.is_err());
    for path in [Path::Managed, Path::Direct] {
        let fresh = RunResultCommand { run_id: "fresh".into(), ..cmd.clone() };
        assert_eq!(flow.publish_run_result(fresh, path, false).await.unwrap(), Outcome::Ineligible);
    }
    assert_eq!(queue.snapshot(None).await.unwrap().len(), 1);
    assert!(fixture.bot_delivery.frames().await.is_empty());
}

#[tokio::test]
async fn full_queue_defers_without_consuming_identity() {
    let (publisher, messages, managed, delivery, _) = publication_fixture_with_options(
        GroupStrategy::Chat, Some(BTreeMap::from([("bot-observer".into(), 0)])),
    ).await;
    let cmd = command();
    assert_eq!(publisher.publish_run_result(cmd.clone(), Path::Managed, false).await.unwrap(), Outcome::Deferred);
    assert_eq!(messages.get_current_seq(&cmd.session_id).await.unwrap(), 0);
    assert!(managed.snapshot(None).await.unwrap().is_empty());
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn policy_flip_preserves_original_path_before_and_after_queue_commit() {
    use bcs_config_api::message_delivery::{BotDeliveryMode, DeliveryPolicy};
    use bcs_message_flow::{delivery_policy::LiveDeliveryPolicy, managed_delivery::ManagedMessageDelivery};
    let fixture = flow_support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let group = fixture.group.get("group-1").await.unwrap();
    let cmd = command();
    let messages = Arc::new(MemoryMessageRepo::new());
    let live = Arc::new(LiveDeliveryPolicy::new(messages.clone(), Default::default()));
    live.scheduler_available.store(true, std::sync::atomic::Ordering::SeqCst);
    let queue = Arc::new(ManagedMessageDelivery::new(messages.clone()).with_policy(live.clone()));
    let mut flow = bcs_message_flow::BcsMessageFlow::new(
        fixture.group, fixture.routing, fixture.registry, fixture.bot_delivery.clone(), fixture.frontend_delivery,
    ).with_message_repo(messages).with_managed_deliveries(queue.clone())
        .with_session_management(Arc::new(session_support::StaticSessionManagement::new(
            session_support::test_session(&cmd.session_id, &cmd.group_id, group.participants),
        )));
    flow.delivery_policy = Some(live);
    let admin = || CallerContext::Human(HumanActor { actor_id: "human_1".into(), staff_no: "1".into() });
    let original_direct = flow.run_result_path(&cmd).await.unwrap();
    assert_eq!(original_direct, Path::Direct);
    let mut policy = DeliveryPolicy::default();
    policy.flow_enabled.group = true;
    policy.flow_enabled.system = true;
    policy.defaults.mode = BotDeliveryMode::Enforce;
    policy.defaults.max_queued = 1;
    flow.replace_delivery_policy(admin(), 0, policy.clone()).await.unwrap();
    let direct = RunResultCommand { run_id: "another".into(), ..cmd.clone() };
    assert_eq!(flow.publish_run_result(direct, original_direct, false).await.unwrap(), Outcome::Delivered);
    let original_managed = flow.run_result_path(&cmd).await.unwrap();
    assert_eq!(original_managed, Path::Managed);
    policy.flow_enabled.group = false;
    policy.flow_enabled.system = false;
    flow.replace_delivery_policy(admin(), 1, policy.clone()).await.unwrap();
    let accepted = flow.publish_run_result(cmd.clone(), original_managed, false).await.unwrap();
    assert!(matches!(accepted, Outcome::Queued { .. }));
    assert_eq!(flow.publish_run_result(cmd.clone(), original_managed, false).await.unwrap(), accepted);
    let waiting = RunResultCommand { run_id: "waiting".into(), ..cmd };
    assert_eq!(flow.publish_run_result(waiting.clone(), original_managed, false).await.unwrap(), Outcome::Deferred);
    assert_eq!(queue.snapshot(None).await.unwrap().len(), 1);
    policy.defaults.max_queued = 2;
    flow.replace_delivery_policy(admin(), 2, policy).await.unwrap();
    assert!(matches!(flow.publish_run_result(waiting, original_managed, false).await.unwrap(),
        Outcome::Queued { .. }));
    assert_eq!(queue.snapshot(None).await.unwrap().len(), 2);
    assert_eq!(fixture.bot_delivery.frames().await.len(), 1);
}

#[tokio::test]
async fn direct_creator_send_distinguishes_acceptance_rejection_and_uncertainty() {
    for expected in [Outcome::Delivered, Outcome::Rejected, Outcome::Unknown] {
        let (publisher, messages, _, delivery, _) = publication_fixture(false).await;
        let cmd = command();
        let path = publisher.run_result_path(&cmd).await.unwrap();
        assert_eq!(path, Path::Direct);
        if expected == Outcome::Rejected { delivery.not_delivered_for(&cmd.creator_bot_id).await; }
        if expected == Outcome::Unknown { delivery.fail_for(&cmd.creator_bot_id).await; }
        assert_eq!(publisher.publish_run_result(cmd.clone(), path, false).await.unwrap(), expected);
        assert_eq!(delivery.frames().await.len(), 1);
        assert_eq!(delivery.targets().await[0].bot_id(), cmd.creator_bot_id);
        assert_eq!(messages.get_current_seq(&cmd.session_id).await.unwrap(), 0);
    }
}

#[cfg(feature = "prometheus-metrics")]
#[tokio::test]
async fn instrumented_flow_forwards_frozen_path_and_reconciliation() {
    let (_, _, managed, delivery, flow) = publication_fixture(true).await;
    let decorated = crate::metrics::InstrumentedMessageFlowService::new(flow, Arc::from("test"));
    let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(decorated));
    let cmd = command();
    let path = publisher.run_result_path(&cmd).await.unwrap();
    assert_eq!(path, Path::Managed);
    let accepted = publisher.publish_run_result(cmd.clone(), path, false).await.unwrap();
    assert_eq!(publisher.publish_run_result(cmd, path, true).await.unwrap(), accepted);
    assert_eq!(managed.snapshot(None).await.unwrap().len(), 1);
    assert!(delivery.frames().await.is_empty());
}

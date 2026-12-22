use super::*;
use bcs_domain::{MessageAudience, MessageVisibilityDomain};
use bcs_message_store::MemoryMessageRepo;
use bcs_test_support::NoopMessageFlowService;
use bcs_service_api::{ManagedMessageDeliveryService, ManagedDeliveryPreparationService, BotDeliveryPort};
use bcs_domain::{GroupStrategy, ParticipantRole, SenderType, NewMessage};
use bcs_domain::message_delivery::MessageDeliveryStatus as Status;
use std::collections::BTreeMap;

#[tokio::test]
async fn unconfigured_message_flow_does_not_prewrite_chat_result_history() {
    let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(NoopMessageFlowService));
    let error = publisher.publish_state_machine_result(publication_command()).await.unwrap_err();
    assert!(error.to_string().contains("state-machine result publication"));
}

#[path = "../../../test-support/message_flow_contract_support.rs"]
mod flow_support;
#[path = "../../../services/bcs-message-flow/tests/support/session.rs"]
mod session_support;
#[path = "../../../services/bcs-message-flow/tests/support/failing_delivery.rs"]
mod failing_delivery;
#[path = "run_result_tests.rs"]
mod run_result;

async fn publication_fixture(queued: bool) -> (
    MessageFlowStateMachineResultPublisher,
    Arc<MemoryMessageRepo>,
    Arc<bcs_message_flow::managed_delivery::ManagedMessageDelivery>,
    Arc<flow_support::RecordingBotDelivery>,
    Arc<bcs_message_flow::BcsMessageFlow>,
) {
    publication_fixture_with_options(GroupStrategy::Chat, queued.then(|| BTreeMap::from([
        ("bot-driver".into(), 10), ("bot-observer".into(), 10),
    ]))).await
}

async fn publication_fixture_with_options(strategy: GroupStrategy, limits: Option<BTreeMap<String, u32>>) -> (
    MessageFlowStateMachineResultPublisher,
    Arc<MemoryMessageRepo>,
    Arc<bcs_message_flow::managed_delivery::ManagedMessageDelivery>,
    Arc<flow_support::RecordingBotDelivery>,
    Arc<bcs_message_flow::BcsMessageFlow>,
) {
    let support = flow_support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let mut group = support.group.get("group-1").await.unwrap();
    group.group_strategy = strategy;
    if strategy == GroupStrategy::ManagerWorker {
        for participant in &mut group.participants {
            if participant.bot_uuid == "bot-driver" { participant.role = ParticipantRole::Manager; }
            if participant.bot_uuid == "bot-observer" { participant.role = ParticipantRole::Worker; }
        }
    }
    support.group.upsert(group.clone()).await.unwrap();
    let messages = Arc::new(MemoryMessageRepo::new());
    let managed = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(messages.clone()));
    let flow = bcs_message_flow::BcsMessageFlow::new(
        support.group, Arc::new(bcs_routing::MessageRouter::new()), support.registry,
        support.bot_delivery.clone(), support.frontend_delivery,
    ).with_message_repo(messages.clone())
        .with_bot_run_context(Arc::new(bcs_message_flow::MemoryBotRunContextStore::new()))
        .with_session_management(Arc::new(session_support::StaticSessionManagement::new(
            session_support::test_session("group-1:result", "group-1", group.participants),
        )));
    let flow = if let Some(limits) = limits {
        flow.with_managed_deliveries(managed.clone()).with_group_delivery_limits(limits)
    } else { flow };
    let flow = Arc::new(flow);
    (MessageFlowStateMachineResultPublisher::new(flow.clone()), messages,
        managed, support.bot_delivery, flow)
}

fn publication_command() -> StateMachineResultPublishCommand {
    StateMachineResultPublishCommand {
        run_id: "one-shot-result".into(), group_id: "group-1".into(),
        session_id: "group-1:result".into(), sender_bot_id: "bot-observer".into(),
        content: "状态机最终结果".into(), created_at_ms: 100,
    }
}

#[tokio::test]
async fn queued_chat_result_creates_delivery_instead_of_an_orphan_history_row() {
    let (publisher, messages, managed, _, _) = publication_fixture(true).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    let rows = managed.snapshot(None).await.unwrap();
    assert!(rows.iter().any(|row| row.target_bot_id == "bot-driver"
        && row.state.kind == bcs_service_api::DeliveryType::Send), "manager/driver must receive a queued Send");
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
}

#[tokio::test]
async fn legacy_chat_result_preserves_original_history_and_delivers_to_driver() {
    let (publisher, messages, _, delivery, _) = publication_fixture(false).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    assert!(delivery.targets().await.iter().any(|target| target.bot_id() == "bot-driver"));
    let saved = messages.get_message_by_id("group-1:result", "state-machine-result:one-shot-result")
        .await.unwrap().unwrap();
    assert_eq!(saved.content, serde_json::json!("状态机最终结果"));
    assert_eq!(saved.run_id, "one-shot-result");
    assert_eq!(saved.created_at, 100);
    assert_eq!(saved.visibility_domain, Some(MessageVisibilityDomain::StateMachine));
    assert_eq!(saved.audience, Some(MessageAudience::Public));
}

#[tokio::test]
async fn queued_result_replays_without_new_rows_and_preserves_history_shape() {
    let (publisher, messages, managed, delivery, flow) = publication_fixture(true).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    let rows = managed.snapshot(None).await.unwrap();
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    assert_eq!(managed.snapshot(None).await.unwrap().len(), rows.len());
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
    assert!(delivery.frames().await.is_empty(), "admission must not invoke legacy transport");
    let saved = messages.run_chat_segments("group-1:result", "bot-observer", "one-shot-result")
        .await.unwrap();
    assert_eq!(saved.len(), 1);
    assert_eq!(saved[0].content, serde_json::json!("状态机最终结果"));
    assert_eq!(saved[0].created_at, 100);
    assert_eq!(saved[0].visibility_domain, Some(MessageVisibilityDomain::StateMachine));
    assert_eq!(saved[0].audience, Some(MessageAudience::Public));
    assert!(messages.list_state_machine_history("group-1", "group-1:result", None, None, 100)
        .await.unwrap().messages.is_empty(), "published chat is ordinary history, not a panel/output projection");
    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
        flow: Arc::downgrade(&flow), deliveries: managed,
    };
    let send = rows.iter().find(|row| row.target_bot_id == "bot-driver").unwrap();
    let prepared = preparer.prepare(send).await.unwrap();
    let wire = serde_json::to_value(&prepared.command.frame).unwrap();
    assert_eq!(wire["method"], "chat.send");
    assert!(wire.to_string().contains("状态机最终结果"));
    assert!(delivery.deliver(prepared.command).await.unwrap().delivered);
    assert_eq!(delivery.targets().await[0].bot_id(), "bot-driver");
}

#[tokio::test]
async fn manager_worker_result_reaches_manager_with_queue_on_or_off() {
    for queued in [false, true] {
        let limits = queued.then(|| BTreeMap::from([("bot-driver".into(), 10)]));
        let (publisher, messages, managed, delivery, flow) =
            publication_fixture_with_options(GroupStrategy::ManagerWorker, limits).await;
        publisher.publish_state_machine_result(publication_command()).await.unwrap();
        if queued {
            let rows = managed.snapshot(None).await.unwrap();
            assert_eq!(rows.len(), 1);
            assert_eq!(rows[0].target_bot_id, "bot-driver");
            assert_eq!(rows[0].state.kind, bcs_service_api::DeliveryType::Send);
            let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
                flow: Arc::downgrade(&flow), deliveries: managed,
            };
            let prepared = preparer.prepare(&rows[0]).await.unwrap();
            assert!(delivery.deliver(prepared.command).await.unwrap().delivered);
        }
        assert_eq!(delivery.targets().await[0].bot_id(), "bot-driver");
        let saved = messages.run_chat_segments("group-1:result", "bot-observer", "one-shot-result")
            .await.unwrap();
        assert_eq!(saved.len(), 1);
        assert_eq!(saved[0].visibility_domain, Some(MessageVisibilityDomain::StateMachine));
    }
}

#[tokio::test]
async fn result_conflicts_are_rejected_before_legacy_delivery_or_duplicate_ack() {
    for queued in [false, true] {
        let (publisher, messages, managed, delivery, _) = publication_fixture(queued).await;
        publisher.publish_state_machine_result(publication_command()).await.unwrap();
        let deliveries = delivery.frames().await.len();
        let admitted = managed.snapshot(None).await.unwrap().len();
        for field in ["content", "timestamp", "sender"] {
            let mut changed = publication_command();
            match field {
                "content" => changed.content = "changed".into(),
                "timestamp" => changed.created_at_ms += 1,
                _ => changed.sender_bot_id = "bot-driver".into(),
            }
            assert!(publisher.publish_state_machine_result(changed).await.is_err());
        }
        assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
        assert_eq!(delivery.frames().await.len(), deliveries);
        assert_eq!(managed.snapshot(None).await.unwrap().len(), admitted);
    }
}

#[tokio::test]
async fn orphan_history_is_an_error_not_a_successful_queue_publication() {
    let (publisher, messages, managed, delivery, _) = publication_fixture(true).await;
    let cmd = publication_command();
    messages.append_message_with_id("state-machine-result:one-shot-result".into(), NewMessage {
        group_id: cmd.group_id, session_id: cmd.session_id, run_id: cmd.run_id,
        sender_id: cmd.sender_bot_id, sender_type: SenderType::Bot, message_type: "chat".into(),
        content: serde_json::json!(cmd.content), client_msg_id: Some("state-machine-result:one-shot-result".into()),
        owner_bot_id: None, created_at: cmd.created_at_ms,
        visibility_domain: MessageVisibilityDomain::StateMachine, audience: Some(MessageAudience::Public),
    }).await.unwrap();
    let error = publisher.publish_state_machine_result(publication_command()).await.unwrap_err();
    assert!(error.to_string().contains("no deliveries"));
    assert!(managed.snapshot(None).await.unwrap().is_empty());
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn rejected_queue_and_failed_admission_do_not_acknowledge_publication() {
    let (publisher, messages, managed, delivery, _) = publication_fixture_with_options(
        GroupStrategy::Chat, Some(BTreeMap::from([("bot-driver".into(), 0)])),
    ).await;
    assert!(publisher.publish_state_machine_result(publication_command()).await.is_err());
    assert!(managed.snapshot(None).await.unwrap().iter().any(|row| row.state.status == Status::RejectedCapacity));
    assert!(delivery.frames().await.is_empty());
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);

    let (publisher, messages, managed, delivery, _) = publication_fixture(true).await;
    managed.set_admission_available(false);
    assert!(publisher.publish_state_machine_result(publication_command()).await.is_err());
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 0);
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn legacy_transport_errors_and_explicit_rejections_are_publication_errors() {
    for rejection in [false, true] {
        let (publisher, _, _, delivery, _) = publication_fixture(false).await;
        if rejection { delivery.not_delivered_for("bot-driver").await; }
        else { delivery.fail_for("bot-driver").await; }
        assert!(publisher.publish_state_machine_result(publication_command()).await.is_err());
    }
}

#[tokio::test]
async fn mixed_result_delivers_legacy_targets_once_and_rejects_ambiguous_replay() {
    let (publisher, messages, managed, delivery, _) = publication_fixture_with_options(
        GroupStrategy::Chat, Some(BTreeMap::from([("bot-driver".into(), 10)])),
    ).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    assert_eq!(managed.snapshot(None).await.unwrap().len(), 1);
    assert_eq!(delivery.targets().await.len(), 1);
    assert_eq!(delivery.targets().await[0].bot_id(), "bot-observer");
    assert!(publisher.publish_state_machine_result(publication_command()).await.is_err());
    assert_eq!(delivery.targets().await.len(), 1, "ambiguous legacy recipients must not be replayed");
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
}

#[tokio::test]
async fn mixed_result_does_not_hide_legacy_failure_after_queue_commit() {
    let (publisher, _, managed, delivery, _) = publication_fixture_with_options(
        GroupStrategy::Chat, Some(BTreeMap::from([("bot-driver".into(), 10)])),
    ).await;
    delivery.not_delivered_for("bot-observer").await;
    assert!(publisher.publish_state_machine_result(publication_command()).await.is_err());
    assert_eq!(managed.snapshot(None).await.unwrap().len(), 1);
}

#[tokio::test]
async fn long_run_identity_uses_the_same_physical_id_as_history_repair() {
    for queued in [false, true] {
        let (publisher, messages, _, _, _) = publication_fixture(queued).await;
        let mut cmd = publication_command();
        cmd.run_id = "r".repeat(90);
        let key = format!("state-machine-result:{}", cmd.run_id);
        let id = bcs_domain::state_machine_history::physical_message_id(&key);
        publisher.publish_state_machine_result(cmd).await.unwrap();
        let saved = messages.get_message_by_id("group-1:result", &id).await.unwrap().unwrap();
        assert_eq!(saved.client_msg_id.as_deref(), Some(key.as_str()));
    }
}

#[tokio::test]
async fn queued_result_string_can_be_bound_as_context_for_the_next_send() {
    let (publisher, _, managed, _, flow) = publication_fixture(true).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    let mut next = publication_command();
    next.run_id = "next-result".into();
    next.content = "@Observer 检查下一条结果".into();
    publisher.publish_state_machine_result(next).await.unwrap();
    let rows = managed.snapshot(None).await.unwrap();
    let observer_send = rows.iter().find(|row| row.target_bot_id == "bot-observer"
        && row.state.kind == bcs_service_api::DeliveryType::Send).unwrap();
    assert!(rows.iter().any(|row| row.target_bot_id == "bot-observer"
        && row.state.status == Status::Bound));
    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
        flow: Arc::downgrade(&flow), deliveries: managed,
    };
    let prepared = preparer.prepare(observer_send).await.unwrap();
    let wire = serde_json::to_value(&prepared.command.frame).unwrap().to_string();
    assert!(wire.contains("状态机最终结果"));
    assert!(wire.contains("检查下一条结果"));
}

struct ResultEventFactory;

impl bcs_service_api::port::EventRecordFactoryPort for ResultEventFactory {
    fn prepare(&self, mut event: bcs_service_api::port::NewEvent) -> std::result::Result<
        Option<bcs_service_api::port::repo::AppendEventRecord>, bcs_service_api::port::EventRecordError,
    > {
        event.event_id = "evt_result_test".into();
        Ok(Some(bcs_service_api::port::repo::AppendEventRecord {
            event, env: "dev".into(), recorded_at: "2026-10-16T00:00:00.000Z".into(),
            retention_until_ms: u64::MAX,
        }))
    }
}

#[tokio::test]
async fn result_history_and_message_event_share_the_canonical_identity() {
    for queued in [false, true] {
        let (publisher, _, _, _, flow) = publication_fixture(false).await;
        drop(publisher);
        let mut flow = Arc::try_unwrap(flow).ok().unwrap();
        let events = Arc::new(bcs_event_store::MemoryEventStore::new());
        let messages = Arc::new(MemoryMessageRepo::new().with_environment("dev".into())
            .with_event_store(events.clone()));
        let managed = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(messages.clone()));
        flow.message_repo = Some(messages.clone());
        flow.event_record_factory = Some(Arc::new(ResultEventFactory));
        if queued {
            flow.managed_deliveries = Some(managed);
            flow.group_delivery_limits = BTreeMap::from([
                ("bot-driver".into(), 10), ("bot-observer".into(), 10),
            ]);
        }
        let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(flow));
        publisher.publish_state_machine_result(publication_command()).await.unwrap();
        let saved = messages.get_message_by_id("group-1:result", "state-machine-result:one-shot-result")
            .await.unwrap().unwrap();
        assert_eq!(saved.content, serde_json::json!("状态机最终结果"));
        assert_eq!(saved.run_id, "one-shot-result");
        assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
        use bcs_service_api::port::repo::EventRepoPort;
        let event = events.get_event("evt_result_test", "dev").await.unwrap().unwrap();
        assert_eq!(event.envelope.subject.id, saved.message_id);
        assert_eq!(event.envelope.event_type, "message.created");
        assert_eq!(event.envelope.data["run_id"], "one-shot-result");
        assert_eq!(event.envelope.data["content"]["json"], saved.content);
    }
}

#[tokio::test]
async fn configured_queue_with_unmanaged_targets_preserves_legacy_result_history() {
    let (publisher, messages, managed, delivery, _) = publication_fixture_with_options(
        GroupStrategy::Chat, Some(BTreeMap::new()),
    ).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    assert!(managed.snapshot(None).await.unwrap().is_empty());
    assert!(delivery.targets().await.iter().any(|target| target.bot_id() == "bot-driver"));
    let saved = messages.run_chat_segments("group-1:result", "bot-observer", "one-shot-result")
        .await.unwrap();
    assert_eq!(saved.len(), 1);
    assert_eq!(saved[0].content, serde_json::json!("状态机最终结果"));
    assert_eq!(saved[0].visibility_domain, Some(MessageVisibilityDomain::StateMachine));
}

#[tokio::test]
async fn disabling_queue_does_not_bypass_an_existing_result_lane() {
    let (publisher, messages, _, delivery, flow) = publication_fixture(true).await;
    publisher.publish_state_machine_result(publication_command()).await.unwrap();
    drop(publisher);
    let mut flow = Arc::try_unwrap(flow).ok().unwrap();
    flow.group_delivery_limits.clear();
    let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(flow));
    let mut next = publication_command();
    next.run_id = "must-wait-for-lane".into();
    let error = publisher.publish_state_machine_result(next).await.unwrap_err();
    assert!(error.to_string().contains("queue_draining"));
    assert!(delivery.frames().await.is_empty());
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
}

#[cfg(feature = "prometheus-metrics")]
#[tokio::test]
async fn instrumented_result_publication_preserves_queue_and_legacy_behavior() {
    for queued in [false, true] {
        let (_, messages, managed, delivery, flow) = publication_fixture(queued).await;
        let instrumented = Arc::new(crate::metrics::InstrumentedMessageFlowService::new(
            flow, Arc::from("test"),
        ));
        let publisher = MessageFlowStateMachineResultPublisher::new(instrumented);
        publisher.publish_state_machine_result(publication_command()).await.unwrap();
        let history = messages.run_chat_segments("group-1:result", "bot-observer", "one-shot-result")
            .await.unwrap();
        assert_eq!(history.len(), 1);
        assert_eq!(history[0].content, serde_json::json!("状态机最终结果"));
        if queued {
            assert!(managed.snapshot(None).await.unwrap().iter().any(|row|
                row.target_bot_id == "bot-driver" && row.state.kind == bcs_service_api::DeliveryType::Send));
            assert!(delivery.frames().await.is_empty());
        } else {
            assert!(delivery.targets().await.iter().any(|target| target.bot_id() == "bot-driver"));
        }
    }
}

#[cfg(feature = "prometheus-metrics")]
#[tokio::test]
async fn instrumented_result_publication_propagates_inner_conflicts_and_delivery_errors() {
    for queued in [false, true] {
        let (_, _, _, delivery, flow) = publication_fixture(queued).await;
        let instrumented = crate::metrics::InstrumentedMessageFlowService::new(flow, Arc::from("test"));
        if queued {
            instrumented.publish_state_machine_result(publication_command()).await.unwrap();
            let mut changed = publication_command();
            changed.content = "conflicting result".into();
            assert!(matches!(instrumented.publish_state_machine_result(changed).await,
                Err(bcs_service_api::ServiceError::Conflict(_))));
        } else {
            delivery.not_delivered_for("bot-driver").await;
            let error = instrumented.publish_state_machine_result(publication_command()).await.unwrap_err();
            assert!(error.to_string().contains("legacy delivery was not accepted"));
        }
    }
}

#[tokio::test]
async fn authorized_group_owner_receives_its_one_shot_result_with_queue_on_or_off() {
    for strategy in [GroupStrategy::Chat, GroupStrategy::ManagerWorker] {
        for queued in [false, true] {
            for decorated in [false, true] {
                let limits = queued.then(|| BTreeMap::from([
                    ("bot-driver".into(), 10), ("bot-observer".into(), 10),
                ]));
                let (_, messages, managed, delivery, flow) =
                    publication_fixture_with_options(strategy, limits).await;
                let group = flow.group.get("group-1").await.unwrap();
                assert_eq!(group.group_kind, bcs_service_api::GroupKind::Normal);
                let mut command = publication_command();
                // The public one-shot permission check requires the group owner;
                // the runtime preserves that caller as created_by/sender_bot_id.
                command.sender_bot_id = group.driver_bot.clone();
                let service: Arc<dyn MessageFlowService> = if decorated {
                    #[cfg(feature = "prometheus-metrics")]
                    { Arc::new(crate::metrics::InstrumentedMessageFlowService::new(flow.clone(), Arc::from("test"))) }
                    #[cfg(not(feature = "prometheus-metrics"))]
                    { flow.clone() }
                } else { flow.clone() };
                let publisher = MessageFlowStateMachineResultPublisher::new(service);
                publisher.publish_state_machine_result(command).await.unwrap();
                let history = messages.run_chat_segments("group-1:result", &group.driver_bot, "one-shot-result")
                    .await.unwrap();
                assert_eq!(history.len(), 1);
                assert_eq!(history[0].sender_id, group.driver_bot);
                assert_eq!(history[0].content, serde_json::json!("状态机最终结果"));
                if queued {
                    let rows = managed.snapshot(None).await.unwrap();
                    let send = rows.iter().find(|row| row.target_bot_id == group.driver_bot
                        && row.state.kind == bcs_service_api::DeliveryType::Send).unwrap();
                    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
                        flow: Arc::downgrade(&flow), deliveries: managed,
                    };
                    let prepared = preparer.prepare(send).await.unwrap();
                    assert_eq!(serde_json::to_value(&prepared.command.frame).unwrap()["method"], "chat.send");
                    assert!(delivery.deliver(prepared.command).await.unwrap().delivered);
                }
                assert!(delivery.targets().await.iter().any(|target| target.bot_id() == group.driver_bot));
            }
        }
    }
}

#[tokio::test]
async fn publication_receipt_distinguishes_closed_admission_from_prior_creator_send() {
    use bcs_service_api::StateMachineChatResultOutcome as Receipt;
    let (publisher, messages, managed, delivery, _) = publication_fixture(true).await;
    let mut command = publication_command();
    command.sender_bot_id = "bot-driver".into();
    managed.set_admission_available(false);
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::Failed { .. }), "{receipt:?}");
    assert!(managed.snapshot(None).await.unwrap().is_empty());
    assert_eq!(messages.get_current_seq(&command.session_id).await.unwrap(), 0);
    assert!(delivery.frames().await.is_empty());

    managed.set_admission_available(true);
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::Published), "{receipt:?}");
    let rows = managed.snapshot(None).await.unwrap();
    assert_eq!(rows.iter().filter(|row| row.target_bot_id == command.sender_bot_id
        && row.state.kind == bcs_service_api::DeliveryType::Send && row.state.status == Status::Queued).count(), 1);
    managed.set_admission_available(false);
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::DeliveryUnknown { .. }), "{receipt:?}");
    command.run_id = "fresh-result".into();
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::Failed { .. }), "{receipt:?}");
    assert_eq!(managed.snapshot(None).await.unwrap().len(), rows.len());
    assert_eq!(messages.get_current_seq(&command.session_id).await.unwrap(), 1);
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn publication_receipt_checks_prior_result_while_draining_a_disabled_lane() {
    use bcs_service_api::StateMachineChatResultOutcome as Receipt;
    let (publisher, _, managed, delivery, flow) = publication_fixture(true).await;
    let mut command = publication_command();
    command.sender_bot_id = "bot-driver".into();
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::Published), "{receipt:?}");
    let admitted = managed.snapshot(None).await.unwrap().len();
    drop(publisher);
    let mut flow = Arc::try_unwrap(flow).ok().unwrap();
    flow.group_delivery_limits.clear();
    let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(flow));
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::DeliveryUnknown { .. }), "{receipt:?}");
    command.run_id = "fresh-while-draining".into();
    let receipt = publisher.publish_chat_result_with_receipt(command).await;
    assert!(matches!(receipt, Receipt::Failed { .. }), "{receipt:?}");
    assert_eq!(managed.snapshot(None).await.unwrap().len(), admitted);
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn publication_receipt_requires_authoritative_absence_after_rejection() {
    use bcs_service_api::StateMachineChatResultOutcome as Receipt;
    let (publisher, _, _, delivery, flow) = publication_fixture(true).await;
    drop(publisher);
    // No schema: a failed primary read must never count as an empty result.
    let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    let repo = Arc::new(MySqlMessageStore::sqlite(db, "dev".into()));
    let managed = Arc::new(bcs_message_flow::managed_delivery::ManagedMessageDelivery::new(repo.clone()));
    managed.set_admission_available(false);
    let flow = Arc::try_unwrap(flow).ok().unwrap().with_message_repo(repo).with_managed_deliveries(managed);
    let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(flow));
    let mut command = publication_command();
    command.sender_bot_id = "bot-driver".into();
    let receipt = publisher.publish_chat_result_with_receipt(command).await;
    assert!(matches!(receipt, Receipt::DeliveryUnknown { .. }), "{receipt:?}");
    assert!(delivery.frames().await.is_empty());
}

#[tokio::test]
async fn publication_receipt_preserves_uncertainty_on_storage_errors_and_lost_commit_ack() {
    use bcs_service_api::StateMachineChatResultOutcome as Receipt;
    for stage in ["admit", "admit_after_commit"] {
        let (publisher, messages, managed, delivery, flow) = publication_fixture(true).await;
        drop(publisher);
        let flow = Arc::try_unwrap(flow).ok().unwrap();
        let fault = Arc::new(failing_delivery::FailingDelivery::new(managed.clone()));
        fault.arm(stage, 1);
        let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(flow.with_managed_deliveries(fault.clone())));
        let mut command = publication_command();
        command.sender_bot_id = "bot-driver".into();
        let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
        assert_eq!(fault.remaining(), 0);
        assert!(matches!(receipt, Receipt::DeliveryUnknown { .. }), "{stage}: {receipt:?}");
        let committed = stage == "admit_after_commit";
        let rows = managed.snapshot(None).await.unwrap();
        assert_eq!(rows.iter().filter(|row| row.target_bot_id == command.sender_bot_id
            && row.state.kind == bcs_service_api::DeliveryType::Send).count(), usize::from(committed));
        assert_eq!(messages.get_current_seq(&command.session_id).await.unwrap(), i64::from(committed));
        assert!(delivery.frames().await.is_empty());
    }
}

#[tokio::test]
async fn publication_receipt_preserves_legacy_creator_send_after_switch_to_closed_queue() {
    use bcs_service_api::StateMachineChatResultOutcome as Receipt;
    let (publisher, _, managed, delivery, flow) = publication_fixture(false).await;
    let mut command = publication_command();
    command.sender_bot_id = "bot-driver".into();
    let receipt = publisher.publish_chat_result_with_receipt(command.clone()).await;
    assert!(matches!(receipt, Receipt::Published), "{receipt:?}");
    drop(publisher);
    let flow = Arc::try_unwrap(flow).ok().unwrap()
        .with_managed_deliveries(managed.clone())
        .with_group_delivery_limits(BTreeMap::from([("bot-driver".into(), 10)]));
    managed.set_admission_available(false);
    let publisher = MessageFlowStateMachineResultPublisher::new(Arc::new(flow));
    let receipt = publisher.publish_chat_result_with_receipt(command).await;
    assert!(matches!(receipt, Receipt::DeliveryUnknown { .. }), "{receipt:?}");
    assert_eq!(delivery.targets().await.iter().filter(|target| target.bot_id() == "bot-driver").count(), 1);
    assert!(managed.snapshot(None).await.unwrap().is_empty());
}

#[tokio::test]
async fn publication_receipt_distinguishes_creator_rejection_from_partial_or_unknown_send() {
    use bcs_service_api::StateMachineChatResultOutcome as Receipt;
    for (queued, rejected) in [(true, false), (false, false), (false, true)] {
        let (publisher, _, managed, delivery, _) = publication_fixture_with_options(
            GroupStrategy::Chat, queued.then(|| BTreeMap::from([("bot-driver".into(), 10)])),
        ).await;
        let mut command = publication_command();
        command.sender_bot_id = "bot-driver".into();
        if queued {
            delivery.not_delivered_for("bot-observer").await;
        } else if rejected {
            delivery.not_delivered_for("bot-driver").await;
        } else {
            delivery.fail_for("bot-driver").await;
        }
        let receipt = publisher.publish_chat_result_with_receipt(command).await;
        if rejected {
            assert!(matches!(receipt, Receipt::Failed { .. }), "{receipt:?}");
        } else {
            assert!(matches!(receipt, Receipt::DeliveryUnknown { .. }), "{receipt:?}");
        }
        if queued {
            let rows = managed.snapshot(None).await.unwrap();
            assert_eq!(rows.len(), 1);
            assert_eq!(rows[0].target_bot_id, "bot-driver");
            assert_eq!(rows[0].state.kind, bcs_service_api::DeliveryType::Send);
        }
    }
}

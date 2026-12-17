use std::collections::BTreeMap;
use std::sync::Arc;

use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status};
use bcs_domain::{MessageAudience, MessageVisibilityDomain, SessionStatus};
use bcs_message_flow::BcsMessageFlow;
use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
use bcs_message_store::MemoryMessageRepo;
use bcs_service_api::{
    BotDeliveryKind, BotDeliveryPort, GroupCoreService, ManagedDeliveryPreparationService,
    ManagedMessageDeliveryService, MessageFlowService, RoutingCoreService,
    StateMachineRunResultPublishCommand, StateMachineRunResultPublishOutcome,
};
use bcs_service_api::port::repo::MessageRepoPort;

#[path = "../../../test-support/message_flow_contract_support.rs"]
mod flow_support;
#[path = "support/session.rs"]
mod session_support;

use session_support::{StaticSessionManagement, test_session};

async fn fixture(
    queued: bool,
    mutate_session: Option<SessionStatus>,
) -> (
    Arc<BcsMessageFlow>,
    Arc<MemoryMessageRepo>,
    Arc<ManagedMessageDelivery>,
    Arc<flow_support::RecordingBotDelivery>,
) {
    let support = flow_support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let participants = support.group.get("group-1").await.unwrap().participants;
    let mut session = test_session("group-1:result", "group-1", participants);
    if let Some(status) = mutate_session {
        session.status = status;
    }
    let messages = Arc::new(MemoryMessageRepo::new());
    let managed = Arc::new(ManagedMessageDelivery::new(messages.clone()));
    let routing: Arc<dyn RoutingCoreService> = support.routing.clone();
    let flow = BcsMessageFlow::new(
        support.group.clone(),
        routing,
        support.registry.clone(),
        support.bot_delivery.clone(),
        support.frontend_delivery.clone(),
    )
    .with_message_repo(messages.clone())
    .with_session_management(Arc::new(StaticSessionManagement::new(session)));
    let flow = if queued {
        flow.with_managed_deliveries(managed.clone())
            .with_group_delivery_limits(BTreeMap::from([("bot-driver".into(), 10)]))
    } else {
        flow
    };
    (Arc::new(flow), messages, managed, support.bot_delivery.clone())
}

fn command(run_id: &str, recipient: &str) -> StateMachineRunResultPublishCommand {
    StateMachineRunResultPublishCommand {
        run_id: run_id.into(),
        group_id: "group-1".into(),
        session_id: "group-1:result".into(),
        recipient_bot_id: recipient.into(),
        content: "[State Machine Run Result]\nrun_id=run-1\nworkflow=Test\nstatus=failed\nreason=node_failed\nfailed_node=second\nfailed_attempt=0\ncompleted_nodes=first".into(),
        created_at_ms: 100,
    }
}

#[tokio::test]
async fn legacy_publish_is_bot_only_idempotent_and_redacted() {
    let (flow, messages, _, delivery) = fixture(false, None).await;
    let outcome = flow
        .publish_state_machine_run_result(command("run-1", "bot-driver"))
        .await
        .unwrap();
    assert_eq!(outcome, StateMachineRunResultPublishOutcome::Accepted);
    let saved = messages
        .get_message_by_id("group-1:result", "run-result:run-1")
        .await
        .unwrap()
        .unwrap();
    assert_eq!(saved.sender_id, "system");
    assert_eq!(saved.owner_bot_id.as_deref(), Some("bot-driver"));
    assert_eq!(saved.visibility_domain, Some(MessageVisibilityDomain::StateMachine));
    assert_eq!(
        saved.audience,
        Some(MessageAudience::directed(["bot-driver"]).unwrap())
    );
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
    assert_eq!(delivery.targets().await.len(), 1);
    assert_eq!(delivery.targets().await[0].bot_id(), "bot-driver");
    assert_eq!(delivery.kinds().await, vec![BotDeliveryKind::Send]);
    let frame = serde_json::to_string(&delivery.frames().await[0]).unwrap();
    assert!(frame.contains("State Machine Run Result"));
    assert!(!frame.contains("artifact"));

    let replay = flow
        .publish_state_machine_run_result(command("run-1", "bot-driver"))
        .await
        .unwrap();
    assert_eq!(replay, StateMachineRunResultPublishOutcome::Accepted);
    assert_eq!(delivery.targets().await.len(), 1);
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
}

#[tokio::test]
async fn boundary_skips_missing_recipient_ended_session_and_closed_group() {
    let (flow, messages, _, delivery) = fixture(false, None).await;
    let skipped = flow
        .publish_state_machine_run_result(command("run-1", "bot-removed"))
        .await
        .unwrap();
    assert_eq!(skipped, StateMachineRunResultPublishOutcome::Skipped);
    assert!(delivery.targets().await.is_empty());
    assert!(messages.get_message_by_id("group-1:result", "run-result:run-1").await.unwrap().is_none());

    let (flow, messages, _, delivery) = fixture(false, Some(SessionStatus::Completed)).await;
    let skipped = flow
        .publish_state_machine_run_result(command("run-1", "bot-driver"))
        .await
        .unwrap();
    assert_eq!(skipped, StateMachineRunResultPublishOutcome::Skipped);
    assert!(delivery.targets().await.is_empty());
    assert!(messages.get_message_by_id("group-1:result", "run-result:run-1").await.unwrap().is_none());

    let (flow, messages, _, delivery) = fixture(false, None).await;
    let mut group = flow.group.get("group-1").await.unwrap();
    group.status = bcs_domain::GroupStatus::Inactive;
    flow.group.upsert(group).await.unwrap();
    let skipped = flow
        .publish_state_machine_run_result(command("run-1", "bot-driver"))
        .await
        .unwrap();
    assert_eq!(skipped, StateMachineRunResultPublishOutcome::Skipped);
    assert!(delivery.targets().await.is_empty());
    assert!(messages.get_message_by_id("group-1:result", "run-result:run-1").await.unwrap().is_none());
}

#[tokio::test]
async fn queued_publish_admits_one_directed_send_for_the_creator_only() {
    let (flow, messages, managed, delivery) = fixture(true, None).await;
    let outcome = flow
        .publish_state_machine_run_result(command("run-1", "bot-driver"))
        .await
        .unwrap();
    assert_eq!(outcome, StateMachineRunResultPublishOutcome::Accepted);
    assert!(delivery.targets().await.is_empty());
    let rows = managed.snapshot(None).await.unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].target_bot_id, "bot-driver");
    assert_eq!(rows[0].flow_kind, DeliveryFlowKind::System);
    assert_eq!(rows[0].state.kind, bcs_domain::DeliveryType::Send);
    assert_eq!(rows[0].state.status, Status::Queued);
    let preparer = bcs_message_flow::queued_group::QueuedGroupPreparation {
        flow: Arc::downgrade(&flow),
        deliveries: managed.clone(),
    };
    let prepared = preparer.prepare(&rows[0]).await.unwrap();
    assert!(delivery.deliver(prepared.command).await.unwrap().delivered);
    let frame = serde_json::to_string(&delivery.frames().await[0]).unwrap();
    assert!(frame.contains("State Machine Run Result"));
    assert_eq!(delivery.targets().await[0].bot_id(), "bot-driver");
    assert_eq!(delivery.kinds().await, vec![BotDeliveryKind::Send]);
    let saved = messages
        .get_message_by_id("group-1:result", "run-result:run-1")
        .await
        .unwrap()
        .unwrap();
    assert_eq!(saved.visibility_domain, Some(MessageVisibilityDomain::StateMachine));
    assert_eq!(
        saved.audience,
        Some(MessageAudience::directed(["bot-driver"]).unwrap())
    );
    let replay = flow
        .publish_state_machine_run_result(command("run-1", "bot-driver"))
        .await
        .unwrap();
    assert_eq!(replay, StateMachineRunResultPublishOutcome::Accepted);
    assert_eq!(managed.snapshot(None).await.unwrap().len(), 1);
    assert_eq!(messages.get_current_seq("group-1:result").await.unwrap(), 1);
}

use super::*;
use bcs_service_api::{
    CancelStateMachineRunCommand, StateMachineRunResultCheckpointStatus as CheckpointStatus,
};

#[derive(Default)]
struct PersistingRunEventFactory {
    events: StdMutex<Vec<NewEvent>>,
}

impl EventRecordFactoryPort for PersistingRunEventFactory {
    fn prepare(&self, event: NewEvent) -> Result<Option<AppendEventRecord>, EventRecordError> {
        self.events.lock().unwrap().push(event.clone());
        Ok(Some(AppendEventRecord {
            recorded_at: event.occurred_at.clone(),
            event,
            retention_until_ms: u64::MAX,
            env: "test".into(),
        }))
    }
}

fn two_node_yaml() -> String {
    r#"
api_version: bcs.collaboration/v1
id: run-result-test
version: 1
name: Run Result Test
participants:
  driver:
    bot_id: driver-bot
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    defaults:
      node_timeout_ms: 60000
      max_attempts: 1
    nodes:
      first:
        kind: bot_task
        display_name: First
        assignee:
          type: bot_binding
          binding: driver
        instruction: First step.
        transitions:
          complete:
            targets: [second]
      second:
        kind: bot_task
        display_name: Second
        assignee:
          type: bot_binding
          binding: driver
        instruction: Second step.
        final_output: true
"#
    .into()
}

async fn start_chat_run(h: &Harness, yaml: String) -> (String, StateMachineRun) {
    let session = h
        .sessions
        .create_or_reactivate(CreateOrReactivateCommand {
            group_id: "group-1".into(),
            session_id: None,
            params: NewSessionParams {
                session_kind: SessionKind::Chat,
                participants: test_group().participants,
                ..Default::default()
            },
        })
        .await
        .unwrap()
        .session;
    let mut start = command(yaml, false);
    start.session_id = Some(session.id.clone());
    start.caller_id = Some("driver-bot".into());
    let run = h
        .runtime
        .start_state_machine_run(start)
        .await
        .unwrap()
        .view
        .run;
    (session.id, run)
}

async fn terminal_state(
    h: &Harness,
    index: usize,
    run: &StateMachineRun,
    state: ChatEventState,
    text: &str,
) -> Result<bcs_service_api::HandleBotTerminalEventOutcome, CollaborationRuntimeError> {
    let id = h.delivery.commands.lock().await[index].run_id.clone();
    h.runtime
        .handle_bot_terminal_event(bcs_service_api::HandleBotTerminalEventCommand {
            bot_id: "driver-bot".into(),
            run_id: id.clone(),
            event_type: "chat.event".into(),
            event_payload: json!({
                "run_id": id,
                "state": if state == ChatEventState::Error { "error" } else { "final" },
                "message": {"content": [{"type": "text", "text": text}]}
            }),
            state,
            bcs_session_id: Some(run.session_id.clone()),
        })
        .await
}

async fn recover_run_results(h: &Harness) -> bcs_service_api::StateMachineProgressionRecoveryPage {
    h.runtime
        .recover_state_machine_run_results(None, 32)
        .await
        .unwrap()
}

#[tokio::test]
async fn failed_chat_run_delivers_redacted_result_once_and_emits_failed_event() {
    let (mut h, _) = harness(&[]).await;
    let events = Arc::new(PersistingRunEventFactory::default());
    let publisher = Arc::new(RecordingResultPublisher::default());
    h.runtime = h
        .runtime
        .with_result_publisher(publisher.clone())
        .with_event_record_factory(events.clone());
    let (_session_id, run) = start_chat_run(&h, two_node_yaml()).await;
    terminal_state(&h, 0, &run, ChatEventState::Final, "first artifact 苹果 secret")
        .await
        .unwrap();
    let _ = terminal_state(&h, 1, &run, ChatEventState::Error, "boom 苹果 secret").await;
    assert_eq!(
        h.store.get_run(&run.run_id).await.unwrap().unwrap().status,
        StateMachineRunStatus::Failed
    );
    let commands = publisher.run_result_commands.lock().await.clone();
    assert_eq!(commands.len(), 1);
    let command = &commands[0];
    assert_eq!(command.run_id, run.run_id);
    assert_eq!(command.recipient_bot_id, "driver-bot");
    for expected in [
        "[State Machine Run Result]",
        &format!("run_id={}", run.run_id),
        "workflow=Run Result Test",
        "status=failed",
        "reason=node_failed",
        "failed_node=second",
        "failed_attempt=0",
        "completed_nodes=first",
    ] {
        assert!(
            command.content.contains(expected),
            "missing {expected}: {}",
            command.content
        );
    }
    for forbidden in ["苹果", "secret", "boom", "first artifact"] {
        assert!(!command.content.contains(forbidden), "{forbidden} leaked");
    }
    let checkpoint = h.store.get_run_result(&run.run_id).await.unwrap().unwrap();
    assert_eq!(checkpoint.status, CheckpointStatus::Delivered);
    let event = events
        .events
        .lock()
        .unwrap()
        .iter()
        .find(|event| event.event_type == "state_machine.run.failed")
        .cloned()
        .expect("failed event");
    assert_eq!(event.data["reason"], "node_failed");
    assert_eq!(event.data["failed_node_id"], "second");
    assert_eq!(event.data["failed_attempt"], 0);
    assert_eq!(event.data["completed_node_ids"], json!(["first"]));
    let serialized = serde_json::to_string(&event.data).unwrap();
    assert!(!serialized.contains("苹果"));
    assert!(!serialized.contains("secret"));
    assert!(!serialized.contains("boom"));
    assert!(h.public_events.get_event(&event.event_id, "test").await.unwrap().is_some());

    assert_eq!(recover_run_results(&h).await.scanned, 0);
    h.runtime
        .cancel_state_machine_run(CancelStateMachineRunCommand {
            run_id: run.run_id.clone(),
            reason: Some("late cancel".into()),
        })
        .await
        .unwrap();
    let _ = terminal_state(&h, 1, &run, ChatEventState::Final, "late artifact").await;
    assert_eq!(publisher.run_result_commands.lock().await.len(), 1);
    assert_eq!(
        h.store.get_run(&run.run_id).await.unwrap().unwrap().status,
        StateMachineRunStatus::Failed
    );
    assert_eq!(
        h.store.get_node_run(&run.run_id, "second").await.unwrap().unwrap().status,
        StateMachineNodeStatus::Failed
    );
}

#[tokio::test]
async fn aborted_chat_run_delivers_user_aborted_result_and_event_once() {
    let (mut h, _) = harness(&[]).await;
    let events = Arc::new(PersistingRunEventFactory::default());
    let publisher = Arc::new(RecordingResultPublisher::default());
    h.runtime = h
        .runtime
        .with_result_publisher(publisher.clone())
        .with_event_record_factory(events.clone());
    let (_session_id, run) = start_chat_run(&h, two_node_yaml()).await;
    terminal_state(&h, 0, &run, ChatEventState::Final, "first done")
        .await
        .unwrap();
    h.runtime
        .cancel_state_machine_run(CancelStateMachineRunCommand {
            run_id: run.run_id.clone(),
            reason: Some("human stop".into()),
        })
        .await
        .unwrap();
    let commands = publisher.run_result_commands.lock().await.clone();
    assert_eq!(commands.len(), 1);
    assert!(commands[0].content.contains("status=aborted"));
    assert!(commands[0].content.contains("reason=user_aborted"));
    assert!(commands[0].content.contains("completed_nodes=first"));
    let event = events
        .events
        .lock()
        .unwrap()
        .iter()
        .find(|event| event.event_type == "state_machine.run.aborted")
        .cloned()
        .expect("aborted event");
    assert_eq!(event.data["reason"], "user_aborted");
    assert_eq!(event.data["completed_node_ids"], json!(["first"]));
    assert_eq!(
        h.store.get_run_result(&run.run_id).await.unwrap().unwrap().status,
        CheckpointStatus::Delivered
    );
    h.runtime
        .cancel_state_machine_run(CancelStateMachineRunCommand {
            run_id: run.run_id.clone(),
            reason: Some("again".into()),
        })
        .await
        .unwrap();
    assert_eq!(publisher.run_result_commands.lock().await.len(), 1);
}

#[tokio::test]
async fn failed_result_is_rescued_by_bounded_recovery_once() {
    let (mut h, _) = harness(&[]).await;
    h.runtime = h
        .runtime
        .with_result_publisher(Arc::new(FailingResultPublisher));
    let (_session_id, run) = start_chat_run(&h, two_node_yaml()).await;
    terminal_state(&h, 0, &run, ChatEventState::Final, "first")
        .await
        .unwrap();
    let _ = terminal_state(&h, 1, &run, ChatEventState::Error, "boom").await;
    assert_eq!(
        h.store.get_run_result(&run.run_id).await.unwrap().unwrap().status,
        CheckpointStatus::Pending
    );
    let publisher = Arc::new(RecordingResultPublisher::default());
    h.runtime = h.runtime.with_result_publisher(publisher.clone());
    let page = recover_run_results(&h).await;
    assert_eq!(page.scanned, 1);
    assert!(page.failures.is_empty());
    assert_eq!(publisher.run_result_commands.lock().await.len(), 1);
    assert_eq!(
        h.store.get_run_result(&run.run_id).await.unwrap().unwrap().status,
        CheckpointStatus::Delivered
    );
    assert_eq!(recover_run_results(&h).await.scanned, 0);
    assert_eq!(publisher.run_result_commands.lock().await.len(), 1);
}

#[tokio::test]
async fn ended_session_or_removed_recipient_skips_result_without_delivery() {
    for removed in [false, true] {
        let (mut h, _) = harness(&[]).await;
        h.runtime = h
            .runtime
            .with_result_publisher(Arc::new(FailingResultPublisher));
        let (session_id, run) = start_chat_run(&h, two_node_yaml()).await;
        terminal_state(&h, 0, &run, ChatEventState::Final, "first")
            .await
            .unwrap();
        let _ = terminal_state(&h, 1, &run, ChatEventState::Error, "boom").await;
        if removed {
            h.sessions
                .remove_participant(&session_id, "driver-bot")
                .await
                .unwrap();
        } else {
            h.sessions
                .complete_if_running(&session_id, None, None)
                .await
                .unwrap();
        }
        let publisher = Arc::new(RecordingResultPublisher::default());
        h.runtime = h.runtime.with_result_publisher(publisher.clone());
        let page = recover_run_results(&h).await;
        assert_eq!(page.scanned, 1);
        assert!(page.failures.is_empty());
        assert!(publisher.run_result_commands.lock().await.is_empty());
        assert_eq!(
            h.store.get_run_result(&run.run_id).await.unwrap().unwrap().status,
            CheckpointStatus::Skipped
        );
    }
}


#[tokio::test]
async fn startup_failure_convergence_delivers_startup_failed_result_and_fact() {
    let (mut h, _) = harness(&[]).await;
    let events = Arc::new(PersistingRunEventFactory::default());
    let publisher = Arc::new(RecordingResultPublisher::default());
    h.runtime = h
        .runtime
        .with_result_publisher(publisher.clone())
        .with_event_record_factory(events.clone());
    let session = h
        .sessions
        .create_or_reactivate(CreateOrReactivateCommand {
            group_id: "group-1".into(),
            session_id: None,
            params: NewSessionParams {
                session_kind: SessionKind::Chat,
                participants: test_group().participants,
                ..Default::default()
            },
        })
        .await
        .unwrap()
        .session;
    let run = StateMachineRun {
        run_id: "startup-gap-run".into(),
        root_run_id: Some("startup-gap-run".into()),
        rerun_of: None,
        definition_id: "missing-snapshot-definition".into(),
        definition_version: 1,
        group_id: "group-1".into(),
        group_version: 1,
        session_id: session.id.clone(),
        session_activation_count: None,
        created_by: Some("driver-bot".into()),
        status: StateMachineRunStatus::Running,
        input: json!({}),
        opening_message_override: None,
        output: None,
        error: None,
        created_at: 1,
        updated_at: 1,
        completed_at: None,
    };
    let node = StateMachineNodeRun {
        run_id: run.run_id.clone(),
        node_id: "answer".into(),
        status: StateMachineNodeStatus::Running,
        attempt: 0,
        node_timeout_ms: Some(60_000),
        timeout_deadline_ms: Some(60_001),
        max_attempts: 1,
        assignee_bot_id: Some("driver-bot".into()),
        outcome: None,
        responded_by: None,
        delivery_request_id: None,
        bot_delivery_run_id: None,
        artifact_text: None,
        error: None,
        started_at: Some(2),
        completed_at: None,
    };
    h.store.create_run(run.clone(), vec![node]).await.unwrap();
    let page = h
        .runtime
        .recover_state_machine_progression(None, 32)
        .await
        .unwrap();
    assert!(page.failures.is_empty(), "{:?}", page.failures);
    assert_eq!(
        h.store.get_run(&run.run_id).await.unwrap().unwrap().status,
        StateMachineRunStatus::Failed
    );
    let fact = h
        .store
        .get_startup_failure(&run.run_id)
        .await
        .unwrap()
        .expect("startup failure fact");
    assert_eq!(
        fact.missing,
        bcs_service_api::StateMachineMissingStartupFact::Snapshot
    );
    let commands = publisher.run_result_commands.lock().await.clone();
    assert_eq!(commands.len(), 1);
    assert!(commands[0].content.contains("reason=startup_failed"));
    assert!(commands[0].content.contains("status=failed"));
    assert_eq!(
        h.store.get_run_result(&run.run_id).await.unwrap().unwrap().status,
        CheckpointStatus::Delivered
    );
    assert!(events
        .events
        .lock()
        .unwrap()
        .iter()
        .any(|event| event.event_type == "state_machine.run.failed"
            && event.data["reason"] == "startup_failed"));
}


#[tokio::test]
async fn ten_fault_injections_deliver_manager_result_once_each() {
    for round in 0..10 {
        let (mut h, _) = harness(&[]).await;
        let events = Arc::new(PersistingRunEventFactory::default());
        let publisher = Arc::new(RecordingResultPublisher::default());
        h.runtime = h
            .runtime
            .with_result_publisher(publisher.clone())
            .with_event_record_factory(events.clone());
        let (_session_id, run) = start_chat_run(&h, two_node_yaml()).await;
        terminal_state(&h, 0, &run, ChatEventState::Final, "first")
            .await
            .unwrap();
        let _ = terminal_state(
            &h,
            1,
            &run,
            ChatEventState::Error,
            &format!("injected player bot failure #{round}"),
        )
        .await;
        assert_eq!(
            h.store.get_run(&run.run_id).await.unwrap().unwrap().status,
            StateMachineRunStatus::Failed,
            "round {round}"
        );
        let commands = publisher.run_result_commands.lock().await.clone();
        assert_eq!(commands.len(), 1, "round {round}");
        assert!(commands[0].content.contains("reason=node_failed"));
        assert_eq!(
            h.store.get_run_result(&run.run_id).await.unwrap().unwrap().status,
            CheckpointStatus::Delivered,
            "round {round}"
        );
        assert!(events
            .events
            .lock()
            .unwrap()
            .iter()
            .any(|event| event.event_type == "state_machine.run.failed"));
    }
}

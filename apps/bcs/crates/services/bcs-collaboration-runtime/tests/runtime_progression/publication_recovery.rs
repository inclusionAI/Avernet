use bcs_service_api::{RunResultCommand, RunResultOutcome, RunResultPath, StateMachineChatResultOutcome as Receipt};
use super::*;
use bcs_service_api::{StateMachineChatResultStatus as Status, CancelStateMachineRunCommand};

async fn start_chat(h: &Harness, yaml: String) -> StateMachineRun {
    let session = h.sessions.create_or_reactivate(CreateOrReactivateCommand {
        group_id: "group-1".into(), session_id: None,
        params: NewSessionParams { session_kind: SessionKind::Chat, participants: test_group().participants, ..Default::default() },
    }).await.unwrap().session;
    let mut start = command(yaml, false); start.session_id = Some(session.id); start.caller_id = Some("driver-bot".into());
    h.runtime.start_state_machine_run(start).await.unwrap().view.run
}

#[tokio::test]
async fn chat_publication_write_failures_before_send_recover_original_output() {
    for stage in ["save", "claim", "marker"] {
        let (mut h, runs) = harness(&[]).await;
        let publisher = Arc::new(RecordingResultPublisher::default());
        h.runtime = h.runtime.with_result_publisher(publisher.clone());
        let run = start_chat(&h, loop_yaml(1, false, false, 1)).await;
        terminal(&h, 0, &run, "iteration output").await.unwrap();
        match stage {
            "save" => &runs.fail_publication_save, "claim" => &runs.fail_publication_claim,
            _ => &runs.fail_publication_marker,
        }.store(true, Ordering::SeqCst);
        assert!(terminal(&h, 1, &run, "original final result").await.is_err());
        assert!(publisher.commands.lock().await.is_empty());
        assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
        h.definitions.hide_definitions.store(true, Ordering::SeqCst);
        install_runtime(&mut h, runs, &[]).await;
        h.runtime = h.runtime.with_result_publisher(publisher.clone());
        recover(&h).await; recover(&h).await;
        assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
        let commands = publisher.commands.lock().await;
        assert_eq!(commands.len(), 1); assert_eq!(commands[0].content, "original final result");
        assert_eq!(commands[0].session_id, run.session_id); assert_eq!(commands[0].sender_bot_id, "driver-bot");
        assert_eq!(h.store.get_chat_result(&run.run_id).await.unwrap().unwrap().payload.command, commands[0]);
        assert_eq!(h.sessions.get(&run.session_id).await.unwrap().unwrap().status, SessionStatus::Running);
        assert_eq!(h.delivery.commands.lock().await.len(), 2);
    }
}

#[tokio::test]
async fn chat_publication_lost_ack_does_not_resend_and_fails_at_original_deadline() {
    let (mut h, runs) = harness(&[]).await;
    let publisher = Arc::new(RecordingResultPublisher::default());
    h.runtime = h.runtime.with_result_publisher(publisher.clone());
    let run = start_chat(&h, single_node_yaml()).await;
    runs.fail_publication_finish.store(true, Ordering::SeqCst);
    assert!(terminal(&h, 0, &run, "may already be visible").await.is_err());
    let saved = h.store.get_chat_result(&run.run_id).await.unwrap().unwrap();
    assert_eq!(saved.status, Status::Delivering); assert!(saved.lease_owner.is_none());
    install_runtime(&mut h, runs, &[]).await;
    h.runtime = h.runtime.with_result_publisher(publisher.clone());
    recover(&h).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(h.store.expire_chat_result(&run.run_id, saved.payload.deadline_ms).await.unwrap());
    recover(&h).await; recover(&h).await;
    let failed = h.store.get_run(&run.run_id).await.unwrap().unwrap();
    assert_eq!(failed.status, StateMachineRunStatus::Failed);
    assert!(failed.error.unwrap().contains("delivery may be unknown"));
    assert!(publisher.results.lock().await.is_empty(), "an uncertain success must not wake the creator again");
    assert!(h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().is_none());
    assert_eq!(publisher.commands.lock().await.len(), 1);
    assert_eq!(h.sessions.get(&run.session_id).await.unwrap().unwrap().status, SessionStatus::Running);
}

#[tokio::test]
async fn chat_publication_saved_failure_recovers_without_calling_publisher_again() {
    let (mut h, runs) = harness(&[]).await;
    h.runtime = h.runtime.with_result_publisher(Arc::new(FailingResultPublisher));
    let run = start_chat(&h, single_node_yaml()).await;
    runs.fail_run_failure.store(true, Ordering::SeqCst);
    assert!(terminal(&h, 0, &run, "original result").await.is_err());
    assert_eq!(h.store.get_chat_result(&run.run_id).await.unwrap().unwrap().status, Status::Failed);
    let publisher = Arc::new(RecordingResultPublisher::default());
    install_runtime(&mut h, runs, &[]).await;
    h.runtime = h.runtime.with_result_publisher(publisher.clone());
    recover(&h).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    assert!(publisher.commands.lock().await.is_empty());
    let results = publisher.results.lock().await;
    assert_eq!(results.len(), 1);
    assert!(results[0].content.contains("publication_failed"));
    assert!(!results[0].content.contains("original result"));
}

struct ReceiptPublisher(Receipt);
#[async_trait]
impl StateMachineResultPublisherPort for ReceiptPublisher {
    async fn publish_chat_result_with_receipt(&self, _: StateMachineResultPublishCommand) -> Receipt {
        self.0.clone()
    }
    async fn publish_state_machine_result(&self, _: StateMachineResultPublishCommand) -> ServiceResult<()> {
        panic!("expected the explicit publication receipt")
    }
}

#[tokio::test]
async fn concurrent_recovery_notifies_once_only_for_a_proven_unsent_publication() {
    for (receipt, unknown) in [
        (Receipt::Failed { error: "private failure".into() }, false),
        (Receipt::DeliveryUnknown { error: "private failure".into() }, true),
    ] {
        let (mut h, runs) = harness(&[]).await;
        h.runtime = h.runtime.with_result_publisher(Arc::new(ReceiptPublisher(receipt)));
        let run = start_chat(&h, single_node_yaml()).await;
        // Interrupt after saving the receipt but before the terminal Run CAS.
        runs.fail_run_failure.store(true, Ordering::SeqCst);
        assert!(terminal(&h, 0, &run, "original result").await.is_err());
        let saved = h.store.get_chat_result(&run.run_id).await.unwrap().unwrap();
        assert_eq!(saved.status, Status::Failed);
        assert_eq!(saved.delivery_unknown, unknown);

        install_runtime(&mut h, runs, &[]).await;
        let publisher = Arc::new(RecordingResultPublisher::default());
        h.runtime = h.runtime.with_result_publisher(publisher.clone());
        tokio::join!(recover(&h), recover(&h));
        assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
        assert!(publisher.commands.lock().await.is_empty());
        assert_eq!(h.runtime.recover_state_machine_run_results(None, 32).await.unwrap().scanned, 0);
        let intent = h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap();
        let results = publisher.results.lock().await;
        if unknown {
            assert!(intent.is_none() && results.is_empty());
        } else {
            let notice = intent.unwrap().command;
            assert_eq!(notice.creator_bot_id, "driver-bot");
            assert!(notice.content.contains("publication_failed"));
            assert!(!notice.content.contains("private failure"));
            assert_eq!(results.as_slice(), &[notice]);
        }
    }
}

struct PausedPublisher { entered: Notify, proceed: Notify, calls: AtomicUsize }
#[async_trait]
impl StateMachineResultPublisherPort for PausedPublisher {
    async fn run_result_path(&self, _: &RunResultCommand) -> ServiceResult<RunResultPath> {
        Ok(RunResultPath::Direct)
    }
    async fn publish_run_result(&self, cmd: RunResultCommand, path: RunResultPath, lookup_only: bool)
        -> ServiceResult<RunResultOutcome> {
        assert_eq!(path, RunResultPath::Direct);
        assert!(!lookup_only);
        self.calls.fetch_add(1, Ordering::SeqCst);
        assert!(cmd.content.contains("user_aborted"));
        Ok(RunResultOutcome::Delivered)
    }

    async fn publish_state_machine_result(&self, _: StateMachineResultPublishCommand) -> ServiceResult<()> {
        self.calls.fetch_add(1, Ordering::SeqCst); self.entered.notify_one();
        self.proceed.notified().await; Ok(())
    }
}

#[tokio::test]
async fn chat_publication_in_flight_fences_concurrent_cancel_and_recovery() {
    let (mut h, _) = harness(&[]).await;
    let publisher = Arc::new(PausedPublisher { entered: Notify::new(), proceed: Notify::new(), calls: AtomicUsize::new(0) });
    h.runtime = h.runtime.with_result_publisher(publisher.clone());
    let run = start_chat(&h, single_node_yaml()).await;
    let foreground = terminal(&h, 0, &run, "cancel race"); tokio::pin!(foreground);
    tokio::select! { result = &mut foreground => panic!("unexpected completion: {result:?}"), () = publisher.entered.notified() => {} }
    recover(&h).await;
    assert_eq!(publisher.calls.load(Ordering::SeqCst), 1);
    let cancel = h.runtime.cancel_state_machine_run(CancelStateMachineRunCommand { run_id: run.run_id.clone(), reason: None }).await;
    assert!(matches!(cancel, Err(CollaborationRuntimeError::Conflict(_))));
    publisher.proceed.notify_one(); foreground.await.unwrap();
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
    assert_eq!(h.store.get_chat_result(&run.run_id).await.unwrap().unwrap().status, Status::Delivered);
    assert!(h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().is_none());
    recover(&h).await;
    assert_eq!(publisher.calls.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn chat_publication_two_recoverers_send_pending_result_once() {
    let (mut h, runs) = harness(&[]).await;
    let publisher = Arc::new(RecordingResultPublisher::default());
    h.runtime = h.runtime.with_result_publisher(publisher.clone());
    let run = start_chat(&h, single_node_yaml()).await;
    runs.fail_publication_claim.store(true, Ordering::SeqCst);
    assert!(terminal(&h, 0, &run, "single publication").await.is_err());
    let (a, b) = tokio::join!(h.runtime.recover_state_machine_progression(None, 32), h.runtime.recover_state_machine_progression(None, 32));
    assert!(a.unwrap().failures.is_empty()); assert!(b.unwrap().failures.is_empty());
    assert_eq!(publisher.commands.lock().await.len(), 1);
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
}

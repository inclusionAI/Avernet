use super::*;
use bcs_service_api::{StateMachineFailureAction, StateMachineFailureGuard};

async fn assert_same_dispatch(h: &Harness, runs: &FaultyRuns, run: &StateMachineRun, count: usize) {
    let dispatch = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!(dispatch.status, Status::Delivered);
    let deliveries = h.delivery.commands.lock().await;
    assert_eq!(deliveries.len(), 1);
    assert_eq!(deliveries[0].run_id, dispatch.payload.delivery_request_id);
    let writes = runs.disconnect_writes.lock().unwrap();
    assert_eq!(writes.len(), count);
    for write in writes.iter() {
        assert_eq!(write.run_id, run.run_id);
        assert_eq!(write.node_id, "answer");
        assert_eq!(write.attempt, 0);
        assert_eq!(write.action, StateMachineFailureAction::FailRun);
        let StateMachineFailureGuard::Disconnected { assignee_bot_id, delivery_request_id, dispatch_token } = &write.guard
            else { panic!("disconnect retry lost its guard") };
        assert_eq!(assignee_bot_id, BOT);
        assert_eq!(delivery_request_id, &dispatch.payload.delivery_request_id);
        assert_eq!(*dispatch_token, dispatch.lease_token);
    }
}

#[tokio::test]
async fn transient_disconnect_write_error_retries_original_attempt_and_notifies_once() {
    let (h, io, sink, runs) = setup_with_runs().await;
    let run = start(&h, 1).await;
    *io.current.lock().unwrap() = Some("b");
    runs.disconnect_failures.store(1, Ordering::SeqCst);
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    terminal(&h, 0, &run, "too late").await.unwrap();
    recover(&h).await;
    assert_same_dispatch(&h, &runs, &run, 2).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    assert!(sink.commands.lock().await.is_empty());
    let notices = sink.results.lock().await;
    assert_eq!(notices.len(), 1);
    assert_eq!(notices[0].run_id, run.run_id);
    assert_eq!(notices[0].creator_bot_id, BOT);
}

#[tokio::test]
async fn lost_disconnect_write_receipt_does_not_overwrite_a_committed_failure() {
    let (h, _, sink, runs) = setup_with_runs().await;
    let run = start(&h, 1).await;
    runs.lose_disconnect_receipt.store(true, Ordering::SeqCst);
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    assert_same_dispatch(&h, &runs, &run, 2).await;
    assert!(h.store.get_node_attempt_failure(&run.run_id, "answer", 0).await.unwrap().is_some());
    assert!(sink.results.lock().await.is_empty());
    recover(&h).await;
    recover(&h).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    assert_eq!(sink.results.lock().await.len(), 1);
}

#[tokio::test]
async fn run_termination_error_after_the_disconnect_cas_uses_durable_recovery() {
    let (h, _, sink, runs) = setup_with_runs().await;
    let run = start(&h, 1).await;
    runs.fail_run_failure.store(true, Ordering::SeqCst);
    assert!(h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.is_err());
    assert_eq!(h.store.get_node_run(&run.run_id, "answer").await.unwrap().unwrap().status,
        StateMachineNodeStatus::Failed);
    assert!(sink.results.lock().await.is_empty());
    recover(&h).await;
    recover(&h).await;
    assert_same_dispatch(&h, &runs, &run, 1).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    assert_eq!(sink.results.lock().await.len(), 1);
}

#[tokio::test]
async fn callback_after_failed_disconnect_write_wins_before_retry() {
    let (h, io, sink, runs) = setup_with_runs().await;
    let run = start(&h, 1).await;
    *io.current.lock().unwrap() = Some("b");
    runs.disconnect_failures.store(1, Ordering::SeqCst);
    let loss = h.runtime.handle_bot_disconnect(BOT, "a", &|| false);
    tokio::pin!(loss);
    // Drive the handler up to its retry delay. Do not poll it again until
    // the original callback has committed, even on a slow test machine.
    tokio::select! {
        biased;
        _ = runs.disconnect_write_failed.notified() => {},
        result = &mut loss => panic!("handler exited before retry: {result:?}"),
    }
    terminal(&h, 0, &run, "finished").await.unwrap();
    loss.await.unwrap();
    assert_same_dispatch(&h, &runs, &run, 2).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
    assert_eq!(sink.commands.lock().await.len(), 1);
    assert!(sink.results.lock().await.is_empty());
}

#[tokio::test]
async fn leadership_loss_during_disconnect_backoff_stops_original_term() {
    let (h, io, sink, runs) = setup_with_runs().await;
    let run = start(&h, 1).await;
    *io.current.lock().unwrap() = Some("b");
    runs.disconnect_failures.store(1, Ordering::SeqCst);
    let lost = AtomicBool::new(false);
    let leadership_lost = || lost.load(Ordering::SeqCst);
    let loss = h.runtime.handle_bot_disconnect(BOT, "a", &leadership_lost);
    tokio::pin!(loss);
    tokio::select! {
        biased;
        _ = runs.disconnect_write_failed.notified() => lost.store(true, Ordering::SeqCst),
        result = &mut loss => panic!("handler exited before demotion: {result:?}"),
    }
    loss.await.unwrap();
    // A later term cannot turn that old connection's loss into a fresh failure.
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    assert_same_dispatch(&h, &runs, &run, 1).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(sink.results.lock().await.is_empty());
}

#[tokio::test]
async fn persistent_disconnect_write_failure_is_bounded_and_preserves_timeout() {
    let (h, io, sink, runs) = setup_with_runs().await;
    let run = start(&h, 1).await;
    let original = h.store.get_node_run(&run.run_id, "answer").await.unwrap().unwrap();
    let deadline = original.timeout_deadline_ms.unwrap();
    *io.current.lock().unwrap() = None;
    runs.disconnect_failures.store(usize::MAX, Ordering::SeqCst);
    let result = tokio::time::timeout(Duration::from_secs(10),
        h.runtime.handle_bot_disconnect(BOT, "a", &|| false)).await.expect("unbounded disconnect retries");
    assert!(result.is_err());
    recover(&h).await;
    assert_same_dispatch(&h, &runs, &run, 4).await;
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(sink.results.lock().await.is_empty());
    // Ask the same repository used by the timeout scanner at the precise
    // deadline boundary without modifying the Node or waiting a full minute.
    assert!(h.store.list_expired_running_node_runs(deadline - 1, 0, 1).await.unwrap().is_empty());
    let due = h.store.list_expired_running_node_runs(deadline, 0, 1).await.unwrap();
    assert_eq!(due.len(), 1);
    assert_eq!(due[0].run_id, run.run_id);
    assert_eq!(due[0].node_id, original.node_id);
    assert_eq!(due[0].attempt, original.attempt);
    assert_eq!(due[0].delivery_request_id, original.delivery_request_id);
    assert_eq!(due[0].timeout_deadline_ms, Some(deadline));
}

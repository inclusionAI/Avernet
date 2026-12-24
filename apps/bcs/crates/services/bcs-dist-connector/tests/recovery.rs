//! Takeover, resume and the SENT policy.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use bcs_dist_model::*;
use bcs_service_api::core::dist_connector::{DistConnectorCoreService, Report, ReportCursor};
use bcs_service_api::port::dist_agent::{AgentReadError, QueryOutcome};
use bcs_service_api::port::repo::distributed::dispatch::*;
use bcs_service_api::port::repo::distributed::inbox::InboxProducerPort;
use bcs_service_api::port::repo::distributed::ownership::Liveness;
use rig::*;
use serde_json::json;
use std::sync::Arc;

/// The agent's typed "no such task" answer, as the agent client reports it.
const TASK_NOT_FOUND: &str = AgentReadError::TASK_NOT_FOUND;

/// A former holder (conn-01) takes the call to `phase` and then dies.
async fn former_holder(rig: &Rig, spec: DispatchSpec, phase: DispatchPhase) -> Box<dyn HeldDispatchPort> {
    rig.worker.create_spec(spec).await;
    let mut held = acquire(&queue(&rig.store), &instance("conn-01")).await;
    if phase != DispatchPhase::Claimed {
        held.begin_send(start_op()).await.unwrap();
    }
    if phase == DispatchPhase::Accepted {
        held.record_acceptance(accepted(start_op())).await.unwrap();
    }
    held
}

fn dead_holders(rig: &mut Rig) {
    rig.membership = Arc::new(FixedLiveness(Liveness::Dead));
}

#[tokio::test]
async fn conservative_recovery_does_not_send_claimed_or_sending_without_deduplication() {
    for phase in [DispatchPhase::Claimed, DispatchPhase::Sending] {
        let mut rig = Rig::new().await;
        rig.config = rig.config.with_conservative_recovery("prior execution could not be confirmed");
        let _old = former_holder(&rig, dispatch_spec(&did()), phase).await;
        dead_holders(&mut rig);
        rig.agent.on_start(Reply::Completed(Payload::Inline(json!({"message":{"parts":[{"text":"answer"}]}}))));
        rig.worker.notify().await;
        use bcs_dist_connector::observer::{Activity, ConnectorEvent, DispatchResult};
        let engine = rig.engine();
        let (signals, activity) = std::sync::mpsc::channel();
        let (tx, attempts) = std::sync::mpsc::channel();
        assert!(engine.install_observers(None, move |event| {
            if let ConnectorEvent::Dispatch(attempt) = event { tx.send(attempt.result).unwrap(); }
        }, Some(Arc::new(move |_, _, _, _, event| { signals.send(event).unwrap(); }))));
        let running = engine.clone();
        let task = tokio::spawn(async move { running.run().await });
        until("terminal failure", || async { rig.phase().await == "ended" && engine.capacity().active_calls == 0 }).await;
        task.abort();
        assert!(matches!(attempts.try_recv(), Ok(DispatchResult::Unknown)));
        let observed: Vec<_> = activity.try_iter().collect();
        assert!(observed.contains(&Activity::Callback));
        assert!(!observed.contains(&Activity::Progress));
        assert_eq!(rig.agent.count("start"), 0);
        assert_eq!(rig.doc().await["execution"]["outcome"], "failed");
        let reported = rig.inbox_events().await;
        assert_eq!(reported.len(), 1);
        assert_eq!(reported[0].1.payload, Payload::Inline(json!({
            "state": "failed",
            "code": "start_outcome_unknown",
            "message": "prior execution could not be confirmed",
        })));
    }
}

#[tokio::test]
async fn conservative_recovery_resends_claimed_only_with_the_original_id_when_idempotent() {
    let mut rig = Rig::new().await;
    rig.config = rig.config.with_conservative_recovery("prior execution could not be confirmed");
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Claimed).await;
    dead_holders(&mut rig);
    rig.agent.change_capabilities(|caps| caps.idempotent_start = true);
    rig.agent.on_start(Reply::Completed(Payload::Inline(json!({"message":{"parts":[{"text":"answer"}]}}))));
    rig.worker.notify().await;
    let _running = rig.start();
    until("dispatch finished", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.doc().await["execution"]["outcome"], "completed");
    assert_eq!(rig.agent.count("start"), 1);
    assert!(rig.agent.calls()[0].starts_with(&format!("start {DID}:start ")));
}

#[tokio::test]
async fn expired_start_before_send_reports_failure_without_calling_the_agent() {
    let rig = Rig::new().await;
    let mut spec = dispatch_spec(&did());
    spec.deadline = TimestampMillis(NOW);
    rig.worker.create_spec(spec).await;
    rig.agent.on_start(Reply::Completed(Payload::Inline(json!({"message":{"parts":[{"text":"answer"}]}}))));
    rig.worker.notify().await;
    let _running = rig.start();
    until("terminal report", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.agent.count("start"), 0);
    assert_eq!(rig.doc().await["execution"]["outcome"], "failed");
    assert_eq!(rig.kinds().await, ["error"]);
}

#[tokio::test]
async fn expired_start_on_takeover_can_query_but_cannot_resend_even_if_idempotent() {
    let mut rig = Rig::new().await;
    let mut spec = dispatch_spec(&did());
    spec.deadline = TimestampMillis(NOW + 1);
    rig.now = Arc::new(|| TimestampMillis(NOW + 1));
    rig.agent.change_capabilities(|c| { c.query_by_request = true; c.idempotent_start = true; });
    let _old = former_holder(&rig, spec, DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    rig.agent.on_request(found(TaskStatus::Completed, json!({"task":{"status":{"state":"TASK_STATE_COMPLETED"}}})));
    rig.agent.on_start(Reply::Completed(Payload::Inline(json!({"message":{"parts":[{"text":"answer"}]}}))));
    rig.worker.notify().await;
    let _running = rig.start();
    until("terminal report", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.agent.count("start"), 0);
    assert_eq!(rig.agent.count("query_request"), 1);
    assert_eq!(rig.kinds().await, ["final"]);
}

#[tokio::test]
async fn expired_start_after_intent_before_network_discards_the_first_permit() {
    use bcs_store_api::json::JsonStorePlugin;
    use futures::FutureExt;

    for dedup in [false, true] {
        let mut rig = Rig::new().await;
        rig.agent.change_capabilities(|c| c.idempotent_start = dedup);
        let spec = dispatch_spec(&did());
        let deadline = spec.deadline;
        // Advance the test clock at the durable phase boundary, not after a
        // wall-clock sleep. The in-memory model's get_json never suspends.
        let store = rig.store.clone();
        rig.now = Arc::new(move || {
            let doc = store.model.get_json(&disp_key()).now_or_never().unwrap().unwrap().unwrap();
            if doc.value["execution"]["phase"] == "sending" { deadline } else { TimestampMillis(NOW) }
        });
        rig.worker.create_spec(spec).await;
        rig.worker.notify().await;
        let running = rig.start();
        until("expired permit is unresolved", || async { running.pending_effects().await == 1 }).await;
        assert_eq!(rig.phase().await, "sending");
        assert_eq!(rig.agent.count("start"), 0);
        assert!(rig.kinds().await.is_empty());
    }
}

#[tokio::test]
async fn expired_start_without_query_does_not_mistake_sending_for_unsent() {
    let mut rig = Rig::new().await;
    let mut spec = dispatch_spec(&did());
    spec.deadline = TimestampMillis(NOW + 1);
    rig.now = Arc::new(|| TimestampMillis(NOW + 1));
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    let _old = former_holder(&rig, spec, DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    rig.worker.notify().await;
    let running = rig.start();
    until("expired intent is unresolved", || async { running.pending_effects().await == 1 }).await;
    assert_eq!(rig.agent.count("start"), 0);
    assert_eq!(rig.phase().await, "sending");
    assert!(rig.kinds().await.is_empty());
}

#[tokio::test]
async fn a_crash_between_final_and_finish_is_completed_by_the_next_holder() {
    let mut rig = Rig::new().await;
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
    // The former holder admitted the final event and died before `finish`.
    let rules = bcs_dist_connector::rules::DistConnectorRules;
    let view = serde_json::from_value::<DispatchView>({
        let mut doc = rig.doc().await;
        doc.as_object_mut().unwrap().remove("connector");
        doc
    })
    .unwrap();
    let mut cursor = ReportCursor { enqueued_at_ms: 3000, holder_epoch: HolderEpoch(1), last_seq: InputSeq(7) };
    let Report::Key(first) = rules.report(&view, &mut cursor, AgentEventKind::Terminal { status: TerminalStatus::Completed }, Some("evt-9".into()), Payload::Inline(json!({"state": "completed"}))) else {
        panic!("final is a key event");
    };
    rig.inbox().admit_connector(first.clone()).await.unwrap();
    assert_eq!(rig.phase().await, "accepted");

    // A new holder takes over, re-reads the remote task and re-reports.
    dead_holders(&mut rig);
    rig.agent.on_task(found(TaskStatus::Completed, json!({"state": "completed", "artifacts": [{"artifactId": "a-1"}]})));
    rig.worker.notify().await;
    let _running = rig.start();
    until("the call ends", || async { rig.phase().await == "ended" }).await;

    let doc = rig.doc().await;
    assert_eq!(doc["execution"]["outcome"], "completed");
    assert_eq!(doc["execution"]["holder"]["epoch"], 2);
    assert_eq!(doc["execution"]["holder"]["instance"]["node"], "conn-03");
    // Same identity, different bytes: the first report won, nothing was added.
    let reported = rig.inbox_events().await;
    assert_eq!(reported.len(), 1, "the final event took effect once");
    assert_eq!(reported[0].0.input_id, first.input.input_id);
    assert_eq!(reported[0].1.holder_epoch, HolderEpoch(1));
    assert_eq!(rig.agent.count("start"), 0, "an accepted call is never sent again");
    assert_eq!(rig.agent.count("query_task"), 1);
}

#[tokio::test]
async fn only_successful_terminal_queries_signal_progress_on_takeover() {
    use bcs_dist_connector::observer::Activity;
    for (status, outcome, progress) in [
        (TerminalStatus::Rejected, "failed", 0),
        (TerminalStatus::Failed, "failed", 0),
        (TerminalStatus::Canceled, "canceled", 0),
        (TerminalStatus::Completed, "completed", 1),
    ] {
        let mut rig = Rig::new().await;
        let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
        dead_holders(&mut rig);
        rig.agent.on_task(found(status.into(), json!({"state": status})));
        let engine = rig.engine();
        let (send, received) = std::sync::mpsc::channel();
        assert!(engine.install_observers(None, |_| {}, Some(Arc::new(move |_, _, _, _, signal| {
            send.send(signal).unwrap();
        }))));
        rig.worker.notify().await;
        let running = engine.clone();
        let task = tokio::spawn(async move { running.run().await });
        until("terminal query", || async { rig.phase().await == "ended" && engine.capacity().active_calls == 0 }).await;
        task.abort();
        assert_eq!(rig.agent.count("query_task"), 1);
        assert_eq!(rig.agent.count("start"), 0);
        assert_eq!(rig.doc().await["execution"]["outcome"], outcome);
        let inbox = rig.inbox_events().await;
        assert_eq!(inbox.len(), 1);
        assert_eq!(inbox[0].1.kind, AgentEventKind::Terminal { status });
        let events: Vec<_> = received.try_iter().collect();
        assert!(events.contains(&Activity::Callback));
        assert_eq!(events.iter().filter(|e| **e == Activity::Progress).count(), progress, "{status:?}");
    }
}

#[tokio::test]
async fn a_takeover_of_an_accepted_call_reattaches_and_restarts_seq_at_one() {
    let mut rig = Rig::new().await;
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
    dead_holders(&mut rig);
    rig.agent.on_task(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
    let events = rig.agent.subscribe_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    until("subscribed", || async { rig.agent.count("subscribe") == 1 }).await;
    events.send(delta("more")).unwrap();
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    let reported = rig.inbox_events().await;
    assert_eq!(rig.kinds().await, vec!["snapshot", "delta", "final"]);
    assert_eq!(
        reported.iter().map(|(_, e)| (e.holder_epoch.0, e.seq.0)).collect::<Vec<_>>(),
        vec![(2, 1), (2, 2), (2, 3)],
        "the new holder generation reports from seq 1"
    );
    assert_eq!(rig.agent.count("start"), 0);
}

/// Takes over an accepted call whose agent answers the task read with
/// `task` and every subscribe with the error `subscribe`.
async fn takeover_of_an_accepted_call(task: QueryOutcome, subscribe: &str) -> (Rig, Running) {
    let mut rig = Rig::new().await;
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
    dead_holders(&mut rig);
    rig.agent.on_task(task);
    rig.agent.fail_subscribe(subscribe);
    rig.worker.notify().await;
    let running = rig.start();
    (rig, running)
}

async fn assert_failed_as_gone(rig: &Rig, running: &Running) {
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    let doc = rig.doc().await;
    assert_eq!(doc["execution"]["outcome"], "failed");
    assert_eq!(doc["connector"]["finish_evidence"], "remote_task_not_found");
    assert_eq!(rig.kinds().await, vec!["error"], "the Worker is told once");
    assert_eq!(
        rig.inbox_events().await[0].1.payload,
        Payload::Inline(json!({"state": "failed", "code": "remote_task_not_found"}))
    );
    until("the actor is released", || async { running.active().await == 0 }).await;
    assert_eq!(running.pending_effects().await, 0);
}

#[tokio::test]
async fn a_takeover_of_a_call_whose_remote_task_is_gone_fails_it_without_subscribing() {
    // The agent lost the task (it kept it in memory, or dropped it when the
    // stream broke): the read says so definitely.
    let (rig, running) = takeover_of_an_accepted_call(QueryOutcome::NotFound, TASK_NOT_FOUND).await;
    assert_failed_as_gone(&rig, &running).await;
    settle().await;
    assert_eq!(rig.agent.count("query_task"), 1, "a definite answer is not asked for again");
    assert_eq!(rig.agent.count("subscribe"), 0, "a task that is gone is not subscribed to");
}

#[tokio::test]
async fn a_subscribe_that_says_the_task_is_gone_fails_a_call_that_cannot_be_read() {
    // No task read does not mean no task: the subscribe is still tried, and
    // its own definite answer ends the call.
    let (rig, running) = takeover_of_an_accepted_call(QueryOutcome::Unsupported, TASK_NOT_FOUND).await;
    assert_failed_as_gone(&rig, &running).await;
    settle().await;
    assert_eq!(rig.agent.count("subscribe"), 1, "a definite answer is not asked for again");
}

#[tokio::test]
async fn an_unreadable_task_is_still_subscribed_to() {
    let mut rig = Rig::new().await;
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
    dead_holders(&mut rig);
    rig.agent.on_task(QueryOutcome::Unsupported);
    let events = rig.agent.subscribe_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    until("subscribed", || async { rig.agent.count("subscribe") == 1 }).await;
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.doc().await["execution"]["outcome"], "completed");
    assert_eq!(rig.kinds().await, vec!["final"]);
}

#[tokio::test]
async fn an_unavailable_agent_is_asked_again_until_it_answers() {
    for (task, subscribe) in [
        (QueryOutcome::Unavailable { code: "transport".into() }, "transport"),
        // A bare 404 or gRPC 5 may come from a proxy or a route: no proof.
        (QueryOutcome::Unavailable { code: "http_404".into() }, "http_404"),
        (QueryOutcome::Unsupported, "grpc_5"),
    ] {
        let (rig, running) = takeover_of_an_accepted_call(task, subscribe).await;
        until("the subscribe is retried", || async { rig.agent.count("subscribe") >= 3 }).await;
        assert_eq!(rig.phase().await, "accepted", "{subscribe}: an unavailable agent proves nothing");
        assert!(rig.kinds().await.is_empty());
        assert_eq!(running.active().await, 1);
        // The agent is back and still has the task.
        rig.agent.on_task(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
        let events = rig.agent.subscribe_stream();
        until("subscribed", || async { rig.agent.subscriptions.lock().unwrap().is_empty() }).await;
        events.send(final_event()).unwrap();
        until("the call ends", || async { rig.phase().await == "ended" }).await;
        assert_eq!(rig.doc().await["execution"]["outcome"], "completed");
    }
}

#[tokio::test]
async fn a_stream_that_says_the_task_is_gone_fails_the_call() {
    // A subscribe-only agent: the stream opens, then its first read says the
    // task does not exist.
    let mut rig = Rig::new().await;
    rig.agent.change_capabilities(|caps| caps.query_by_task = false);
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
    dead_holders(&mut rig);
    let events = rig.agent.subscribe_stream();
    rig.worker.notify().await;
    let running = rig.start();
    until("subscribed", || async { rig.agent.count("subscribe") == 1 }).await;
    events.send(Err(AgentReadError::task_not_found())).unwrap();
    assert_failed_as_gone(&rig, &running).await;
    settle().await;
    assert_eq!(rig.agent.count("subscribe"), 1);
}

#[tokio::test]
async fn a_polled_task_that_is_gone_fails_the_call() {
    let mut rig = Rig::new().await;
    rig.agent.change_capabilities(|caps| caps.subscribe = false);
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Accepted).await;
    dead_holders(&mut rig);
    rig.agent.on_task(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
    rig.agent.on_task(QueryOutcome::NotFound);
    rig.worker.notify().await;
    let running = rig.start();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.doc().await["connector"]["finish_evidence"], "remote_task_not_found");
    assert_eq!(rig.kinds().await, vec!["snapshot", "error"]);
    until("the actor is released", || async { running.active().await == 0 }).await;
    settle().await;
    assert_eq!(rig.agent.count("query_task"), 2, "a definite answer is not asked for again");
}

#[tokio::test]
async fn a_possibly_sent_call_is_not_resent_without_a_capability() {
    let mut rig = Rig::new().await;
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    rig.worker.notify().await;
    let running = rig.start();
    until("the call is held and unresolved", || async { running.pending_effects().await == 1 }).await;
    settle().await;
    assert_eq!(rig.agent.count("start"), 0, "no blind resend");
    assert_eq!(rig.agent.count("query_request"), 0);
    assert_eq!(rig.phase().await, "sending", "it stays in its phase");
    assert_eq!(running.active().await, 1, "still held and polled");
    assert_eq!(rig.doc().await["execution"]["holder"]["epoch"], 2);

    // A cancel from the Worker's deadline is seen, but unknown is never
    // promoted to an end.
    rig.worker.cancel().await;
    until("the cancel is observed", || async {
        rig.doc().await["execution"]["cancellation"]["kind"] == "outcome_unknown"
    })
    .await;
    settle().await;
    assert_eq!(rig.phase().await, "sending");
    assert_eq!(rig.agent.count("cancel"), 0, "no remote task to cancel");
    assert!(rig.kinds().await.is_empty());
}

#[tokio::test]
async fn an_idempotent_start_is_resent_with_the_same_request_id() {
    let mut rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    let events = rig.agent.start_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    assert!(rig.agent.calls()[0].starts_with(&format!("start {DID}:start ")), "{:?}", rig.agent.calls());
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.agent.count("start"), 1);
}

#[tokio::test]
async fn an_agent_that_can_be_asked_is_asked_instead_of_resent() {
    let mut rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.query_by_request = true);
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    rig.agent.on_request(found(TaskStatus::Working, json!({"task": {}})));
    rig.agent.on_task(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
    let events = rig.agent.subscribe_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    assert_eq!(rig.agent.count("start"), 0);
    assert!(rig.agent.calls()[0].starts_with(&format!("query_request {DID}:start")));
    assert_eq!(rig.doc().await["execution"]["remote"]["task_id"], "rt-77c2");
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
}

#[tokio::test]
async fn an_agent_that_does_not_know_the_request_leaves_the_call_unresolved() {
    let mut rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.query_by_request = true);
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    rig.agent.on_request(QueryOutcome::NotFound);
    rig.worker.notify().await;
    let running = rig.start();
    until("unresolved", || async { running.pending_effects().await == 1 }).await;
    assert_eq!(rig.agent.count("start"), 0, "not found is no licence to resend");
    assert_eq!(rig.phase().await, "sending");
}

#[tokio::test]
async fn an_unknown_first_send_follows_the_same_policy() {
    // No capability: unresolved after one attempt.
    let rig = Rig::new().await;
    rig.worker.create().await;
    rig.worker.notify().await;
    rig.agent.on_start(Reply::Unknown);
    let running = rig.start();
    until("unresolved", || async { running.pending_effects().await == 1 }).await;
    settle().await;
    assert_eq!(rig.agent.count("start"), 1);
    assert_eq!(rig.phase().await, "sending");

    // A modeled durable receiver admitted the first call but lost its reply.
    let mut rig = Rig::new().await;
    Arc::get_mut(&mut rig.agent).unwrap().dedup_store = Some(Arc::default());
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    let mut spec = dispatch_spec(&did());
    spec.downstream_context = Some("keep-this-context".into());
    rig.worker.create_spec(spec).await;
    rig.worker.notify().await;
    let _running = rig.start();
    until("the original call ends", || async { rig.phase().await == "ended" }).await;
    let calls = rig.agent.calls();
    assert_eq!(rig.agent.count("start"), 2);
    assert_eq!(calls[0], calls[1], "same original ID, target, payload and context");
    assert_eq!(rig.agent.admissions.load(std::sync::atomic::Ordering::SeqCst), 1);
    assert_eq!(rig.doc().await["execution"]["outcome"], "completed");
}

#[tokio::test]
async fn a_rejected_resend_does_not_fail_a_start_that_may_have_arrived() {
    let rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    rig.worker.create_spec(dispatch_spec(&did())).await;
    rig.worker.notify().await;
    // The first send may have reached the agent; only the resend is refused.
    rig.agent.on_start(Reply::Unknown);
    rig.agent.on_start(Reply::Rejected("http_401"));
    let _running = rig.start();
    until("the resend was refused", || async { rig.agent.count("start") == 2 }).await;
    tokio::time::sleep(std::time::Duration::from_millis(150)).await;
    assert_eq!(rig.phase().await, "sending", "unresolved, not failed");
    assert!(rig.kinds().await.is_empty(), "no error event for a call whose task may be running");
    assert_eq!(rig.agent.count("start"), 2);
}

#[tokio::test]
async fn a_definite_not_sent_is_retried_three_times_then_unresolved() {
    let rig = Rig::new().await;
    rig.worker.create().await;
    rig.worker.notify().await;
    for _ in 0..4 {
        rig.agent.on_start(Reply::NotSent);
    }
    let running = rig.start();
    until("unresolved", || async { running.pending_effects().await == 1 }).await;
    settle().await;
    assert_eq!(rig.agent.count("start"), 4, "one attempt and three retries");
    assert_eq!(rig.phase().await, "sending");
    assert!(rig.kinds().await.is_empty(), "nothing is reported for a transport failure");

    // Nothing reached the agent, so the Worker's cancel simply ends the call.
    rig.worker.cancel().await;
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    let doc = rig.doc().await;
    assert_eq!(doc["execution"]["outcome"], "canceled");
    assert_eq!(doc["connector"]["finish_evidence"], "canceled_before_send");
    let reported = rig.inbox_events().await;
    assert_eq!(reported[0].1.payload, Payload::Inline(json!({"state": "canceled", "code": "canceled_before_send"})));
    assert_eq!(rig.agent.count("cancel"), 0);
    until("the actor is gone", || async { running.active().await == 0 }).await;
}

#[tokio::test]
async fn a_not_sent_start_succeeds_on_a_retry() {
    let rig = Rig::new().await;
    rig.worker.create().await;
    rig.worker.notify().await;
    rig.agent.on_start(Reply::NotSent);
    rig.agent.on_start(Reply::NotSent);
    let events = rig.agent.start_stream();
    let running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    assert_eq!(rig.agent.count("start"), 3);
    assert_eq!(running.pending_effects().await, 0);
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
}

#[tokio::test]
async fn owned_by_me_without_an_actor_resumes_under_a_new_generation() {
    let rig = Rig::new().await;
    rig.worker.create().await;
    // This instance holds the call but runs no actor for it (its claim answer
    // was lost, or the actor died).
    let orphan = acquire(&queue(&rig.store), &instance("conn-03")).await;
    assert_eq!(orphan.holder().epoch, HolderEpoch(1));
    let events = rig.agent.start_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    assert_eq!(rig.doc().await["execution"]["holder"]["epoch"], 2, "resume advances the generation");
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.inbox_events().await[0].1.holder_epoch, HolderEpoch(2));
}

#[tokio::test]
async fn a_holder_that_lost_the_call_stops_and_writes_nothing() {
    let mut rig = Rig::new().await;
    rig.config.poll_interval = std::time::Duration::from_secs(30); // it will not find out by polling
    let events = rig.agent.start_stream();
    rig.worker.create().await;
    rig.worker.notify().await;
    let running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;

    // Another Connector takes the call over (this one was only cut off).
    let other = queue_with(&rig.store, Arc::new(FixedLiveness(Liveness::Dead)), config(1));
    let ClaimOutcome::Acquired(mut second) = other.claim(claim_request(&instance("conn-07"))).await.unwrap() else {
        panic!("no takeover");
    };
    let version = stored(&rig.store).await.1;
    assert_eq!(running.active().await, 1, "the old actor does not know yet");

    // The old holder still receives the agent's final event. Its key event
    // is harmless (same identity for every holder), but its `finish` is
    // fenced: it stops and the dispatch is untouched.
    events.send(final_event()).unwrap();
    until("the old actor stops", || async { running.active().await == 0 }).await;
    assert_eq!(stored(&rig.store).await.1, version, "a lost holder writes nothing to the dispatch");
    assert_eq!(rig.phase().await, "accepted");
    assert_eq!(rig.doc().await["execution"]["holder"]["instance"]["node"], "conn-07");
    let reported = rig.inbox_events().await;
    assert_eq!(reported.len(), 1);
    assert_eq!(reported[0].1.holder_epoch, HolderEpoch(1), "tagged with the old holder epoch");

    // The new holder's own report of the same final takes effect once.
    second.finish(FinalDispatchOutcome::Completed, "by the new holder".into()).await.unwrap();
    assert_eq!(rig.doc().await["connector"]["finish_evidence"], "by the new holder");
}

#[tokio::test]
async fn an_actor_that_dies_is_resumed_under_a_new_generation() {
    let rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    rig.worker.create_spec(dispatch_spec(&did())).await;
    rig.worker.notify().await;
    rig.agent.on_start(Reply::Panic);
    let events = rig.agent.start_stream();
    let running = rig.start();
    until("accepted by the resumed actor", || async { rig.phase().await == "accepted" }).await;
    assert_eq!(rig.doc().await["execution"]["holder"]["epoch"], 2);
    assert_eq!(rig.agent.count("start"), 2, "the idempotent start is sent again with the same id");
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    until("idle", || async { running.active().await == 0 }).await;
}

#[tokio::test]
async fn a_failed_resume_is_retried_until_it_succeeds() {
    let rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    rig.worker.create_spec(dispatch_spec(&did())).await;
    rig.worker.notify().await;
    rig.agent.on_start(Reply::Panic);
    let events = rig.agent.start_stream();
    let running = rig.start();
    until("the first start was attempted", || async { rig.agent.count("start") == 1 }).await;
    // The resume's first write fails; the call must not be forgotten.
    rig.store.fail_write(1);
    until("accepted after a retried resume", || async { rig.phase().await == "accepted" }).await;
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    let _ = running;
}

#[tokio::test]
async fn a_resume_owed_from_a_failure_never_replaces_the_actor_that_settled_it() {
    let mut rig = Rig::new().await;
    // Long enough for a hint to arrive between two rounds of the main loop.
    rig.config.receive_timeout = std::time::Duration::from_millis(1000);
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    rig.worker.create_spec(dispatch_spec(&did())).await;
    rig.worker.notify().await;
    rig.agent.on_start(Reply::Panic);
    let events = rig.agent.start_stream();
    let _running = rig.start();
    until("the first start was attempted", || async { rig.agent.count("start") == 1 }).await;
    // The resume of the dead actor fails once and is owed.
    let writes = || rig.store.count("json.mutate") + rig.store.count("zset.add");
    rig.store.fail_write(1);
    let before = writes();
    until("the resume failed", || async { writes() > before }).await;
    // A hint for the same call arrives before the retry and resumes it.
    rig.worker.notify().await;
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    // Several rounds later the owed retry must not have replaced that actor:
    // one claim, one resume, and the resumed actor ends the call itself.
    tokio::time::sleep(std::time::Duration::from_millis(2500)).await;
    assert_eq!(rig.doc().await["execution"]["holder"]["epoch"], 2, "the running actor was replaced");
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.agent.count("start"), 2);
}

#[tokio::test]
async fn a_resume_that_landed_without_an_answer_is_resumed_again() {
    let rig = Rig::new().await;
    rig.agent.change_capabilities(|c| c.idempotent_start = true);
    rig.worker.create_spec(dispatch_spec(&did())).await;
    rig.worker.notify().await;
    rig.agent.on_start(Reply::Panic);
    let events = rig.agent.start_stream();
    let running = rig.start();
    until("the first start was attempted", || async { rig.agent.count("start") == 1 }).await;
    // The resume's claim write lands, but its read-back fails: the engine
    // gets no handle although the dispatch now names a newer generation of
    // this process. It must not forget the call.
    rig.store.fail_get(2);
    until("accepted after the lost resume", || async { rig.phase().await == "accepted" }).await;
    assert_eq!(rig.doc().await["execution"]["holder"]["epoch"], 3, "one lost resume, one more");
    events.send(final_event()).unwrap();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    until("idle", || async { running.active().await == 0 }).await;
}

#[tokio::test]
async fn a_request_id_lookup_that_already_has_the_result_ends_the_call() {
    // The agent can be asked by request id but offers no way to follow a task.
    let mut rig = Rig::new().await;
    rig.agent.change_capabilities(|c| {
        c.query_by_request = true;
        c.subscribe = false;
        c.query_by_task = false;
    });
    let _old = former_holder(&rig, dispatch_spec(&did()), DispatchPhase::Sending).await;
    dead_holders(&mut rig);
    rig.agent.on_request(found(TaskStatus::Completed, json!({"task":{"status":{"state":"TASK_STATE_COMPLETED"}, "artifacts": [{"artifactId": "a-1"}]}})));
    rig.worker.notify().await;
    let running = rig.start();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.doc().await["execution"]["outcome"], "completed");
    assert_eq!(rig.doc().await["execution"]["remote"]["task_id"], "rt-77c2", "acceptance is recorded first");
    assert_eq!(rig.kinds().await, vec!["final"]);
    assert_eq!(rig.agent.count("start"), 0);
    until("idle", || async { running.active().await == 0 }).await;
}

#[tokio::test]
async fn a_takeover_of_a_call_whose_request_is_gone_fails_it_cleanly() {
    // Nothing was ever sent (the former holder died right after its claim)
    // and the request blob no longer exists.
    let mut rig = Rig::new().await;
    let mut spec = dispatch_spec(&did());
    spec.request = Payload::Ref(BlobRef { key: "gone".into(), digest: Digest("sha256:x".into()) });
    let _old = former_holder(&rig, spec, DispatchPhase::Claimed).await;
    dead_holders(&mut rig);
    rig.worker.notify().await;
    let _running = rig.start();
    until("the call ends", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.agent.count("start"), 0);
    assert_eq!(rig.doc().await["execution"]["outcome"], "failed");
    assert_eq!(rig.doc().await["connector"]["finish_evidence"], "request_unavailable");
}

#[tokio::test]
async fn first_start_reaches_agent_after_a_single_held_indexed_dispatch_write_only_with_dedup() {
    for (dedup, expected_writes) in [(true, 1), (false, 2)] {
        let mut rig = Rig::new().await;
        rig.config.not_sent_retries = 0; // permission for a first call, not a recovery resend
        rig.agent.change_capabilities(|caps| caps.idempotent_start = dedup);
        let mut spec = dispatch_spec(&did());
        spec.downstream_context = Some("original-context".into());
        rig.worker.create_spec(spec).await;
        let _gate = rig.agent.gate_start();
        rig.worker.notify().await;
        rig.store.clear();
        let _running = rig.start();
        until("first agent call", || async { rig.agent.count("start") == 1 }).await;
        let calls = rig.store.calls();
        let writes: Vec<_> = calls.iter().enumerate().filter(|(_, c)| **c == format!("json.mutate {}", disp_key())).collect();
        assert_eq!(writes.len(), expected_writes, "dedup={dedup}: {calls:?}");
        let pre_permit = &calls[..=writes.last().unwrap().0];
        let reads = pre_permit.iter().filter(|c| **c == format!("json.get {}", disp_key())).count();
        assert_eq!(reads, if dedup { 1 } else { 4 }, "dedup={dedup}: {pre_permit:?}");
        assert!(calls.iter().position(|c| c.starts_with("zset.add") && c.ends_with(":held")).unwrap() < writes[0].0);
        let start = &rig.agent.calls()[0];
        assert!(start.contains(&format!("{DID}:start")) && start.contains("original-context") && start.contains("compare") && start.contains("phase=sending"), "{start}");
    }
}

#[tokio::test]
async fn uncertain_start_outside_the_dedup_id_limit_queries_without_resending() {
    let rig = Rig::new().await;
    rig.worker.create().await; // fixed inspection key used by the scripted agent; never notified
    let mut long = did();
    long.0.push_str(&"x".repeat(256 - long.0.len())); // legal DID; `<did>:start` exceeds the contract
    rig.agent.change_capabilities(|c| { c.idempotent_start = true; c.query_by_request = true; });
    rig.worker.create_spec(dispatch_spec(&long)).await;
    rig.agent.on_start(Reply::Unknown);
    rig.worker.notify_did(&long).await;
    let _running = rig.start();
    until("uncertain send decision", || async { rig.agent.count("start") > 1 || rig.agent.count("query_request") > 0 }).await;
    assert_eq!(rig.agent.count("start"), 1, "a capability outside its ID limit is not proof");
    assert!(rig.agent.calls().iter().any(|c| c.starts_with(&format!("query_request {}:start ", long.0))));
}

#[tokio::test]
async fn takeover_settles_an_uncertain_hitl_reply_before_admitting_the_next_batch() {
    let mut rig = Rig::new().await;
    rig.worker.create().await;
    let mut old = acquire(&queue(&rig.store), &instance("conn-01")).await;
    old.begin_send(start_op()).await.unwrap();
    let mut accepted = accepted(start_op());
    accepted.remote.hitl = true;
    old.record_acceptance(accepted).await.unwrap();

    let wait = |id: &str| json!({"task":{"status":{"state":"TASK_STATE_INPUT_REQUIRED","message":{
        "messageId":id,"role":"ROLE_AGENT","extensions":[HITL_V1],
        "parts":[{"data":{"phase":"requested","interactionId":id,"kind":"ask_user"}}]
    }}}});
    let first = wait("first");
    let mut cursor = ReportCursor { enqueued_at_ms: 3000, holder_epoch: HolderEpoch(1), last_seq: InputSeq(0) };
    let Report::Key(admission) = bcs_dist_connector::rules::DistConnectorRules.report(
        old.view(), &mut cursor, AgentEventKind::Waiting { status: TaskStatus::InputRequired },
        None, Payload::Inline(first.clone()),
    ) else { panic!("waiting requires admission") };
    rig.inbox().admit_connector(admission).await.unwrap();
    let mut input = pending(1);
    input.payload = Payload::Inline(json!({"extensions":[HITL_V1], "waitingMessageId":"first",
        "waitingDigest":bcs_dist_encoding::digest_json(&first["task"]["status"]["message"]),
        "parts":[{"data":{"phase":"resolve","interactionId":"first","kind":"ask_user","action":"cancel"}}]}));
    rig.worker.push(input).await;
    old.begin_send(input_op(1)).await.unwrap();

    dead_holders(&mut rig);
    rig.agent.on_task(found(TaskStatus::InputRequired, wait("second")));
    let events = rig.agent.subscribe_stream();
    events.send(event(AgentEventKind::Waiting { status: TaskStatus::InputRequired }, wait("second"))).unwrap();
    rig.worker.notify().await;
    let _running = rig.start();
    until("second question", || async { rig.inbox_events().await.len() == 2 }).await;
    let reports = rig.inbox_events().await;
    assert_ne!(reports[0].0.input_id, reports[1].0.input_id);
    assert_eq!(reports[1].1.payload, Payload::Inline(wait("second")));
    assert_eq!(rig.doc().await["execution"]["confirmed_input_through"], 1);
    assert_eq!(rig.agent.count("input"), 0);
    assert_eq!(rig.agent.count("subscribe"), 0);
}

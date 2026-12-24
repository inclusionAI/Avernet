#![allow(clippy::unwrap_used, reason = "test assertions")]
mod rig;

use bcs_dist_connector::observer::{ConnectorEvent, DeliveryKind, DispatchResult};
use bcs_dist_model::FinalDispatchOutcome;
use rig::*;
use std::sync::{Arc, Mutex};

#[tokio::test]
async fn repeated_hints_observe_one_attempt_through_terminal_callback() {
    let rig = Rig::new().await;
    let stream = rig.agent.start_stream();
    let mut initial = dispatch_spec(&did());
    initial.downstream_context = None;
    rig.worker.create_spec(initial).await;
    rig.worker.notify().await;
    let engine = rig.engine();
    let events = Arc::new(Mutex::new(Vec::new()));
    let recorded = events.clone();
    use bcs_dist_connector::observer::Activity;
    let (tx, signals) = std::sync::mpsc::channel();
    assert!(engine.install_observers(None, move |event| recorded.lock().unwrap().push(event),
        Some(Arc::new(move |_, _, _, _, event| { let _ = tx.send(event); }))));
    let running = engine.clone();
    let task = tokio::spawn(async move { running.run().await });
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    assert_eq!(engine.capacity().active_calls, 1);
    rig.worker.notify().await;
    settle().await;
    assert!(!events.lock().unwrap().iter().any(|event| matches!(event, ConnectorEvent::Dispatch(_))));
    stream.send(final_event()).unwrap();
    until("actor stopped", || async { engine.capacity().active_calls == 0 }).await;
    task.abort();
    let observed: Vec<_> = signals.try_iter().collect();
    assert_eq!(observed.first(), Some(&Activity::Claimed));
    assert_eq!(observed.last(), Some(&Activity::Ended));
    assert!(observed.contains(&Activity::Progress));
    assert_eq!(observed.iter().filter(|e| **e == Activity::Callback).count(),
        observed.iter().filter(|e| **e == Activity::CallbackEnded).count());
    let events = events.lock().unwrap();
    assert!(events.iter().any(|event| matches!(event, ConnectorEvent::Ownership { partition: 0, .. })));
    let mut attempts = events.iter().filter_map(|event| match event {
        ConnectorEvent::Dispatch(attempt) => Some(attempt),
        _ => None,
    });
    let attempt = attempts.next().unwrap();
    assert_eq!(attempt.did, did());
    let spec = dispatch_spec(&did());
    assert_eq!(attempt.trace_id, spec.hop.trace_id);
    assert_eq!(attempt.timing, spec.hop.timing_at(NOW));
    assert_eq!(attempt.delivery, DeliveryKind::Live);
    assert_eq!(attempt.result, DispatchResult::Finished(FinalDispatchOutcome::Completed));
    assert!(attempt.total >= attempt.claim);
    assert!(attempt.callback_max.is_some());
    assert!(attempt.callback_total >= attempt.callback_max);
    assert_eq!(attempt.chunks, 1);
    assert_eq!((attempt.context_reports, attempt.identity_rejections), (1, 0));
    assert!(attempt.downstream.is_none());
    assert!(attempts.next().is_none());
}

#[tokio::test]
async fn a_rejected_context_counts_once_and_does_not_report_a_binding() {
    let rig = Rig::new().await;
    rig.worker.create().await;
    rig.agent.on_start(Reply::Message("changed".into(), bcs_dist_model::Payload::Inline(serde_json::Value::Null)));
    rig.worker.notify().await;
    let engine = rig.engine();
    let (sender, events) = std::sync::mpsc::channel();
    assert!(engine.install_observer(move |event| {
        if let ConnectorEvent::Dispatch(attempt) = event {
            sender.send((attempt.context_reports, attempt.identity_rejections, attempt.result)).unwrap();
        }
    }));
    let running = engine.clone();
    let task = tokio::spawn(async move { running.run().await });
    until("failed", || async { rig.phase().await == "ended" && engine.capacity().active_calls == 0 }).await;
    task.abort();
    assert_eq!(events.try_recv().unwrap(), (0, 1, DispatchResult::Finished(FinalDispatchOutcome::Failed)));
}

#[tokio::test]
async fn abort_reports_once_and_a_failed_observer_cannot_prevent_delivery() {
    let mut rig = Rig::new().await;
    rig.config.max_active_calls = 1;
    let _stream = rig.agent.start_stream();
    rig.worker.create().await;
    rig.worker.notify().await;
    let engine = rig.engine();
    let (sender, events) = std::sync::mpsc::channel();
    assert!(engine.install_observer(move |event| {
        if matches!(event, ConnectorEvent::Ownership { .. }) {
            panic!("observer failed");
        }
        let _ = sender.send(event);
    }));
    let running = engine.clone();
    let task = tokio::spawn(async move { running.run().await });
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    settle().await;
    engine.abort().await;
    task.await.unwrap().unwrap();
    assert_eq!(engine.capacity().active_calls, 0);
    let events = events.try_iter().collect::<Vec<_>>();
    assert!(events.iter().any(|event| matches!(event, ConnectorEvent::AtCapacity)));
    let results = events.iter().filter_map(|event| match event {
        ConnectorEvent::Dispatch(attempt) => Some(attempt.result),
        _ => None,
    }).collect::<Vec<_>>();
    assert_eq!(results, [DispatchResult::Cancelled]);
}

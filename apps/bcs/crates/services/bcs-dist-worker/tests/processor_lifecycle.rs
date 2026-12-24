#![allow(clippy::unwrap_used, reason = "public provider lifecycle assertions")]
#[path = "processor_lifecycle/quota.rs"]
mod quota;
#[path = "processor_lifecycle/thinking.rs"]
mod thinking;
mod lifecycle_support;
mod processor_support;
mod support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{
    dispatch::DispatchControlPort, inbox::*, result::*,
};
use lifecycle_support::*;
use processor_support::Fixture;
use std::sync::atomic::Ordering;

#[tokio::test(start_paused = true)]
async fn matching_interaction_on_another_queued_task_is_consumed_without_reducing() {
    let runner = Runner::new(Mode::Interaction);
    let f = Fixture::new(runner.clone()).await;
    let (tx, events) = std::sync::mpsc::channel();
    assert!(f.runtime.install_activity_observer(move |event| {
        use bcs_dist_worker::activity::Activity;
        match event {
            Activity::Begin { id, stage } => tx.send((stage, Some((id, true)))).unwrap(),
            Activity::End { id, stage, .. } => tx.send((stage, Some((id, false)))).unwrap(),
            Activity::Task { phase, .. } => tx.send((phase, None)).unwrap(),
            _ => {}
        }
    }));
    let running = f.admit_for(session(), "running").await;
    let queued = f.admit_for(session(), "queued").await;
    f.warm().await;
    until_status(&f, &f.processor, &running, TaskStatus::InputRequired).await;
    for _ in 0..100 {
        drive(&f, &f.processor, 1).await;
        if f.checkpoint().await.tasks.len() == 2 {
            break;
        }
    }
    assert_eq!(f.checkpoint().await.tasks.len(), 2);
    let tasks = f.processor.observations().await.unwrap().tasks;
    assert!(tasks.iter().any(|t| t.phase == "queued" && t.age_ms.is_some()));
    assert!(tasks.iter().any(|t| t.phase == "waiting_input"));
    let events: Vec<_> = events.try_iter().collect();
    for expected in ["visit", "runner", "commit", "queued", "waiting_input"] {
        assert!(events.iter().any(|(name, _)| *name == expected), "{expected}");
    }
    for (name, activity) in &events {
        if let Some((id, true)) = activity {
            assert!(events.contains(&(*name, Some((*id, false)))));
        }
    }
    let consumed = f.checkpoint().await.consumed;
    send(
        &f,
        &queued,
        "wrong-task-reply",
        InputBody::HumanReply {
            responder: PrincipalId("p".into()),
            waiting_input_id: InputId("confirm".into()),
            payload: Payload::Inline(serde_json::json!("wrong task")),
        },
    )
    .await;
    until_consumed_changes(&f, &f.processor, consumed).await;
    assert_eq!(runner.calls(), 1);
    assert_eq!(
        f.snapshot(&running).await.content.status,
        TaskStatus::InputRequired
    );
    assert_eq!(
        f.snapshot(&queued).await.content.status,
        TaskStatus::Submitted
    );
    assert!(
        f.dispatch
            .get(&dispatch_id(&running))
            .await
            .unwrap()
            .unwrap()
            .view
            .control
            .pending_input
            .is_empty()
    );
}

#[tokio::test(start_paused = true)]
async fn human_reply_requires_current_interaction_and_replays_once_through_dispatch_and_archive() {
    let runner = Runner::new(Mode::Interaction);
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit_for(session(), "interaction").await;
    f.warm().await;
    until_status(&f, &f.processor, &tid, TaskStatus::InputRequired).await;
    assert_eq!(
        f.snapshot(&tid).await.content.detail.waiting.unwrap().input_id,
        InputId("confirm".into())
    );
    let consumed = f.checkpoint().await.consumed;
    send(
        &f,
        &tid,
        "wrong",
        InputBody::HumanReply {
            responder: PrincipalId("p".into()),
            waiting_input_id: InputId("stale".into()),
            payload: Payload::Inline(serde_json::json!("ignored")),
        },
    )
    .await;
    until_consumed_changes(&f, &f.processor, consumed).await;
    assert_eq!(runner.calls(), 1);
    assert_eq!(
        f.snapshot(&tid).await.content.status,
        TaskStatus::InputRequired
    );
    let request = control(
        &tid,
        "reply",
        InputBody::HumanReply {
            responder: PrincipalId("p".into()),
            waiting_input_id: InputId("confirm".into()),
            payload: Payload::Inline(serde_json::json!("approved")),
        },
    );
    assert!(matches!(
        f.inbox.admit(request.clone()).await.unwrap(),
        AdmitOutcome::Accepted(_)
    ));
    assert!(matches!(
        f.inbox.admit(request.clone()).await.unwrap(),
        AdmitOutcome::Duplicate(_)
    ));
    let mut conflict = request;
    conflict.input.body = InputBody::HumanReply {
        responder: PrincipalId("p".into()),
            waiting_input_id: InputId("confirm".into()),
        payload: Payload::Inline(serde_json::json!("changed")),
    };
    assert_eq!(
        f.inbox.admit(conflict).await.unwrap(),
        AdmitOutcome::ContentConflict
    );
    until_status(&f, &f.processor, &tid, TaskStatus::Completed).await;
    let record = f
        .archive
        .get_final(&session().scope, &tid)
        .await
        .unwrap()
        .unwrap();
    let dispatch = f.dispatch.get(&dispatch_id(&tid)).await.unwrap().unwrap();
    assert_eq!(dispatch.view.control.pending_input.len(), 1);
    assert_eq!(
        dispatch.view.control.pending_input[0].payload,
        Payload::Inline(serde_json::json!("approved"))
    );
    assert_eq!(runner.calls(), 2);
    assert!(f.snapshot(&tid).await.content.detail.waiting.is_none());
    let consumed = f.checkpoint().await.consumed;
    send(
        &f,
        &tid,
        "late",
        InputBody::HumanReply {
            responder: PrincipalId("p".into()),
            waiting_input_id: InputId("confirm".into()),
            payload: Payload::Inline(serde_json::json!("late")),
        },
    )
    .await;
    until_consumed_changes(&f, &f.processor, consumed).await;
    assert_eq!(runner.calls(), 2);
    assert_eq!(
        f.archive.get_final(&session().scope, &tid).await.unwrap(),
        Some(record)
    );
}

#[tokio::test(start_paused = true)]
async fn cancel_before_finish_is_independent_and_retires_only_after_dispatch_cancel_and_archive() {
    let runner = Runner::new(Mode::Interaction);
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit_for(session(), "cancel").await;
    f.warm().await;
    until_status(&f, &f.processor, &tid, TaskStatus::InputRequired).await;
    send(
        &f,
        &tid,
        "cancel-control",
        InputBody::Cancel {
            reason: Some("user canceled".into()),
        },
    )
    .await;
    until_status(&f, &f.processor, &tid, TaskStatus::Canceled).await;
    let record = f
        .archive
        .get_final(&session().scope, &tid)
        .await
        .unwrap()
        .unwrap();
    let dispatch = f.dispatch.get(&dispatch_id(&tid)).await.unwrap().unwrap();
    assert!(dispatch.view.control.cancel.is_some());
    assert!(
        dispatch.view.execution.outcome.is_none(),
        "local cancel is not remote completion"
    );
    assert_eq!(
        runner.calls(),
        1,
        "independent finalizer must not reduce Cancel"
    );
    let consumed = f.checkpoint().await.consumed;
    send(
        &f,
        &tid,
        "reply-after-cancel",
        InputBody::HumanReply {
            responder: PrincipalId("p".into()),
            waiting_input_id: InputId("confirm".into()),
            payload: Payload::Inline(serde_json::json!("too late")),
        },
    )
    .await;
    until_consumed_changes(&f, &f.processor, consumed).await;
    assert_eq!(runner.calls(), 1);
    assert_eq!(
        f.archive.get_final(&session().scope, &tid).await.unwrap(),
        Some(record)
    );
    assert!(f.checkpoint().await.tasks.is_empty());
}

#[tokio::test(start_paused = true)]
async fn state_machine_completes_beyond_the_legacy_step_limit() {
    let runner = Runner::new(Mode::Interaction);
    let f = Fixture::new(runner.clone()).await;
    let s = session();
    assert_eq!(s.mode_envelope.mode, CollaborationMode::StateMachine);
    let tid = f.admit_for(s, "past-step-limit").await;
    f.warm().await;
    until_status(&f, &f.processor, &tid, TaskStatus::InputRequired).await;
    for seq in 1..=100 {
        let consumed = f.checkpoint().await.consumed;
        delta(&f, &tid, seq, "update").await;
        until_consumed_changes(&f, &f.processor, consumed).await;
    }
    assert_eq!(runner.calls(), 101); // Start + 100 updates
    send(
        &f,
        &tid,
        "reply-past-step-limit",
        InputBody::HumanReply {
            responder: PrincipalId("p".into()),
            waiting_input_id: InputId("confirm".into()),
            payload: Payload::Inline(serde_json::json!("approved")),
        },
    )
    .await;
    until_status(&f, &f.processor, &tid, TaskStatus::Completed).await;
    assert_eq!(runner.calls(), 102);
    let record = f
        .archive
        .get_final(&session().scope, &tid)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(record.status, TerminalStatus::Completed);
    let dispatch = f.dispatch.get(&dispatch_id(&tid)).await.unwrap().unwrap();
    assert!(dispatch.view.control.cancel.is_none());
}

#[tokio::test(start_paused = true)]
async fn terminal_publication_is_observed_without_a_step_observer() {
    let f = Fixture::new(Runner::new(Mode::Finish)).await;
    let (sender, events) = std::sync::mpsc::channel();
    assert!(f.runtime.install_activity_observer(move |event| {
        if let bcs_dist_worker::activity::Activity::Task { tid, phase, .. } = event {
            sender.send((tid.clone(), phase)).unwrap();
        }
    }));
    let first = f.admit_for(session(), "first").await;
    f.warm().await;
    until_status(&f, &f.processor, &first, TaskStatus::Completed).await;
    let phases: Vec<_> = events.try_iter().filter(|(tid, _)| tid == &first).map(|(_, phase)| phase).collect();
    assert!(phases.ends_with(&["terminal_committed", "terminal_published"]), "{phases:?}");
    assert!(f.processor.observations().await.unwrap().tasks.iter().all(|t| t.tid != first));
}

#[tokio::test(start_paused = true)]
async fn task_timeout_finalizes_without_isolation_and_allows_next_task() {
    use bcs_dist_worker::observer::{Direction, WorkerEvent};
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    let (sender, events) = std::sync::mpsc::channel();
    assert!(f.runtime.install_observer(move |event| { let _ = sender.send(event); }));
    let s = session();
    let first = f.admit_for(s.clone(), "first").await;
    // Deadlines are frozen at admission; at t=61s only the first is due.
    f.clock.0.store(2_000, Ordering::SeqCst);
    let second = f.admit_for_at(s, "second", TimestampMillis(2_000)).await;
    f.warm().await;
    until_status(&f, &f.processor, &first, TaskStatus::Working).await;
    drive(&f, &f.processor, 20).await;
    f.clock.0.store(61_000, Ordering::SeqCst);
    until_status(&f, &f.processor, &first, TaskStatus::Failed).await;
    until_status(&f, &f.processor, &second, TaskStatus::Working).await;
    let mut steps = Vec::new();
    let mut tasks = Vec::new();
    for event in events.try_iter() {
        match event {
            WorkerEvent::Step(step) => steps.push(step),
            WorkerEvent::Task(task) => tasks.push(task),
            _ => {}
        }
    }
    assert_eq!(steps.len(), 2, "timer and queued task activation do not consume new inputs");
    assert_eq!(steps[0].direction, Direction::Forward);
    assert_eq!(steps[0].did.as_ref(), Some(&dispatch_id(&first)));
    assert!(steps[1].runner.is_none());
    assert_eq!(tasks.len(), 1);
    assert_eq!(tasks[0].tid, first);
    assert_eq!(tasks[0].reason, "TaskDeadlineExceeded");
    assert_eq!(tasks[0].elapsed_ms, 61_000);
    assert_eq!(tasks[0].dispatch_count, 1);
    assert_eq!(tasks[0].redeliver_count, 0);
    let record = f
        .archive
        .get_final(&session().scope, &first)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        record.result,
        Payload::Inline(serde_json::json!({"code": "TaskDeadlineExceeded"}))
    );
    assert_eq!(runner.calls(), 2, "one Start per task; timeout does not reduce");
    assert!(
        f.dispatch
            .get(&dispatch_id(&first))
            .await
            .unwrap()
            .unwrap()
            .view
            .control
            .cancel
            .is_some()
    );
}

#[tokio::test(start_paused = true)]
async fn callback_skew_and_cancel_classification_follow_the_consumed_envelope() {
    use bcs_dist_worker::observer::{DeliveryKind, Direction, WorkerEvent};
    let fixture = Fixture::new(Runner::new(Mode::Wait)).await;
    let (sender, events) = std::sync::mpsc::channel();
    assert!(fixture.runtime.install_observer(move |event| {
        let _ = sender.send((event, bcs_observability::current_trace_id()));
    }));
    let tid = fixture.admit_for(session(), "observed").await;
    fixture.warm().await;
    until_status(&fixture, &fixture.processor, &tid, TaskStatus::Working).await;
    let before = fixture.checkpoint().await.consumed;
    fixture.inbox.append_stream(AppendAgentEvent {
        sid: session().sid,
        tid: tid.clone(),
        hop: HopMetadata::new(1_012, Some("callback:trace".into())),
        event: AgentEvent {
            retry_refused: false,
            did: dispatch_id(&tid), holder_epoch: HolderEpoch(2), seq: InputSeq(1),
            kind: AgentEventKind::ArtifactDelta, remote_event_id: None, payload: Payload::Inline(serde_json::json!("data")),
        },
    }).await.unwrap();
    until_consumed_changes(&fixture, &fixture.processor, before).await;
    let mut cancel = control(&tid, "cancel", InputBody::Cancel { reason: None });
    cancel.input.hop = HopMetadata::new(1_000, Some("cancel:trace".into()));
    fixture.inbox.admit(cancel).await.unwrap();
    until_status(&fixture, &fixture.processor, &tid, TaskStatus::Canceled).await;
    assert_eq!(bcs_observability::current_trace_id(), None);
    let events = events.try_iter().map(|(event, trace)| {
        match &event {
            WorkerEvent::Step(step) => assert_eq!(trace, step.trace_id),
            WorkerEvent::Task(task) => {
                assert_eq!(trace.as_deref(), Some("cancel:trace"));
                assert_eq!(trace, task.trace_id);
            }
            _ => {}
        }
        event
    }).collect::<Vec<_>>();
    let steps = events.iter().filter_map(|event| match event {
        WorkerEvent::Step(step) => Some(step),
        _ => None,
    }).collect::<Vec<_>>();
    assert_eq!(steps.len(), 3);
    assert_eq!(steps[1].direction, Direction::Callback);
    assert_eq!(steps[1].delivery, DeliveryKind::Recovery);
    assert_eq!(steps[1].trace_id.as_deref(), Some("callback:trace"));
    assert_eq!(steps[1].timing, HopTiming { queue_ms: 0, clock_skew_neg_ms: 12 });
    assert_eq!(steps[2].direction, Direction::Cancel);
    assert!(steps[2].runner.is_none());
    assert!(events.iter().any(|event| matches!(event,
        WorkerEvent::Task(task) if task.status == TerminalStatus::Canceled && task.redeliver_count == 1)));
}

#[tokio::test(start_paused = true)]
async fn frozen_finish_wins_late_cancel_and_archive_or_terminal_publish_failure_blocks_next_task() {
    let runner = Runner::new(Mode::Finish);
    let f = Fixture::new(runner.clone()).await;
    let output = Publisher::new(&f);
    let results = Results::new(&f);
    results.unavailable.store(true, Ordering::SeqCst);
    let p = processor(&f, runner.clone(), output.clone(), results.clone());
    let first = f.admit_for(session(), "first").await;
    let second = f.admit_for(session(), "second").await;
    f.warm().await;
    for _ in 0..80 {
        let _ = f.runtime.tick().await;
        let _ = p.tick().await;
        tokio::time::sleep(std::time::Duration::from_millis(20)).await;
    }
    assert!(!results.requests.lock().unwrap().is_empty());
    assert!(
        f.archive
            .get_final(&session().scope, &first)
            .await
            .unwrap()
            .is_none()
    );
    assert_ne!(
        f.snapshot(&first).await.content.status,
        TaskStatus::Completed
    );
    assert_eq!(runner.calls(), 1);
    send(
        &f,
        &first,
        "late-cancel",
        InputBody::Cancel { reason: None },
    )
    .await;
    results.unavailable.store(false, Ordering::SeqCst);
    results.lose_reply.store(true, Ordering::SeqCst);
    output.reject_terminal.store(true, Ordering::SeqCst);
    for _ in 0..80 {
        let _ = f.runtime.tick().await;
        let _ = p.tick().await;
        tokio::time::sleep(std::time::Duration::from_millis(20)).await;
    }
    let frozen = f
        .archive
        .get_final(&session().scope, &first)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(runner.calls(), 1);
    assert_eq!(
        f.snapshot(&second).await.content.status,
        TaskStatus::Submitted
    );
    assert_ne!(
        f.snapshot(&first).await.content.status,
        TaskStatus::Completed
    );
    let requests = results.requests.lock().unwrap().clone();
    assert!(requests.len() >= 3);
    assert!(
        requests.iter().all(|r| r == &requests[0]),
        "every archive retry preserves the complete frozen record and source"
    );
    output.reject_terminal.store(false, Ordering::SeqCst);
    until_status(&f, &p, &second, TaskStatus::Completed).await;
    assert_eq!(
        f.snapshot(&first).await.content.status,
        TaskStatus::Completed
    );
    assert_eq!(runner.calls(), 2);
    assert_eq!(
        f.archive.get_final(&session().scope, &first).await.unwrap(),
        Some(frozen)
    );
}

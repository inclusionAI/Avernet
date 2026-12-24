#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "processor behavior assertions"
)]
mod processor_support;
mod support;
use bcs_dist_model::*;
use bcs_service_api::{
    core::dist_runner::*,
    port::repo::distributed::{result::*, session::*, task_feed::*},
};
use futures::StreamExt;
use processor_support::*;
use std::{
    sync::{Arc, atomic::Ordering},
    time::Duration,
};

#[tokio::test(start_paused = true)]
async fn large_output_is_archived_and_published_before_starting_the_next_task() {
    let runner = Arc::new(FinishingRunner {
        // One byte above the former 1 MiB quota once the JSON string is encoded.
        text: 1_048_575,
        ..Default::default()
    });
    let f = Fixture::new(runner.clone()).await;
    let first = f.admit("first").await;
    let second = f.admit("second").await;
    f.warm().await;
    let mut observed_awaiting = false;
    for _ in 0..100 {
        f.step().await.unwrap();
        let checkpoint = f.checkpoint().await;
        if checkpoint
            .tasks
            .iter()
            .any(|t| t.tid == first && matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        {
            observed_awaiting = true;
            assert_ne!(
                f.snapshot(&first).await.content.status,
                TaskStatus::Completed
            );
        }
        if runner.calls.load(Ordering::SeqCst) > 1 {
            assert_eq!(
                f.snapshot(&first).await.content.status,
                TaskStatus::Completed
            );
        }
        if f.snapshot(&second).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert!(observed_awaiting);
    assert_eq!(runner.calls.load(Ordering::SeqCst), 2);
    for tid in [first, second] {
        let snapshot = f.snapshot(&tid).await;
        assert_eq!(snapshot.content.status, TaskStatus::Completed);
        assert_eq!(snapshot.output_usage.cumulative_bytes, 1_048_577);
        let record = f.archive.get_final(&spec().scope, &tid).await.unwrap().unwrap();
        assert_eq!(record.result, Payload::Inline(serde_json::json!({"finished":true})));
    }
}

#[tokio::test(start_paused = true)]
async fn lost_commit_response_keeps_the_decision_and_large_blob_identity() {
    use bcs_dist_worker::observer::{Direction, WorkerEvent};
    let runner = Arc::new(FinishingRunner {
        text: 9 * 1024 * 1024,
        ..Default::default()
    });
    let f = Fixture::new(runner.clone()).await;
    let events = Arc::new(std::sync::Mutex::new(Vec::new()));
    let recorded = events.clone();
    assert!(f.runtime.install_observer(move |event| {
        recorded.lock().unwrap().push(event);
    }));
    let tid = f.admit("large").await;
    f.warm().await;
    // Commit the queue admission, then freeze the Runner decision.
    for _ in 0..30 {
        f.step().await.unwrap();
        if runner.calls.load(Ordering::SeqCst) == 1 {
            break;
        }
    }
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    f.sessions.lose_commit.store(true, Ordering::SeqCst);
    let mut lost = false;
    for _ in 0..40 {
        let result = f.step().await;
        if !f.sessions.lost.lock().unwrap().is_empty() {
            assert_eq!(result.unwrap_err().code, "store_outcome_unknown");
            lost = true;
            break;
        }
        result.unwrap();
    }
    assert!(lost, "candidate never reached the injected commit");
    assert!(!events.lock().unwrap().iter().any(|event| matches!(event, WorkerEvent::Step(_) | WorkerEvent::Task(_))));
    assert_eq!(f.processor.observations().await.unwrap().unknown_commits, 1);
    let frozen = f.sessions.lost.lock().unwrap()[0].clone();
    assert_eq!(
        frozen.candidate.outbox.as_ref().unwrap().created_at,
        Some(TimestampMillis(1000))
    );
    assert!(matches!(
        frozen.candidate.tasks[0]
            .finalization
            .as_ref()
            .unwrap()
            .record
            .snapshot,
        Payload::Ref(_)
    ));
    assert_ne!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    tokio::time::sleep(Duration::from_millis(210)).await;
    for _ in 0..30 {
        f.step().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    {
        let events = events.lock().unwrap();
        let mut steps = events.iter().filter_map(|event| match event {
            WorkerEvent::Step(step) => Some(step),
            _ => None,
        });
        let step = steps.next().unwrap();
        assert_eq!(step.tid, tid);
        assert_eq!(step.direction, Direction::Forward);
        assert!(step.offloaded);
        assert!(step.runner.is_some());
        assert!(step.commit >= Duration::from_millis(210));
        assert_eq!(step.cas_retries, 0);
        assert!(steps.next().is_none());
        let mut tasks = events.iter().filter_map(|event| match event {
            WorkerEvent::Task(task) => Some(task),
            _ => None,
        });
        let task = tasks.next().unwrap();
        assert_eq!(task.tid, tid);
        assert_eq!(task.status, TerminalStatus::Completed);
        assert_eq!(task.step_count, 1);
        assert!(task.archive_write.is_some());
        assert!(tasks.next().is_none());
    }
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    assert_eq!(f.processor.observations().await.unwrap().unknown_commits, 0);
    let archived = f
        .archive
        .get_final(&spec().scope, &tid)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        archived,
        frozen.candidate.tasks[0]
            .finalization
            .as_ref()
            .unwrap()
            .record
    );
    let Some(RestoredTask::Final(view)) = f.feed.restore(&spec().scope, &tid).await.unwrap() else {
        panic!("final output")
    };
    let Payload::Inline(value) = view.content.snapshot else {
        panic!("resolved snapshot")
    };
    let display: DisplaySnapshot = serde_json::from_value(value).unwrap();
    assert_eq!(display.units[0].content.as_str().unwrap().len(), 9 * 1024 * 1024);

}

#[tokio::test(start_paused = true)]
async fn canceling_the_processing_future_keeps_its_unknown_commit_for_resolution() {
    let runner = Arc::new(FinishingRunner {
        text: 100,
        ..Default::default()
    });
    let f = Arc::new(Fixture::new(runner.clone()).await);
    let tid = f.admit("cancel-future").await;
    f.warm().await;
    for _ in 0..30 {
        f.step().await.unwrap();
        if runner.calls.load(Ordering::SeqCst) == 1 {
            break;
        }
    }
    f.sessions.pause_commit.store(true, Ordering::SeqCst);
    let running = tokio::spawn({
        let f = f.clone();
        async move { f.processor.tick().await }
    });
    tokio::time::timeout(Duration::from_secs(2), f.sessions.entered.notified())
        .await
        .unwrap();
    running.abort();
    assert!(running.await.unwrap_err().is_cancelled());
    // DB committed, caller future vanished before any confirmation/effects.
    assert!(matches!(
        f.checkpoint().await.tasks[0].phase,
        TaskPhase::AwaitingResult { .. }
    ));
    assert_ne!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    for _ in 0..40 {
        f.step().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
}

#[tokio::test(start_paused = true)]
async fn takeover_after_archive_replays_the_frozen_result_without_running_the_reducer() {
    takeover_after_archive(spec()).await;
}

#[tokio::test(start_paused = true)]
async fn takeover_after_archive_preserves_the_session_deadline() {
    takeover_after_archive(expiring_spec()).await;
}

#[tokio::test(start_paused = true)]
async fn expiry_before_first_processor_visit_releases_the_recovering_session() {
    let runner = Arc::new(FinishingRunner::default());
    let fixture = Fixture::new(runner.clone()).await;
    fixture.admit_for(expiring_spec(), "cold").await;
    fixture.warm().await;
    assert_eq!(fixture.runtime.acquired_sessions().unwrap().len(), 1);
    fixture.clock.0.store(120_000, Ordering::SeqCst);
    fixture.model.advance(Duration::from_secs(120));
    fixture.processor.tick().await.unwrap();
    assert!(fixture.runtime.acquired_sessions().unwrap().is_empty());
    assert_eq!(fixture.sessions.release_calls.load(Ordering::SeqCst), 1);
    assert_eq!(runner.calls.load(Ordering::SeqCst), 0);
}

async fn takeover_after_archive(definition: SessionSpec) {
    let runner = Arc::new(FinishingRunner {
        text: 70000,
        ..Default::default()
    });
    let f = Fixture::new(runner.clone()).await;
    let deadline = definition.expires_at_ms;
    let tid = f.admit_for(definition, "takeover").await;
    f.warm().await;
    for _ in 0..40 {
        f.step().await.unwrap();
        if f.archive
            .get_final(&spec().scope, &tid)
            .await
            .unwrap()
            .is_some()
        {
            break;
        }
    }
    let record = f
        .archive
        .get_final(&spec().scope, &tid)
        .await
        .unwrap()
        .unwrap();
    assert!(matches!(
        f.checkpoint().await.tasks[0].phase,
        TaskPhase::AwaitingResult { .. }
    ));
    let original_owner = f
        .coordination
        .load(&spec().sid)
        .await
        .unwrap()
        .unwrap()
        .owner;
    f.model.advance(Duration::from_secs(10));
    let (replacement, processor) = f.replacement(runner.clone()).await;
    let (observed, events) = std::sync::mpsc::channel();
    assert!(replacement.install_activity_observer(move |event| {
        if let bcs_dist_worker::activity::Activity::Recovery { tid, stage, .. } = event {
            observed.send((tid.clone(), stage)).unwrap();
        }
    }));
    for _ in 0..4 {
        tokio::time::sleep(Duration::from_secs(1)).await;
        replacement.tick().await.unwrap();
    }
    let load = replacement.local_load().unwrap();
    assert_eq!(load.recovering, 1);
    assert!(load.ready);
    assert_eq!(load.pending_outboxes, 1);
    assert_ne!(
        f.coordination
            .load(&spec().sid)
            .await
            .unwrap()
            .unwrap()
            .owner,
        original_owner
    );
    for _ in 0..50 {
        replacement.tick().await.unwrap();
        processor.tick().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    let stages = events.try_iter().filter(|(task, _)| task == &tid).map(|(_, stage)| stage).collect::<Vec<_>>();
    assert_eq!(stages, ["discovered", "acquired", "resumed"]);
    assert_eq!(replacement.local_load().unwrap().recovering, 0);
    if deadline.0 != 0 {
        let deadlines = f.model.key_deadlines();
        for kind in ["ckpt", "task", "task-terminal-append", "ev", "schedule"] {
            let mut matches = deadlines.iter().filter(|(key, _)| key.contains(&format!(":{kind}:"))).peekable();
            assert!(matches.peek().is_some(), "{kind}");
            assert!(matches.all(|(_, at)| *at == Some(deadline.0 as u64)), "{kind}");
        }
    }
    assert_eq!(
        f.archive
            .get_final(&spec().scope, &tid)
            .await
            .unwrap()
            .unwrap(),
        record
    );
}

#[tokio::test(start_paused = true)]
async fn release_failure_retries_the_release_instead_of_starting_another_round() {
    let runner = Arc::new(FinishingRunner {
        text: 100,
        ..Default::default()
    });
    let f = Fixture::new(runner).await;
    let tid = f.admit("release").await;
    f.warm().await;
    f.sessions.fail_release.store(true, Ordering::SeqCst);
    let mut failed = false;
    for _ in 0..80 {
        if let Err(error) = f.step().await {
            assert_eq!(error.code, "store_not_applied");
            failed = true;
            break;
        }
    }
    assert!(failed);
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    assert_eq!(f.sessions.release_calls.load(Ordering::SeqCst), 1);
    tokio::time::sleep(Duration::from_millis(210)).await;
    f.step().await.unwrap();
    assert_eq!(f.sessions.release_calls.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn full_reader_capacity_rebuilds_without_losing_pending_input_or_unknown_commit() {
    let runner = Arc::new(FinishingRunner {
        text: 100,
        ..Default::default()
    });
    let f = Fixture::with_reader_limits(runner.clone(), 1, 2, 4).await;
    let first = f.admit("reader-first").await;
    let mut other = spec();
    other.sid = Sid("s0001.other".into());
    let second = f.admit_for(other, "reader-second").await;
    f.warm().await;
    // First tick recovers both. Second reads one Session and freezes admission,
    // while the other remains idle, causing the next reader visit to fail.
    f.step().await.unwrap();
    f.step().await.unwrap();
    f.consumer.fail.store(true, Ordering::SeqCst);
    let error = f.step().await.unwrap_err();
    assert_eq!(error.code, "store_not_applied");
    assert_eq!(f.consumer.opens.load(Ordering::SeqCst), 2);
    for _ in 0..100 {
        f.step().await.unwrap();
        if f.snapshot(&first).await.content.status == TaskStatus::Completed
            && f.snapshot(&second).await.content.status == TaskStatus::Completed
        {
            break;
        }
    }
    assert_eq!(
        f.snapshot(&first).await.content.status,
        TaskStatus::Completed
    );
    assert_eq!(
        f.snapshot(&second).await.content.status,
        TaskStatus::Completed
    );
    assert_eq!(runner.calls.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn a_locally_released_session_can_be_reacquired_under_the_same_owner() {
    let runner = Arc::new(FinishingRunner {
        text: 10,
        ..Default::default()
    });
    let f = Fixture::new(runner.clone()).await;
    let first = f.admit("initial").await;
    f.warm().await;
    for _ in 0..80 {
        f.step().await.unwrap();
        if f.sessions.release_calls.load(Ordering::SeqCst) > 0 {
            break;
        }
    }
    assert_eq!(
        f.snapshot(&first).await.content.status,
        TaskStatus::Completed
    );
    assert!(f.sessions.release_calls.load(Ordering::SeqCst) > 0);
    let previous = f
        .coordination
        .load(&spec().sid)
        .await
        .unwrap()
        .unwrap()
        .owner;
    let second = f.admit("after-release").await;
    // Local fairness cooldown uses monotonic time, independent of business time.
    tokio::time::sleep(Duration::from_millis(550)).await;
    for _ in 0..80 {
        f.step().await.unwrap();
        if f.snapshot(&second).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(
        f.coordination
            .load(&spec().sid)
            .await
            .unwrap()
            .unwrap()
            .owner,
        previous
    );
    assert_eq!(
        f.snapshot(&second).await.content.status,
        TaskStatus::Completed
    );
    assert_eq!(runner.calls.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn busy_session_read_ahead_does_not_exhaust_receipts_for_a_healthy_sibling() {
    let runner = Arc::new(FinishingRunner {
        text: 10,
        ..Default::default()
    });
    let f = Fixture::with_reader_limits(runner.clone(), 1, 2, 3).await;
    let slow = f.admit("slow").await;
    let mut other = spec();
    other.sid = Sid("s0001.other".into());
    let healthy = f.admit_for(other, "healthy").await;
    *f.sessions.reject_session.lock().unwrap() = Some(spec().sid);
    f.warm().await;
    for _ in 0..100 {
        if let Err(error) = f.step().await {
            assert_eq!(error.code, "store_not_applied");
        }
        if f.snapshot(&healthy).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(
        f.snapshot(&healthy).await.content.status,
        TaskStatus::Completed
    );
    assert_eq!(
        f.snapshot(&slow).await.content.status,
        TaskStatus::Submitted
    );
    // A healthy reader never had to fail/rebuild just to reclaim ignored receipts.
    assert_eq!(f.consumer.opens.load(Ordering::SeqCst), 1);
    *f.sessions.reject_session.lock().unwrap() = None;
    tokio::time::sleep(Duration::from_millis(210)).await;
    for _ in 0..80 {
        f.step().await.unwrap();
        if f.snapshot(&slow).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(
        f.snapshot(&slow).await.content.status,
        TaskStatus::Completed
    );
}

#[tokio::test(start_paused = true)]
async fn mixed_failure_and_delivery_retains_the_healthy_input_even_if_rewatch_fails() {
    let runner = Arc::new(FinishingRunner {
        text: 10,
        ..Default::default()
    });
    let f = Fixture::new(runner).await;
    f.admit("unhealthy-watch").await;
    let mut healthy_spec = spec();
    healthy_spec.sid = Sid("s0001.other".into());
    let healthy = f.admit_for(healthy_spec, "mixed-healthy").await;
    f.warm().await;
    f.step().await.unwrap();
    *f.consumer.failed_watch.lock().unwrap() = Some(spec().sid);
    *f.consumer.mixed_failure.lock().unwrap() = Some(spec().sid);
    for _ in 0..80 {
        if let Err(error) = f.step().await {
            assert_eq!(error.code, "store_not_applied");
        }
        if f.snapshot(&healthy).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(
        f.snapshot(&healthy).await.content.status,
        TaskStatus::Completed
    );
}

struct AppendingRunner;
#[async_trait::async_trait]
impl DistRunnerCoreService for AppendingRunner {
    fn validate_session(
        &self, _: &SessionSpec, _: &serde_json::Value,
    ) -> Result<Arc<dyn std::any::Any + Send + Sync>, RunnerError> {
        Ok(Arc::new(()))
    }
    async fn init(&self, context: &EvaluationContext<'_>) -> Result<RunnerState, RunnerError> {
        FinishingRunner::default().init(context).await
    }
    async fn reduce(
        &self,
        context: &EvaluationContext<'_>,
        state: &RunnerState,
        inputs: &[RunnerInput],
    ) -> Result<Decision, RunnerError> {
        let mut decision = FinishingRunner {
            text: 1_048_574,
            ..Default::default()
        }
        .reduce(context, state, inputs).await?;
        let ActionIntent::Show { update, .. } = &mut decision.actions[0] else {
            panic!()
        };
        let ArtifactUpdate::Upsert { content } = update else {
            panic!()
        };
        *update = ArtifactUpdate::AppendText {
            delta: content.clone(),
        };
        let mut baseline = decision.actions[0].clone();
        let ActionIntent::Show { update, completion, .. } = &mut baseline else { panic!() };
        *completion = ArtifactCompletion::InProgress;
        *update = ArtifactUpdate::Upsert { content: Payload::Inline(serde_json::json!("")) };
        decision.actions.insert(0, baseline);
        Ok(decision)
    }
}

#[tokio::test(start_paused = true)]
async fn one_mib_append_externalizes_outbox_and_restores_the_same_complete_text() {
    let f = Fixture::new(Arc::new(AppendingRunner)).await;
    let tid = f.admit("large-append").await;
    let Some(RestoredTask::Live { cursor, .. }) =
        f.feed.restore(&spec().scope, &tid).await.unwrap()
    else {
        panic!()
    };
    f.warm().await;
    for _ in 0..100 {
        f.step().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    let requests = f.publisher.append_requests.lock().unwrap().clone();
    assert!(
        requests
            .iter()
            .flat_map(|r| &r.events)
            .any(|event| matches!(
                &event.body,
                OutputBody::Artifact {
                    update: ArtifactUpdate::AppendText {
                        delta: Payload::Ref(_)
                    },
                    ..
                }
            ))
    );
    let Some(RestoredTask::Final(view)) = f.feed.restore(&spec().scope, &tid).await.unwrap() else {
        panic!()
    };
    let Payload::Inline(snapshot) = view.content.snapshot else {
        panic!()
    };
    let display: DisplaySnapshot = serde_json::from_value(snapshot).unwrap();
    assert_eq!(display.units.len(), 1);
    assert_eq!(
        display.units[0].content,
        serde_json::json!("x".repeat(1_048_574))
    );
    let mut follow = f.feed.follow(spec().scope, cursor);
    let mut deltas = Vec::new();
    while let Some(item) = tokio::time::timeout(Duration::from_secs(2), follow.next())
        .await
        .unwrap()
    {
        let FollowItem::Events { items, .. } = item.unwrap() else {
            panic!("unexpected Gap")
        };
        for event in items {
            if let OutputBody::Artifact {
                update: ArtifactUpdate::AppendText { delta },
                ..
            } = event.body
            {
                deltas.push(delta);
            }
        }
    }
    assert_eq!(
        deltas,
        vec![Payload::Inline(serde_json::json!("x".repeat(1_048_574)))]
    );
}

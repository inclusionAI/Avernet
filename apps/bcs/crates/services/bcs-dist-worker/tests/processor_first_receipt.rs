#![allow(
    clippy::unwrap_used,
    reason = "checkpoint and admission contract assertions"
)]
mod lifecycle_support;
mod processor_support;
mod support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{dispatch::*, session::*};
use lifecycle_support::*;
use processor_support::Fixture;
use std::sync::atomic::Ordering;

#[tokio::test(start_paused = true)]
async fn idle_start_and_running_enqueue_each_consume_exactly_one_checkpoint() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    let first = f.admit_for(session(), "first").await;
    let second = f.admit_for(session(), "second").await;
    let deadline = TimestampMillis(f.snapshot(&first).await.created_at.0 + 60_000);
    f.clock.0.store(4000, Ordering::SeqCst);
    f.warm().await;
    for _ in 0..100 {
        f.step().await.unwrap();
        let cp = f.checkpoint().await;
        if cp.commit_seq == CommitSeq(1) {
            assert_eq!(cp.tasks[0].phase, TaskPhase::Running);
            assert!(cp.consumed.is_some());
            assert!(cp.deadlines.iter().any(|d| d.at == deadline
                && matches!(&d.kind, DeadlineKind::Task { tid } if tid == &first)));
            assert!(cp.outbox.unwrap().effects.iter().any(|e| matches!(&e.kind, EffectKind::CreateDispatch { spec } if spec.deadline == deadline && spec.did == dispatch_id(&first))));
        } else if cp.commit_seq == CommitSeq(2) {
            assert_eq!(cp.tasks[1].tid, second);
            assert_eq!(cp.tasks[1].phase, TaskPhase::Queued);
            assert!(cp.outbox.unwrap().effects.is_empty());
            assert_eq!(runner.calls(), 1);
            assert!(
                f.dispatch
                    .get(&dispatch_id(&second))
                    .await
                    .unwrap()
                    .is_none()
            );
            return;
        }
    }
    panic!("second canonical Start not covered");
}

#[tokio::test(start_paused = true)]
async fn first_receipt_budget_can_expire_before_the_first_worker_turn() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit_for(session(), "expired").await;
    f.clock.0.store(
        f.snapshot(&tid).await.created_at.0 + 60_000,
        Ordering::SeqCst,
    );
    f.warm().await;
    until_status(&f, &f.processor, &tid, TaskStatus::Failed).await;
    assert_eq!(runner.calls(), 0);
    assert!(f.dispatch.get(&dispatch_id(&tid)).await.unwrap().is_none());
}

#[tokio::test(start_paused = true)]
async fn normal_runner_and_outbox_leave_no_attempt_history() {
    let runner = Runner::new(Mode::Finish);
    let f = Fixture::new(runner).await;
    f.model.measure_io.store(true, Ordering::Relaxed);
    let tid = f.admit_for(session(), "ordinary").await;
    f.warm().await;
    until_status(&f, &f.processor, &tid, TaskStatus::Completed).await;
    f.assert_no_isolation_io();
}

#[tokio::test(start_paused = true)]
async fn expired_queued_task_never_starts_or_disturbs_the_running_task() {
    use bcs_service_api::port::repo::distributed::result::ResultStorePort;
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    // The second request was received first at another Gateway, but admission
    // serialized its Start behind the first. Its deadline comes due first.
    let first = f
        .admit_for_at(session(), "running", TimestampMillis(2000))
        .await;
    let queued = f
        .admit_for_at(session(), "queued", TimestampMillis(1000))
        .await;
    f.clock.0.store(3000, Ordering::SeqCst);
    f.warm().await;
    for _ in 0..80 {
        f.step().await.unwrap();
        if f.checkpoint().await.commit_seq == CommitSeq(2) {
            break;
        }
    }
    let cp = f.checkpoint().await;
    assert_eq!(cp.tasks[1].phase, TaskPhase::Queued);
    assert_eq!(cp.tasks[1].tid, queued);
    f.clock.0.store(61000, Ordering::SeqCst);
    until_status(&f, &f.processor, &queued, TaskStatus::Failed).await;
    assert_eq!(runner.calls(), 1);
    assert!(
        f.dispatch
            .get(&dispatch_id(&queued))
            .await
            .unwrap()
            .is_none()
    );
    let record = f
        .archive
        .get_final(&session().scope, &queued)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        record.result,
        Payload::Inline(serde_json::json!({"code":"TaskDeadlineExceeded"}))
    );
    let cp = f.checkpoint().await;
    assert_eq!(cp.tasks[0].phase, TaskPhase::Running);
    assert_eq!(cp.runner_state.unwrap().tid, first);
}

#[tokio::test(start_paused = true)]
async fn a_recoverable_pure_panic_retries_from_the_same_unconsumed_head() {
    use bcs_service_api::core::dist_runner::*;
    use std::sync::{Arc, atomic::AtomicBool};
    struct Once(AtomicBool, processor_support::FinishingRunner);
    #[async_trait::async_trait]
    impl DistRunnerCoreService for Once {
        fn validate_session(
            &self,
            _: &SessionSpec,
            _: &serde_json::Value,
        ) -> Result<Arc<dyn std::any::Any + Send + Sync>, RunnerError> {
            Ok(Arc::new(()))
        }
        async fn init(&self, c: &EvaluationContext<'_>) -> Result<RunnerState, RunnerError> {
            self.1.init(c).await
        }
        async fn reduce(
            &self,
            c: &EvaluationContext<'_>,
            state: &RunnerState,
            inputs: &[RunnerInput],
        ) -> Result<Decision, RunnerError> {
            if self.0.swap(false, Ordering::SeqCst) {
                panic!("recoverable pure computation");
            }
            self.1.reduce(c, state, inputs).await
        }
    }
    let runner = Arc::new(Once(AtomicBool::new(true), Default::default()));
    let f = Fixture::new(runner.clone()).await;
    let (tx, attempts) = std::sync::mpsc::channel();
    assert!(f.runtime.install_activity_observer(move |signal| {
        if let bcs_dist_worker::activity::Activity::End { stage: "runner", retried, result, .. } = signal {
            tx.send((retried, result.is_some_and(|r| r.is_ok()))).unwrap();
        }
    }));
    let tid = f.admit("panic-once").await;
    f.warm().await;
    let mut reported = false;
    for _ in 0..40 {
        if f.step().await.is_err_and(|e| e.code == "runner_panicked") {
            reported = true;
            break;
        }
    }
    assert!(reported);
    let cp = f.checkpoint().await;
    assert_eq!(cp.commit_seq, CommitSeq(0));
    assert!(cp.consumed.is_none() && cp.outbox.is_none());
    assert_eq!(f.publisher.append_calls.load(Ordering::SeqCst), 0);
    tokio::time::advance(std::time::Duration::from_secs(31)).await;
    until_status(&f, &f.processor, &tid, TaskStatus::Completed).await;
    assert_eq!(runner.1.calls.load(Ordering::SeqCst), 1);
    assert_eq!(attempts.try_iter().collect::<Vec<_>>(), [(false, false), (true, true)]);
    let next = f.admit("next").await;
    until_status(&f, &f.processor, &next, TaskStatus::Completed).await;
    assert_eq!(attempts.try_iter().collect::<Vec<_>>(), [(false, true)]);
}

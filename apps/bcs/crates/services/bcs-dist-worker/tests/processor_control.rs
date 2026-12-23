#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "real-provider failure and takeover assertions"
)]
mod processor_support;
mod support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::result::*;
use processor_support::*;
use std::{
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};

#[tokio::test(start_paused = true)]
async fn unsupported_runner_state_yields_slot_without_closing_admission_or_consuming_input() {
    let runner = Arc::new(InvalidRunner {
        calls: AtomicUsize::new(0),
        corrupt: true,
    });
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit("blocked").await;
    f.warm().await;
    let mut diagnosed = false;
    for _ in 0..45 {
        diagnosed |= f.step().await.is_err_and(|e| e.code == "runner_unsupported_format");
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    assert!(diagnosed);
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    assert!(f.checkpoint().await.consumed.is_none());
    assert!(f.sessions.release_calls.load(Ordering::SeqCst) > 0);
    f.admit("still-open").await;
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Submitted);
    assert!(
        f.archive
            .get_final(&spec().scope, &tid)
            .await
            .unwrap()
            .is_none()
    );
}

#[tokio::test(start_paused = true)]
async fn undecodable_checkpoint_is_reported_by_successor_without_mutating_the_document() {
    use bcs_store_api::document::DocumentStorePlugin;
    let runner = Arc::new(FinishingRunner::default());
    let f = Fixture::new(runner.clone()).await;
    f.admit("corrupt").await;
    f.warm().await;
    let key = f.layout.ckpt(&spec().sid).unwrap();
    let mut raw = f.model.read_document(&key).await.unwrap().unwrap();
    raw.value["checkpoint"]["runner_state"] = serde_json::json!({"invalid":"shape"});
    let body = raw.value["checkpoint"].clone();
    f.model
        .replace_document(&key, raw.version, &raw.value)
        .await
        .unwrap();
    f.model.advance(Duration::from_secs(10));
    let (replacement, processor) = f.replacement(runner.clone()).await;
    let mut diagnosed = false;
    for _ in 0..4 {
        tokio::time::sleep(Duration::from_secs(1)).await;
        diagnosed |= replacement.tick().await.is_err();
    }
    for _ in 0..12 {
        diagnosed |= processor.tick().await.is_err();
        diagnosed |= replacement.tick().await.is_err();
    }
    assert!(diagnosed);
    assert_eq!(
        f.model.read_document(&key).await.unwrap().unwrap().value["checkpoint"],
        body
    );
    assert_eq!(runner.calls.load(Ordering::SeqCst), 0);
}

#[tokio::test(start_paused = true)]
async fn lost_task_failure_commit_is_recovered_without_rerunning() {
    let runner = Arc::new(InvalidRunner { calls: AtomicUsize::new(0), corrupt: false });
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit("bad").await;
    f.warm().await;
    f.sessions.lose_commit.store(true, Ordering::SeqCst);
    for _ in 0..30 {
        if f.step().await.is_err_and(|e| e.code == "store_outcome_unknown") { break; }
    }
    let committed = f.sessions.lost.lock().unwrap()[0].candidate.clone();
    assert_eq!(committed.consumed, f.checkpoint().await.consumed);
    let expected = committed.tasks[0].finalization.as_ref().unwrap().record.clone();
    assert_eq!(expected.result, Payload::Inline(serde_json::json!({"code":"RunnerInvalidDecision"})));
    f.model.advance(Duration::from_secs(10));
    let (runtime, processor) = f.replacement(runner.clone()).await;
    for _ in 0..120 {
        tokio::time::sleep(Duration::from_millis(100)).await;
        runtime.tick().await.unwrap(); processor.tick().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Failed { break; }
    }
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Failed);
    assert_eq!(f.archive.get_final(&spec().scope, &tid).await.unwrap().unwrap(), expected);
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    f.admit("following-task").await;
}

#[tokio::test(start_paused = true)]
async fn a_registered_deadline_occurrence_cannot_be_rearmed_by_returning_its_same_identity() {
    let runner = Arc::new(DeadlineRunner(AtomicUsize::new(0)));
    let f = Fixture::new(runner.clone()).await;
    f.admit("deadline").await;
    f.warm().await;
    for _ in 0..45 {
        f.step().await.unwrap();
    }
    assert_eq!(
        runner.0.load(Ordering::SeqCst),
        2,
        "one Start plus one timeout occurrence"
    );
}

#[tokio::test(start_paused = true)]
async fn changed_business_body_at_the_same_head_is_reported_without_overwriting_evidence() {
    use bcs_store_api::document::DocumentStorePlugin;
    let runner = Arc::new(FinishingRunner::default());
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit("body-change").await;
    f.warm().await;
    for _ in 0..10 {
        f.step().await.unwrap();
        if f.checkpoint().await.commit_seq == CommitSeq(1) {
            break;
        }
    }
    let key = f.layout.ckpt(&spec().sid).unwrap();
    let mut raw = f.model.read_document(&key).await.unwrap().unwrap();
    raw.value["checkpoint"]["runner_state"] =
        serde_json::json!({"tid":tid,"state":{"format_version":1,"value":"damaged state"}});
    let body = raw.value["checkpoint"].clone();
    f.model
        .replace_document(&key, raw.version, &raw.value)
        .await
        .unwrap();
    let mut diagnosed = false;
    for _ in 0..12 {
        diagnosed |= f.step().await.is_err_and(|e| e.code == "checkpoint_content_changed");
    }
    assert!(diagnosed);
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    assert_eq!(
        f.model.read_document(&key).await.unwrap().unwrap().value["checkpoint"],
        body
    );
}

#[tokio::test(start_paused = true)]
async fn successful_effect_history_does_not_freeze_the_clock_for_a_future_deadline() {
    let runner = Arc::new(FutureDeadlineRunner(AtomicUsize::new(0)));
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit("future").await;
    f.warm().await;
    for _ in 0..18 {
        f.step().await.unwrap();
    }
    assert_eq!(runner.0.load(Ordering::SeqCst), 1);
    f.clock.0.store(3000, Ordering::SeqCst);
    // Released Sessions re-enter after the bounded local fairness cooldown.
    tokio::time::sleep(Duration::from_millis(550)).await;
    for _ in 0..55 {
        f.step().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(runner.0.load(Ordering::SeqCst), 2);
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
}
#[tokio::test(start_paused = true)]
async fn takeover_replays_the_committed_effect_identity_without_attempt_writes() {
    let runner = Arc::new(FinishingRunner::default());
    let f = Fixture::new(runner.clone()).await;
    f.model.measure_io.store(true, Ordering::Relaxed);
    let tid = f.admit("transient-replay").await;
    f.warm().await;
    f.publisher.lose_append.store(true, Ordering::SeqCst);
    for _ in 0..40 { if f.step().await.is_err() { break; } }
    let original = f.publisher.append_requests.lock().unwrap().last().unwrap().clone();
    assert_eq!(original.source.commit.sequence, f.checkpoint().await.commit_seq);
    f.model.advance(Duration::from_secs(10));
    let (runtime, processor) = f.replacement(runner.clone()).await;
    for _ in 0..150 {
        tokio::time::sleep(Duration::from_millis(100)).await;
        runtime.tick().await.unwrap(); processor.tick().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed { break; }
    }
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    assert!(f.publisher.append_requests.lock().unwrap().iter().filter(|req| req.source.effect_id == original.source.effect_id && req.source.content_digest == original.source.content_digest && req.events == original.events).count() >= 2);
    f.assert_no_isolation_io();
}

#[tokio::test(start_paused = true)]
async fn uncommitted_pure_runner_is_recomputed_after_takeover_using_current_time() {
    let runner = Arc::new(FutureDeadlineRunner(AtomicUsize::new(0)));
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit("frozen-time").await;
    f.warm().await;
    for _ in 0..18 {
        f.step().await.unwrap();
    }
    f.clock.0.store(3000, Ordering::SeqCst);
    // Released Sessions re-enter after the bounded local fairness cooldown.
    tokio::time::sleep(Duration::from_millis(550)).await;
    for _ in 0..25 {
        f.step().await.unwrap();
        if runner.0.load(Ordering::SeqCst) == 2 {
            break;
        }
    }
    let checkpoint = f.checkpoint().await;
    assert!(!checkpoint.outbox.as_ref().unwrap().effects.is_empty());
    f.model.advance(Duration::from_secs(10));
    f.clock.0.store(9000, Ordering::SeqCst);
    let (runtime, processor) = f.replacement(runner.clone()).await;
    for _ in 0..4 {
        tokio::time::sleep(Duration::from_secs(1)).await;
        runtime.tick().await.unwrap();
    }
    for _ in 0..65 {
        runtime.tick().await.unwrap();
        processor.tick().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed {
            break;
        }
    }
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    assert_eq!(
        f.archive
            .get_final(&spec().scope, &tid)
            .await
            .unwrap()
            .unwrap()
            .finalized_at,
        TimestampMillis(9000)
    );
    assert_eq!(runner.0.load(Ordering::SeqCst), 3);
}

#[tokio::test(start_paused = true)]
async fn a_transient_blob_failure_retries_the_frozen_decision_once() {
    let bytes = serde_json::to_vec(&serde_json::json!({"done":true})).unwrap();
    let reference = bcs_dist_encoding::blob_reference("test-result", &bytes);
    let runner = Arc::new(RefRunner {
        calls: AtomicUsize::new(0),
        result: reference.clone(),
    });
    let f = Fixture::new(runner.clone()).await;
    f.archive.put_immutable(reference, bytes).await.unwrap();
    f.model.measure_io.store(true, Ordering::Relaxed);
    let tid = f.admit("frozen-ref").await;
    f.warm().await;
    f.blobs.fail_read.store(true, Ordering::SeqCst);
    let mut observed = false;
    for _ in 0..80 {
        if let Err(error) = f.step().await {
            assert_eq!(error.code, "store_not_applied");
            assert!(!observed);
            observed = true;
        }
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed { break; }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    assert!(observed);
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    f.assert_no_isolation_io();
}

#[tokio::test(start_paused = true)]
async fn ordinary_commits_cannot_rewrite_a_frozen_result() {
    use bcs_service_api::port::repo::distributed::{common::{SessionOwnership, StoreError}, session::*};
    let f = Fixture::new(Arc::new(FinishingRunner::default())).await;
    f.admit("immutable").await;
    f.warm().await;
    for _ in 0..40 {
        f.step().await.unwrap();
        let before = f.checkpoint().await;
        if !before.tasks.front().is_some_and(|task| matches!(task.phase, TaskPhase::AwaitingResult { .. })) {
            continue;
        }
        let mut candidate = before.clone();
        candidate.tasks[0].finalization.as_mut().unwrap().record.result =
            Payload::Inline(serde_json::json!({"rewritten":true}));
        candidate.commit_seq.0 += 1;
        let commit_id = CommitId("rewrite".into());
        let content_digest = Digest("rewrite".into());
        candidate.outbox = Some(CommittedBatch {
            created_at: None,
            commit_id: commit_id.clone(),
            source_commit: candidate.commit_seq,
            content_digest: content_digest.clone(),
            effects: vec![],
        });
        let result = f.coordination.commit(CommitRequest {
            owner: SessionOwnership {
                sid: spec().sid,
                shard: bcs_dist_store::layout::KeyLayout::shard_of(&spec().sid).unwrap(),
                owner: f.coordination.load(&spec().sid).await.unwrap().unwrap().owner,
            },
            expected_commit_seq: before.commit_seq,
            commit_id,
            content_digest,
            candidate,
        }).await;
        assert!(matches!(result, Err(StoreError::Invalid { code }) if code == "frozen_result_changed"));
        assert_eq!(f.checkpoint().await, before);
        return;
    }
    panic!("task never entered AwaitingResult");
}

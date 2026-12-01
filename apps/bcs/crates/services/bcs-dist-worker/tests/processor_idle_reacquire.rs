#![allow(clippy::unwrap_used, reason = "real-provider idle scheduling regression")]
mod processor_support;
mod support;
use bcs_dist_model::TaskStatus;
use bcs_service_api::port::repo::distributed::session::TaskPhase;
use bcs_service_api::port::repo::distributed::{common::PageRequest, inbox::InboxConsumerPort};
use processor_support::{Fixture, FinishingRunner};
use std::{sync::{Arc, atomic::Ordering}, time::Duration};

#[tokio::test(start_paused = true)]
async fn settled_session_without_obligations_does_not_cycle_through_local_reacquisition() {
    let runner = Arc::new(FinishingRunner::default());
    let f = Fixture::new(runner.clone()).await;
    let tid = f.admit("finish").await;
    f.warm().await;
    for _ in 0..100 {
        f.step().await.unwrap();
        if f.snapshot(&tid).await.content.status == TaskStatus::Completed
            && f.checkpoint().await.tasks.front().is_some_and(|t| t.phase == TaskPhase::Done)
            && f.sessions.release_calls.load(Ordering::SeqCst) > 0
        {
            break;
        }
    }
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
    assert!(f.checkpoint().await.tasks.front().is_some_and(|t| t.phase == TaskPhase::Done));
    assert!(f.checkpoint().await.deadlines.is_empty());
    let releases = f.sessions.release_calls.load(Ordering::SeqCst);
    assert!(releases > 0, "session must have reached quiescent local release");
    tokio::time::sleep(Duration::from_secs(1)).await;
    f.inbox.enumerate_pending(processor_support::spec().shard,
        PageRequest { after: None, limit: std::num::NonZeroU32::MIN }).await.unwrap();
    let pending = f.inbox.enumerate_pending(processor_support::spec().shard,
        PageRequest { after: None, limit: std::num::NonZeroU32::MIN }).await.unwrap();
    assert!(pending.items.is_empty(), "isolate local retries from stale index visits");
    for _ in 0..20 {
        tokio::time::sleep(Duration::from_secs(1)).await;
        f.step().await.unwrap();
    }
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);
    assert_eq!(f.sessions.release_calls.load(Ordering::SeqCst), releases,
        "no input/deadline/outbox remains: repeated acquire/observe/settle/release is wasted store IO");
}

#[tokio::test(start_paused = true)]
async fn new_input_after_idle_release_is_discovered_without_a_local_retry() {
    let runner = Arc::new(FinishingRunner::default());
    let f = Fixture::new(runner.clone()).await;
    let first = f.admit("first").await;
    f.warm().await;
    for _ in 0..100 {
        f.step().await.unwrap();
        if f.snapshot(&first).await.content.status == TaskStatus::Completed
            && f.checkpoint().await.tasks.front().is_some_and(|t| t.phase == TaskPhase::Done)
            && f.sessions.release_calls.load(Ordering::SeqCst) > 0
        { break; }
    }
    assert_eq!(f.snapshot(&first).await.content.status, TaskStatus::Completed);
    assert!(f.checkpoint().await.tasks.front().is_some_and(|t| t.phase == TaskPhase::Done));
    assert!(f.sessions.release_calls.load(Ordering::SeqCst) > 0);
    let second = f.admit("new-input").await;
    for _ in 0..100 {
        tokio::time::sleep(Duration::from_millis(100)).await;
        f.step().await.unwrap();
        if f.snapshot(&second).await.content.status == TaskStatus::Completed { break; }
    }
    assert_eq!(f.snapshot(&second).await.content.status, TaskStatus::Completed);
    assert!(!f.checkpoint().await.tasks.iter().any(|t| t.tid == first), "retire on the next business commit");
    assert_eq!(runner.calls.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn input_during_canceled_idle_release_survives_cleanup_retry() {
    let runner = Arc::new(FinishingRunner::default());
    let f = Arc::new(Fixture::new(runner.clone()).await);
    let first = f.admit("before-release").await;
    f.warm().await;
    f.sessions.pause_release.store(true, Ordering::SeqCst);
    let running = tokio::spawn({
        let f = f.clone();
        async move {
            for _ in 0..100 { f.step().await.unwrap(); }
        }
    });
    tokio::time::timeout(Duration::from_secs(2), f.sessions.release_entered.notified())
        .await.unwrap();
    assert_eq!(f.snapshot(&first).await.content.status, TaskStatus::Completed);
    assert!(f.checkpoint().await.tasks.front().is_some_and(|t| t.phase == TaskPhase::Done));
    // The native local cache has been released, but Worker cleanup has not
    // returned. New input must survive without depending on the old idle hint.
    let second = f.admit("during-release").await;
    running.abort();
    assert!(running.await.unwrap_err().is_cancelled());
    let releases = f.sessions.release_calls.load(Ordering::SeqCst);
    for _ in 0..100 {
        f.step().await.unwrap();
        if f.snapshot(&second).await.content.status == TaskStatus::Completed { break; }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert!(f.sessions.release_calls.load(Ordering::SeqCst) > releases,
        "canceled cleanup must be retried before reacquiring");
    assert_eq!(f.snapshot(&second).await.content.status, TaskStatus::Completed);
    assert!(!f.checkpoint().await.tasks.iter().any(|t| t.tid == first), "retire on the next business commit");
    assert_eq!(runner.calls.load(Ordering::SeqCst), 2);
}

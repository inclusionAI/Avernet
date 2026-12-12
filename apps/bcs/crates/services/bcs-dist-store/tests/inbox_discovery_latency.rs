#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]
mod common;
mod latency_support;
#[path = "latency_support/zset.rs"]
mod delayed_zset;
use bcs_dist_model::*;
use bcs_dist_store::{budget::SharedScanBudget, inbox::*, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::{common::*, inbox::*};
use common::*;
use delayed_zset::DelayedZset;
use std::{num::NonZeroU32, sync::{Arc, atomic::{AtomicU64, AtomicUsize, Ordering}}};

fn setup(write_ms: u64, read_ms: u64) -> (StoreInboxProducer, Arc<DelayedZset>, Arc<Recorder>) {
    let store = Arc::new(Recorder::default());
    let zset = Arc::new(DelayedZset {
        store: store.clone(), active_write_ms: AtomicU64::new(write_ms),
        range_ms: AtomicU64::new(read_ms), range_calls: AtomicUsize::new(0),
    });
    let inbox = provider(store.clone(), zset.clone());
    (inbox, zset, store)
}
fn provider(store: Arc<Recorder>, zset: Arc<DelayedZset>) -> StoreInboxProducer {
    StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(), zset.clone(), store.clone(),
        KeyLayout::new("test", "discovery-latency").unwrap(), Arc::new(FixedClock(100)),
        InboxProducerConfig::new(BackendId("model".into())),
    ).unwrap()
}
fn request() -> AdmitRequest {
    AdmitRequest {
        scope: scope(), input: user_input("slow-discovery", "hello"),
        create_session: Some(spec("g")), create_task: Some(task()),
    }
}
async fn pending(p: &StoreInboxProducer) -> Result<Page<Sid>, StoreError> {
    p.enumerate_pending(ShardId(42), PageRequest {
        after: None, limit: NonZeroU32::new(32).unwrap(),
    }).await
}

#[tokio::test]
async fn accepted_input_remains_discoverable_when_active_index_write_exceeds_one_tick() {
    let (p, _, _) = setup(120, 0);
    assert!(matches!(p.admit(request()).await.unwrap(), AdmitOutcome::Accepted(_)));
    // Replay is not an alternative discovery mechanism: accepted work must be
    // discoverable even if its client never submits again.
    assert_eq!(pending(&p).await.unwrap().items, vec![Sid(SID.into())]);
}

#[tokio::test]
async fn pending_enumeration_can_finish_one_range_read_slower_than_one_tick() {
    let (p, _, _) = setup(0, 120);
    assert!(matches!(p.admit(request()).await.unwrap(), AdmitOutcome::Accepted(_)));
    let observed = pending(&p).await;
    assert!(observed.is_ok(), "bounded healthy index read was canceled: {observed:?}");
    assert_eq!(observed.unwrap().items, vec![Sid(SID.into())]);
}

#[tokio::test]
async fn due_enumeration_can_finish_one_range_read_slower_than_one_tick() {
    let (p, _, _) = setup(0, 120);
    assert!(matches!(p.admit(request()).await.unwrap(), AdmitOutcome::Accepted(_)));
    let observed = p.due(ShardId(42), TimestampMillis(100), PageRequest {
        after: None, limit: NonZeroU32::new(32).unwrap(),
    }).await;
    assert!(observed.is_ok(), "healthy due-page read was canceled: {observed:?}");
    assert_eq!(observed.unwrap().items, vec![Sid(SID.into())]);
}

#[tokio::test]
async fn hung_range_is_bounded_and_does_not_leak_scan_capacity() {
    use std::time::{Duration, Instant};
    let (p, delay, _) = setup(0, 10_000);
    assert!(matches!(p.admit(request()).await.unwrap(), AdmitOutcome::Accepted(_)));
    let started = Instant::now();
    assert!(pending(&p).await.is_err());
    assert!(started.elapsed() < Duration::from_secs(1), "hung IO exceeded provider bound");
    assert_eq!(delay.range_calls.load(Ordering::Relaxed), 1, "failed page must not fan out or retry IO");
    delay.range_ms.store(0, Ordering::Relaxed);
    assert_eq!(pending(&p).await.unwrap().items, vec![Sid(SID.into())]);
    assert_eq!(delay.range_calls.load(Ordering::Relaxed), 2);
}

#[tokio::test]
async fn failed_discovery_write_is_uncertain_and_replay_repairs_discovery() {
    let (p, delay, _) = setup(10_000, 0);
    let outcome = p.admit(request()).await;
    assert!(matches!(outcome, Err(StoreError::OutcomeUnknown { .. })),
            "unconfirmed discovery must not return Accepted: {outcome:?}");
    delay.active_write_ms.store(0, Ordering::Relaxed);
    assert!(matches!(p.admit(request()).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(pending(&p).await.unwrap().items, vec![Sid(SID.into())]);
}

#[tokio::test]
async fn optional_wake_failure_does_not_revoke_confirmed_discovery() {
    let (p, _, store) = setup(0, 0);
    let wake = KeyLayout::new("test", "discovery-latency").unwrap().wake(ShardId(42));
    let pause = store.pause_after("stream.append", &wake, 1);
    let outcome = tokio::time::timeout(std::time::Duration::from_secs(1), p.admit(request())).await;
    pause.resume();
    assert!(matches!(outcome.unwrap().unwrap(), AdmitOutcome::Accepted(_)));
    assert_eq!(pending(&p).await.unwrap().items, vec![Sid(SID.into())]);
}

async fn assert_one_accepted_input(store: &Recorder) {
    use bcs_store_api::{document::DocumentStorePlugin, stream::StreamStorePlugin};
    let layout = KeyLayout::new("test", "discovery-latency").unwrap();
    let schedule = store.read_document(&layout.schedule(&Sid(SID.into())).unwrap())
        .await.unwrap().unwrap().value;
    assert_eq!(schedule["activation"], 1, "replay must not activate the input twice");
    let rows = StreamStorePlugin::range(store, &layout.inbox(&Sid(SID.into())).unwrap(),
        std::ops::Bound::Unbounded, std::ops::Bound::Unbounded,
        NonZeroU32::new(32).unwrap(), false).await.unwrap();
    assert_eq!(rows.entries.len(), 1, "index repair must not append another Inbox input");
}

async fn publication_cancellation_replays_with_fresh_provider(operation: &str) {
    let (p, zset, store) = setup(0, 0);
    let active = KeyLayout::new("test", "discovery-latency").unwrap().active(ShardId(42));
    let pause = store.pause_after(operation, &active, 1);
    let first = tokio::spawn(async move { p.admit(request()).await });
    pause.reached().await;
    assert_one_accepted_input(&store).await;
    first.abort();
    assert!(first.await.unwrap_err().is_cancelled());
    pause.resume();
    // All transient producer state is lost. Only durable admission/index state
    // can repair cancellation before publication or after a lost ZADD reply.
    let restarted = provider(store.clone(), zset);
    assert!(matches!(restarted.admit(request()).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(pending(&restarted).await.unwrap().items, vec![Sid(SID.into())]);
    assert_one_accepted_input(&store).await;
}

#[tokio::test]
async fn cancelled_publication_is_repaired_by_a_fresh_provider() {
    publication_cancellation_replays_with_fresh_provider("before.zset.add").await;
}

#[tokio::test]
async fn applied_publication_with_lost_reply_replays_without_another_input() {
    publication_cancellation_replays_with_fresh_provider("zset.add").await;
}


#[tokio::test]
async fn remote_latency_can_complete_publication_and_slot_release_in_separate_episodes() {
    let store = Arc::new(Recorder::default());
    let documents = Arc::new(latency_support::DelayedDocuments {
        store: store.clone(), millis: AtomicU64::new(110), slow_key: Default::default(),
    });
    let zset = Arc::new(DelayedZset {
        store: store.clone(), active_write_ms: AtomicU64::new(110),
        range_ms: AtomicU64::new(110), range_calls: AtomicUsize::new(0),
    });
    let p = StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        documents, zset, store.clone(),
        KeyLayout::new("test", "discovery-latency").unwrap(), Arc::new(FixedClock(100)),
        InboxProducerConfig::new(BackendId("model".into())),
    ).unwrap();
    let outcome = tokio::time::timeout(std::time::Duration::from_secs(10), p.admit(request())).await.unwrap();
    assert!(matches!(outcome, Ok(AdmitOutcome::Accepted(_))), "{outcome:?}");
    assert_eq!(pending(&p).await.unwrap().items, vec![Sid(SID.into())]);
    assert_one_accepted_input(&store).await;
}

#[tokio::test]
async fn lost_coverage_confirmation_reply_is_resolved_by_a_fresh_provider() {
    let (p, zset, store) = setup(0, 0);
    let layout = KeyLayout::new("test", "discovery-latency").unwrap();
    // Schedule replace #1 accepts the input; #2 confirms index coverage.
    let pause = store.pause_after("document.replace", &layout.schedule(&Sid(SID.into())).unwrap(), 2);
    let first = tokio::spawn(async move { p.admit(request()).await });
    pause.reached().await;
    first.abort();
    assert!(first.await.unwrap_err().is_cancelled());
    pause.resume();
    let restarted = provider(store.clone(), zset);
    assert!(matches!(restarted.admit(request()).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(pending(&restarted).await.unwrap().items, vec![Sid(SID.into())]);
    assert_one_accepted_input(&store).await;
}

#[tokio::test]
async fn decided_admission_replay_does_not_spend_publication_budget_on_the_prefix_read() {
    let (p, zset, store) = setup(0, 0);
    let layout = KeyLayout::new("test", "discovery-latency").unwrap();
    let pause = store.pause_after("before.zset.add", &layout.active(ShardId(42)), 1);
    let first = tokio::spawn(async move { p.admit(request()).await });
    pause.reached().await;
    first.abort();
    assert!(first.await.unwrap_err().is_cancelled());
    pause.resume();
    zset.active_write_ms.store(160, Ordering::Relaxed);
    let documents = Arc::new(latency_support::DelayedDocuments {
        store: store.clone(), millis: AtomicU64::new(160), slow_key: Default::default(),
    });
    let restarted = StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        documents, zset, store.clone(), layout, Arc::new(FixedClock(100)),
        InboxProducerConfig::new(BackendId("model".into())),
    ).unwrap();
    let result = restarted.admit(request()).await;
    assert!(matches!(result, Ok(AdmitOutcome::Duplicate(_))), "{result:?}");
    assert_eq!(pending(&restarted).await.unwrap().items, vec![Sid(SID.into())]);
    assert_one_accepted_input(&store).await;
}

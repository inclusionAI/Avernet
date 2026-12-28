//! The command feed's consumer groups: created on open by default, or only by
//! the first read of a partition when `create_groups_on_open` is off.
//!
//! Every test runs on the in-memory store model, whose group read and idle
//! takeover answer `GroupMissing` for a missing group or stream.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod common;

use bcs_dist_connector_store::{DispatchBoardConfig, StoreDispatchQueue};
use bcs_dist_model::*;
use bcs_dist_store::command::CommandStreams;
use bcs_service_api::port::repo::distributed::dispatch::*;
use bcs_service_api::port::repo::distributed::ownership::Liveness;
use bcs_store_api::stream::{GroupStart, StreamStorePlugin};
use common::*;
use std::num::NonZeroU32;
use std::sync::Arc;
use std::time::Duration;

const GROUP: &str = bcs_dist_store::command::GROUP;
const SHORT: Duration = Duration::from_millis(60);

fn max(n: u32) -> NonZeroU32 {
    NonZeroU32::new(n).unwrap()
}

fn board(store: &Arc<Recorder>, config: DispatchBoardConfig) -> StoreDispatchQueue {
    queue_with(store, Arc::new(FixedLiveness(Liveness::Unknown)), config)
}

/// `partitions` command partitions, no group creation on open.
fn lazy(partitions: u32) -> DispatchBoardConfig {
    let mut config = config(partitions);
    config.create_groups_on_open = false;
    config
}

/// Opens a feed that owns every partition.
async fn open(store: &Arc<Recorder>, config: DispatchBoardConfig, node: &str) -> Box<dyn CommandFeedPort> {
    let partitions = config.streams.partitions();
    let mut feed = board(store, config).notifications(pool(), instance(node)).await.unwrap();
    feed.assign(&(0..partitions).collect::<Vec<_>>());
    feed
}

fn worker(store: &Arc<Recorder>, partitions: u32) -> WorkerFixture {
    WorkerFixture { store: store.clone(), streams: CommandStreams::new(max(partitions)) }
}

fn dids(count: usize) -> Vec<Did> {
    (0..count).map(|n| Did(format!("s0042.7f3a9c.b21e.n{n}.a1"))).collect()
}

/// Receives until `want` hints arrived, then checks that nothing else comes.
async fn drain(feed: &mut dyn CommandFeedPort, want: usize) -> Vec<CommandDelivery> {
    let mut got = Vec::new();
    while got.len() < want {
        let batch = feed.receive(max(64), Duration::from_millis(300)).await.unwrap();
        assert!(!batch.is_empty(), "missing hints: {} of {want}", got.len());
        got.extend(batch);
    }
    assert!(feed.receive(max(64), SHORT).await.unwrap().is_empty(), "a hint came twice");
    got
}

fn sorted(dids: impl Iterator<Item = Did>) -> Vec<String> {
    let mut names: Vec<_> = dids.map(|did| did.0).collect();
    names.sort();
    names
}

#[tokio::test]
async fn by_default_open_creates_one_group_per_partition() {
    let store = Arc::new(Recorder::default());
    let untouched = DispatchBoardConfig::new(BackendId("model".into()), CommandStreams::new(max(4)));
    assert!(untouched.create_groups_on_open, "the default keeps today's behaviour");

    worker(&store, 4).notify().await; // before any group existed
    let mut feed = open(&store, config(4), "conn-03").await;
    assert_eq!(store.count("stream.create_group"), 4);
    assert_eq!(store.count("stream.read_group"), 0);
    assert_eq!(drain(feed.as_mut(), 1).await[0].did, did());
    assert_eq!(store.count("stream.create_group"), 4, "no read had to repair a group");

    // Explicitly on: the same commands, and the existing groups are kept.
    store.clear();
    let mut explicit = config(4);
    explicit.create_groups_on_open = true;
    let mut again = open(&store, explicit, "conn-04").await;
    assert_eq!(store.count("stream.create_group"), 4);
    assert!(again.receive(max(10), SHORT).await.unwrap().is_empty());
}

#[tokio::test]
async fn off_with_existing_groups_sends_no_group_creation() {
    let store = Arc::new(Recorder::default());
    drop(open(&store, config(4), "conn-old").await); // an earlier run created the groups
    store.clear();

    let mut feed = open(&store, lazy(4), "conn-03").await;
    assert_eq!(store.calls(), Vec::<String>::new(), "open sends nothing at all");
    let posted = dids(12);
    let worker = worker(&store, 4);
    for did in &posted {
        worker.notify_did(did).await;
    }
    let got = drain(feed.as_mut(), posted.len()).await;
    assert_eq!(sorted(got.iter().map(|d| d.did.clone())), sorted(posted.into_iter()));
    for delivery in &got {
        feed.ack(delivery).await.unwrap();
    }
    assert_eq!(store.count("stream.create_group"), 0);
}

#[tokio::test]
async fn off_with_a_missing_group_the_first_read_creates_it() {
    let store = Arc::new(Recorder::default());
    worker(&store, 1).notify().await; // the stream exists, the group does not
    let mut feed = open(&store, lazy(1), "conn-03").await;
    assert_eq!(store.count("stream.create_group"), 0);

    let got = drain(feed.as_mut(), 1).await;
    assert_eq!(got[0].did, did());
    assert!(!got[0].redelivered);
    assert_eq!(store.count("stream.create_group"), 1);
    feed.ack(&got[0]).await.unwrap();

    // The group is now there: another Connector neither recreates it nor
    // sees the hint again.
    let mut other = open(&store, lazy(1), "conn-04").await;
    assert!(other.receive(max(10), SHORT).await.unwrap().is_empty());
    assert_eq!(store.count("stream.create_group"), 1);
}

#[tokio::test]
async fn off_with_a_missing_stream_the_first_read_creates_stream_and_group() {
    let store = Arc::new(Recorder::default());
    let mut feed = open(&store, lazy(1), "conn-03").await;

    assert!(feed.receive(max(10), SHORT).await.unwrap().is_empty());
    assert_eq!(store.count("stream.create_group"), 1);

    worker(&store, 1).notify().await;
    assert_eq!(drain(feed.as_mut(), 1).await[0].did, did());
    assert_eq!(store.count("stream.create_group"), 1);
}

#[tokio::test]
async fn off_with_every_group_missing_each_partition_is_repaired_once() {
    let store = Arc::new(Recorder::default());
    let posted = dids(12);
    let worker = worker(&store, 4);
    for did in &posted {
        worker.notify_did(did).await; // before any group existed
    }
    let mut feed = open(&store, lazy(4), "conn-03").await;

    // One receive repairs every partition: it returns the first hints only
    // after each partition's read reported its missing group and was redone.
    let got = drain(feed.as_mut(), posted.len()).await;
    assert_eq!(sorted(got.iter().map(|d| d.did.clone())), sorted(posted.into_iter()));
    assert_eq!(store.count("stream.create_group"), 4, "one creation per partition");
}

#[tokio::test]
async fn a_missing_group_does_not_hold_back_healthy_partitions() {
    let store = Arc::new(Recorder::default());
    let streams = CommandStreams::new(max(4));
    // Partitions 0 and 1 have their group; 2 and 3 do not.
    for partition in 0..2 {
        let key = layout().command(&pool(), partition).unwrap();
        store.model.create_group(&key, GROUP, GroupStart::Beginning).await.unwrap();
    }
    let posted = dids(12);
    let worker = worker(&store, 4);
    for did in &posted {
        worker.notify_did(did).await;
    }
    let partitions: std::collections::BTreeSet<_> = posted.iter().map(|did| streams.partition_of(did)).collect();
    assert!(partitions.iter().any(|p| *p < 2) && partitions.iter().any(|p| *p >= 2), "fixture covers both kinds");

    let mut feed = open(&store, lazy(4), "conn-03").await;
    let got = drain(feed.as_mut(), posted.len()).await;
    assert_eq!(sorted(got.iter().map(|d| d.did.clone())), sorted(posted.into_iter()));
    assert_eq!(store.count("stream.create_group"), 2, "only the missing groups were created");
}

#[tokio::test]
async fn takeover_and_ack_are_harmless_without_a_group() {
    let store = Arc::new(Recorder::default());
    let mut config = lazy(1);
    config.reclaim_min_idle = Duration::ZERO;
    let mut feed = open(&store, config, "conn-03").await;
    // Keep the read from repairing the group: this test is about the others.
    store.simulate_idle.store(true, std::sync::atomic::Ordering::SeqCst);

    // Neither the stream nor the group exists. The idle takeover fails and
    // is only logged; the receive itself succeeds.
    assert!(feed.receive(max(10), SHORT).await.unwrap().is_empty());
    assert_eq!(store.count("stream.claim_idle"), 1);

    let delivery = CommandDelivery {
        hop: dispatch_spec(&did()).hop,
        compensation: false,
        redelivered: false,
        did: did(),
        backend: BackendId("model".into()),
        consumer_generation: "conn-03:1794370950000".into(),
        opaque: "p0:1-0".into(),
    };
    feed.ack(&delivery).await.unwrap();

    // The same with the stream present and only the group missing.
    let posted = worker(&store, 1).notify().await;
    let mut config = lazy(1);
    config.reclaim_min_idle = Duration::ZERO;
    let mut second = open(&store, config, "conn-04").await;
    assert!(second.receive(max(10), SHORT).await.unwrap().is_empty());
    assert_eq!(store.count("stream.claim_idle"), 2);
    let delivery = CommandDelivery {
        consumer_generation: "conn-04:1794370950000".into(),
        opaque: format!("p0:{}-{}", posted.major, posted.minor),
        ..delivery
    };
    second.ack(&delivery).await.unwrap();
    assert_eq!(store.count("stream.create_group"), 0, "none of them created a group");

    // Nothing was consumed meanwhile: once reads go through, the hint comes.
    store.simulate_idle.store(false, std::sync::atomic::Ordering::SeqCst);
    let got = drain(second.as_mut(), 1).await;
    assert_eq!(got[0].did, did());
    assert!(!got[0].redelivered);
}

#[tokio::test]
async fn two_connectors_repairing_one_group_deliver_the_hint_once() {
    let store = Arc::new(Recorder::default());
    worker(&store, 1).notify().await;
    let mut a = open(&store, lazy(1), "conn-a").await;
    let mut b = open(&store, lazy(1), "conn-b").await;
    // Both reads report the missing group before either creation runs.
    *store.create_group_gate.lock().unwrap() = Some(Arc::new(tokio::sync::Barrier::new(2)));

    let wait = Duration::from_millis(300);
    let (got_a, got_b) = tokio::join!(a.receive(max(10), wait), b.receive(max(10), wait));
    let (got_a, got_b) = (got_a.unwrap(), got_b.unwrap());
    assert_eq!(store.count("stream.create_group"), 2);
    assert_eq!(got_a.len() + got_b.len(), 1, "the second creation must not reset the group");
    *store.create_group_gate.lock().unwrap() = None;
    assert!(a.receive(max(10), SHORT).await.unwrap().is_empty());
    assert!(b.receive(max(10), SHORT).await.unwrap().is_empty());
}

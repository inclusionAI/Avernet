//! Pure-read `XREAD` command feed: bounded tail replay, planned handoff cursor
//! continuity, contiguous handled cursor tracking, immediate `AbortHandle`
//! cancellation, and per-partition `EmptyReadBackoff`.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod common;

use bcs_dist_model::*;
use bcs_dist_store::command::{CommandStreams, encode_notification};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::dispatch::*;
use bcs_service_api::port::repo::distributed::ownership::Liveness;
use bcs_store_api::stream::{AppendId, StreamId, StreamStorePlugin};
use common::*;
use std::collections::{BTreeMap, BTreeSet};
use std::num::NonZeroU32;
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

fn max(n: u32) -> NonZeroU32 {
    NonZeroU32::new(n).unwrap()
}

const SHORT: Duration = Duration::from_millis(60);

fn assign_all(feed: &mut dyn CommandFeedPort, partitions: u32, node: &str) {
    let items: Vec<PartitionAssignment> = (0..partitions)
        .map(|p| assignment(p, node, 1, None))
        .collect();
    feed.assign(&items);
}

async fn feed(store: &Arc<Recorder>, node: &str) -> Box<dyn CommandFeedPort> {
    let mut feed = queue(store).notifications(pool(), instance(node)).await.unwrap();
    assign_all(feed.as_mut(), 1, node);
    feed
}

fn assert_no_consumer_group_ops(store: &Recorder) {
    assert_eq!(store.count("stream.create_group"), 0, "{:?}", store.calls());
    assert_eq!(store.count("stream.read_group"), 0, "{:?}", store.calls());
    assert_eq!(store.count("stream.ack"), 0, "{:?}", store.calls());
    assert_eq!(store.count("stream.claim_idle"), 0, "{:?}", store.calls());
}

#[tokio::test]
async fn pure_xread_uses_zero_consumer_group_operations() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    worker.notify().await;
    let mut feed = queue(&store).notifications(pool(), instance("conn-03")).await.unwrap();
    assert!(store.calls().iter().all(|c| !c.starts_with("stream.create_group")));
    feed.assign(&[assignment(0, "conn-03", 1, None)]);
    let got = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(got.len(), 1);
    assert_eq!(got[0].did, did());
    assert_eq!(got[0].backend, BackendId("model".into()));
    assert_eq!(got[0].consumer_generation, "conn-03:1794370950000");
    assert!(got[0].opaque.starts_with("p0:"), "{}", got[0].opaque);
    let cursor = feed.mark_handled(&got[0]).unwrap();
    assert_eq!(cursor.0, partition_claim(0, "conn-03", 1));
    assert_eq!(feed.handled_cursor(0), Some(cursor));
    // Live follow via XREAD after seeding.
    let second = Did("s0042.7f3a9c.b21e.n9.a1".into());
    worker.notify_did(&second).await;
    let next = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(next.len(), 1);
    assert_eq!(next[0].did, second);
    assert!(store.count("stream.read") >= 1);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn unseeded_tail_replay_bounds_to_k_and_deduplicates_by_did() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    let d3 = Did("s0042.7f3a9c.b21e.n3.a1".into());
    let d4 = Did("s0042.7f3a9c.b21e.n4.a1".into());
    // 5 entries total; with K = 4 the oldest (d1) is outside the tail window,
    // and duplicate d2 entries collapse to one (the newest entry for d2).
    let _id1 = worker.notify_did(&d1).await;
    let _id2_old = worker.notify_did(&d2).await;
    let id3 = worker.notify_did(&d3).await;
    let id2_new = worker.notify_did(&d2).await;
    let id4 = worker.notify_did(&d4).await;

    let mut cfg = config(1);
    cfg.initial_tail_replay = 4;
    let mut feed = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg)
        .notifications(pool(), instance("conn-03"))
        .await
        .unwrap();
    feed.assign(&[assignment(0, "conn-03", 1, None)]);
    let got = feed.receive(max(10), SHORT).await.unwrap();
    let got_dids: Vec<Did> = got.iter().map(|d| d.did.clone()).collect();
    assert_eq!(got_dids, vec![d3, d2, d4]);
    assert_eq!(got[0].opaque, format!("p0:{}-{}", id3.major, id3.minor));
    assert_eq!(got[1].opaque, format!("p0:{}-{}", id2_new.major, id2_new.minor));
    assert_eq!(got[2].opaque, format!("p0:{}-{}", id4.major, id4.minor));

    // Contiguous cursor advances as each entry is marked handled, skipping the
    // earlier deduplicated d2 entry once d3 is handled.
    let c0 = feed.mark_handled(&got[0]).unwrap();
    assert_eq!(c0.1, format!("{}-{}", id3.major, id3.minor));
    let c1 = feed.mark_handled(&got[1]).unwrap();
    assert_eq!(c1.1, format!("{}-{}", id2_new.major, id2_new.minor));
    let c2 = feed.mark_handled(&got[2]).unwrap();
    assert_eq!(c2.1, format!("{}-{}", id4.major, id4.minor));

    // Subsequent live append arrives via XREAD after id4.
    let d5 = Did("s0042.7f3a9c.b21e.n5.a1".into());
    worker.notify_did(&d5).await;
    let live = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(live.len(), 1);
    assert_eq!(live[0].did, d5);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn initial_tail_replay_zero_starts_at_pure_tail_without_replaying() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let old = Did("s0042.7f3a9c.b21e.n0.a1".into());
    let tail_id = worker.notify_did(&old).await;

    let mut cfg = config(1);
    cfg.initial_tail_replay = 0;
    let mut feed = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg)
        .notifications(pool(), instance("conn-03"))
        .await
        .unwrap();
    feed.assign(&[assignment(0, "conn-03", 1, None)]);
    assert!(feed.receive(max(10), SHORT).await.unwrap().is_empty());
    assert_eq!(
        feed.handled_cursor(0).map(|(_, c)| c),
        Some(format!("{}-{}", tail_id.major, tail_id.minor))
    );

    let fresh = Did("s0042.7f3a9c.b21e.n1.a1".into());
    worker.notify_did(&fresh).await;
    let got = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(got.len(), 1);
    assert_eq!(got[0].did, fresh);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test(start_paused = true)]
async fn xrevrange_error_retries_per_partition_without_fallback_to_zero_or_blocking_siblings() {
    let store = Arc::new(Recorder::default());
    let streams = CommandStreams::new(max(2));
    let worker = WorkerFixture { store: store.clone(), streams };
    let mut did_p0 = None;
    let mut did_p1 = None;
    for n in 0..20 {
        let candidate = Did(format!("s0042.7f3a9c.b21e.n{n}.a1"));
        match streams.partition_of(&candidate) {
            0 if did_p0.is_none() => did_p0 = Some(candidate),
            1 if did_p1.is_none() => did_p1 = Some(candidate),
            _ => {}
        }
    }
    let (did_p0, did_p1) = (did_p0.unwrap(), did_p1.unwrap());
    // Existing pre-tail entries on p0 (with K = 0 these MUST NOT be replayed if XREVRANGE fails).
    let old_p0 = worker.notify_did(&did_p0).await;
    worker.notify_did(&did_p1).await;

    let p0_key = layout().command(&pool(), 0).unwrap();
    store.fail_range.lock().unwrap().insert(p0_key.clone(), 2);

    let mut cfg = config(2);
    cfg.initial_tail_replay = 0;
    cfg.read_block = Duration::from_secs(60);
    let mut feed = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg)
        .notifications(pool(), instance("conn-03"))
        .await
        .unwrap();
    feed.assign(&[
        assignment(0, "conn-03", 1, None),
        assignment(1, "conn-03", 1, None),
    ]);

    // Healthy partition 1 seeds immediately and delivers live hints even while
    // partition 0's XREVRANGE is failing and backing off.
    assert!(feed.receive(max(10), Duration::from_millis(50)).await.unwrap().is_empty());
    let live_p1 = Did(format!("{}.live", did_p1.0));
    let mut live_p1_candidate = live_p1;
    for n in 100..200 {
        let c = Did(format!("s0042.7f3a9c.b21e.n{n}.a1"));
        if streams.partition_of(&c) == 1 {
            live_p1_candidate = c;
            break;
        }
    }
    worker.notify_did(&live_p1_candidate).await;
    let got_p1 = feed.receive(max(10), Duration::from_millis(50)).await.unwrap();
    assert_eq!(got_p1.len(), 1);
    assert_eq!(got_p1[0].did, live_p1_candidate);
    // Partition 0 has still not fallen back to 0-0.
    assert!(feed.handled_cursor(0).is_none());

    // Advance virtual time past p0's two XREVRANGE backoff retries (100ms + 200ms).
    assert!(feed.receive(max(10), Duration::from_millis(400)).await.unwrap().is_empty());
    assert_eq!(
        feed.handled_cursor(0).map(|(_, c)| c),
        Some(format!("{}-{}", old_p0.major, old_p0.minor)),
        "p0 retried XREVRANGE and seeded at tail without replaying old entry"
    );
    assert_eq!(store.count(&format!("stream.range {p0_key}")), 3);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn planned_handoff_seed_resumes_directly_with_xread_and_preserves_unhandled_entries() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let d0 = Did("s0042.7f3a9c.b21e.n0.a1".into());
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    let id0 = worker.notify_did(&d0).await;
    let _id1 = worker.notify_did(&d1).await;
    let _id2 = worker.notify_did(&d2).await;

    let mut feed_a = feed(&store, "conn-a").await;
    // Receive only 1 of the 3 fetched entries; d1 and d2 remain buffered in feed_a.
    let first = feed_a.receive(max(1), SHORT).await.unwrap();
    assert_eq!(first.len(), 1);
    assert_eq!(first[0].did, d0);
    // Before mark_handled, handled_cursor is still None.
    assert!(feed_a.handled_cursor(0).is_none());
    let (_, handoff_cursor) = feed_a.mark_handled(&first[0]).unwrap();
    assert_eq!(handoff_cursor, format!("{}-{}", id0.major, id0.minor));

    // Hand off to feed_b with the frozen handled_cursor (must not skip buffered d1, d2).
    store.clear();
    let mut feed_b = queue(&store).notifications(pool(), instance("conn-b")).await.unwrap();
    feed_b.assign(&[assignment(0, "conn-b", 2, Some(&handoff_cursor))]);
    let rest = feed_b.receive(max(10), SHORT).await.unwrap();
    let rest_dids: Vec<Did> = rest.iter().map(|d| d.did.clone()).collect();
    assert_eq!(rest_dids, vec![d1, d2]);
    assert_eq!(store.count("stream.range"), 0, "valid seed skips XREVRANGE");
    assert!(store.count("stream.read") >= 1);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn failed_or_unhandled_entry_holds_contiguous_handled_cursor() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let d0 = Did("s0042.7f3a9c.b21e.n0.a1".into());
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    let id0 = worker.notify_did(&d0).await;
    let _id1 = worker.notify_did(&d1).await;
    let id2 = worker.notify_did(&d2).await;

    let mut feed = feed(&store, "conn-03").await;
    let batch = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(batch.len(), 3);
    // Mark d0 handled -> cursor advances to id0.
    let (_, c0) = feed.mark_handled(&batch[0]).unwrap();
    assert_eq!(c0, format!("{}-{}", id0.major, id0.minor));
    // d1 fails (not marked handled), d2 succeeds -> cursor MUST stay at id0.
    let (_, c_after_d2) = feed.mark_handled(&batch[2]).unwrap();
    assert_eq!(c_after_d2, format!("{}-{}", id0.major, id0.minor));
    assert_eq!(feed.handled_cursor(0).unwrap().1, c0);
    // If d1 is later marked handled, cursor jumps contiguously to id2.
    let (_, c_final) = feed.mark_handled(&batch[1]).unwrap();
    assert_eq!(c_final, format!("{}-{}", id2.major, id2.minor));
}

#[tokio::test]
async fn same_claim_assign_preserves_cursor_and_epoch_change_resets_to_new_seed() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let d0 = Did("s0042.7f3a9c.b21e.n0.a1".into());
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let id0 = worker.notify_did(&d0).await;
    let id1 = worker.notify_did(&d1).await;

    let mut feed = queue(&store).notifications(pool(), instance("conn-03")).await.unwrap();
    let seed0 = format!("{}-{}", id0.major, id0.minor);
    feed.assign(&[assignment(0, "conn-03", 1, Some(&seed0))]);
    let got = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(got.len(), 1);
    assert_eq!(got[0].did, d1);
    feed.mark_handled(&got[0]);
    assert_eq!(
        feed.handled_cursor(0).unwrap().1,
        format!("{}-{}", id1.major, id1.minor)
    );

    // Re-assigning the exact same ShardClaim with the old seed MUST NOT rewind.
    feed.assign(&[assignment(0, "conn-03", 1, Some(&seed0))]);
    assert_eq!(
        feed.handled_cursor(0).unwrap().1,
        format!("{}-{}", id1.major, id1.minor)
    );
    assert!(feed.receive(max(10), SHORT).await.unwrap().is_empty());

    // Changing the ShardClaim epoch applies the new assignment and seed.
    feed.assign(&[assignment(0, "conn-03", 2, Some(&seed0))]);
    assert_eq!(feed.handled_cursor(0).unwrap().1, seed0);
    let replayed = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(replayed.len(), 1);
    assert_eq!(replayed[0].did, d1);
}

#[tokio::test]
async fn malformed_or_implausibly_ahead_seed_cursors_fall_back_to_tail_seed() {
    let future_major = (NOW as u64) + 24 * 60 * 60 * 1_000;
    let future_cursor = format!("{future_major}-0");
    let invalid_cursors = [
        "",
        "not-a-cursor",
        "1",
        "0-0",
        "01-0",
        "1-00",
        "+1-0",
        "1-2-3",
        "18446744073709551615-0",
        "1-18446744073709551615",
        &future_cursor,
    ];
    for bad in invalid_cursors {
        let store = Arc::new(Recorder::default());
        let worker = WorkerFixture::new(&store);
        worker.notify().await;
        let mut feed = queue(&store).notifications(pool(), instance("conn-03")).await.unwrap();
        feed.assign(&[assignment(0, "conn-03", 1, Some(bad))]);
        let got = feed.receive(max(10), SHORT).await.unwrap();
        assert_eq!(got.len(), 1, "bad seed {bad:?} should fall back to XREVRANGE");
        assert_eq!(got[0].did, did());
        assert_eq!(store.count("stream.range"), 1, "bad seed {bad:?} must seed via range");
    }
}

#[tokio::test(start_paused = true)]
async fn revoking_partition_or_dropping_feed_aborts_in_flight_xread_immediately() {
    let store = Arc::new(Recorder::default());
    store.simulate_idle.store(true, Ordering::SeqCst);
    let mut cfg = config(1);
    cfg.read_block = Duration::from_secs(120);
    let mut feed = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg.clone())
        .notifications(pool(), instance("conn-a"))
        .await
        .unwrap();
    feed.assign(&[assignment(0, "conn-a", 1, Some("1-0"))]);
    // Start the long blocking XREAD and return on receive_timeout while keeping it alive.
    assert!(feed.receive(max(1), Duration::from_secs(1)).await.unwrap().is_empty());
    assert_eq!(store.reads_in_flight.load(Ordering::SeqCst), 1);
    assert_eq!(store.reads_aborted.load(Ordering::SeqCst), 0);

    // Revoke WITHOUT calling receive() again: the spawned task aborts immediately!
    feed.assign(&[]);
    for _ in 0..4 {
        tokio::task::yield_now().await;
    }
    assert_eq!(store.reads_in_flight.load(Ordering::SeqCst), 0);
    assert_eq!(store.reads_aborted.load(Ordering::SeqCst), 1);

    // Re-assign, start blocking XREAD again, then drop the feed: aborts immediately!
    feed.assign(&[assignment(0, "conn-a", 2, Some("1-0"))]);
    assert!(feed.receive(max(1), Duration::from_secs(1)).await.unwrap().is_empty());
    assert_eq!(store.reads_in_flight.load(Ordering::SeqCst), 1);
    drop(feed);
    for _ in 0..4 {
        tokio::task::yield_now().await;
    }
    assert_eq!(store.reads_in_flight.load(Ordering::SeqCst), 0);
    assert_eq!(store.reads_aborted.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn retry_wait_is_local_and_a_revoked_partition_does_not_reissue() {
    let store = Arc::new(Recorder::default());
    let mut board = config(2);
    board.read_block = Duration::from_secs(120);
    let mut reader = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), board)
        .notifications(pool(), instance("conn-a"))
        .await
        .unwrap();
    reader.assign(&[
        assignment(0, "conn-a", 1, Some("1-0")),
        assignment(1, "conn-a", 1, Some("1-0")),
    ]);
    store.early_empty.store(true, Ordering::SeqCst);
    for (ms, count) in [(90, 2), (195, 3), (20, 4)] {
        assert!(reader.receive(max(1), Duration::from_millis(ms)).await.unwrap().is_empty());
        assert_eq!(store.count("stream.read"), count);
    }
    reader.assign(&[assignment(1, "conn-a", 1, Some("1-0"))]);
    assert!(reader.receive(max(1), Duration::from_secs(1)).await.unwrap().is_empty());
    assert_eq!(store.count("stream.read"), 4);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test(start_paused = true)]
async fn idle_partition_read_count_over_thirty_virtual_minutes() {
    for (seconds, expected) in [(1, 1800), (120, 15)] {
        let store = Arc::new(Recorder::default());
        store.simulate_idle.store(true, Ordering::SeqCst);
        let mut board = config(1);
        board.read_block = Duration::from_secs(seconds);
        let mut reader = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), board)
            .notifications(pool(), instance("conn-a"))
            .await
            .unwrap();
        reader.assign(&[assignment(0, "conn-a", 1, Some("1-0"))]);
        for _ in 0..1800 {
            assert!(reader.receive(max(1), Duration::from_secs(1)).await.unwrap().is_empty());
        }
        assert_eq!(store.count("stream.read"), expected);
        assert_no_consumer_group_ops(&store);
    }
}

#[tokio::test]
async fn a_started_read_is_kept_across_receive_calls() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let mut feed = feed(&store, "conn-03").await;
    // Complete initial empty seed first.
    assert!(feed.receive(max(10), Duration::from_millis(2)).await.unwrap().is_empty());
    store.clear();
    // Three short receives keep the single blocking XREAD alive.
    for _ in 0..3 {
        assert!(feed.receive(max(10), Duration::from_millis(2)).await.unwrap().is_empty());
    }
    assert!(store.count("stream.read") <= 1, "{:?}", store.calls());
    worker.notify().await;
    let got = feed.receive(max(10), Duration::from_millis(300)).await.unwrap();
    assert_eq!(got.len(), 1);
    assert_eq!(got[0].did, did());
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn receive_honours_max_and_keeps_the_rest() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    for n in 0..5 {
        worker.notify_did(&Did(format!("s0042.7f3a9c.b21e.n{n}.a1"))).await;
    }
    let mut feed = feed(&store, "conn-03").await;
    let first = feed.receive(max(2), SHORT).await.unwrap();
    assert_eq!(first.len(), 2);
    let rest = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(rest.len(), 3);
    let order: Vec<_> = first.iter().chain(&rest).map(|d| d.did.0.clone()).collect();
    assert_eq!(order[0], "s0042.7f3a9c.b21e.n0.a1");
    assert_eq!(order[4], "s0042.7f3a9c.b21e.n4.a1");
}

#[tokio::test]
async fn every_partition_is_read_on_its_own_stream() {
    let store = Arc::new(Recorder::default());
    let streams = CommandStreams::new(max(4));
    let worker = WorkerFixture { store: store.clone(), streams };
    let q = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), config(4));
    let mut feed = q.notifications(pool(), instance("conn-03")).await.unwrap();
    assign_all(feed.as_mut(), 4, "conn-03");
    let dids: Vec<Did> = (0..12).map(|n| Did(format!("s0042.7f3a9c.b21e.n{n}.a1"))).collect();
    for did in &dids {
        worker.notify_did(did).await;
    }
    let mut got = Vec::new();
    while got.len() < dids.len() {
        let batch = feed.receive(max(20), Duration::from_millis(300)).await.unwrap();
        assert!(!batch.is_empty(), "missing hints: {} of {}", got.len(), dids.len());
        got.extend(batch);
    }
    let mut partitions = BTreeSet::new();
    for delivery in &got {
        let partition: u32 = delivery.opaque[1..].split(':').next().unwrap().parse().unwrap();
        assert_eq!(partition, streams.partition_of(&delivery.did));
        partitions.insert(partition);
        assert!(feed.mark_handled(delivery).is_some());
    }
    assert!(partitions.len() > 1, "the fixture should spread over partitions");
    let mut seen: Vec<_> = got.iter().map(|d| d.did.0.clone()).collect();
    seen.sort();
    let mut want: Vec<_> = dids.iter().map(|d| d.0.clone()).collect();
    want.sort();
    assert_eq!(seen, want);
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn malformed_entries_are_skipped_and_advance_handled_cursor() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let key = layout().command(&pool(), 0).unwrap();
    let mut junk = BTreeMap::new();
    junk.insert("other".to_owned(), b"x".to_vec());
    let _m1 = store.model.append(&key, AppendId::Auto, &junk).await.unwrap();
    let mut empty = BTreeMap::new();
    empty.insert("did".to_owned(), Vec::new());
    let _m2 = store.model.append(&key, AppendId::Auto, &empty).await.unwrap();
    let mut invalid = encode_notification(&did(), &dispatch_spec(&did()).hop, "create").unwrap();
    invalid.insert("origin".into(), b"unknown".to_vec());
    let _m3 = store.model.append(&key, AppendId::Auto, &invalid).await.unwrap();
    invalid.insert("origin".into(), b"create".to_vec());
    invalid.insert("hop".into(), vec![b'x'; 193]);
    let m4 = store.model.append(&key, AppendId::Auto, &invalid).await.unwrap();
    let valid_id = worker.notify().await;
    // Trailing malformed entry after the valid entry.
    let trailing_bad = store.model.append(&key, AppendId::Auto, &junk).await.unwrap();

    let mut feed = feed(&store, "conn-03").await;
    let got = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(got.iter().map(|d| d.did.clone()).collect::<Vec<_>>(), vec![did()]);
    // Leading malformed entries already advanced handled_cursor to m4, stopping before valid_id.
    assert_eq!(
        feed.handled_cursor(0).unwrap().1,
        format!("{}-{}", m4.major, m4.minor)
    );
    // Marking the valid entry handled advances contiguously through trailing_bad.
    let (_, after) = feed.mark_handled(&got[0]).unwrap();
    assert!(valid_id < trailing_bad);
    assert_eq!(after, format!("{}-{}", trailing_bad.major, trailing_bad.minor));
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn bad_instance_is_rejected_and_feed_reads_only_assigned_partitions() {
    let store = Arc::new(Recorder::default());
    let bad = Instance { node: "conn:03".into(), incarnation: "1".into() };
    assert!(matches!(
        queue(&store).notifications(pool(), bad).await.map(|_| ()),
        Err(StoreError::Invalid { .. })
    ));

    let streams = CommandStreams::new(max(2));
    let worker = WorkerFixture { store: store.clone(), streams };
    let dids: Vec<Did> = (0..6).map(|n| Did(format!("s0042.7f3a9c.b21e.n{n}.a1"))).collect();
    for did in &dids {
        worker.notify_did(did).await;
    }
    let q = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), config(2));
    let mut feed = q.notifications(pool(), instance("conn-03")).await.unwrap();
    assert!(feed.receive(max(10), SHORT).await.unwrap().is_empty());
    feed.assign(&[assignment(1, "conn-03", 1, None)]);
    let mut got = Vec::new();
    for _ in 0..10 {
        got.extend(feed.receive(max(10), SHORT).await.unwrap());
    }
    let expected: Vec<&Did> = dids.iter().filter(|did| streams.partition_of(did) == 1).collect();
    assert!(!expected.is_empty());
    assert_eq!(got.len(), expected.len());
    assert!(got.iter().all(|delivery| streams.partition_of(&delivery.did) == 1));
    assert_no_consumer_group_ops(&store);
}

#[tokio::test]
async fn explicit_stream_id_ordering_is_respected_in_cursor_comparison() {
    let store = Arc::new(Recorder::default());
    let key = layout().command(&pool(), 0).unwrap();
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    let id1 = StreamId { major: NOW as u64 - 10, minor: 0 };
    let id2 = StreamId { major: NOW as u64 - 5, minor: 0 };
    store
        .model
        .append(&key, AppendId::Explicit(id1), &encode_notification(&d1, &dispatch_spec(&d1).hop, "create").unwrap())
        .await
        .unwrap();
    store
        .model
        .append(&key, AppendId::Explicit(id2), &encode_notification(&d2, &dispatch_spec(&d2).hop, "create").unwrap())
        .await
        .unwrap();

    let mut feed = queue(&store).notifications(pool(), instance("conn-03")).await.unwrap();
    let seed = format!("{}-{}", id1.major, id1.minor);
    feed.assign(&[assignment(0, "conn-03", 1, Some(&seed))]);
    let got = feed.receive(max(10), SHORT).await.unwrap();
    assert_eq!(got.len(), 1);
    assert_eq!(got[0].did, d2);
}

#[tokio::test]
async fn large_read_batch_4096_and_4097_advance_handled_cursor_without_reread() {
    for count in [4_096u32, 4_097u32] {
        let store = Arc::new(Recorder::default());
        let worker = WorkerFixture::new(&store);
        let key = layout().command(&pool(), 0).unwrap();

        // Seed entry so the feed transitions to steady-state `XREAD`.
        let init_did = Did(format!("s0042.7f3a9c.b21e.init{count}.a1"));
        let id0 = worker.notify_did(&init_did).await;
        let mut cfg = config(1);
        cfg.read_batch = max(count);
        cfg.initial_tail_replay = 64;
        let q = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg.clone());
        let mut feed_a = q.notifications(pool(), instance("conn-03")).await.unwrap();
        feed_a.assign(&[assignment(0, "conn-03", 1, None)]);
        let initial = feed_a.receive(max(10), SHORT).await.unwrap();
        assert_eq!(initial.len(), 1);
        let (_, cur0) = feed_a.mark_handled(&initial[0]).unwrap();
        assert_eq!(cur0, format!("{}-{}", id0.major, id0.minor));

        // Append `count` entries in one backlog and read them through live `XREAD`.
        let mut last_id = id0;
        let hop = dispatch_spec(&did()).hop;
        for i in 1..=count {
            let d = Did(format!("s0042.7f3a9c.b21e.rb{count}n{i}.a1"));
            let fields = encode_notification(&d, &hop, "create").unwrap();
            last_id = store.model.append(&key, AppendId::Auto, &fields).await.unwrap();
        }
        let mut handled = 0u32;
        while handled < count {
            let batch = feed_a.receive(max(count), Duration::from_millis(500)).await.unwrap();
            assert!(!batch.is_empty(), "count={count}: stalled at handled={handled}");
            for delivery in &batch {
                assert!(feed_a.mark_handled(delivery).is_some());
                handled += 1;
            }
        }
        let expected_cursor = format!("{}-{}", last_id.major, last_id.minor);
        let actual_cursor = feed_a.handled_cursor(0).map(|(_, c)| c);
        assert_eq!(
            actual_cursor.as_deref(),
            Some(expected_cursor.as_str()),
            "count={count}: handled_cursor must advance to the last contiguous entry"
        );

        // Hand off to successor with the cursor and verify zero prefix re-read.
        store.clear();
        let mut feed_b = q.notifications(pool(), instance("conn-07")).await.unwrap();
        feed_b.assign(&[assignment(0, "conn-07", 2, actual_cursor.as_deref())]);
        let fresh_did = Did(format!("s0042.7f3a9c.b21e.fresh{count}.a1"));
        let fresh_id = worker.notify_did(&fresh_did).await;
        let got_b = feed_b.receive(max(10), SHORT).await.unwrap();
        assert_eq!(
            got_b.iter().map(|d| d.did.clone()).collect::<Vec<_>>(),
            vec![fresh_did],
            "count={count}: successor must not re-read already-handled prefix"
        );
        assert_eq!(
            got_b[0].opaque,
            format!("p0:{}-{}", fresh_id.major, fresh_id.minor)
        );
        assert_eq!(store.count("stream.range"), 0, "count={count}: seeded handoff must skip XREVRANGE");
        assert_no_consumer_group_ops(&store);
    }
}

#[tokio::test]
async fn large_initial_tail_replay_4096_and_4097_advance_handled_cursor_without_reread() {
    for count in [4_096u32, 4_097u32] {
        let store = Arc::new(Recorder::default());
        let worker = WorkerFixture::new(&store);
        let key = layout().command(&pool(), 0).unwrap();
        let hop = dispatch_spec(&did()).hop;
        let mut last_id = StreamId { major: 1, minor: 0 };
        for i in 1..=count {
            let d = Did(format!("s0042.7f3a9c.b21e.tr{count}n{i}.a1"));
            let fields = encode_notification(&d, &hop, "create").unwrap();
            last_id = store.model.append(&key, AppendId::Auto, &fields).await.unwrap();
        }

        let mut cfg = config(1);
        cfg.read_batch = max(count);
        cfg.initial_tail_replay = count;
        let q = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg);
        let mut feed_a = q.notifications(pool(), instance("conn-03")).await.unwrap();
        feed_a.assign(&[assignment(0, "conn-03", 1, None)]);
        let mut handled = 0u32;
        while handled < count {
            let batch = feed_a.receive(max(count), Duration::from_millis(500)).await.unwrap();
            assert!(!batch.is_empty(), "count={count}: tail replay stalled at handled={handled}");
            for delivery in &batch {
                assert!(feed_a.mark_handled(delivery).is_some());
                handled += 1;
            }
        }
        let expected_cursor = format!("{}-{}", last_id.major, last_id.minor);
        let actual_cursor = feed_a.handled_cursor(0).map(|(_, c)| c);
        assert_eq!(
            actual_cursor.as_deref(),
            Some(expected_cursor.as_str()),
            "count={count}: initial_tail_replay handled_cursor must advance to last entry"
        );

        // Hand off to successor with the cursor and verify zero prefix re-read.
        store.clear();
        let mut feed_b = q.notifications(pool(), instance("conn-07")).await.unwrap();
        feed_b.assign(&[assignment(0, "conn-07", 2, actual_cursor.as_deref())]);
        let fresh_did = Did(format!("s0042.7f3a9c.b21e.trfresh{count}.a1"));
        let fresh_id = worker.notify_did(&fresh_did).await;
        let got_b = feed_b.receive(max(10), SHORT).await.unwrap();
        assert_eq!(
            got_b.iter().map(|d| d.did.clone()).collect::<Vec<_>>(),
            vec![fresh_did],
            "count={count}: successor must not re-read already-handled tail prefix"
        );
        assert_eq!(
            got_b[0].opaque,
            format!("p0:{}-{}", fresh_id.major, fresh_id.minor)
        );
        assert_eq!(store.count("stream.range"), 0, "count={count}: seeded handoff must skip XREVRANGE");
        assert_no_consumer_group_ops(&store);
    }
}

#[tokio::test]
async fn real_unhandled_gap_freezes_handled_cursor_with_bounded_memory() {
    let store = Arc::new(Recorder::default());
    let key = layout().command(&pool(), 0).unwrap();
    let hop = dispatch_spec(&did()).hop;
    let total = 4_200u32;
    for i in 0..total {
        let d = Did(format!("s0042.7f3a9c.b21e.gap{i}.a1"));
        let fields = encode_notification(&d, &hop, "create").unwrap();
        store.model.append(&key, AppendId::Auto, &fields).await.unwrap();
    }

    let mut cfg = config(1);
    cfg.read_batch = max(512);
    cfg.initial_tail_replay = total;
    let q = queue_with(&store, Arc::new(FixedLiveness(Liveness::Unknown)), cfg);
    let mut feed = q.notifications(pool(), instance("conn-03")).await.unwrap();
    feed.assign(&[assignment(0, "conn-03", 1, None)]);

    let mut received = 0u32;
    while received < total {
        let batch = feed.receive(max(512), Duration::from_millis(500)).await.unwrap();
        assert!(!batch.is_empty(), "gap test stalled at received={received}");
        for delivery in &batch {
            // Leave entry #0 permanently unhandled to create a real gap.
            if received > 0 {
                assert!(feed.mark_handled(delivery).is_none());
            }
            received += 1;
        }
    }
    assert_eq!(
        feed.handled_cursor(0),
        None,
        "handled_cursor must stay frozen before the real unhandled gap"
    );
    assert_no_consumer_group_ops(&store);
}

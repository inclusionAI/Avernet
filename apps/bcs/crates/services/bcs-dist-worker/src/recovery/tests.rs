#![allow(clippy::unwrap_used, reason = "deterministic recovery fixtures")]
#[path = "../../tests/support/mod.rs"]
mod support;
use super::*;
use std::{
    sync::{Arc, atomic::Ordering},
    time::Duration,
};
use support::{World, sid, warm};

#[tokio::test(start_paused = true)]
async fn busy_scan_cannot_block_hot_turn_and_duplicate_hint_cannot_delay_retry() {
    let w = World::new();
    let r = w.worker("wake").await;
    warm(std::slice::from_ref(&r)).await;
    w.pending(&sid()).await;
    let scanning = r.tick_guard.lock().await;
    assert!(
        !timeout(
            Duration::from_millis(1),
            r.acquire_woken(ShardId(42), &sid())
        )
        .await
        .unwrap()
        .unwrap()
    );
    let scheduled = r.state().unwrap().retries[&sid()].1;
    tokio::time::advance(Duration::from_millis(100)).await;
    assert!(!r.acquire_woken(ShardId(42), &sid()).await.unwrap());
    assert_eq!(r.state().unwrap().retries[&sid()].1, scheduled);
    assert!(w.data.probes.lock().unwrap().is_empty());
    drop(scanning);
    tokio::time::sleep_until(scheduled).await;
    // A pending retry must independently recheck the hint (no page required).
    r.resolve_acquisitions().await.unwrap();
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
}

#[tokio::test(start_paused = true)]
async fn eviction_requires_confirmed_cold_work_in_current_shard() {
    let w = World::new();
    let r = w.worker_with_capacity("wake", 1).await;
    w.pending(&sid()).await;
    warm(std::slice::from_ref(&r)).await;
    let cold = Sid("s0042.zz".into());
    w.pending(&cold).await;
    w.data.empty.lock().unwrap().insert(cold.clone());
    let shard = ShardId(42);
    assert!(!r.acquire_woken(shard, &cold).await.unwrap());
    w.data.empty.lock().unwrap().remove(&cold);
    w.data.unknown_probe.store(true, Ordering::SeqCst);
    assert!(!r.acquire_woken(shard, &cold).await.unwrap());
    assert!(r.state().unwrap().retries.contains_key(&cold));
    w.data.unknown_probe.store(false, Ordering::SeqCst);
    tokio::time::advance(r.config.check_interval).await;
    assert!(!r.acquire_woken(ShardId(7), &cold).await.unwrap());
    assert!(!r.acquire_woken(shard, &sid()).await.unwrap());
    assert!(r.acquire_woken(shard, &cold).await.unwrap());
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
    // Once a slot is free the return value is false, not an eviction request.
    let owner = r.acquired_sessions().unwrap().pop().unwrap().ownership;
    r.recovery_completed(&owner).await.unwrap();
    r.release_session(&owner).await.unwrap();
    let (one, two) = tokio::join!(r.acquire_woken(shard, &cold), r.acquire_woken(shard, &cold));
    assert!(!one.unwrap() && !two.unwrap());
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid(), cold]);
}

#[tokio::test(start_paused = true)]
async fn future_deadline_schedules_one_named_wake_from_the_committed_position() {
    let w = World::new();
    w.data.sid_wakes.store(true, Ordering::SeqCst);
    let r = w.worker("timer").await;
    let claim = w.claim("timer").await;
    warm(std::slice::from_ref(&r)).await;
    let start = Instant::now();
    r.install_recovery_clock(Arc::new(move || {
        TimestampMillis(start.elapsed().as_millis() as i64)
    }))
    .unwrap();
    w.pending(&sid()).await;
    w.data.empty.lock().unwrap().insert(sid());
    let position = InboxPos {
        sid: sid(),
        token: ReplayToken {
            backend: BackendId("fixture".into()),
            generation: LogGeneration("1".into()),
            value: "42".into(),
        },
    };
    let mut checkpoint = Checkpoint::empty();
    checkpoint.consumed = Some(position.clone());
    checkpoint.deadlines.push(Deadline {
        at: TimestampMillis(120),
        id: DeadlineId("deadline".into()),
        kind: DeadlineKind::Task {
            tid: Tid("t".into()),
        },
    });
    let AcquireOutcome::Acquired(seed) = w.store.acquire(&sid(), &claim, checkpoint).await.unwrap()
    else {
        panic!("seed")
    };
    w.store.release_local(&seed.ownership).await.unwrap();
    assert!(!r.acquire_woken(claim.shard, &sid()).await.unwrap());
    assert_eq!(
        *w.data.probes.lock().unwrap(),
        vec![(sid(), Some(position))]
    );
    assert!(w.sessions.acquire_calls.lock().unwrap().is_empty());
    let (stop, rx) = tokio::sync::watch::channel(false);
    let timer = tokio::spawn({
        let r = r.clone();
        async move { r.run_cold_timers(rx).await }
    });
    tokio::task::yield_now().await;
    tokio::time::advance(Duration::from_millis(119)).await;
    assert!(r.take_signals(4).unwrap().is_empty());
    tokio::time::advance(Duration::from_millis(1)).await;
    tokio::task::yield_now().await;
    assert_eq!(r.take_signals(4).unwrap(), vec![(claim.shard, sid())]);
    assert!(!r.acquire_woken(claim.shard, &sid()).await.unwrap());
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
    assert_eq!(
        w.data.probes.lock().unwrap().len(),
        1,
        "due obligation needs no Inbox probe"
    );
    stop.send(true).unwrap();
    timer.await.unwrap().unwrap();
}

#[tokio::test(start_paused = true)]
async fn release_retries_feed_publication_without_an_inbox_page() {
    let w = World::new();
    let r = w.worker("publisher").await;
    let claim = w.claim("publisher").await;
    warm(std::slice::from_ref(&r)).await;
    let sid = sid();
    w.pending(&sid).await;
    w.data.pending.lock().unwrap().clear();
    w.data.empty.lock().unwrap().insert(sid.clone());

    let mut checkpoint = Checkpoint::empty();
    checkpoint.feed_publications.push(FeedPublication {
        schema_version: 1,
        sid: sid.clone(),
        tid: Tid("round".into()),
        scope: TaskScope {
            tenant: TenantId("t".into()),
            principal: PrincipalId("p".into()),
        },
        group: GroupId("g".into()),
        generation: std::num::NonZeroU64::MIN,
        commit_id: CommitId("commit".into()),
        commit_digest: Digest("commit-digest".into()),
        consumed: None,
        effect: EffectId {
            sid: sid.clone(),
            commit: CommitSeq(1),
            index: NonZeroU32::MIN,
        },
        content_digest: Digest("effect-digest".into()),
        kind: EffectKind::AppendEvents {
            previous: None,
            events: vec![],
        },
    });
    let AcquireOutcome::Acquired(seed) = w.store.acquire(&sid, &claim, checkpoint).await.unwrap()
    else {
        panic!("seed")
    };
    w.store.release_local(&seed.ownership).await.unwrap();

    assert!(!r.acquire_woken(claim.shard, &sid).await.unwrap());
    r.recovery_completed(&seed.ownership).await.unwrap();
    r.release_session(&seed.ownership).await.unwrap();
    r.resolve_acquisitions().await.unwrap();
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid.clone()]);

    tokio::time::advance(r.config.check_interval).await;
    r.resolve_acquisitions().await.unwrap();
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid.clone(), sid]);
    assert!(r.state().unwrap().publication_retries.is_empty());
    assert!(w.data.probes.lock().unwrap().is_empty());
}

#[tokio::test(start_paused = true)]
async fn settled_consumed_only_head_is_quiet_but_a_different_head_still_owes_ack() {
    use bcs_dist_store::layout::KeyLayout;
    use bcs_store_api::document::DocumentStorePlugin;
    let w = World::new();
    let r = w.worker_with_capacity("repair", 1).await;
    w.pending(&sid()).await;
    warm(std::slice::from_ref(&r)).await;
    let mut envelope = r.acquired_sessions().unwrap().pop().unwrap().envelope;
    let cold = Sid("s0042.other".into());
    w.pending(&cold).await;
    w.data.empty.lock().unwrap().insert(cold.clone());
    let pos = InboxPos {
        sid: cold.clone(),
        token: ReplayToken {
            backend: BackendId("fixture".into()),
            generation: LogGeneration("1".into()),
            value: "42".into(),
        },
    };
    let head = SettledHead {
        source_commit: CommitSeq(1),
        commit_id: CommitId("committed".into()),
        content_digest: Digest("digest".into()),
    };
    envelope.checkpoint.commit_seq = head.source_commit;
    envelope.checkpoint.consumed = Some(pos.clone());
    envelope.checkpoint.outbox = Some(CommittedBatch {
        commit_id: head.commit_id.clone(),
        source_commit: head.source_commit,
        content_digest: head.content_digest.clone(),
        effects: vec![],
        created_at: None,
    });
    let key = KeyLayout::new("test", "runtime")
        .unwrap()
        .ckpt(&cold)
        .unwrap();
    w.model
        .create_document(&key, &serde_json::to_value(envelope).unwrap())
        .await
        .unwrap();
    *w.scheduling.settled.lock().unwrap() = Some(head.clone());
    w.data.probes.lock().unwrap().clear();
    assert!(!r.acquire_woken(ShardId(42), &cold).await.unwrap());
    assert_eq!(
        *w.data.probes.lock().unwrap(),
        vec![(cold.clone(), Some(pos))]
    );
    *w.scheduling.settled.lock().unwrap() = Some(SettledHead {
        commit_id: CommitId("not-this-batch".into()),
        ..head
    });
    assert!(r.acquire_woken(ShardId(42), &cold).await.unwrap());
    assert_eq!(w.data.probes.lock().unwrap().len(), 1);
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
}

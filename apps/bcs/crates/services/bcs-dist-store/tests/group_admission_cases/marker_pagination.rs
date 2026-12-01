//! A stalled strict marker must not pin the Worker's shard cursor.
use super::*;

async fn stalled_prefix() -> (Rig, Gateway, String) {
    let rig = Rig::new().await;
    let gateway = rig.gateway();
    let mut slow_spec = spec(GROUP);
    slow_spec.sid = Sid("s0042.0".into());
    let key = rig.layout.spec(&slow_spec.sid).unwrap();
    rig.store.create_document(&key, &serde_json::to_value(&slow_spec).unwrap()).await.unwrap();
    for (rid, sid) in [("slow", slow_spec.sid), ("later", Sid(SID.into()))] {
        let mut r = round(rid, 1);
        r.input.key.tid = Tid(format!("{}.{}.g1", sid.0, rid));
        r.input.key.sid = sid.clone();
        let pause = rig.store.pause_after("document.replace", &rig.layout.ckpt(&sid).unwrap(), 1);
        let rounds = gateway.rounds.clone();
        let admission = tokio::spawn(async move { rounds.admit(&r).await });
        tokio::time::timeout(Duration::from_secs(5), pause.reached()).await.unwrap();
        admission.abort();
        assert!(admission.await.unwrap_err().is_cancelled());
        pause.resume();
    }
    let entries = rig.store.range(&rig.layout.active(rig.claim.shard), &ZSetRange {
        min: std::ops::Bound::Unbounded, max: std::ops::Bound::Unbounded,
        after: None, limit: NonZeroU32::new(8).unwrap(),
    }).await.unwrap();
    assert_eq!(entries.len(), 2);
    let stalled = entries[0].member.clone();
    assert!(stalled.contains("s0042.0"));
    (rig, gateway, stalled)
}

async fn page(gateway: &Gateway, after: Option<PageToken>) -> Result<Page<Sid>, StoreError> {
    gateway.producer.enumerate_pending(ShardId(42), PageRequest {
        after, limit: NonZeroU32::MIN,
    }).await
}

async fn assert_progress(rig: &Rig, gateway: &Gateway, stalled: &str) {
    let checkpoint = rig.layout.ckpt(&Sid("s0042.0".into())).unwrap();
    let reads_before = rig.store.calls().iter()
        .filter(|call| **call == format!("document.read {checkpoint}")).count();
    let pause = rig.store.pause_after("document.read", &checkpoint, 1);
    let skipped = tokio::time::timeout(Duration::from_millis(50), page(gateway, None))
        .await.expect("a canceled marker must yield a cursor even after its backoff expired")
        .unwrap();
    assert!(skipped.items.is_empty());
    assert!(skipped.next.is_some(), "use the skipped marker as the continuation");
    assert_eq!(rig.store.calls().iter()
        .filter(|call| **call == format!("document.read {checkpoint}")).count(), reads_before,
        "skip must not issue another stalled read");
    let repaired = tokio::time::timeout(Duration::from_millis(500), page(gateway, skipped.next))
        .await.unwrap().unwrap();
    assert_eq!(repaired.items, [Sid(SID.into())]);
    assert_eq!(rig.inbox_entries(gateway).await, 1);
    let remaining = rig.store.range(&rig.layout.active(rig.claim.shard), &ZSetRange {
        min: std::ops::Bound::Unbounded,
        max: std::ops::Bound::Unbounded,
        after: None,
        limit: NonZeroU32::new(8).unwrap(),
    }).await.unwrap();
    assert!(remaining.iter().any(|entry| entry.member == stalled),
        "skipping is not durable acknowledgement or marker removal");
    pause.resume();
    // A later scan must retry the failed identity, not permanently forget it.
    tokio::time::sleep(Duration::from_millis(1100)).await;
    for _ in 0..2 {
        let first = page(gateway, None).await.unwrap();
        assert_eq!(first.items, [Sid(SID.into())]);
        let repaired = page(gateway, first.next).await.unwrap();
        if repaired.items == [Sid("s0042.0".into())] {
            let mut feed = gateway.producer.open(rig.claim.shard).await.unwrap();
            feed.watch(Sid("s0042.0".into()), None).await.unwrap();
            let batch = feed.next(ReadLimits {
                max_sessions: NonZeroU32::MIN, max_entries: NonZeroU32::new(8).unwrap(),
                max_bytes: NonZeroU32::new(1024 * 1024).unwrap(),
            }, Duration::ZERO).await.unwrap();
            assert_eq!(batch.sessions.iter().map(|s| s.entries.len()).sum::<usize>(), 1);
            return;
        }
        assert!(repaired.items.is_empty());
    }
    panic!("original licensed marker was never repaired");
}

#[tokio::test]
async fn stalled_marker_returns_failure_inside_the_standard_worker_page_timeout() {
    let (rig, gateway, stalled) = stalled_prefix().await;
    let checkpoint = rig.layout.ckpt(&Sid("s0042.0".into())).unwrap();
    let pause = rig.store.pause_after("document.read", &checkpoint, 1);
    let result = tokio::time::timeout(Duration::from_millis(500), page(&gateway, None)).await;
    assert!(result.is_ok(), "marker repair must finish before the outer Worker timeout");
    assert!(matches!(result.unwrap(), Err(StoreError::OutcomeUnknown { operation_id }) if operation_id == "strict_marker_repair"),
        "the page-relative repair budget must expire before the individual store read");
    pause.resume();
    assert_progress(&rig, &gateway, &stalled).await;
}

#[tokio::test]
async fn short_worker_timeout_still_advances_past_the_stalled_marker() {
    let (rig, gateway, stalled) = stalled_prefix().await;
    let checkpoint = rig.layout.ckpt(&Sid("s0042.0".into())).unwrap();
    let pause = rig.store.pause_after("document.read", &checkpoint, 1);
    assert!(tokio::time::timeout(Duration::from_millis(20), page(&gateway, None)).await.is_err());
    pause.resume();
    // Real scanner scheduling may revisit after the nominal retry delay.
    tokio::time::sleep(Duration::from_millis(1100)).await;
    assert_progress(&rig, &gateway, &stalled).await;
}

#[tokio::test]
async fn caller_cancellation_still_advances_past_the_stalled_marker() {
    let (rig, gateway, stalled) = stalled_prefix().await;
    let checkpoint = rig.layout.ckpt(&Sid("s0042.0".into())).unwrap();
    let pause = rig.store.pause_after("document.read", &checkpoint, 1);
    let visit = tokio::spawn({
        let producer = gateway.producer.clone();
        async move {
            producer.enumerate_pending(ShardId(42), PageRequest {
                after: None, limit: NonZeroU32::MIN,
            }).await
        }
    });
    pause.reached().await;
    visit.abort();
    assert!(visit.await.unwrap_err().is_cancelled());
    pause.resume();
    tokio::time::sleep(Duration::from_millis(1100)).await;
    assert_progress(&rig, &gateway, &stalled).await;
}

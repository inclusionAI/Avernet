use super::*;

#[tokio::test]
async fn create_records_dispatch_then_schedule_and_notifies_from_memory() {
    let f = Fixture::new().await;
    let spec = spec();
    let source = f
        .base
        .commit(1, vec![EffectKind::CreateDispatch { spec: spec.clone() }])
        .await
        .remove(0);
    f.base.storage.clear();
    let request = CreateCommittedDispatch {
        source,
        spec: spec.clone(),
    };
    assert_eq!(
        f.board.create(request.clone()).await.unwrap(),
        IdempotentWrite::Applied
    );
    f.board.notify(&spec.pool, &spec.did).await.unwrap();
    let calls = f.base.storage.calls();
    let operations: Vec<_> = calls
        .iter()
        .filter(|call| !call.contains(":ckpt:") && !call.starts_with("stream.trim "))
        .map(|call| call.split_whitespace().next().unwrap())
        .collect();
    assert_eq!(
        operations,
        ["json.mutate", "zset.add", "stream.append"],
        "{calls:?}"
    );
    f.base.commit(2, vec![]).await;
    assert_eq!(
        f.reopen().create(request.clone()).await.unwrap(),
        IdempotentWrite::AlreadyApplied
    );
    let mut changed = request;
    changed.spec.pool.0.push('x');
    assert_eq!(
        f.reopen().create(changed).await.unwrap(),
        IdempotentWrite::ContentConflict
    );
    assert_eq!(
        f.reopen()
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items,
        vec![spec.did]
    );
    assert!(
        f.base
            .storage
            .calls()
            .iter()
            .all(|op| !op.contains(":dispatch-journal"))
    );
}

#[tokio::test]
async fn worker_replay_repairs_each_creation_gap_and_lost_command() {
    for (nth, lost_reply) in [(1, false), (1, true), (2, true), (2, false)] {
        let f = Fixture::new().await;
        let spec = spec();
        let source = f
            .base
            .commit(1, vec![EffectKind::CreateDispatch { spec: spec.clone() }])
            .await
            .remove(0);
        let request = CreateCommittedDispatch {
            source,
            spec: spec.clone(),
        };
        if lost_reply {
            f.base.storage.lose_write(nth);
        } else {
            f.base.storage.fail_write(nth);
        }
        assert!(matches!(
            f.reopen().create(request.clone()).await,
            Err(StoreError::OutcomeUnknown { .. })
        ));
        let board = f.reopen();
        assert_eq!(
            board.create(request).await.unwrap(),
            if nth == 1 && !lost_reply {
                IdempotentWrite::Applied
            } else {
                IdempotentWrite::AlreadyApplied
            }
        );
        f.base.storage.fail_write(1);
        assert!(board.notify(&spec.pool, &spec.did).await.is_err());
        assert_eq!(
            f.reopen()
                .scan_due(ShardId(42), TimestampMillis(1), page())
                .await
                .unwrap()
                .items,
            vec![spec.did]
        );
        assert!(
            f.base
                .storage
                .calls()
                .iter()
                .all(|op| !op.contains(":dispatch-journal"))
        );
    }
}

#[tokio::test]
async fn replaying_a_settled_create_leaves_it_off_the_schedule() {
    let f = Fixture::new().await;
    let request = f.create().await;
    let did = &request.spec.did;
    f.claim()
        .await
        .finish(FinalDispatchOutcome::Completed, "remote-done".into())
        .await
        .unwrap();
    let ended = f.board.get(did).await.unwrap().unwrap();
    assert_eq!(
        f.board
            .reschedule(did, ended.revision, TimestampMillis(1))
            .await
            .unwrap(),
        RecheckOutcome::Ended
    );

    // The committed create is still in the outbox when a new Worker replays it.
    f.base.storage.clear();
    assert_eq!(
        f.reopen().create(request).await.unwrap(),
        IdempotentWrite::AlreadyApplied
    );
    let calls = f.base.storage.calls();
    assert!(
        !calls.iter().any(|op| op.starts_with("zset.add ")),
        "{calls:?}"
    );
}

#[tokio::test]
async fn terminal_wakeup_and_stale_removal_preserve_late_control() {
    let f = Fixture::new().await;
    let did = f.create().await.spec.did;
    let created = f.board.get(&did).await.unwrap().unwrap();
    assert_eq!(
        f.board
            .reschedule(&did, created.revision, TimestampMillis(999999))
            .await
            .unwrap(),
        RecheckOutcome::Applied
    );
    assert!(
        f.reopen()
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items
            .is_empty()
    );
    let mut held = f.claim().await;
    held.finish(FinalDispatchOutcome::Completed, "remote-done".into())
        .await
        .unwrap();
    assert_eq!(
        f.reopen()
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items,
        vec![did.clone()]
    );
    let ended = f.board.get(&did).await.unwrap().unwrap();
    let pause =
        f.base
            .storage
            .pause_after("before.zset.remove", &f.base.layout.sched(ShardId(42)), 1);
    let board = f.reopen();
    let id = did.clone();
    let settlement = tokio::spawn(async move {
        board
            .reschedule(&id, ended.revision, TimestampMillis(1))
            .await
    });
    pause.reached().await;
    let cancel = f.cancel(2).await;
    let expected = ControlOutcome::SupersededTerminal {
        outcome: FinalDispatchOutcome::Completed,
        evidence: "remote-done".into(),
    };
    assert_eq!(
        f.board.request_cancel(cancel.clone()).await.unwrap(),
        expected
    );
    pause.resume();
    assert_eq!(settlement.await.unwrap().unwrap(), RecheckOutcome::Ended);
    assert_eq!(
        f.reopen()
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items,
        vec![did.clone()]
    );
    let last = f.board.get(&did).await.unwrap().unwrap();
    assert_eq!(
        f.board
            .reschedule(&did, last.revision, TimestampMillis(1))
            .await
            .unwrap(),
        RecheckOutcome::Ended
    );
    f.base.commit(3, vec![]).await;
    assert_eq!(
        f.reopen().request_cancel(cancel).await.unwrap(),
        expected
    );
    assert!(
        f.reopen()
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items
            .is_empty()
    );
}

#[tokio::test]
async fn enforces_per_dispatch_quota_and_preserves_cancel_headroom() {
    let mut f = Fixture::new().await;
    let config = DispatchConfig {
        max_receipts: 17,
        ..Default::default()
    };
    f.board = build(&f.base, f.membership.clone(), config);
    f.create().await;
    let input = f.input(2, 1).await;
    assert!(
        matches!(f.board.push_input(input).await, Err(StoreError::NotApplied { code }) if code == "dispatch_receipt_capacity")
    );
    let cancel = f.cancel(3).await;
    assert_eq!(
        f.board.request_cancel(cancel.clone()).await.unwrap(),
        ControlOutcome::Applied
    );
    assert_eq!(
        f.board.request_cancel(cancel).await.unwrap(),
        ControlOutcome::AlreadyApplied
    );
    assert!(
        f.base
            .storage
            .calls()
            .iter()
            .all(|op| !op.contains(":dispatch-journal"))
    );
}

#[tokio::test(start_paused = true)]
async fn pages_yield_shards_resume_after_restart_and_allow_an_immediate_new_sweep() {
    use std::collections::BTreeSet;
    let f = Fixture::new().await;
    let board = f.reopen();
    let mut expected = BTreeSet::new();
    for i in 1..=18 {
        let mut spec = spec();
        spec.did.0.push_str(&format!("-{i}"));
        expected.insert(spec.did.0.clone());
        let source = f
            .base
            .commit(i, vec![EffectKind::CreateDispatch { spec: spec.clone() }])
            .await
            .remove(0);
        board
            .create(CreateCommittedDispatch { source, spec })
            .await
            .unwrap();
    }
    let shard = ShardId(42);
    let first = board
        .scan_due(shard, TimestampMillis(0), page())
        .await
        .unwrap();
    assert_eq!(first.items.len(), 8);
    assert!(first.next.is_some() && board.scan_can_yield(shard));
    let cold = f.reopen();
    f.base.storage.clear();
    let next = cold
        .scan_due(
            shard,
            TimestampMillis(0),
            PageRequest {
                after: first.next,
                ..page()
            },
        )
        .await
        .unwrap();
    assert_eq!(next.items.len(), 8);
    assert!(next.next.is_some() && cold.scan_can_yield(shard));
    let calls = f.base.storage.calls();
    assert_eq!(
        calls.iter().filter(|c| c.starts_with("json.get ")).count(),
        8,
        "{calls:?}"
    );
    assert_eq!(
        calls
            .iter()
            .filter(|c| c.starts_with("document.read "))
            .count(),
        1,
        "{calls:?}"
    );
    assert_eq!(
        calls
            .iter()
            .filter(|c| c.starts_with("document.replace "))
            .count(),
        1,
        "{calls:?}"
    );
    let last = cold
        .scan_due(
            shard,
            TimestampMillis(0),
            PageRequest {
                after: next.next,
                ..page()
            },
        )
        .await
        .unwrap();
    assert_eq!(last.items.len(), 2);
    assert!(last.next.is_none());
    let seen: BTreeSet<_> = first
        .items
        .into_iter()
        .chain(next.items)
        .chain(last.items)
        .map(|d| d.0)
        .collect();
    assert_eq!(seen, expected);
    // A caller can start a fresh sweep immediately after the last real page.
    let limited = cold
        .scan_due(
            shard,
            TimestampMillis(0),
            PageRequest {
                after: None,
                limit: NonZeroU32::MIN,
            },
        )
        .await
        .unwrap();
    assert_eq!(limited.items.len(), 1);
    assert!(limited.next.is_some() && cold.scan_can_yield(shard));
}

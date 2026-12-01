#![allow(clippy::unwrap_used, clippy::expect_used, reason = "provider tests")]
mod common;
mod dispatch_support;
mod task_feed_support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::*, dispatch::*, ownership::*};
use bcs_store_api::zset::ZSetStorePlugin;
use dispatch_support::*;

#[tokio::test]
async fn creation_retains_provenance_and_repairs_missing_schedule() {
    let f = Fixture::new().await;
    let request = f.create().await;
    f.base
        .storage
        .remove(&f.base.layout.sched(ShardId(42)), &[spec().did.0.clone()])
        .await
        .unwrap();
    f.base.commit(2, vec![]).await;
    assert_eq!(
        f.reopen().create(request.clone()).await.unwrap(),
        IdempotentWrite::AlreadyApplied
    );
    assert_eq!(
        f.board
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items,
        vec![spec().did]
    );
    let mut changed = request;
    changed.spec.attempt = 2;
    assert_eq!(
        f.board.create(changed).await.unwrap(),
        IdempotentWrite::ContentConflict
    );
}

#[tokio::test]
async fn a_persisted_create_intent_survives_failure_and_independent_scan() {
    let f = Fixture::new().await;
    let spec = spec();
    let source = f
        .base
        .commit(
            1,
            vec![
                bcs_service_api::port::repo::distributed::session::EffectKind::CreateDispatch {
                    spec: spec.clone(),
                },
            ],
        )
        .await
        .remove(0);
    f.base.storage.fail_write(2);
    assert!(matches!(
        f.board
            .create(CreateCommittedDispatch {
                source,
                spec: spec.clone()
            })
            .await,
        Err(StoreError::OutcomeUnknown { .. })
    ));
    let due = f
        .reopen()
        .scan_due(ShardId(42), TimestampMillis(1), page())
        .await
        .unwrap();
    assert!(due.items.contains(&spec.did));
    assert!(f.board.get(&spec.did).await.unwrap().is_some());
}

#[tokio::test]
async fn unknown_holder_cannot_be_taken_over_and_resume_fences_old_actor() {
    let f = Fixture::new().await;
    f.create().await;
    let mut old = f.claim().await;
    *f.membership.0.lock().unwrap() = Liveness::Unknown;
    let other = DispatchClaimRequest {
        did: spec().did,
        me: Instance {
            node: "other".into(),
            incarnation: "two".into(),
        },
        request_id: RequestId("other".into()),
        partition: None,
    };
    assert!(matches!(
        f.queue.claim(other.clone()).await.unwrap(),
        ClaimOutcome::HeldByOther(_)
    ));
    *f.membership.0.lock().unwrap() = Liveness::Alive;
    let resume = ResumeOwnedDispatch {
        did: spec().did,
        previous: old.holder().clone(),
        request_id: RequestId("resume".into()),
    };
    assert!(matches!(
        f.queue.resume_owned(resume.clone()).await.unwrap(),
        ClaimOutcome::Acquired(_)
    ));
    assert!(matches!(
        f.queue.resume_owned(resume).await.unwrap(),
        ClaimOutcome::OwnedByMe(_)
    ));
    assert!(matches!(
        old.begin_send(start()).await,
        Err(HolderError::Lost)
    ));
    *f.membership.0.lock().unwrap() = Liveness::Dead;
    assert!(matches!(
        f.queue.claim(other).await.unwrap(),
        ClaimOutcome::Acquired(_)
    ));
}

#[tokio::test]
async fn input_confirmation_requires_send_intent_and_contiguous_acceptance() {
    let f = Fixture::new().await;
    f.create().await;
    let one = f.input(2, 1).await;
    f.board.push_input(one.clone()).await.unwrap();
    let two = f.input(3, 2).await;
    f.board.push_input(two).await.unwrap();
    let mut held = f.claim().await;
    held.begin_send(start()).await.unwrap();
    held.record_acceptance(acceptance(start())).await.unwrap();
    let input = |seq| SendOperation::Input {
        seq: InputSeq(seq),
        request_id: RequestId(format!("send-{seq}")),
    };
    assert!(
        held.confirm_input(InputSeq(1), acceptance(input(1)))
            .await
            .is_err()
    );
    assert!(held.begin_send(input(2)).await.is_err());
    held.begin_send(input(1)).await.unwrap();
    held.confirm_input(InputSeq(1), acceptance(input(1)))
        .await
        .unwrap();
    f.base.commit(4, vec![]).await;
    assert_eq!(
        f.reopen().push_input(one).await.unwrap(),
        ControlOutcome::AlreadyApplied
    );
    assert_eq!(held.refresh().await.unwrap().control.pending_input.len(), 1);
}

#[tokio::test]
async fn old_scan_cannot_hide_cancel_and_terminal_evidence_remains_until_supervision() {
    let f = Fixture::new().await;
    f.create().await;
    let old = f.board.get(&spec().did).await.unwrap().unwrap();
    let cancel = f.cancel(2).await;
    f.board.request_cancel(cancel).await.unwrap();
    assert_eq!(
        f.board
            .reschedule(&spec().did, old.revision, TimestampMillis(999999))
            .await
            .unwrap(),
        RecheckOutcome::NeedsRecheck
    );
    let mut held = f.claim().await;
    held.record_cancel(CancelObservation::OutcomeUnknown)
        .await
        .unwrap();
    assert_ne!(
        held.refresh().await.unwrap().execution.phase,
        DispatchPhase::Ended
    );
    held.finish(FinalDispatchOutcome::Canceled, "confirmed-cancel".into())
        .await
        .unwrap();
    let ended = f.board.get(&spec().did).await.unwrap().unwrap();
    assert_eq!(ended.terminal_evidence.as_deref(), Some("confirmed-cancel"));
    assert!(
        f.board
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items
            .contains(&spec().did)
    );
    assert_eq!(
        f.board
            .reschedule(&spec().did, ended.revision, TimestampMillis(1))
            .await
            .unwrap(),
        RecheckOutcome::Ended
    );
    assert!(
        f.board
            .scan_due(ShardId(42), TimestampMillis(1), page())
            .await
            .unwrap()
            .items
            .is_empty()
    );
}

#[tokio::test]
async fn accepted_operations_never_grant_another_network_send_permit() {
    let f = Fixture::new().await;
    f.create().await;
    let input = f.input(2, 1).await;
    f.board.push_input(input).await.unwrap();
    let mut held = f.claim().await;
    held.begin_send(start()).await.unwrap();
    held.begin_send(start()).await.unwrap();
    held.record_acceptance(acceptance(start())).await.unwrap();
    assert!(matches!(
        held.begin_send(start()).await,
        Err(HolderError::InvalidTransition { .. })
    ));
    let op = SendOperation::Input {
        seq: InputSeq(1),
        request_id: RequestId("input-once".into()),
    };
    held.begin_send(op.clone()).await.unwrap();
    held.confirm_input(InputSeq(1), acceptance(op.clone()))
        .await
        .unwrap();
    assert!(matches!(
        held.begin_send(op.clone()).await,
        Err(HolderError::InvalidTransition { .. })
    ));
    assert_eq!(
        held.confirm_input(InputSeq(1), acceptance(op))
            .await
            .unwrap(),
        IdempotentWrite::AlreadyApplied
    );
}

#[tokio::test]
async fn later_cancels_share_one_obligation_without_losing_request_identity() {
    let f = Fixture::new().await;
    f.create().await;
    let first = f.cancel_with(2, "runner", "retry attempt").await;
    assert_eq!(
        f.board.request_cancel(first.clone()).await.unwrap(),
        ControlOutcome::Applied
    );
    let mut held = f.claim().await;
    held.record_cancel(CancelObservation::OutcomeUnknown)
        .await
        .unwrap();
    let task = f.cancel_with(3, "task", "user canceled task").await;
    assert_eq!(
        f.board.request_cancel(task.clone()).await.unwrap(),
        ControlOutcome::Applied
    );
    let active = f.board.get(&first.did).await.unwrap().unwrap();
    assert_eq!(active.view.control.cancel, Some(first.intent.clone()));
    assert_eq!(active.view.execution.cancellation, CancelObservation::OutcomeUnknown);
    assert_eq!(
        f.board.request_cancel(f.cancel_with(4, "task", "changed").await).await.unwrap(),
        ControlOutcome::ContentConflict
    );
    assert_eq!(
        f.reopen().request_cancel(task).await.unwrap(),
        ControlOutcome::AlreadyApplied
    );

    held.finish(FinalDispatchOutcome::Canceled, "remote-confirmed".into())
        .await
        .unwrap();
    let late = f.cancel_with(5, "late", "terminal check").await;
    assert_eq!(
        f.board.request_cancel(late.clone()).await.unwrap(),
        ControlOutcome::SupersededTerminal {
            outcome: FinalDispatchOutcome::Canceled,
            evidence: "remote-confirmed".into(),
        }
    );
    assert_eq!(
        f.board.request_cancel(f.cancel_with(6, "late", "changed").await).await.unwrap(),
        ControlOutcome::ContentConflict
    );
    assert_eq!(
        f.reopen().request_cancel(late).await.unwrap(),
        ControlOutcome::SupersededTerminal {
            outcome: FinalDispatchOutcome::Canceled,
            evidence: "remote-confirmed".into(),
        }
    );
    assert_eq!(
        f.board.request_cancel(f.cancel_with(7, "runner", "changed").await).await.unwrap(),
        ControlOutcome::ContentConflict
    );
}

/// Interleave a real Worker cancel after the Connector has read, before it claims.
#[tokio::test]
async fn takeover_preserves_a_concurrent_worker_cancel_in_the_same_document() {
    use bcs_store_api::json::JsonStorePlugin;
    let f = Fixture::new().await;
    f.create().await;
    let key = f.base.layout.disp(&spec().did).unwrap();
    let cancel = f.cancel(2).await;
    let pause = f.base.storage.pause_after("json.get", &key, 1);
    let queue = f.queue.clone();
    let claim = tokio::spawn(async move {
        queue
            .claim(DispatchClaimRequest {
                did: spec().did,
                me: me(),
                request_id: RequestId("interleaved".into()),
                partition: None,
            })
            .await
    });
    pause.reached().await;
    f.board.request_cancel(cancel.clone()).await.unwrap();
    pause.resume();
    let ClaimOutcome::Acquired(mut held) = claim.await.unwrap().unwrap() else {
        panic!("claim failed")
    };
    assert_eq!(
        held.refresh().await.unwrap().control.cancel,
        Some(cancel.intent)
    );
    let raw = f.base.storage.get_json(&key).await.unwrap().unwrap();
    assert_eq!(raw.version.0, 1_000_000_000);
    assert_eq!(raw.value["spec"]["did"], spec().did.0);
    assert_eq!(raw.value["receipts"].as_array().unwrap().len(), 2);
    assert!(raw.value.get("view").is_none() && raw.value.get("data").is_none());
}

#[tokio::test]
async fn fresh_create_uses_the_reservation_and_create_receipt_not_dispatch_reads() {
    let f = Fixture::new().await;
    f.base.storage.clear();
    let first = f.create().await.spec;
    f.board.notify(&first.pool, &first.did).await.unwrap();
    let journal = f.base.layout.dispatch_journal(ShardId(42));
    let sched = f.base.layout.sched(ShardId(42));
    let check = |expected_reads, did: &Did| {
        let calls = f.base.storage.calls();
        let disp = f.base.layout.disp(did).unwrap();
        assert_eq!(calls.iter().filter(|c| **c == format!("document.read {journal}")).count(), expected_reads, "{calls:?}");
        assert!(!calls.contains(&format!("json.get {disp}")), "{calls:?}");
        assert!(!calls.contains(&format!("zset.add {sched}")), "{calls:?}");
    };
    check(1, &first.did);
    let mut second = first.clone();
    second.did.0.push('b');
    let source = f.base.commit(2, vec![bcs_service_api::port::repo::distributed::session::EffectKind::CreateDispatch { spec: second.clone() }]).await.remove(0);
    f.base.storage.clear();
    f.board.create(CreateCommittedDispatch { source, spec: second.clone() }).await.unwrap();
    assert!(f.board.notify(&PoolId("wrong".into()), &second.did).await.is_err());
    f.base.storage.fail_write(1);
    assert!(f.board.notify(&second.pool, &second.did).await.is_err());
    check(0, &second.did);
    // A new process has no cached route. Directory scanning works without a command or an index hint.
    let cold = f.reopen();
    assert!(cold.notify(&PoolId("wrong".into()), &second.did).await.is_err());
    assert!(cold.scan_due(ShardId(42), TimestampMillis(1), page()).await.unwrap().items.contains(&second.did));
}

#[tokio::test]
async fn stale_cached_reservation_cannot_replace_another_workers_registration() {
    use bcs_service_api::port::repo::distributed::session::EffectKind;
    use bcs_store_api::document::DocumentStorePlugin;
    let f = Fixture::new().await;
    let first = f.create().await.spec;
    let other = f.reopen();
    let journal = f.base.layout.dispatch_journal(ShardId(42));
    for (sequence, provider) in [(2, &other), (3, &f.board)] {
        let mut spec = first.clone();
        spec.did.0.push_str(&sequence.to_string());
        let source = f.base.commit(sequence, vec![EffectKind::CreateDispatch { spec: spec.clone() }]).await.remove(0);
        f.base.storage.clear();
        assert_eq!(provider.create(CreateCommittedDispatch { source, spec }).await.unwrap(), IdempotentWrite::Applied);
    }
    let calls = f.base.storage.calls();
    let ops: Vec<_> = calls.iter().filter_map(|s| s.split_once(' ')).filter(|(_, key)| *key == journal).map(|(op, _)| op).collect();
    assert_eq!(ops, ["document.replace", "document.read", "document.replace", "document.replace"]);
    let value = f.base.storage.read_document(&journal).await.unwrap().unwrap().value;
    assert_eq!(value["directory"].as_array().unwrap().len(), 3);
    assert!(value["directory"].as_array().unwrap().iter().all(|d| d["receipts"] == 1));
}

#[tokio::test]
async fn every_command_appends_but_each_stream_trims_only_about_every_128() {
    use bcs_service_api::port::repo::distributed::session::EffectKind;
    let f = Fixture::new().await;
    let first = f.create().await.spec;
    let mut second = first.clone();
    second.did.0.push('b');
    second.pool = PoolId("second".into());
    let source = f.base.commit(2, vec![EffectKind::CreateDispatch { spec: second.clone() }]).await.remove(0);
    f.board.create(CreateCommittedDispatch { source, spec: second.clone() }).await.unwrap();
    f.base.storage.clear();
    for _ in 0..256 {
        for spec in [&first, &second] {
            f.board.notify(&spec.pool, &spec.did).await.unwrap();
        }
    }
    let calls = f.base.storage.calls();
    for spec in [&first, &second] {
        let key = f.base.layout.command(&spec.pool, 0).unwrap();
        assert_eq!(calls.iter().filter(|c| **c == format!("stream.append {key}")).count(), 256);
        assert_eq!(calls.iter().filter(|c| **c == format!("stream.trim {key}")).count(), 2);
    }
}

#[tokio::test]
async fn cleanup_retries_a_stale_journal_read_without_consuming_another_intent() {
    use bcs_service_api::port::repo::distributed::session::EffectKind;
    use bcs_store_api::document::DocumentStorePlugin;
    let f = Fixture::new().await;
    let a = spec();
    let mut b = a.clone();
    b.did.0.push('b');
    let sources = f.base.commit(1, vec![
        EffectKind::CreateDispatch { spec: a.clone() },
        EffectKind::CreateDispatch { spec: b.clone() },
    ]).await;
    let first = CreateCommittedDispatch { source: sources[0].clone(), spec: a };
    let second = CreateCommittedDispatch { source: sources[1].clone(), spec: b };
    let journal = f.base.layout.dispatch_journal(ShardId(42));
    let pause = f.base.storage.pause_after("document.create", &journal, 1); // A has reserved the older version
    let board = f.reopen();
    let create = tokio::spawn(async move { board.create(first).await });
    pause.reached().await;
    f.base.storage.fail_write(2); // B reserved in the journal; its dispatch write did not land
    assert!(f.board.create(second.clone()).await.is_err());
    pause.resume();
    assert_eq!(create.await.unwrap().unwrap(), IdempotentWrite::Applied);
    let root = f.base.storage.read_document(&journal).await.unwrap().unwrap().value;
    let pending = root["pending"].as_array().unwrap();
    assert_eq!(pending.len(), 1);
    assert_eq!(pending[0]["effect"], serde_json::to_value(&second.source.effect_id).unwrap());
    assert_eq!(f.reopen().create(second).await.unwrap(), IdempotentWrite::Applied);
    let root = f.base.storage.read_document(&journal).await.unwrap().unwrap().value;
    assert!(root["pending"].as_array().unwrap().is_empty());
    assert!(root["directory"].as_array().unwrap().iter().all(|d| d["receipts"] == 1));
}

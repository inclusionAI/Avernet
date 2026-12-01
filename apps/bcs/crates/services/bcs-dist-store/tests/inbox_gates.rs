#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]
mod common;
use bcs_dist_model::*;
use bcs_dist_store::{inbox::*, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::{
    admission::*, common::*, control::*, inbox::*, session::*,
};
use bcs_store_api::document::DocumentStorePlugin;
use common::*;
use std::sync::Arc;
fn layout() -> KeyLayout {
    KeyLayout::new("test", "gates").unwrap()
}
fn provider(store: Arc<Recorder>) -> StoreInboxProducer {
    StoreInboxProducer::new(
        Arc::new(
            bcs_dist_store::budget::SharedScanBudget::new(
                bcs_dist_store::budget::ScanBudgetConfig::default(),
            )
            .unwrap(),
        ),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(),
        store.clone(),
        store,
        layout(),
        Arc::new(FixedClock(100)),
        InboxProducerConfig::new(BackendId("model".into())),
    )
    .unwrap()
}
fn request(id: &str) -> AdmitRequest {
    AdmitRequest {
        scope: scope(),
        input: user_input(id, "hello"),
        create_session: Some(spec("g")),
        create_task: Some(task()),
    }
}
async fn owner(store: &Recorder, p: &StoreInboxProducer) -> SessionOwnership {
    let owner = SessionOwnership {
        sid: Sid(SID.into()),
        shard: ShardId(42),
        owner: ShardOwner {
            instance: Instance {
                node: "worker".into(),
                incarnation: "one".into(),
            },
            epoch: WorkerEpoch(1),
        },
    };
    let envelope = CheckpointEnvelope {
        owner: owner.owner.clone(),
        checkpoint: Checkpoint {
            format_version: 1,
            commit_seq: CommitSeq(0),
            consumed: None,
            tasks: Default::default(),
            downstream_generation: 0,
            pending_cancel_did: None,
            runner_state: None,
            dispatch_seq: Default::default(),
            deadlines: vec![],
            deadline_history: Default::default(),
            view_drafts: Default::default(),
            last_event_id: None,
            feed_publications: Vec::new(),
            outbox: None,
        },
        recovery: RecoveryMetadata {
            takeover_streak: 0,
            last_attempt: None,
            quarantined: false,
            last_active_at: TimestampMillis(100),
        },
    };
    let mut raw = serde_json::to_value(envelope).unwrap();
    let mut control = SessionControl {
        revision: 1,
        ..Default::default()
    };
    control.mode = ControlMode::Quarantined {
        isolation: IsolationRecord {
            operation_id: RequestId("isolate".into()),
            reason: "test".into(),
            head: CommitSeq(0),
            failed_attempt: RequestId("attempt".into()),
            closure: None,
            completion: None,
        },
    };
    raw["control"] = serde_json::to_value(control).unwrap();
    store
        .create_document(&layout().ckpt(&owner.sid).unwrap(), &raw)
        .await
        .unwrap();
    assert!(matches!(
        p.observe(&owner).await.unwrap(),
        ScheduleObservation::Observed(_)
    ));
    owner
}
async fn close(p: &StoreInboxProducer, owner: &SessionOwnership) -> AdmissionClosure {
    match p
        .close_gate(
            ControlGuard {
                owner: owner.clone(),
                expected_head: CommitSeq(0),
                expected_revision: 1,
            },
            1,
            RequestId("isolate".into()),
        )
        .await
        .unwrap()
    {
        GateCloseOutcome::Closed(c) => c,
        x => panic!("{x:?}"),
    }
}
#[tokio::test]
async fn critical_event_is_stable_across_holders_and_survives_a_closed_gate() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("start")).await.unwrap();
    let o = owner(&store, &p).await;
    close(&p, &o).await;
    let mut r = request("remote-final");
    r.create_session = None;
    r.create_task = None;
    r.input.body = InputBody::Agent {
        event: AgentEvent {
            did: Did(format!("{TID}.d")),
            holder_epoch: HolderEpoch(1),
            seq: InputSeq(7),
            kind: AgentEventKind::Final,
            remote_event_id: Some("upstream-stable".into()),
            payload: Payload::Inline(serde_json::json!("result")),
        },
    };
    r.input.input_id = bcs_dist_store::identity::critical_agent_input_id(
        &Did(format!("{TID}.d")),
        "upstream-stable",
    );
    let mut forged = r.clone();
    forged.input.input_id = InputId("holder-specific-id".into());
    assert!(
        matches!(p.admit(forged).await,Err(StoreError::Invalid{code}) if code=="critical_input_id_mismatch")
    );
    assert!(matches!(
        p.admit(r.clone()).await.unwrap(),
        AdmitOutcome::Accepted(_)
    ));
    if let InputBody::Agent { event } = &mut r.input.body {
        event.holder_epoch = HolderEpoch(9);
        event.seq = InputSeq(999);
    }
    assert!(matches!(
        p.admit(r.clone()).await.unwrap(),
        AdmitOutcome::Duplicate(_)
    ));
    if let InputBody::Agent { event } = &mut r.input.body {
        event.payload = Payload::Inline(serde_json::json!("changed"));
    }
    assert_eq!(p.admit(r).await.unwrap(), AdmitOutcome::ContentConflict);
}
#[tokio::test]
async fn forged_owner_and_old_activation_tokens_do_not_authorize_settle() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("start")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else {
        panic!()
    };
    p.admit(request("again")).await.unwrap();
    assert_eq!(
        p.settle(SettleSession {
            owner: o.clone(),
            observed: token,
            next_check: None
        })
        .await
        .unwrap(),
        SettleOutcome::NeedsRecheck
    );
    let mut forged = o.clone();
    forged.owner.epoch = WorkerEpoch(500);
    assert_eq!(
        p.observe(&forged).await.unwrap(),
        ScheduleObservation::Fenced
    );
    forged = o;
    forged.owner.instance.incarnation = "wrong".into();
    assert_eq!(
        p.observe(&forged).await.unwrap(),
        ScheduleObservation::Fenced
    );
}

#[tokio::test]
async fn reader_help_rejects_abandoned_start_and_leaves_its_closed_slot() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("a")).await.unwrap();
    let o = owner(&store, &p).await;
    let mut b = request("b");
    b.input.tid = Tid(format!("{SID}.b"));
    b.create_task.as_mut().unwrap().tid = b.input.tid.clone();
    let pause = store.pause_after("stream.append", &layout().inbox(&o.sid).unwrap(), 1);
    {
        let admission = p.admit(b.clone());
        tokio::pin!(admission);
        tokio::select! {
            _ = pause.reached() => (),
            result = &mut admission => panic!("admission finished before crash: {result:?}"),
        }
    }
    close(&p, &o).await;
    let mut feed = p.open(o.shard).await.unwrap();
    feed.watch(o.sid.clone(), None).await.unwrap();
    let mut delivered = Vec::new();
    for _ in 0..6 {
        let batch = feed
            .next(
                ReadLimits {
                    max_sessions: std::num::NonZeroU32::MIN,
                    max_entries: std::num::NonZeroU32::new(8).unwrap(),
                    max_bytes: std::num::NonZeroU32::new(1024 * 1024).unwrap(),
                },
                std::time::Duration::ZERO,
            )
            .await
            .unwrap();
        assert!(batch.failures.is_empty());
        delivered.extend(
            batch
                .sessions
                .into_iter()
                .flat_map(|s| s.entries.into_iter().map(|e| e.input_id.0)),
        );
    }
    assert_eq!(delivered, ["a"]);
    assert_eq!(
        p.admission_decision(&b.scope, &b.input.input_id)
            .await
            .unwrap(),
        Some(AdmitOutcome::Quarantined)
    );
    let schedule = store
        .read_document(&layout().schedule(&o.sid).unwrap())
        .await
        .unwrap()
        .unwrap();
    let key = layout().admission(&b.scope, &b.input.input_id).unwrap();
    assert!(schedule.value["slots"].get(&key).is_some());
}

async fn late_settle_cannot_hide_new_admission(next_check: Option<TimestampMillis>) {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("first")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else {
        panic!("owner must observe schedule");
    };
    // Pause after the old decision's authority CAS, before its index effect.
    // The next admission must remain discoverable even when that effect runs last.
    let pause = store.pause_after("document.replace", &layout().schedule(&o.sid).unwrap(), 1);
    let settling = p.clone();
    let old_settle = tokio::spawn(async move {
        settling.settle(SettleSession { owner: o, observed: token, next_check }).await
    });
    pause.reached().await;
    assert!(matches!(p.admit(request("second")).await.unwrap(), AdmitOutcome::Accepted(_)));
    pause.resume();
    assert_eq!(old_settle.await.unwrap().unwrap(), SettleOutcome::Applied);
    let page = p.due(ShardId(42), TimestampMillis(100), PageRequest {
        after: None, limit: std::num::NonZeroU32::new(32).unwrap(),
    }).await.unwrap();
    assert!(page.items.contains(&Sid(SID.into())),
        "old settle must not remove or postpone a subsequently accepted input: {page:?}");
}

#[tokio::test]
async fn late_idle_settle_does_not_remove_newly_accepted_work() {
    late_settle_cannot_hide_new_admission(None).await;
}

#[tokio::test]
async fn late_future_settle_does_not_postpone_newly_accepted_work() {
    late_settle_cannot_hide_new_admission(Some(TimestampMillis(60_000))).await;
}

#[tokio::test]
async fn one_schedule_observation_cannot_settle_twice() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("first")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else { panic!() };
    let settle = SettleSession { owner: o, observed: token, next_check: None };
    assert_eq!(p.settle(settle.clone()).await.unwrap(), SettleOutcome::Applied);
    assert_eq!(p.settle(settle).await.unwrap(), SettleOutcome::NeedsRecheck);
}

#[tokio::test]
async fn duplicate_of_an_idle_input_does_not_reactivate_completed_work() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("first")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else { panic!() };
    assert_eq!(p.settle(SettleSession { owner: o, observed: token, next_check: None })
        .await.unwrap(), SettleOutcome::Applied);
    assert!(matches!(p.admit(request("first")).await.unwrap(), AdmitOutcome::Duplicate(_)));
    let page = p.enumerate_pending(ShardId(42), PageRequest {
        after: None, limit: std::num::NonZeroU32::new(32).unwrap(),
    }).await.unwrap();
    assert!(page.items.is_empty(), "a completed input is not new work: {page:?}");
}

async fn active_members(store: &Recorder) -> Vec<bcs_store_api::zset::ZSetEntry> {
    use bcs_store_api::zset::*;
    ZSetStorePlugin::range(store, &layout().active(ShardId(42)), &ZSetRange {
        min: std::ops::Bound::Unbounded, max: std::ops::Bound::Unbounded,
        after: None, limit: std::num::NonZeroU32::new(128).unwrap(),
    }).await.unwrap()
}

#[tokio::test]
async fn interrupted_future_publication_keeps_the_previous_discovery_anchor() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("first")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else { panic!() };
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let settling = p.clone();
    let operation = tokio::spawn(async move {
        settling.settle(SettleSession {
            owner: o, observed: token, next_check: Some(TimestampMillis(60_000)),
        }).await
    });
    pause.reached().await;
    operation.abort();
    assert!(operation.await.unwrap_err().is_cancelled());
    pause.resume();
    let restarted = provider(store.clone());
    let page = restarted.enumerate_pending(ShardId(42), PageRequest {
        after: None, limit: std::num::NonZeroU32::new(32).unwrap(),
    }).await.unwrap();
    assert_eq!(page.items, vec![Sid(SID.into())], "unpublished replacement cannot retire the last anchor");
    assert!(matches!(restarted.admit(request("first")).await.unwrap(), AdmitOutcome::Duplicate(_)));
    restarted.enumerate_pending(ShardId(42), PageRequest { after: None, limit: std::num::NonZeroU32::MIN }).await.unwrap();
    let entries = active_members(&store).await;
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0].score, 60_000.0, "retry must preserve the captured deadline");
}

#[tokio::test]
async fn late_old_publisher_is_reclaimed_after_restart_without_deleting_new_work() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let first = tokio::spawn(async move { p.admit(request("first")).await });
    pause.reached().await;
    let newer = provider(store.clone());
    assert!(matches!(newer.admit(request("second")).await.unwrap(), AdmitOutcome::Accepted(_)));
    newer.enumerate_pending(ShardId(42), PageRequest { after: None, limit: std::num::NonZeroU32::MIN }).await.unwrap();
    pause.resume();
    assert!(matches!(first.await.unwrap(), Err(StoreError::OutcomeUnknown { .. })));
    assert_eq!(active_members(&store).await.len(), 2, "old write really arrived after cleanup");
    let restarted = provider(store.clone());
    assert!(matches!(restarted.admit(request("first")).await.unwrap(), AdmitOutcome::Duplicate(_)));
    let page = restarted.enumerate_pending(ShardId(42), PageRequest {
        after: None, limit: std::num::NonZeroU32::new(32).unwrap(),
    }).await.unwrap();
    assert_eq!(page.items, vec![Sid(SID.into())], "raw revisions must not duplicate a Session within a page");
    owner(&store, &restarted).await;
    restarted.enumerate_pending(ShardId(42), PageRequest { after: None, limit: std::num::NonZeroU32::MIN }).await.unwrap();
    assert_eq!(active_members(&store).await.len(), 1, "late stale entries must not accumulate forever");
    let due = restarted.due(ShardId(42), TimestampMillis(100), PageRequest {
        after: None, limit: std::num::NonZeroU32::new(32).unwrap(),
    }).await.unwrap();
    assert_eq!(due.items, vec![Sid(SID.into())]);
}

#[tokio::test]
async fn cleanup_failure_does_not_revoke_confirmed_settlement() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("first")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else { panic!() };
    store.fail_removes(true);
    assert_eq!(p.settle(SettleSession {
        owner: o, observed: token, next_check: Some(TimestampMillis(60_000)),
    }).await.unwrap(), SettleOutcome::Applied);
    assert_eq!(p.enumerate_pending(ShardId(42), PageRequest {
        after: None, limit: std::num::NonZeroU32::MIN,
    }).await.unwrap().items, vec![Sid(SID.into())], "cleanup failure must not revoke a confirmed discovery page");
    assert_eq!(active_members(&store).await.len(), 2, "failed cleanup keeps the retired row retryable");
    assert!(active_members(&store).await.iter().any(|row| row.score == 60_000.0));
    store.fail_removes(false);
    p.enumerate_pending(ShardId(42), PageRequest { after: None, limit: std::num::NonZeroU32::MIN }).await.unwrap();
    let rows = active_members(&store).await;
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].score, 60_000.0);
}

#[tokio::test(start_paused = true)]
async fn slow_retirement_cannot_revoke_the_takeover_page() {
    use std::time::Duration;
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    p.admit(request("first")).await.unwrap();
    p.admit(request("second")).await.unwrap();
    assert_eq!(active_members(&store).await.len(), 2);
    let pause = store.pause_after("before.zset.remove", &layout().active(ShardId(42)), 1);
    let scan = p.clone();
    let result = tokio::spawn(async move {
        tokio::time::timeout(Duration::from_millis(500), scan.enumerate_pending(
            ShardId(42), PageRequest { after: None, limit: std::num::NonZeroU32::MIN },
        )).await
    });
    pause.reached().await;
    let page = result.await.unwrap().expect("cleanup must finish before the Worker page deadline").unwrap();
    assert_eq!(page.items, vec![Sid(SID.into())]);
    pause.resume();
    assert_eq!(active_members(&store).await.len(), 2);
    p.enumerate_pending(ShardId(42), PageRequest {
        after: None, limit: std::num::NonZeroU32::MIN,
    }).await.unwrap();
    assert_eq!(active_members(&store).await.len(), 1, "retry removes only the retired member");
}

#[tokio::test]
async fn settlement_witness_is_read_only_and_cannot_certify_a_newer_checkpoint() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone());
    let owner = owner(&store, &p).await;
    let key = layout().ckpt(&owner.sid).unwrap();
    let ScheduleObservation::Observed(old) = p.observe(&owner).await.unwrap() else { panic!("owner") };
    let mut row = store.read_document(&key).await.unwrap().unwrap();
    let batch = CommittedBatch { source_commit: CommitSeq(1), commit_id: CommitId("batch".into()), content_digest: Digest("digest".into()), created_at: None, effects: vec![] };
    row.value["checkpoint"]["commit_seq"] = serde_json::json!(1);
    row.value["checkpoint"]["outbox"] = serde_json::to_value(&batch).unwrap();
    store.replace_document(&key, row.version, &row.value).await.unwrap();
    let request = |observed| SettleSession { owner: owner.clone(), observed, next_check: None };
    assert_eq!(p.settle(request(old)).await.unwrap(), SettleOutcome::NeedsRecheck);
    assert_eq!(p.settled_head(&owner.sid).await.unwrap(), None);
    let ScheduleObservation::Observed(current) = p.observe(&owner).await.unwrap() else { panic!("owner") };
    assert_eq!(p.settle(request(current)).await.unwrap(), SettleOutcome::Applied);
    store.clear();
    assert_eq!(p.settled_head(&owner.sid).await.unwrap(), Some(SettledHead { source_commit: batch.source_commit, commit_id: batch.commit_id, content_digest: batch.content_digest }));
    let calls = store.calls();
    assert_eq!(calls.len(), 1, "{calls:?}");
    assert!(calls[0].contains("document.read"));
}

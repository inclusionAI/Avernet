//! Producer side of the streaming-return contract; observe real store commands and rows.
#![allow(clippy::unwrap_used, reason = "test assertions")]
mod common;
use bcs_dist_encoding::connector::{KeyEvent, key_input_id};
use bcs_dist_model::*;
use bcs_dist_store::{budget::SharedScanBudget, inbox::*, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::{
    common::*,
    inbox::*,
    session::{Checkpoint, CheckpointEnvelope, RecoveryMetadata},
};
use bcs_store_api::{
    document::DocumentStorePlugin,
    stream::{AppendId, StreamId, StreamStorePlugin, TrimPolicy},
};
use common::*;
use std::{num::NonZeroU32, ops::Bound, sync::Arc, time::Duration};

const SID_B: &str = "s0042.second";
fn layout() -> KeyLayout {
    KeyLayout::new("test", "streaming").unwrap()
}
fn provider(store: &Arc<Recorder>) -> StoreInboxProducer {
    provider_with_clock(store, Arc::new(FixedClock(100)))
}
fn provider_with_clock(store: &Arc<Recorder>, clock: Arc<dyn Clock>) -> StoreInboxProducer {
    StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(),
        store.clone(),
        store.clone(),
        layout(),
        clock,
        InboxProducerConfig::new(BackendId("model".into())),
    )
    .unwrap()
}
struct FixedInboxClock(u64);
impl Clock for FixedInboxClock {
    fn now(&self) -> TimestampMillis {
        TimestampMillis(100)
    }
    fn unix_micros(&self) -> u64 {
        self.0
    }
}
async fn seed(store: &Recorder, sid: &str) {
    let mut s = spec("group");
    s.sid = Sid(sid.into());
    let mut t = task();
    t.sid = s.sid.clone();
    t.tid = Tid(format!("{sid}.task"));
    store
        .model
        .create_document(
            &layout().spec(&s.sid).unwrap(),
            &serde_json::to_value(&s).unwrap(),
        )
        .await
        .unwrap();
    store
        .model
        .create_document(
            &layout().task(&t.tid).unwrap(),
            &serde_json::to_value(&t).unwrap(),
        )
        .await
        .unwrap();
}
fn delta(sid: &str, seq: u64) -> AppendAgentEvent {
    AppendAgentEvent {
        hop: HopMetadata::new(3000, Some("callback-trace".into())),
        sid: Sid(sid.into()),
        tid: Tid(format!("{sid}.task")),
        event: AgentEvent {
            retry_refused: false,
            did: Did(format!("{sid}.task.d")),
            holder_epoch: HolderEpoch(1),
            seq: InputSeq(seq),
            kind: AgentEventKind::ArtifactDelta,
            remote_event_id: None,
            payload: Payload::Inline(serde_json::json!(seq)),
        },
    }
}
fn terminal(key: KeyEvent) -> ConnectorAdmission {
    let chunk = delta(SID, 3);
    let kind = match key {
        KeyEvent::Final => AgentEventKind::Terminal { status: TerminalStatus::Completed },
        KeyEvent::Error => AgentEventKind::Terminal { status: TerminalStatus::Failed },
        _ => unreachable!(),
    };
    let state = kind.state_word();
    ConnectorAdmission {
        input: InputEnvelope {
            hop: chunk.hop,
            schema_version: INBOX_SCHEMA_VERSION,
            input_id: key_input_id(&chunk.event.did, key),
            sid: chunk.sid,
            tid: chunk.tid,
            business_digest: Digest(String::new()),
            body: InputBody::Agent {
                event: AgentEvent { kind, payload: Payload::Inline(serde_json::json!({"state":state})), ..chunk.event },
            },
        },
        identity: ConnectorEventIdentity {
            waiting_message: None,
            round: None,
            state: state.into(),
        },
    }
}
#[tokio::test]
async fn control_status_must_agree_with_the_admitted_frame() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    for frame in [
        serde_json::json!({"task":{"status":{"state":"TASK_STATE_CANCELED"}}}),
        serde_json::json!({"statusUpdate":{"status":{"state":"TASK_STATE_WORKING"}}}),
        serde_json::json!({"state":"failed","code":"internal"}),
        serde_json::json!({"artifactUpdate":{"append":true}}),
    ] {
        let mut admission = terminal(KeyEvent::Final);
        let InputBody::Agent { event } = &mut admission.input.body else { panic!() };
        event.payload = Payload::Inline(frame);
        assert!(matches!(p.admit_connector(admission).await,
            Err(StoreError::Invalid { code }) if code == "connector_event_state"));
    }
    p.admit_connector(terminal(KeyEvent::Final)).await.unwrap();
}

fn count(store: &Recorder, op: &str, key: &str) -> usize {
    store
        .calls()
        .iter()
        .filter(|c| **c == format!("{op} {key}"))
        .count()
}
async fn wakes(store: &Recorder) -> Vec<String> {
    store
        .model
        .range(
            &layout().wake(ShardId(42)),
            Bound::Unbounded,
            Bound::Unbounded,
            NonZeroU32::new(128).unwrap(),
            false,
        )
        .await
        .unwrap()
        .entries
        .into_iter()
        .map(|e| String::from_utf8(e.fields["sid"].clone()).unwrap())
        .collect()
}
async fn tick(ms: u64) {
    tokio::task::yield_now().await;
    tokio::time::advance(Duration::from_millis(ms)).await;
    tokio::task::yield_now().await;
}

#[tokio::test]
async fn delta_recovers_a_lost_append_reply_without_a_candidate_document() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let event = delta(SID, 1);
    let original = event.hop.clone();
    let key = layout().inbox(&event.sid).unwrap();
    store.lose_write(1);
    let pos = p.append_stream(event).await.unwrap();
    assert_eq!(count(&store, "stream.append", &key), 1);
    assert_eq!(count(&store, "stream.range", &key), 1);
    assert!(!store.calls().iter().any(|call| call.contains(":inbox-append:")));
    let rows = store.model.range(&key, Bound::Unbounded, Bound::Unbounded,
        NonZeroU32::new(8).unwrap(), false).await.unwrap().entries;
    assert_eq!(rows.len(), 1);
    assert_eq!(bcs_dist_store::codec::decode_hop(&rows[0].fields).unwrap(), original);
    assert_eq!(rows[0].id.major, 1);
    assert_eq!(pos.token.value, format!("1-{}", rows[0].id.minor));
}

#[tokio::test(start_paused = true)]
async fn empty_exact_read_after_uncertain_reply_keeps_the_original_candidate() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let event = delta(SID, 1);
    let key = layout().inbox(&event.sid).unwrap();
    store.lose_inbox_write_before_apply();
    let pos = p.append_stream(event).await.unwrap();
    assert_eq!(count(&store, "stream.range", &key), 1);
    assert_eq!(count(&store, "stream.append", &key), 2);
    let id = pos.token.value.strip_prefix("1-").unwrap().parse().unwrap();
    assert_eq!(store.inbox_append_ids(), vec![AppendId::Explicit(StreamId { major: 1, minor: id }); 2]);
}

#[tokio::test(start_paused = true)]
async fn a_definite_retry_failure_does_not_resolve_an_earlier_uncertain_write() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let event = delta(SID, 1);
    let key = layout().inbox(&event.sid).unwrap();
    let pause = store.pause_after("before.stream.append", &key, 1);
    store.lose_inbox_write_before_apply();
    let pending = tokio::spawn(async move { p.append_stream(event).await });
    pause.reached().await;
    store.fail_write(1);
    pause.resume();

    pending.await.unwrap().unwrap();
    let ids = store.inbox_append_ids();
    assert_eq!(ids.len(), 3);
    assert!(ids.iter().all(|id| *id == ids[0]));
}

#[tokio::test(start_paused = true)]
async fn a_300ms_append_can_use_the_remaining_budget() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let event = delta(SID, 1);
    let key = layout().inbox(&event.sid).unwrap();
    let pause = store.pause_after("before.stream.append", &key, 1);
    let pending = tokio::spawn(async move { p.append_stream(event).await });
    pause.reached().await;
    tick(300).await;
    pause.resume();
    pending.await.unwrap().unwrap();
    assert_eq!(count(&store, "stream.append", &key), 1);
    assert_eq!(count(&store, "stream.range", &key), 0);
}

#[tokio::test(start_paused = true)]
async fn budget_expiry_returns_unknown_without_sending_a_second_id() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let event = delta(SID, 1);
    let key = layout().inbox(&event.sid).unwrap();
    let pause = store.pause_after("before.stream.append", &key, 1);
    let pending = tokio::spawn(async move { p.append_stream(event).await });
    pause.reached().await;
    assert!(matches!(pending.await.unwrap(), Err(StoreError::OutcomeUnknown { .. })));
    assert_eq!(count(&store, "stream.append", &key), 1);
}

#[tokio::test(start_paused = true)]
async fn two_collisions_refresh_the_tail_without_waiting_after_selection() {
    let store = Arc::new(Recorder::default());
    let fast = provider_with_clock(&store, Arc::new(FixedInboxClock(100)));
    let slow = provider_with_clock(&store, Arc::new(FixedInboxClock(100)));
    seed(&store, SID).await;
    fast.append_stream(delta(SID, 1)).await.unwrap();
    let key = layout().inbox(&Sid(SID.into())).unwrap();
    let tail_read = store.pause_after("stream.range", &key, 2);
    let start = tokio::time::Instant::now();
    let pending = tokio::spawn(async move { slow.append_stream(delta(SID, 2)).await });
    tail_read.reached().await;
    let mid = provider_with_clock(&store, Arc::new(FixedInboxClock(101)));
    assert_eq!(mid.append_stream(delta(SID, 3)).await.unwrap().token.value, "1-101");
    tail_read.resume();
    assert_eq!(pending.await.unwrap().unwrap().token.value, "1-102");
    assert_eq!(start.elapsed(), Duration::ZERO);
    assert_eq!(
        store.inbox_append_ids(),
        [100, 100, 101, 101, 102].map(|minor| AppendId::Explicit(StreamId { major: 1, minor })),
    );
}

#[tokio::test(start_paused = true)]
async fn an_inbox_uses_the_grant_generation_and_rejects_an_older_writer() {
    let store = Arc::new(Recorder::default());
    let old = provider_with_clock(&store, Arc::new(FixedInboxClock(100)))
        .with_write_generation(std::num::NonZeroU64::new(1).unwrap(), || true);
    let active = provider_with_clock(&store, Arc::new(FixedInboxClock(10)))
        .with_write_generation(std::num::NonZeroU64::new(4).unwrap(), || true);
    seed(&store, SID).await;
    seed(&store, SID_B).await;
    let key = layout().inbox(&Sid(SID.into())).unwrap();

    assert_eq!(old.append_stream(delta(SID, 1)).await.unwrap().token.value, "1-100");
    assert_eq!(active.append_stream(delta(SID, 2)).await.unwrap().token.value, "4-10");
    assert_eq!(active.append_stream(delta(SID, 3)).await.unwrap().token.value, "4-11");
    assert_eq!(
        old.append_stream(delta(SID, 4)).await,
        Err(StoreError::NotApplied { code: "cell_write_fenced".into() }),
    );

    let entries = store.model.range(
        &key, Bound::Unbounded, Bound::Unbounded, NonZeroU32::new(10).unwrap(), false,
    ).await.unwrap().entries;
    let actual: Vec<_> = entries.into_iter().map(|row| (row.id.major, row.id.minor)).collect();
    assert_eq!(actual, [(1, 100), (4, 10), (4, 11)]);
    assert_eq!(count(&store, "stream.append", &key), 5);
    assert_eq!(
        old.append_stream(delta(SID_B, 1)).await,
        Err(StoreError::NotApplied { code: "cell_write_fenced".into() }),
    );
    let second_key = layout().inbox(&Sid(SID_B.into())).unwrap();
    assert_eq!(count(&store, "stream.append", &second_key), 0);
}

#[tokio::test(start_paused = true)]
async fn revoked_callback_does_not_mutate_the_inbox_and_remains_fenced_after_retry() {
    let store = Arc::new(Recorder::default());
    let permitted = Arc::new(std::sync::atomic::AtomicBool::new(true));
    let active = provider_with_clock(&store, Arc::new(FixedInboxClock(10)))
        .with_write_generation(std::num::NonZeroU64::new(4).unwrap(), {
            let permitted = permitted.clone();
            move || permitted.load(std::sync::atomic::Ordering::SeqCst)
        });
    seed(&store, SID).await;

    let spec_key = layout().spec(&Sid(SID.into())).unwrap();
    let key = layout().inbox(&Sid(SID.into())).unwrap();
    let pause = store.pause_after("document.read", &spec_key, 1);
    let pending = tokio::spawn({
        let active = active.clone();
        async move { active.append_stream(delta(SID, 1)).await }
    });
    pause.reached().await;
    permitted.store(false, std::sync::atomic::Ordering::SeqCst);
    pause.resume();

    let fenced = Err(StoreError::NotApplied { code: "cell_write_fenced".into() });
    assert_eq!(pending.await.unwrap(), fenced);
    assert_eq!(active.append_stream(delta(SID, 1)).await, fenced);
    assert_eq!(count(&store, "stream.append", &key), 0);
}

#[tokio::test(start_paused = true)]
async fn closing_a_writer_does_not_let_a_pending_wake_use_its_old_grant() {
    let store = Arc::new(Recorder::default());
    let writer = provider(&store)
        .with_write_generation(std::num::NonZeroU64::new(4).unwrap(), || true);
    seed(&store, SID).await;
    writer.append_stream(delta(SID, 1)).await.unwrap();
    writer.append_stream(delta(SID, 2)).await.unwrap();
    assert_eq!(wakes(&store).await, [SID]);

    writer.clone().close_writer().await;
    tick(51).await;
    assert_eq!(wakes(&store).await, [SID]);
}

#[tokio::test(start_paused = true)]
async fn closing_a_writer_waits_for_an_admitted_write_and_rejects_new_clone_writes() {
    let store = Arc::new(Recorder::default());
    let writer = provider(&store)
        .with_write_generation(std::num::NonZeroU64::new(4).unwrap(), || true);
    seed(&store, SID).await;
    let key = layout().inbox(&Sid(SID.into())).unwrap();
    let pause = store.pause_after("before.stream.append", &key, 1);
    let outstanding = tokio::spawn({
        let writer = writer.clone();
        async move { writer.append_stream(delta(SID, 1)).await }
    });
    pause.reached().await;

    let close = writer.close_writer();
    tokio::pin!(close);
    assert!(futures::poll!(&mut close).is_pending(), "the write has not settled");
    assert_eq!(
        writer.clone().append_stream(delta(SID, 2)).await,
        Err(StoreError::NotApplied { code: "cell_write_fenced".into() }),
    );
    assert_eq!(count(&store, "stream.append", &key), 1);
    pause.resume();
    close.await;
    assert!(matches!(outstanding.await.unwrap(), Err(StoreError::OutcomeUnknown { .. })));

    let entries = store.model.range(
        &key, Bound::Unbounded, Bound::Unbounded, NonZeroU32::new(10).unwrap(), false,
    ).await.unwrap().entries;
    assert_eq!(entries.len(), 1, "only the write admitted before close may settle");
    assert_eq!(entries[0].id.major, 4);
    assert!(wakes(&store).await.is_empty());
}

#[tokio::test(start_paused = true)]
async fn first_chunks_wake_each_sid_and_later_chunks_share_a_non_sliding_trailing_timer() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    seed(&store, SID_B).await;
    p.append_stream(delta(SID, 5)).await.unwrap(); // first Delta need not be the holder's first report
    assert_eq!(wakes(&store).await, [SID]);
    p.clone().append_stream(delta(SID, 6)).await.unwrap();
    p.append_stream(delta(SID_B, 1)).await.unwrap();
    assert_eq!(wakes(&store).await, [SID, SID_B]);
    tick(40).await;
    p.append_stream(delta(SID, 7)).await.unwrap();
    p.append_stream(delta(SID_B, 2)).await.unwrap();
    assert_eq!(wakes(&store).await, [SID, SID_B]);
    tick(11).await;
    assert_eq!(
        wakes(&store).await,
        [SID, SID_B, SID],
        "new arrivals must not postpone A"
    );
    tick(40).await;
    assert_eq!(
        wakes(&store).await,
        [SID, SID_B, SID, SID_B],
        "B needs no further chunk"
    );
    p.append_stream(delta(SID, 8)).await.unwrap();
    assert_eq!(
        wakes(&store).await.len(),
        4,
        "later isolated chunk also uses the timer"
    );
    tick(51).await;
    tick(150).await;
    assert_eq!(
        wakes(&store).await,
        [SID, SID_B, SID, SID_B, SID],
        "no idle notifications"
    );
    let mut next_round = delta(SID, 1);
    next_round.event.did.0.push_str("2");
    p.append_stream(next_round.clone()).await.unwrap();
    assert_eq!(
        wakes(&store).await.len(),
        6,
        "a new dispatch gets an immediate first wake"
    );
    next_round.event.holder_epoch = HolderEpoch(2);
    p.append_stream(next_round).await.unwrap();
    assert_eq!(wakes(&store).await.len(), 7, "a new holder starts a fresh stream");
}
#[tokio::test(start_paused = true)]
async fn only_confirmed_immutable_specs_are_cached_across_delta_and_key_reports() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    assert!(p.append_stream(delta(SID, 1)).await.is_err()); // do not cache absence
    seed(&store, SID).await;
    store.clear();
    p.append_stream(delta(SID, 1)).await.unwrap();
    p.clone().append_stream(delta(SID, 2)).await.unwrap();
    assert!(matches!(
        p.admit_connector(terminal(KeyEvent::Final)).await.unwrap(),
        AdmitOutcome::Accepted(_)
    ));
    let spec_key = layout().spec(&Sid(SID.into())).unwrap();
    assert_eq!(
        count(&store, "document.read", &spec_key),
        1,
        "only one cold spec read, including validation"
    );
    assert_eq!(
        count(
            &store,
            "document.read",
            &layout().task(&delta(SID, 1).tid).unwrap()
        ),
        1,
        "key admission still checks mutable task evidence"
    );
    provider(&store).append_stream(delta(SID, 4)).await.unwrap();
    assert_eq!(
        count(&store, "document.read", &spec_key),
        2,
        "cold provider reads through"
    );
}
#[tokio::test(start_paused = true)]
async fn terminal_wake_waits_for_durable_discovery_but_never_for_the_delta_timer() {
    for key in [KeyEvent::Final, KeyEvent::Error] {
        let store = Arc::new(Recorder::default());
        let p = provider(&store);
        seed(&store, SID).await;
        p.append_stream(delta(SID, 1)).await.unwrap();
        p.append_stream(delta(SID, 2)).await.unwrap();
        let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
        let admission = tokio::spawn(async move { p.admit_connector(terminal(key)).await });
        pause.reached().await;
        assert_eq!(wakes(&store).await, [SID], "no terminal hint before coverage");
        pause.resume();
        assert!(matches!(
            admission.await.unwrap().unwrap(),
            AdmitOutcome::Accepted(_)
        ));
        assert_eq!(wakes(&store).await, [SID, SID], "immediate terminal hint");
    }
}
#[tokio::test(start_paused = true)]
async fn retry_completing_terminal_publication_after_producer_loss_notifies_immediately() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let admission = tokio::spawn(async move { p.admit_connector(terminal(KeyEvent::Final)).await });
    pause.reached().await;
    admission.abort();
    assert!(admission.await.unwrap_err().is_cancelled());
    assert!(wakes(&store).await.is_empty());
    let mut replay = terminal(KeyEvent::Final);
    let original = replay.input.hop.clone();
    replay.input.hop = HopMetadata::new(4000, Some("new-holder".into()));
    let InputBody::Agent { event } = &mut replay.input.body else { unreachable!() };
    event.holder_epoch = HolderEpoch(2);
    assert!(matches!(
        provider(&store)
            .admit_connector(replay.clone())
            .await
            .unwrap(),
        AdmitOutcome::Duplicate(_)
    ));
    let stored = provider(&store).lookup(&scope(), &replay.input.input_id).await.unwrap().unwrap();
    assert_eq!(stored.input.hop, original);
    assert_eq!(wakes(&store).await, [SID]);
    assert_eq!(
        count(
            &store,
            "stream.append",
            &layout().inbox(&Sid(SID.into())).unwrap()
        ),
        1
    );
}
async fn checkpoint_after(store: &Recorder, first: &InboxPos) -> SessionOwnership {
    let owner = SessionOwnership {
        sid: first.sid.clone(),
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
            consumed: Some(first.clone()),
            commit_seq: CommitSeq(1),
            ..Checkpoint::empty()
        },
        recovery: RecoveryMetadata {
            takeover_streak: 0,
            last_attempt: None,
            last_active_at: TimestampMillis(100),
        },
    };
    store
        .model
        .create_document(
            &layout().ckpt(&owner.sid).unwrap(),
            &serde_json::to_value(envelope).unwrap(),
        )
        .await
        .unwrap();
    owner
}
fn page_request() -> PageRequest {
    PageRequest {
        after: None,
        limit: NonZeroU32::new(32).unwrap(),
    }
}
async fn repair_from_checkpoint(store: &Arc<Recorder>, first: &InboxPos) -> Vec<InputBody> {
    // A fresh provider gets no SID from the caller and receives no wake. It must
    // discover the SID, prefilter against the checkpoint, and deliver its suffix.
    let recovered = provider(store);
    let page = recovered
        .enumerate_pending(ShardId(42), page_request())
        .await
        .unwrap();
    assert_eq!(page.items, [first.sid.clone()]);
    let sid = &page.items[0];
    assert!(recovered.has_unconsumed(sid, Some(first)).await.unwrap());
    let mut feed = recovered.open(ShardId(42)).await.unwrap();
    feed.watch(sid.clone(), Some(first.clone())).await.unwrap();
    let batch = feed
        .next(
            ReadLimits {
                max_sessions: NonZeroU32::MIN,
                max_entries: NonZeroU32::new(32).unwrap(),
                max_bytes: NonZeroU32::new(1024 * 1024).unwrap(),
            },
            Duration::ZERO,
        )
        .await
        .unwrap();
    assert!(batch.failures.is_empty(), "{:?}", batch.failures);
    let [session]: [SessionBatch; 1] = batch.sessions.try_into().unwrap();
    assert_eq!(&session.sid, sid);
    session.entries.into_iter().map(|row| row.body).collect()
}
#[tokio::test(start_paused = true)]
async fn a_lost_timer_cannot_let_a_stale_drain_settle_or_hide_an_ordered_delta() {
    let store = Arc::new(Recorder::default());
    seed(&store, SID).await;
    let p = provider(&store);
    let first = p.append_stream(delta(SID, 1)).await.unwrap();
    let owner = checkpoint_after(&store, &first).await;
    let ScheduleObservation::Observed(observed) = p.observe(&owner).await.unwrap() else {
        panic!("not sealed")
    };
    assert!(!p.has_unconsumed(&owner.sid, Some(&first)).await.unwrap());
    for n in 2..=8 {
        p.append_stream(delta(SID, n)).await.unwrap();
    }
    assert_eq!(
        p.settle(SettleSession {
            owner,
            observed,
            next_check: None
        })
        .await
        .unwrap(),
        SettleOutcome::NeedsRecheck
    );
    drop(p);
    tick(300_000).await; // no repair, wake reader, producer retry or intervening traffic
    assert_eq!(wakes(&store).await, [SID], "producer lost before trailing flush");
    let expected: Vec<_> = (2..=8)
        .map(|n| InputBody::Agent {
            event: delta(SID, n).event,
        })
        .collect();
    assert_eq!(repair_from_checkpoint(&store, &first).await, expected);
}
#[tokio::test(start_paused = true)]
async fn already_settled_sid_is_registered_again_even_if_all_later_wakes_are_lost() {
    for key in [None, Some(KeyEvent::Final), Some(KeyEvent::Error)] {
        let store = Arc::new(Recorder::default());
        seed(&store, SID).await;
        let p = provider(&store);
        let first = p.append_stream(delta(SID, 1)).await.unwrap();
        let owner = checkpoint_after(&store, &first).await;
        let ScheduleObservation::Observed(observed) = p.observe(&owner).await.unwrap() else {
            panic!("not sealed")
        };
        assert!(!p.has_unconsumed(&owner.sid, Some(&first)).await.unwrap());
        assert_eq!(
            p.settle(SettleSession {
                owner,
                observed,
                next_check: None
            })
            .await
            .unwrap(),
            SettleOutcome::Applied
        );
        assert!(
            p.enumerate_pending(ShardId(42), page_request())
                .await
                .unwrap()
                .items
                .is_empty(),
            "no old anchor"
        );
        // Only one new input per case: a later terminal must not mask an unregistered Delta.
        let expected = if let Some(key) = key {
            let r = terminal(key);
            let body = r.input.body.clone();
            assert!(matches!(
                p.admit_connector(r).await.unwrap(),
                AdmitOutcome::Accepted(_)
            ));
            assert_eq!(wakes(&store).await, [SID, SID]);
            body
        } else {
            let d = delta(SID, 2);
            p.append_stream(d.clone()).await.unwrap();
            assert_eq!(wakes(&store).await, [SID]);
            InputBody::Agent { event: d.event }
        };
        drop(p); // lose the Delta timer; any terminal hint is trimmed before delivery
        store
            .model
            .trim(&layout().wake(ShardId(42)), TrimPolicy::MaxLen(0))
            .await
            .unwrap();
        tick(300_000).await;
        assert!(wakes(&store).await.is_empty());
        assert_eq!(repair_from_checkpoint(&store, &first).await, [expected]);
    }
}
#[tokio::test(start_paused = true)]
async fn later_delta_does_not_succeed_or_notify_on_unconfirmed_registration() {
    let store = Arc::new(Recorder::default());
    seed(&store, SID).await;
    let p = provider(&store);
    p.append_stream(delta(SID, 1)).await.unwrap();
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let producer = p.clone();
    let append = tokio::spawn(async move { producer.append_stream(delta(SID, 2)).await });
    pause.reached().await;
    store.fail_write(1);
    pause.resume();
    assert!(matches!(
        append.await.unwrap(),
        Err(StoreError::OutcomeUnknown { .. })
    ));
    tick(51).await;
    assert_eq!(wakes(&store).await, [SID]);
}

#[tokio::test(start_paused = true)]
async fn delta_arriving_during_trailing_wake_io_gets_its_own_timer() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    p.append_stream(delta(SID, 1)).await.unwrap();
    p.append_stream(delta(SID, 2)).await.unwrap();
    assert_eq!(wakes(&store).await, [SID], "second chunk is covered by the timer");
    let pause = store.pause_after("stream.append", &layout().wake(ShardId(42)), 1);
    tick(51).await;
    assert_eq!(wakes(&store).await.len(), 2);
    // The timer's wake has hit storage but its reply is still in flight.
    // A reader can already have drained and be going back to sleep.
    pause.reached().await;
    p.append_stream(delta(SID, 3)).await.unwrap();
    pause.resume();
    assert_eq!(wakes(&store).await.len(), 2);
    tick(51).await;
    assert_eq!(wakes(&store).await.len(), 3);
}

#[tokio::test(start_paused = true)]
async fn overlapping_dispatches_on_one_sid_have_leading_hints_but_share_one_trailing_hint() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    for seq in [1, 2, 3] {
        for did in ["a", "b"] {
            let mut d = delta(SID, seq);
            d.event.did.0.push_str(did);
            p.append_stream(d).await.unwrap();
        }
    }
    assert_eq!(wakes(&store).await.len(), 2);
    tick(51).await;
    assert_eq!(wakes(&store).await.len(), 3);
    for (seq, kind) in [
        (4, AgentEventKind::Stream),
        (5, AgentEventKind::Stream),
        (6, AgentEventKind::Stream),
    ] {
        let mut d = delta(SID, seq);
        d.event.kind = kind;
        p.append_stream(d).await.unwrap();
    }
    assert_eq!(
        wakes(&store).await.len(),
        6,
        "other intermediate reports keep their immediate hints"
    );
}

#[test]
fn canceled_timer_releases_its_sid_registration_for_a_surviving_producer() {
    let runtime = || {
        tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .start_paused(true)
            .build()
            .unwrap()
    };
    let store = Arc::new(Recorder::default());
    let rt = runtime();
    let p = rt.block_on(async {
        let p = provider(&store);
        seed(&store, SID).await;
        p.append_stream(delta(SID, 1)).await.unwrap();
        p.append_stream(delta(SID, 2)).await.unwrap();
        assert_eq!(wakes(&store).await, [SID]);
        p
    });
    drop(rt); // cancel a registered timer without dropping the producer
    runtime().block_on(async {
        p.append_stream(delta(SID, 3)).await.unwrap();
        assert_eq!(wakes(&store).await, [SID]);
        tick(51).await;
        assert_eq!(wakes(&store).await, [SID, SID]);
    });
}

#[tokio::test(start_paused = true)]
async fn saturated_timer_budget_still_coalesces_a_hot_sid() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    for n in 0..128 {
        let sid = format!("s0042.hot{n}");
        seed(&store, &sid).await;
        p.append_stream(delta(&sid, 1)).await.unwrap();
        p.append_stream(delta(&sid, 2)).await.unwrap();
    }
    seed(&store, SID).await;
    p.append_stream(delta(SID, 1)).await.unwrap();
    let wake_key = layout().wake(ShardId(42));
    assert_eq!(count(&store, "stream.append", &wake_key), 129);
    let pressure = {
        let p = p.clone();
        tokio::spawn(async move { p.append_stream(delta(SID, 2)).await })
    };
    tokio::task::yield_now().await;
    p.append_stream(delta(SID, 3)).await.unwrap();
    assert_eq!(
        count(&store, "stream.append", &wake_key),
        129,
        "no per-chunk wakes at saturation"
    );
    tick(51).await;
    pressure.await.unwrap().unwrap();
    assert_eq!(
        count(&store, "stream.append", &wake_key),
        258,
        "one trailing hint per SID"
    );
}

#[tokio::test(start_paused = true)]
async fn warm_burst_reduces_wake_writes_but_keeps_one_activation_per_row() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    seed(&store, SID).await;
    let sid = Sid(SID.into());
    let spec = layout().spec(&sid).unwrap();
    let schedule = layout().schedule(&sid).unwrap();
    let inbox = layout().inbox(&sid).unwrap();
    let active = layout().active(ShardId(42));
    let wake = layout().wake(ShardId(42));
    p.append_stream(delta(SID, 1)).await.unwrap();
    assert_eq!(count(&store, "document.read", &spec), 1);
    assert_eq!(count(&store, "stream.append", &wake), 1);
    store.clear();
    for seq in 2..=9 {
        p.append_stream(delta(SID, seq)).await.unwrap();
    }
    assert_eq!(count(&store, "document.read", &spec), 0);
    assert_eq!(count(&store, "stream.append", &inbox), 8);
    assert_eq!(count(&store, "document.read", &schedule), 16);
    assert_eq!(count(&store, "document.replace", &schedule), 16);
    assert_eq!(count(&store, "zset.add", &active), 8);
    assert_eq!(count(&store, "stream.append", &wake), 0);
    tick(50).await;
    assert_eq!(count(&store, "stream.append", &wake), 1);
    assert_eq!(count(&store, "stream.trim", &wake), 0);
}

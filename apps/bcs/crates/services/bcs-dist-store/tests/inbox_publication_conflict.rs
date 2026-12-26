//! A schedule replaced by another writer during discovery publication is a
//! normal conflict: the publisher rereads and confirms the current revision
//! inside one bounded episode instead of reporting an accepted input as unknown.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]
mod common;
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_dist_store::{budget::SharedScanBudget, inbox::*, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::{common::*, inbox::*, session::*};
use bcs_store_api::{document::DocumentStorePlugin, stream::StreamStorePlugin, zset::*};
use common::*;
use std::{
    num::NonZeroU32,
    ops::Bound,
    sync::{Arc, atomic::{AtomicUsize, Ordering}},
    time::{Duration, Instant},
};

fn layout() -> KeyLayout {
    KeyLayout::new("test", "publication-conflict").unwrap()
}
fn sid() -> Sid {
    Sid(SID.into())
}
fn provider_over(store: &Arc<Recorder>, zset: Arc<dyn ZSetStorePlugin>) -> StoreInboxProducer {
    StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(), zset, store.clone(), layout(), Arc::new(FixedClock(100)),
        InboxProducerConfig::new(BackendId("model".into())),
    ).unwrap()
}
fn provider(store: &Arc<Recorder>) -> StoreInboxProducer {
    provider_over(store, store.clone())
}
fn request(id: &str) -> AdmitRequest {
    AdmitRequest {
        scope: scope(), input: user_input(id, "hello"),
        create_session: Some(spec("g")), create_task: Some(task()),
    }
}
fn cancel(id: &str) -> AdmitRequest {
    let body = InputBody::Cancel { reason: None };
    let mut input = user_input(id, "");
    input.business_digest = bcs_dist_store::identity::digest_json(&serde_json::to_value(&body).unwrap());
    input.body = body;
    AdmitRequest { scope: scope(), input, create_session: None, create_task: None }
}
fn delta(seq: u64) -> AppendAgentEvent {
    AppendAgentEvent {
        hop: HopMetadata::new(3000, None),
        sid: sid(),
        tid: Tid(TID.into()),
        event: AgentEvent {
            retry_refused: false,
            did: Did(format!("{TID}.d")),
            holder_epoch: HolderEpoch(1),
            seq: InputSeq(seq),
            kind: AgentEventKind::ArtifactDelta,
            remote_event_id: None,
            payload: Payload::Inline(serde_json::json!("chunk")),
        },
    }
}
fn all() -> PageRequest {
    PageRequest { after: None, limit: NonZeroU32::new(32).unwrap() }
}
async fn inbox(store: &Recorder) -> Vec<InputEnvelope> {
    StreamStorePlugin::range(&store.model, &layout().inbox(&sid()).unwrap(), Bound::Unbounded, Bound::Unbounded,
        NonZeroU32::new(64).unwrap(), false).await.unwrap().entries.iter()
        .map(|row| bcs_dist_store::codec::decode_inbox_entry(&sid(), &row.fields).unwrap())
        .collect()
}
async fn schedule(store: &Recorder) -> serde_json::Value {
    store.model.read_document(&layout().schedule(&sid()).unwrap()).await.unwrap().unwrap().value
}
/// Revisions of the Session that still have a member in the `active` index.
async fn active_revisions(store: &Recorder) -> Vec<u64> {
    ZSetStorePlugin::range(&store.model, &layout().active(ShardId(42)), &ZSetRange {
        min: Bound::Unbounded, max: Bound::Unbounded, after: None, limit: NonZeroU32::new(128).unwrap(),
    }).await.unwrap().iter()
        .map(|entry| serde_json::from_str::<(Sid, u64, TimestampMillis)>(&entry.member).unwrap())
        .filter(|(member, _, _)| member == &sid())
        .map(|(_, revision, _)| revision)
        .collect()
}
async fn owner(store: &Recorder, p: &StoreInboxProducer) -> SessionOwnership {
    let owner = SessionOwnership {
        sid: sid(),
        shard: ShardId(42),
        owner: ShardOwner {
            instance: Instance { node: "worker".into(), incarnation: "one".into() },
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
            downstream_contexts: Default::default(),
            pending_cancel_did: None,
            runner_state: None,
            dispatch_seq: Default::default(),
            deadlines: vec![],
            deadline_history: Default::default(),
            view_drafts: Default::default(),
            last_event_id: None,
            outbox: None,
        },
        recovery: RecoveryMetadata { takeover_streak: 0, last_attempt: None, last_active_at: TimestampMillis(100) },
    };
    store.create_document(&layout().ckpt(&owner.sid).unwrap(), &serde_json::to_value(envelope).unwrap())
        .await.unwrap();
    assert!(matches!(p.observe(&owner).await.unwrap(), ScheduleObservation::Observed(_)));
    owner
}

#[tokio::test]
async fn admission_overtaken_during_publication_is_accepted() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    // A has a durable decision and is held before its discovery index write.
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let held = p.clone();
    let first = tokio::spawn(async move { held.admit(request("first")).await });
    pause.reached().await;
    // B registers, decides, publishes and releases on the same Session meanwhile.
    let newer = provider(&store);
    assert!(matches!(newer.admit(request("second")).await.unwrap(), AdmitOutcome::Accepted(_)));
    pause.resume();
    let first = first.await.unwrap();
    assert!(matches!(first, Ok(AdmitOutcome::Accepted(_))), "{first:?}");

    let ids: Vec<_> = inbox(&store).await.into_iter().map(|input| input.input_id.0).collect();
    assert_eq!(ids, ["first", "second"], "one Inbox row for each admission");
    let stored = schedule(&store).await;
    assert_eq!(stored["activation"], 2, "the conflict retry must not activate again");
    assert_eq!(stored["retire_before"], 2);
    assert_eq!(stored["slots"], serde_json::json!({}), "both accepted slots are released");
    assert_eq!(active_revisions(&store).await, [1, 2], "the overtaken index write still arrived");

    // The late entry of the older revision is retired by the ordinary scan path.
    let restarted = provider(&store);
    assert_eq!(restarted.enumerate_pending(ShardId(42), all()).await.unwrap().items, vec![sid()]);
    owner(&store, &restarted).await;
    restarted.enumerate_pending(ShardId(42), all()).await.unwrap();
    assert_eq!(active_revisions(&store).await, [2], "one live member remains after cleanup");
    assert_eq!(restarted.due(ShardId(42), TimestampMillis(100), all()).await.unwrap().items, vec![sid()]);
    assert!(matches!(restarted.admit(request("first")).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(inbox(&store).await.len(), 2);
}

#[tokio::test]
async fn cancel_overtaken_by_an_agent_event_is_accepted() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    assert!(matches!(p.admit(request("start")).await.unwrap(), AdmitOutcome::Accepted(_)));
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let held = p.clone();
    let canceling = tokio::spawn(async move { held.admit(cancel("cancel")).await });
    pause.reached().await;
    // The running agent reports output on the same Session; its append activates the schedule.
    p.append_stream(delta(1)).await.expect("the agent event is appended");
    pause.resume();
    let answer = canceling.await.unwrap();
    assert!(matches!(answer, Ok(AdmitOutcome::Accepted(_))), "{answer:?}");

    let rows = inbox(&store).await;
    assert_eq!(rows.len(), 3, "start, cancel and one agent event");
    assert_eq!(rows.iter().filter(|input| matches!(input.body, InputBody::Cancel { .. })).count(), 1);
    let stored = schedule(&store).await;
    assert_eq!(stored["activation"], 3, "start, cancel and the agent event activate once each");
    assert_eq!(stored["retire_before"], 3);
    assert!(matches!(p.admit(cancel("cancel")).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(inbox(&store).await.len(), 3, "the duplicate appended nothing");
    assert_eq!(p.due(ShardId(42), TimestampMillis(100), all()).await.unwrap().items, vec![sid()]);
}

#[tokio::test]
async fn settlement_overtaken_during_publication_is_applied() {
    let store = Arc::new(Recorder::default());
    let p = provider(&store);
    p.admit(request("first")).await.unwrap();
    let o = owner(&store, &p).await;
    let ScheduleObservation::Observed(token) = p.observe(&o).await.unwrap() else { panic!() };
    // The settlement CAS is durable; its future-check publication is held.
    let pause = store.pause_after("before.zset.add", &layout().active(ShardId(42)), 1);
    let settling = p.clone();
    let settle = tokio::spawn(async move {
        settling.settle(SettleSession { owner: o, observed: token, next_check: Some(TimestampMillis(60_000)) }).await
    });
    pause.reached().await;
    assert!(matches!(p.admit(request("second")).await.unwrap(), AdmitOutcome::Accepted(_)));
    pause.resume();
    assert_eq!(settle.await.unwrap(), Ok(SettleOutcome::Applied));
    let stored = schedule(&store).await;
    assert_eq!(stored["activation"], 3, "admission, settlement, admission");
    assert_eq!(stored["retire_before"], 3);
    assert_eq!(p.due(ShardId(42), TimestampMillis(100), all()).await.unwrap().items, vec![sid()],
        "the newer input stays due now");
}

/// Replaces the schedule, as an activation whose own publication has not run
/// yet, just before each of the next `conflicts` discovery index writes.
struct ContendedIndex {
    store: Arc<Recorder>,
    conflicts: AtomicUsize,
    writes: AtomicUsize,
}
impl ContendedIndex {
    async fn activate(&self) {
        let key = layout().schedule(&sid()).unwrap();
        let mut stored = self.store.model.read_document(&key).await.unwrap().unwrap();
        stored.value["activation"] = (stored.value["activation"].as_u64().unwrap() + 1).into();
        self.store.model.replace_document(&key, stored.version, &stored.value).await.unwrap();
    }
}
impl bcs_store_api::StorePlugin for ContendedIndex {
    fn supports(&self, capability: bcs_store_api::StoreCapability) -> bool {
        self.store.supports(capability)
    }
}
#[async_trait]
impl ZSetStorePlugin for ContendedIndex {
    async fn add(&self, key: &str, entries: &[ZSetEntry], mode: ZAddMode) -> bcs_store_api::StoreResult<u64> {
        self.writes.fetch_add(1, Ordering::Relaxed);
        if self.conflicts.fetch_update(Ordering::Relaxed, Ordering::Relaxed, |left| left.checked_sub(1)).is_ok() {
            self.activate().await;
        }
        self.store.add(key, entries, mode).await
    }
    async fn remove(&self, key: &str, members: &[String]) -> bcs_store_api::StoreResult<u64> {
        self.store.remove(key, members).await
    }
    async fn range(&self, key: &str, range: &ZSetRange) -> bcs_store_api::StoreResult<Vec<ZSetEntry>> {
        ZSetStorePlugin::range(self.store.as_ref(), key, range).await
    }
    async fn snapshot(&self, key: &str, range: &ZSetRange) -> bcs_store_api::StoreResult<ZSetSnapshot> {
        self.store.snapshot(key, range).await
    }
    async fn update_if_version(
        &self, key: &str, expected: Option<bcs_store_api::Version>, mutations: &[ZSetMutation],
    ) -> bcs_store_api::StoreResult<bcs_store_api::WriteOutcome> {
        self.store.update_if_version(key, expected, mutations).await
    }
}
fn contended(conflicts: usize) -> (Arc<Recorder>, Arc<ContendedIndex>, StoreInboxProducer) {
    let store = Arc::new(Recorder::default());
    let index = Arc::new(ContendedIndex {
        store: store.clone(), conflicts: AtomicUsize::new(conflicts), writes: AtomicUsize::new(0),
    });
    let p = provider_over(&store, index.clone());
    (store, index, p)
}

#[tokio::test]
async fn unconfirmed_newer_revision_is_published_by_the_conflict_retry() {
    let (store, index, p) = contended(1);
    let outcome = p.admit(request("first")).await;
    assert!(matches!(outcome, Ok(AdmitOutcome::Accepted(_))), "{outcome:?}");
    assert_eq!(index.writes.load(Ordering::Relaxed), 2, "one index write for each revision read");
    let stored = schedule(&store).await;
    assert_eq!(stored["activation"], 2);
    assert_eq!(stored["retire_before"], 2, "success requires coverage of the current revision");
    assert_eq!(active_revisions(&store).await, [1, 2]);
    assert_eq!(inbox(&store).await.len(), 1);
    assert_eq!(p.enumerate_pending(ShardId(42), all()).await.unwrap().items, vec![sid()]);
    assert_eq!(active_revisions(&store).await, [2], "the covered older revision is retired");
}

#[tokio::test]
async fn schedule_replaced_on_every_attempt_exhausts_one_publication_episode() {
    let (store, index, p) = contended(usize::MAX);
    let started = Instant::now();
    let outcome = p.admit(request("busy")).await;
    let elapsed = started.elapsed();
    assert!(matches!(outcome, Err(StoreError::OutcomeUnknown { .. })), "{outcome:?}");
    assert!(elapsed < Duration::from_millis(500), "episode budget was refreshed: {elapsed:?}");
    let attempts = index.writes.load(Ordering::Relaxed);
    assert!((2..=8).contains(&attempts), "bounded conflict retries, got {attempts}");
    let stored = schedule(&store).await;
    assert_eq!(stored["activation"], 1 + attempts as u64, "only the other writer activated");
    assert_eq!(stored["retire_before"], 0, "no coverage was confirmed");
    assert_eq!(stored["slots"].as_object().unwrap().len(), 1, "an unconfirmed slot is not released");

    index.conflicts.store(0, Ordering::Relaxed);
    assert!(matches!(p.admit(request("busy")).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(inbox(&store).await.len(), 1, "neither the retries nor the replay appended again");
    let stored = schedule(&store).await;
    assert_eq!(stored["activation"], 1 + attempts as u64, "the replay must not activate again");
    assert_eq!(stored["retire_before"], stored["activation"]);
    assert_eq!(p.enumerate_pending(ShardId(42), all()).await.unwrap().items, vec![sid()]);
}

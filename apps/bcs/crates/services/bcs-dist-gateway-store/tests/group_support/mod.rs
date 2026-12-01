//! Shared fixture of the strict group A2A plane over the same in-memory store
//! model the crate's other tests use: a fake strict archive (plan T7) that
//! serves exactly the terminal proofs a test installs — the store re-verifies
//! every field, so installing inconsistent facts is a refusal, never a false
//! grant — plus the checkpoint/session/task index a real Worker would have
//! written for a licensed strict round, and the committed TaskFeed the
//! Gateway's strict follow path wraps.
#![allow(dead_code, reason = "shared group test support")]
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

use crate::common::{MemoryBlobs, MemoryResults, NOW, eid, layout, scope};
use async_trait::async_trait;
use bcs_dist_gateway_store::{GatewayStoreConfig, StoreTaskReader};
use bcs_dist_model::*;
use bcs_dist_store::codec::{encode_json, stream_id};
use bcs_dist_store::layout::KeyLayout;
use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedConfig, TaskFeedStores};
use bcs_service_api::port::repo::distributed::common::{EffectSource, IdempotentWrite, StoreError};
use bcs_service_api::port::repo::distributed::group_round::StrictLicense;
use bcs_service_api::port::repo::distributed::result::{
    ArchiveGrants, ArchivedTaskView, ProjectionCheck, SavedArchive, TaskArchiveRepoPort,
    TaskFinalArchive,
};
use bcs_store_api::document::DocumentStorePlugin;
use bcs_store_api::json::{JsonMutation, JsonStorePlugin};
use bcs_store_api::stream::{AppendId, StreamStorePlugin};
use bcs_store_api::zset::{ZAddMode, ZSetEntry, ZSetStorePlugin};
use bcs_store_api::{Expiry, WriteCondition};
use bcs_test_support::store_model::Model;
use std::collections::{BTreeMap, HashMap};
use std::num::{NonZeroU32, NonZeroU64};
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::{Arc, Mutex};

/// The published group every strict session of this fixture targets.
pub const GROUP: &str = "grp-research-01";
/// One strict session's task id helper: `s0042.g<16 hex>` namespaces.
pub fn gsid(n: u32) -> Sid {
    Sid(format!("s0042.g{n:016x}"))
}

pub fn group() -> GroupId {
    GroupId(GROUP.into())
}

/// One strict round's installed authority: the sealed proof and the archive
/// row the fake serves. The store checks every field against both.
pub struct StrictRound {
    pub proof: TerminalProof,
    pub archive: TaskFinalArchive,
    pub check: ProjectionCheck,
}

#[derive(Default)]
pub struct FakeArchive {
    rounds: Mutex<HashMap<String, StrictRound>>,
    proof_reads: std::sync::atomic::AtomicUsize,
}

impl FakeArchive {
    pub fn install(&self, round: StrictRound) {
        self.rounds
            .lock()
            .unwrap()
            .insert(round.archive.round.tid.0.clone(), round);
    }
    /// How many terminal-authority reads the store performed.
    pub fn terminal_proof_reads(&self) -> usize {
        self.proof_reads.load(Ordering::SeqCst)
    }
}

fn unused() -> StoreError {
    StoreError::NotApplied {
        code: "fake_archive_write_unsupported".into(),
    }
}

#[async_trait]
impl TaskArchiveRepoPort for FakeArchive {
    async fn archive_final(
        &self,
        _source: EffectSource,
        _archive: TaskFinalArchive,
    ) -> Result<SavedArchive, StoreError> {
        Err(unused())
    }
    async fn get_archived(
        &self,
        _grants: &ArchiveGrants,
        scope: &TaskScope,
        group: &GroupId,
        tid: &Tid,
    ) -> Result<Option<ArchivedTaskView>, StoreError> {
        let rounds = self.rounds.lock().unwrap();
        Ok(rounds
            .get(&tid.0)
            .filter(|round| round.archive.round.scope == *scope && round.archive.round.group == *group)
            .map(|round| ArchivedTaskView::Committed {
                archive: round.archive.clone(),
                check: round.check.clone(),
            }))
    }
    async fn list_archived_tasks(
        &self,
        _grants: &ArchiveGrants,
        _scope: &TaskScope,
        _group: &GroupId,
        _offset: u32,
        _limit: NonZeroU32,
    ) -> Result<Vec<Tid>, StoreError> {
        Err(unused())
    }
    async fn task_artifacts(
        &self,
        _grants: &ArchiveGrants,
        _scope: &TaskScope,
        _group: &GroupId,
        _tids: &[Tid],
    ) -> Result<Vec<(Tid, ArtifactPart)>, StoreError> {
        Err(unused())
    }
    async fn read_task_result(
        &self,
        _grants: &ArchiveGrants,
        _scope: &TaskScope,
        _group: &GroupId,
        _tid: &Tid,
        _limit: NonZeroU32,
    ) -> Result<Option<(Vec<u8>, u64)>, StoreError> {
        Err(unused())
    }
    async fn mark_task_expired(
        &self,
        _scope: &TaskScope,
        _group: &GroupId,
        _tid: &Tid,
    ) -> Result<IdempotentWrite, StoreError> {
        Err(unused())
    }
    async fn reclaim_expired(
        &self,
        _scope: &TaskScope,
        _group: &GroupId,
        _tid: &Tid,
    ) -> Result<IdempotentWrite, StoreError> {
        Err(unused())
    }
    async fn confirm_terminal_proof(
        &self,
        _scope: &TaskScope,
        _group: &GroupId,
        _tid: &Tid,
        _proof: &TerminalProof,
    ) -> Result<IdempotentWrite, StoreError> {
        Err(unused())
    }
    async fn get_terminal_proof(
        &self,
        _grants: &ArchiveGrants,
        scope: &TaskScope,
        group: &GroupId,
        tid: &Tid,
    ) -> Result<Option<TerminalProof>, StoreError> {
        self.proof_reads.fetch_add(1, Ordering::SeqCst);
        let rounds = self.rounds.lock().unwrap();
        Ok(rounds
            .get(&tid.0)
            .filter(|round| round.proof.key.scope == *scope && round.proof.key.group == *group)
            .map(|round| round.proof.clone()))
    }
}

/// The whole strict plane: store model, fake archive, committed feed and the
/// reader wired with group archives (`StoreTaskReader::with_group_archives`),
/// plus cursor signing and a clock the test advances explicitly.
pub struct GroupFixture {
    pub model: Arc<Model>,
    pub results: Arc<MemoryResults>,
    pub blobs: Arc<MemoryBlobs>,
    pub archive: Arc<FakeArchive>,
    pub feed: Arc<StoreTaskFeed>,
    pub reader: StoreTaskReader,
    pub clock: Arc<AtomicI64>,
}

impl GroupFixture {
    pub fn now(&self) -> i64 {
        self.clock.load(Ordering::SeqCst)
    }
    pub fn advance_clock(&self, millis: i64) {
        self.clock.fetch_add(millis, Ordering::SeqCst);
    }
}

pub fn group_fixture() -> GroupFixture {
    group_fixture_built(true, None, |_| ())
}

pub fn group_fixture_without_projections() -> GroupFixture {
    group_fixture_built(false, None, |_| ())
}

pub fn group_fixture_with(tune: impl FnOnce(&mut GatewayStoreConfig)) -> GroupFixture {
    group_fixture_built(true, None, tune)
}

/// The reader's document store wraps the fixture's model with the decorator
/// the test supplies, so a test can race the document CAS deterministically.
pub fn group_fixture_on(
    wrap: impl Fn(Arc<Model>) -> Arc<dyn DocumentStorePlugin>,
) -> GroupFixture {
    group_fixture_built(
        true,
        Some(&wrap as &dyn Fn(Arc<Model>) -> Arc<dyn DocumentStorePlugin>),
        |_| (),
    )
}

fn group_fixture_built(
    projections: bool,
    wrap: Option<&dyn Fn(Arc<Model>) -> Arc<dyn DocumentStorePlugin>>,
    tune: impl FnOnce(&mut GatewayStoreConfig),
) -> GroupFixture {
    let model = Arc::new(Model::default());
    let results = Arc::new(MemoryResults::default());
    let blobs = Arc::new(MemoryBlobs::default());
    let feed = Arc::new(
        StoreTaskFeed::new(
            TaskFeedStores {
                documents: model.clone(),
                streams: model.clone(),
                index: model.clone(),
                blobs: blobs.clone(),
                results: results.clone(),
            },
            Arc::new(bcs_dist_projection::OutputProjectionService),
            layout(),
            TaskFeedConfig::default(),
        )
        .unwrap(),
    );
    let archive = Arc::new(FakeArchive::default());
    let clock = Arc::new(AtomicI64::new(NOW));
    let mut config = GatewayStoreConfig::new(BackendId("tbase".into()));
    config.cursor_signing_key = Some(vec![42; 32]);
    {
        let clock = clock.clone();
        config.now = Arc::new(move || TimestampMillis(clock.load(Ordering::SeqCst)));
    }
    tune(&mut config);
    let documents: Arc<dyn DocumentStorePlugin> = match wrap {
        Some(wrap) => wrap(model.clone()),
        None => model.clone(),
    };
    let reader = StoreTaskReader::with_group_archives(
        documents,
        model.clone(),
        model.clone(),
        results.clone(),
        layout(),
        config,
        (archive.clone(), feed.clone()),
    )
    .unwrap();
    let reader = if projections {
        reader.with_group_projections(model.clone(), Arc::new(|payload| Box::pin(async move {
            match payload { Payload::Inline(v) => Ok(v), Payload::Ref(_) => Err(StoreError::Invalid { code: "fixture_expected_inline".into() }) }
        }))).unwrap()
    } else {
        reader
    };
    GroupFixture {
        model,
        results,
        blobs,
        archive,
        feed,
        reader,
        clock,
    }
}

/// The strict license of a session's current round (plan T2 shape).
pub fn license(sid: &Sid, tid: &Tid) -> StrictLicense {
    StrictLicense {
        schema_version: 1,
        history_cut: None,
        scope: scope(),
        group: group(),
        sid: sid.clone(),
        tid: tid.clone(),
        generation: NonZeroU64::new(5).unwrap(),
        request_id: "round-request".into(),
        request_digest: "sha256:round".into(),
    }
}

/// The session spec frozen at the group's publication (plan T8 index input).
pub fn group_spec(sid: &Sid) -> SessionSpec {
    SessionSpec {
        schema_version: 1,
        sid: sid.clone(),
        shard: KeyLayout::shard_of(sid).unwrap(),
        scope: scope(),
        target: SessionTarget::Group { group: group() },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "7".into(),
            digest: Digest("sha256:ab12".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: vec![],
        limits: SessionLimits {
            max_queued_tasks: 16,
            max_task_steps: 200,
            task_timeout_millis: 1_800_000,
            max_inline_bytes: 65_536,
        },
        digest: Digest("sha256:3f1a".into()),
        created_at: TimestampMillis(NOW),
    }
}

pub fn group_snapshot(
    sid: &Sid,
    tid: &Tid,
    status: TaskStatus,
    created_at: i64,
    updated_at: i64,
    payload: serde_json::Value,
) -> TaskSnapshot {
    TaskSnapshot {
        deadline: None,
        schema_version: 1,
        scope: scope(),
        sid: sid.clone(),
        tid: tid.clone(),
        content: TaskContent {
            status,
            interactions: vec![],
            snapshot: Payload::Inline(payload),
            result_ref: None,
        },
        output_limits: PHASE_ONE_OUTPUT_LIMITS,
        output_usage: OutputUsage::default(),
        snapshot_event_id: None,
        created_at: TimestampMillis(created_at),
        updated_at: TimestampMillis(updated_at),
        source_commit: CommitSeq(1),
    }
}

pub fn final_record(sid: &Sid, tid: &Tid, status: TerminalStatus, finalized_at: i64) -> FinalTaskRecord {
    FinalTaskRecord {
        schema_version: 1,
        scope: scope(),
        sid: sid.clone(),
        tid: tid.clone(),
        status,
        snapshot: Payload::Inline(serde_json::json!({"format_version": 1, "units": []})),
        result: Payload::Inline(serde_json::json!("done")),
        source_commit: CommitSeq(9),
        finalized_at: TimestampMillis(finalized_at),
    }
}

/// Publishes one archived strict round: final record in the result store, its
/// bytes under the immutable result reference, and the sealed authority in the
/// fake archive. Returns the proof the checkpoint retains.
pub fn install_round(
    f: &GroupFixture,
    sid: &Sid,
    tid: &Tid,
    generation: NonZeroU64,
    record: FinalTaskRecord,
    history: Vec<OutputEvent>,
) -> TerminalProof {
    let result_ref = bcs_dist_store::archive::result_blob_reference(&record).unwrap();
    f.results.put(record.clone());
    f.blobs
        .put(&result_ref.key, &serde_json::to_vec(&record).unwrap());
    let key = RoundKey {
        scope: scope(),
        group: group(),
        sid: sid.clone(),
        tid: tid.clone(),
        generation,
    };
    let proof = TerminalProof {
        schema_version: RoundSchemaVersion::V1,
        key: key.clone(),
        commit_id: CommitId(format!("terminal:{}", tid.0)),
        commit_seq: CommitSeq(11),
        status: record.status,
        result_ref: result_ref.clone(),
        closure_ref: BlobRef {
            key: format!("closure:{}", tid.0),
            digest: Digest("sha256:ff".into()),
        },
    };
    f.archive.install(StrictRound {
        proof: proof.clone(),
        archive: TaskFinalArchive {
            schema_version: 2,
            record,
            round: key,
            public_history: history,
            result_digest: result_ref.digest.clone(),
            artifacts: vec![],
        },
        check: ProjectionCheck {
            budget_version: 1,
            projection_digest: Digest("sha256:check".into()),
            measured_bytes: 64,
            fits: true,
        },
    });
    proof
}

/// The checkpoint of a session: the current round's license, optionally the
/// round's retained terminal proof, plus the cold index of superseded rounds.
/// Replaces any previous checkpoint, so a test can rotate the round.
pub async fn install_checkpoint(
    f: &GroupFixture,
    sid: &Sid,
    license: &StrictLicense,
    terminal: Option<&TerminalProof>,
    cold: &[Tid],
) {
    let mut runner = serde_json::json!({
        "group_admission": serde_json::to_value(license).unwrap()
    });
    if let Some(proof) = terminal {
        runner["group_terminal"] = serde_json::to_value(proof).unwrap();
    }
    if !cold.is_empty() {
        runner["group_cold"] = serde_json::Value::Array(
            cold.iter()
                .map(|tid| serde_json::json!({"schema_version": 1, "tid": tid.0}))
                .collect(),
        );
    }
    let value = serde_json::json!({
        "checkpoint": {
            "commit_seq": 97,
            "runner_state": {"state": {"value": runner}}
        }
    });
    let key = layout().ckpt(sid).unwrap();
    let existing = f.model.read_document(&key).await.unwrap();
    let outcome = match existing {
        Some(doc) => f.model.replace_document(&key, doc.version, &value).await.unwrap(),
        None => f.model.create_document(&key, &value).await.unwrap(),
    };
    assert!(matches!(outcome, bcs_store_api::WriteOutcome::Applied { .. }));
}

/// One strict session visible to the reader (spec document only).
pub async fn open_session(f: &GroupFixture, sid: &Sid) {
    let key = layout().spec(sid).unwrap();
    let spec = encode_json(&group_spec(sid)).unwrap();
    f.model
        .create_document(&key, &spec)
        .await
        .unwrap();
}

/// One strict session fully visible to the reader: spec, checkpoint and the
/// live snapshot of its licensed round, listed in the scope's task index.
pub async fn open_live_round(
    f: &GroupFixture,
    sid: &Sid,
    task: &TaskSnapshot,
    cold: &[Tid],
) {
    open_session(f, sid).await;
    let tid = task.tid.clone();
    publish_task(f, task).await;
    install_checkpoint(f, sid, &license(sid, &tid), None, cold).await;
    index_task(f, &tid, task.created_at.0).await;
}

pub async fn publish_task(f: &GroupFixture, task: &TaskSnapshot) {
    let key = layout().task(&task.tid).unwrap();
    let doc = encode_json(task).unwrap();
    let outcome = match f.model.read_document(&key).await.unwrap() {
        Some(existing) => f
            .model
            .replace_document(&key, existing.version, &doc)
            .await
            .unwrap(),
        None => f.model.create_document(&key, &doc).await.unwrap(),
    };
    assert!(matches!(outcome, bcs_store_api::WriteOutcome::Applied { .. }));
}

/// Admission's scope task index: the member is the full task id.
pub async fn index_task(f: &GroupFixture, tid: &Tid, score: i64) {
    let key = layout().tasks(&scope()).unwrap();
    f.model
        .add(
            &key,
            &[ZSetEntry {
                member: tid.0.clone(),
                score: score as f64,
            }],
            ZAddMode::InsertOnly,
        )
        .await
        .unwrap();
}

/// A committed feed event of one strict round, in the wire shape the canonical
/// feed stores: the `event` bytes and the `effect` that committed them.
pub async fn publish_feed_event(f: &GroupFixture, event: &OutputEvent) {
    let sid = Sid(event.tid.0.rsplit_once('.').unwrap().0.to_owned());
    let mut fields = BTreeMap::new();
    fields.insert(
        "event".to_owned(),
        serde_json::to_vec(event).unwrap(),
    );
    fields.insert(
        "effect".to_owned(),
        serde_json::to_vec(&EffectId {
            sid: sid.clone(),
            commit: event.id.commit,
            index: event.id.index,
        })
        .unwrap(),
    );
    StreamStorePlugin::append(
        f.model.as_ref(),
        &layout().ev(&sid).unwrap(),
        AppendId::Explicit(stream_id(event.id)),
        &fields,
    )
    .await
    .unwrap();
}

/// The feed's committed output head: everything `through` is durable.
pub async fn commit_output_head(f: &GroupFixture, sid: &Sid, through: Option<EventId>) {
    let key = layout().output_head(sid).unwrap();
    let value = serde_json::json!({
        "schema_version": 1,
        "completed_head": serde_json::to_value(through).unwrap(),
        "keep_from": serde_json::Value::Null,
        "removed_through": serde_json::Value::Null,
        "pending": serde_json::Value::Null
    });
    let outcome = match f.model.read_document(&key).await.unwrap() {
        Some(existing) => f
            .model
            .replace_document(&key, existing.version, &value)
            .await
            .unwrap(),
        None => f.model.create_document(&key, &value).await.unwrap(),
    };
    assert!(matches!(outcome, bcs_store_api::WriteOutcome::Applied { .. }));
}

pub fn feed_event(tid: &Tid, id: (u64, u32), body: OutputBody) -> OutputEvent {
    OutputEvent {
        id: eid(id.0, id.1),
        tid: tid.clone(),
        body,
    }
}

/// Storage key of a materialized group cut.
pub fn cut_key(cut: &str) -> String {
    format!("{}:group-cut:{}", layout().namespace_identity(), cut)
}

/// Dropping a whole document (the model has no document delete).
pub async fn drop_document(model: &Arc<Model>, key: &str) {
    model
        .mutate_json(key, WriteCondition::Any, JsonMutation::Delete, Expiry::Persistent)
        .await
        .unwrap();
}

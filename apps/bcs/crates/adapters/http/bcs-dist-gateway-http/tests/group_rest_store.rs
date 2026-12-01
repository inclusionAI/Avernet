//! The strict group REST surface over the whole real chain (plan T8): the
//! public listing with its materialized cuts and signed single-use cursors,
//! the strict task guard, the idempotent cancel replay of an authoritative
//! canceled round and the discovery Card — integration through the public
//! `group_router`, over the in-memory store model with the strict reader the
//! mounted host installs (`StoreTaskReader::with_group_archives`).
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

#[path = "../../../../services/bcs-dist-gateway-store/tests/common/mod.rs"]
mod common;

use async_trait::async_trait;
use axum::Router;
use axum::body::Body;
use axum::extract::Extension;
use axum::http::{Request, StatusCode};
use bcs_app_dist_gateway::{DistGateway, DistGatewayConfig, GroupDiscovery, GroupDiscoveryConfig, GroupGateway};
use bcs_dist_a2a_output::A2aOutputAdapter;
use bcs_dist_gateway::DistGatewayCore;
use bcs_dist_gateway_http::{GatewayCaller, GatewayHttpConfig, GROUPS_PREFIX, group_router};
use bcs_dist_model::*;
use bcs_dist_projection::OutputProjectionService;
use bcs_dist_store::archive::result_blob_reference;
use bcs_dist_store::budget::SharedScanBudget;
use bcs_dist_store::codec::encode_json;
use bcs_dist_store::inbox::{InboxProducerConfig, StoreInboxProducer};
use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedConfig, TaskFeedStores};
use bcs_dist_worker::WorkerTaskAdmission;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::application::principal::{CallerContext, HumanActor};
use bcs_service_api::port::dist_agent::{DirectoryError, DistSessionDirectoryPort, FrozenSessionProposal};
use bcs_service_api::port::repo::distributed::common::{EffectSource, IdempotentWrite, StoreError};
use bcs_service_api::port::repo::distributed::group_round::StrictLicense;
use bcs_service_api::port::repo::distributed::result::{
    ArchiveGrants, ArchivedTaskView, ProjectionCheck, SavedArchive, TaskArchiveRepoPort, TaskFinalArchive,
};
use bcs_store_api::document::DocumentStorePlugin;
use bcs_store_api::json::{JsonMutation, JsonStorePlugin};
use bcs_store_api::zset::{ZAddMode, ZSetEntry, ZSetStorePlugin};
use bcs_store_api::{Expiry, WriteCondition};
use bcs_test_support::store_model::Model;
use serde_json::{Value, json};
use std::collections::HashMap;
use std::num::{NonZeroU32, NonZeroU64};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tower::ServiceExt;

const GROUP: &str = "grp-research-01";
const OTHER_GROUP: &str = "grp-rest-other";

/// The subject of every seeded row and signed cursor: human `user-001`, the
/// exact scope `scope_of` derives from this caller.
fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("t-ant".into()),
        principal: PrincipalId("human:user-001".into()),
    }
}

fn group() -> GroupId {
    GroupId(GROUP.into())
}

fn subject() -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("t-ant".into()),
        caller: CallerContext::Human(HumanActor {
            actor_id: "user-001".into(),
            staff_no: "000001".into(),
        }),
    }
}

fn another_subject(actor: &str) -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("t-ant".into()),
        caller: CallerContext::Human(HumanActor {
            actor_id: actor.into(),
            staff_no: "000002".into(),
        }),
    }
}

fn gsid(n: u32) -> Sid {
    Sid(format!("s0042.g{n:016x}"))
}

// ---- the strict fixture, seeded under the caller's own scope ----

/// The authoritative rounds a test installs; the store re-verifies every
/// field of the proof against the archive row before disclosing it.
#[derive(Default)]
struct FakeArchive {
    rounds: Mutex<HashMap<String, (TerminalProof, TaskFinalArchive)>>,
}

impl FakeArchive {
    fn install(&self, proof: TerminalProof, archive: TaskFinalArchive) {
        self.rounds
            .lock()
            .unwrap()
            .insert(archive.round.tid.0.clone(), (proof, archive));
    }
}

fn unused() -> StoreError {
    StoreError::NotApplied {
        code: "fake_archive_write_unsupported".into(),
    }
}

#[async_trait]
impl TaskArchiveRepoPort for FakeArchive {
    async fn archive_final(&self, _: EffectSource, _: TaskFinalArchive) -> Result<SavedArchive, StoreError> {
        Err(unused())
    }
    async fn get_archived(
        &self,
        _: &ArchiveGrants,
        scope: &TaskScope,
        group_of: &GroupId,
        tid: &Tid,
    ) -> Result<Option<ArchivedTaskView>, StoreError> {
        let rounds = self.rounds.lock().unwrap();
        Ok(match rounds.get(&tid.0) {
            Some((_, archive)) if archive.round.scope == *scope && archive.round.group == *group_of => {
                Some(ArchivedTaskView::Committed {
                    archive: archive.clone(),
                    check: ProjectionCheck {
                        budget_version: 1,
                        projection_digest: Digest("sha256:check".into()),
                        measured_bytes: 64,
                        fits: true,
                    },
                })
            }
            _ => None,
        })
    }
    async fn list_archived_tasks(
        &self, _: &ArchiveGrants, _: &TaskScope, _: &GroupId, _: u32, _: NonZeroU32,
    ) -> Result<Vec<Tid>, StoreError> {
        Err(unused())
    }
    async fn task_artifacts(
        &self, _: &ArchiveGrants, _: &TaskScope, _: &GroupId, _: &[Tid],
    ) -> Result<Vec<(Tid, ArtifactPart)>, StoreError> {
        Err(unused())
    }
    async fn read_task_result(
        &self, _: &ArchiveGrants, _: &TaskScope, _: &GroupId, _: &Tid, _: NonZeroU32,
    ) -> Result<Option<(Vec<u8>, u64)>, StoreError> {
        Err(unused())
    }
    async fn mark_task_expired(&self, _: &TaskScope, _: &GroupId, _: &Tid) -> Result<IdempotentWrite, StoreError> {
        Err(unused())
    }
    async fn reclaim_expired(&self, _: &TaskScope, _: &GroupId, _: &Tid) -> Result<IdempotentWrite, StoreError> {
        Err(unused())
    }
    async fn confirm_terminal_proof(
        &self, _: &TaskScope, _: &GroupId, _: &Tid, _: &TerminalProof,
    ) -> Result<IdempotentWrite, StoreError> {
        Err(unused())
    }
    async fn get_terminal_proof(
        &self,
        _: &ArchiveGrants,
        scope: &TaskScope,
        group_of: &GroupId,
        tid: &Tid,
    ) -> Result<Option<TerminalProof>, StoreError> {
        let rounds = self.rounds.lock().unwrap();
        Ok(rounds
            .get(&tid.0)
            .filter(|(_, archive)| archive.round.scope == *scope && archive.round.group == *group_of)
            .map(|(proof, _)| proof.clone()))
    }
}

struct Strict {
    model: Arc<Model>,
    results: Arc<common::MemoryResults>,
    blobs: Arc<common::MemoryBlobs>,
    archive: Arc<FakeArchive>,
    #[allow(dead_code, reason = "the fixture keeps the feed the reader follows")]
    feed: Arc<StoreTaskFeed>,
    reader: Arc<bcs_dist_gateway_store::StoreTaskReader>,
}

/// The whole strict reading plane over one store model, exactly the way the
/// mounted host installs it: archives, the committed TaskFeed, cursor signing
/// and (optionally) pinned group projections.
fn strict_fixture(projections: bool) -> Strict {
    let model = Arc::new(Model::default());
    let results = Arc::new(common::MemoryResults::default());
    let blobs = Arc::new(common::MemoryBlobs::default());
    let feed = Arc::new(
        StoreTaskFeed::new(
            TaskFeedStores {
                documents: model.clone(),
                streams: model.clone(),
                index: model.clone(),
                blobs: blobs.clone(),
                results: results.clone(),
            },
            Arc::new(OutputProjectionService),
            common::layout(),
            TaskFeedConfig::default(),
        )
        .unwrap(),
    );
    let archive = Arc::new(FakeArchive::default());
    let mut config = bcs_dist_gateway_store::GatewayStoreConfig::new(BackendId("tbase".into()));
    config.cursor_signing_key = Some(vec![42; 32]);
    config.now = Arc::new(|| TimestampMillis(common::NOW));
    let reader = bcs_dist_gateway_store::StoreTaskReader::with_group_archives(
        model.clone(),
        model.clone(),
        model.clone(),
        results.clone(),
        common::layout(),
        config,
        (archive.clone(), feed.clone()),
    )
    .unwrap();
    let reader = if projections {
        reader.with_group_projections(model.clone(), bcs_dist_worker::WorkerOutputReader::frozen_snapshot_formatter(blobs.clone(), Arc::new(A2aOutputAdapter))).unwrap()
    } else {
        reader
    };
    Strict {
        model,
        results,
        blobs,
        archive,
        feed,
        reader: Arc::new(reader),
    }
}

fn license(sid: &Sid, tid: &Tid) -> StrictLicense {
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

async fn write_document(model: &Arc<Model>, key: &str, value: Value) {
    let outcome = match model.read_document(key).await.unwrap() {
        Some(existing) => model.replace_document(key, existing.version, &value).await.unwrap(),
        None => model.create_document(key, &value).await.unwrap(),
    };
    assert!(matches!(outcome, bcs_store_api::WriteOutcome::Applied { .. }));
}

async fn open_session(f: &Strict, sid: &Sid) {
    let spec = SessionSpec {
        schema_version: 1,
        sid: sid.clone(),
        shard: bcs_dist_store::layout::KeyLayout::shard_of(sid).unwrap(),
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
        created_at: TimestampMillis(common::NOW),
    };
    write_document(&f.model, &common::layout().spec(sid).unwrap(), encode_json(&spec).unwrap()).await;
}

async fn install_checkpoint(
    f: &Strict,
    sid: &Sid,
    licensed: &StrictLicense,
    terminal: Option<&TerminalProof>,
    cold: &[Tid],
) {
    let mut runner = json!({ "group_admission": serde_json::to_value(licensed).unwrap() });
    if let Some(proof) = terminal {
        runner["group_terminal"] = serde_json::to_value(proof).unwrap();
    }
    if !cold.is_empty() {
        runner["group_cold"] = Value::Array(
            cold.iter().map(|tid| json!({ "schema_version": 1, "tid": tid.0 })).collect(),
        );
    }
    let value = json!({
        "checkpoint": {
            "commit_seq": 97,
            "runner_state": {"state": {"value": runner}}
        }
    });
    write_document(&f.model, &common::layout().ckpt(sid).unwrap(), value).await;
}

fn group_snapshot(sid: &Sid, tid: &Tid, status: TaskStatus, created_at: i64, updated_at: i64) -> TaskSnapshot {
    TaskSnapshot {
        deadline: None,
        schema_version: 1,
        scope: scope(),
        sid: sid.clone(),
        tid: tid.clone(),
        content: TaskContent {
            status,
            interactions: vec![],
            snapshot: Payload::Inline(json!({ "format_version": 1, "units": [] })),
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

async fn index_task(f: &Strict, tid: &Tid, score: i64) {
    ZSetStorePlugin::add(
        f.model.as_ref(),
        &common::layout().tasks(&scope()).unwrap(),
        &[ZSetEntry {
            member: tid.0.clone(),
            score: score as f64,
        }],
        ZAddMode::InsertOnly,
    )
    .await
    .unwrap();
}

/// One live strict round of a session, fully visible to the reader: session
/// spec, checkpoint license, snapshot and the subject's task index.
async fn open_live_round(f: &Strict, sid: &Sid, tid: &Tid, status: TaskStatus, updated_at: i64, cold: &[Tid]) {
    open_session(f, sid).await;
    let task = group_snapshot(sid, tid, status, updated_at - 1, updated_at);
    write_document(&f.model, &common::layout().task(tid).unwrap(), encode_json(&task).unwrap()).await;
    install_checkpoint(f, sid, &license(sid, tid), None, cold).await;
    index_task(f, tid, updated_at).await;
}

/// One authoritative terminal round of its session: final record in the
/// result store, its bytes under the result reference, the sealed proof in
/// the fake archive and the retained authority in the checkpoint.
async fn open_terminal_round(f: &Strict, sid: &Sid, tid: &Tid, status: TerminalStatus, finalized_at: i64) {
    open_session(f, sid).await;
    let record = FinalTaskRecord {
        schema_version: 1,
        scope: scope(),
        sid: sid.clone(),
        tid: tid.clone(),
        status,
        snapshot: Payload::Inline(json!({ "format_version": 1, "units": [] })),
        result: Payload::Inline(json!("done")),
        source_commit: CommitSeq(9),
        finalized_at: TimestampMillis(finalized_at),
    };
    let result_ref = result_blob_reference(&record).unwrap();
    f.results.put(record.clone());
    f.blobs.put(&result_ref.key, &serde_json::to_vec(&record).unwrap());
    let key = RoundKey {
        scope: scope(),
        group: group(),
        sid: sid.clone(),
        tid: tid.clone(),
        generation: NonZeroU64::new(5).unwrap(),
    };
    let proof = TerminalProof {
        schema_version: RoundSchemaVersion::V1,
        commit_id: CommitId(format!("terminal:{}", tid.0)),
        commit_seq: CommitSeq(11),
        status,
        key: key.clone(),
        result_ref: result_ref.clone(),
        closure_ref: BlobRef {
            key: format!("closure:{}", tid.0),
            digest: Digest("sha256:ff".into()),
        },
    };
    f.archive.install(
        proof.clone(),
        TaskFinalArchive {
            schema_version: 2,
            record,
            round: key,
            public_history: vec![],
            result_digest: result_ref.digest.clone(),
            artifacts: vec![],
        },
    );
    install_checkpoint(f, sid, &license(sid, tid), Some(&proof), &[]).await;
    index_task(f, tid, finalized_at).await;
}

// ---- the trusted boundary pieces the host would register ----

struct Directory;
#[async_trait]
impl DistSessionDirectoryPort for Directory {
    async fn authorize(&self, _: &TaskScope, _: &SessionTarget) -> Result<(), DirectoryError> {
        Ok(())
    }

    async fn resolve(&self, _scope: &TaskScope, target: &SessionTarget) -> Result<FrozenSessionProposal, DirectoryError> {
        Ok(FrozenSessionProposal {
            target: target.clone(),
            mode_envelope: ModeConfigEnvelope {
                mode: CollaborationMode::StateMachine,
                mode_version: 1,
                payload: Payload::Inline(serde_json::json!({})),
                revision: "7".into(),
                digest: Digest("sha256:ab12".into()),
            },
            authorized_agents: vec![],
            limits: SessionLimits {
                max_queued_tasks: 16,
                max_task_steps: 200,
                task_timeout_millis: 1_800_000,
                max_inline_bytes: 65_536,
            },
        })
    }
}

struct Published;
#[async_trait]
impl GroupGrantService for Published {
    async fn grants(&self, _: &GatewayCaller, _: &GroupId) -> GroupRoundGrants {
        GroupRoundGrants {
            published: true,
            invoke: true,
            read: true,
            cancel: true,
        }
    }
}

struct Unpublished;
#[async_trait]
impl GroupGrantService for Unpublished {
    async fn grants(&self, _: &GatewayCaller, _: &GroupId) -> GroupRoundGrants {
        GroupRoundGrants {
            published: false,
            invoke: false,
            read: false,
            cancel: false,
        }
    }
}

fn stack(f: &Strict, policy: Arc<dyn GroupGrantService>, caller: GatewayCaller) -> Router {
    let model = f.model.clone();
    let inbox = Arc::new(
        StoreInboxProducer::new(
            Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
            Arc::new(OutputProjectionService),
            model.clone(),
            model.clone(),
            model.clone(),
            common::layout(),
            Arc::new(common::FixedClock(common::NOW)),
            InboxProducerConfig::new(BackendId("tbase".into())),
        )
        .unwrap(),
    );
    let admission = WorkerTaskAdmission::new(inbox, Arc::new(|| TimestampMillis(common::NOW)));
    let output = bcs_dist_worker::WorkerOutputReader::new(
        f.reader.clone() as Arc<dyn bcs_service_api::port::repo::distributed::task_feed::TaskReaderPort>,
        f.blobs.clone(),
        Arc::new(A2aOutputAdapter),
    );
    let sessions = bcs_dist_gateway_store::GatewaySessionStore::new(model.clone(), common::layout()).unwrap();
    let core = DistGatewayCore::new(Arc::new(admission), Arc::new(output), Arc::new(sessions));
    let mut config = DistGatewayConfig::new(64);
    config.snapshot_cover_retry = Duration::from_millis(10);
    config.snapshot_cover_limit = Duration::from_millis(300);
    let gateway = DistGateway::new(Arc::new(core), Arc::new(Directory), config).unwrap();
    let group_gateway = GroupGateway::new(
        Arc::new(gateway),
        policy.clone(),
        f.reader.clone() as Arc<dyn bcs_service_api::port::repo::distributed::group_listing::GroupListingPort>,
        ShardId(0),
    );
    let discovery = GroupDiscovery::new(
        Arc::new(Directory),
        policy,
        GroupDiscoveryConfig {
            extensions: vec!["https://ext.example/x".into()],
        },
    );
    let mut http = GatewayHttpConfig::new("https://gw.example");
    http.cancel_wait = Duration::from_millis(150);
    group_router(Arc::new(group_gateway), Arc::new(discovery), http).layer(Extension(caller))
}

async fn answer_of(app: &Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = axum::body::to_bytes(response.into_body(), 1 << 20).await.unwrap();
    let body = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, body)
}

fn tasks_uri(group_of: &str, query: &str) -> String {
    format!("{GROUPS_PREFIX}/{group_of}/tasks{query}")
}

fn empty_body(uri: &str) -> Request<Body> {
    Request::get(uri).body(Body::empty()).unwrap()
}

/// A live round, an input-waiting round and an authoritative canceled round
/// of three sessions of the published group.
async fn seeded_group(projections: bool) -> Strict {
    let f = strict_fixture(projections);
    let sid_a = gsid(1);
    let tid_a = Tid(format!("{}.live-a", sid_a.0));
    open_live_round(&f, &sid_a, &tid_a, TaskStatus::Working, 200, &[]).await;
    let sid_b = gsid(2);
    let tid_b = Tid(format!("{}.live-b", sid_b.0));
    open_live_round(&f, &sid_b, &tid_b, TaskStatus::InputRequired, 100, &[]).await;
    let sid_c = gsid(3);
    let tid_c = Tid(format!("{}.canceled-c", sid_c.0));
    open_terminal_round(&f, &sid_c, &tid_c, TerminalStatus::Canceled, 350).await;
    f
}

#[tokio::test]
async fn the_listing_serves_versioned_cuts_and_signed_single_use_cursors() {
    let f = seeded_group(true).await;
    let app = stack(&f, Arc::new(Published), subject());

    // An unknown group materializes an empty cut: no rows, no continuation.
    let (status, page) = answer_of(&app, empty_body(&tasks_uri("grp-rest-none", ""))).await;
    assert_eq!(status, StatusCode::OK, "{page}");
    assert_eq!(page["totalSize"], json!(0));
    assert_eq!(page["nextPageCursor"], Value::Null);

    // The group's rows, newest state first: the archived authority answers
    // with its finalized_at channel.
    let (status, page) = answer_of(&app, empty_body(&tasks_uri(GROUP, ""))).await;
    assert_eq!(status, StatusCode::OK, "{page}");
    assert_eq!(page["totalSize"], json!(3));
    assert_eq!(page["tasks"].as_array().unwrap().len(), 3);
    assert_eq!(page["tasks"][0]["id"], json!("s0042.g0000000000000003.canceled-c"));
    assert_eq!(page["tasks"][0]["status"]["state"], "TASK_STATE_CANCELED");
    assert_eq!(page["tasks"][1]["id"], json!("s0042.g0000000000000001.live-a"));
    assert!(page["tasks"][0].get("artifacts").is_none(), "off by default");

    // A one-row page materializes the same cut and continues by signed cursor.
    let (status, first) = answer_of(&app, empty_body(&tasks_uri(GROUP, "?pageSize=1"))).await;
    assert_eq!(status, StatusCode::OK, "{first}");
    assert_eq!(first["totalSize"], json!(3));
    assert_eq!(first["tasks"].as_array().unwrap().len(), 1);
    let token = first["nextPageCursor"].as_str().unwrap().to_owned();
    let cut = first["cut"].as_str().unwrap().to_owned();
    assert!(token.starts_with("2."), "a signed cursor: {token}");
    let (status, second) = answer_of(&app, empty_body(&tasks_uri(GROUP, &format!("?pageSize=1&pageCursor={token}")))).await;
    assert_eq!(status, StatusCode::OK, "{second}");
    assert_eq!(second["cut"], json!(cut), "one materialized cut answers every page");
    assert_eq!(second["tasks"][0]["id"], json!("s0042.g0000000000000001.live-a"));

    // The status filter answers from its own cut.
    let (status, filtered) = answer_of(&app, empty_body(&tasks_uri(GROUP, "?status=input_required"))).await;
    assert_eq!(status, StatusCode::OK, "{filtered}");
    assert_eq!(filtered["totalSize"], json!(1));
    assert_eq!(filtered["tasks"][0]["id"], json!("s0042.g0000000000000002.live-b"));
    assert_eq!(filtered["tasks"][0]["contextId"], json!("s0042.g0000000000000002"));
    assert_eq!(filtered["tasks"][0]["statusUpdatedAt"], json!(100));

    // The pinned projections of a loaded page serve heavy rows of that cut.
    let (status, heavy) = answer_of(&app, empty_body(&tasks_uri(GROUP, "?pageSize=2&includeArtifacts=true"))).await;
    assert_eq!(status, StatusCode::OK, "{heavy}");
    assert_eq!(heavy["tasks"].as_array().unwrap().len(), 2);
    assert_eq!(heavy["tasks"][0]["id"], json!("s0042.g0000000000000003.canceled-c"));
    assert!(heavy["tasks"][0]["status"].is_object(), "a projected row is a full task: {heavy}");

    // The candidate profile bound is a maximum, never silently raised.
    for query in ["?pageSize=101", "?pageSize=988"] {
        let (status, body) = answer_of(&app, empty_body(&tasks_uri(GROUP, query))).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{query}");
        assert_eq!(body["error"]["code"], "INVALID_ARGUMENT", "{query}");
    }
    // The status filter has its own budget: eight filters are fine, nine refused.
    let eight = "?status=submitted,working,input_required,auth_required,completed,failed,canceled,rejected";
    let (status, _) = answer_of(&app, empty_body(&tasks_uri(GROUP, eight))).await;
    assert_eq!(status, StatusCode::OK);
    let (status, body) = answer_of(&app, empty_body(&tasks_uri(GROUP, &format!("{eight},rejected")))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    assert_eq!(body["error"]["code"], "INVALID_ARGUMENT");
}

#[tokio::test]
async fn cursor_refusals_keep_the_discipline_machine_stable() {
    let f = seeded_group(true).await;
    let app = stack(&f, Arc::new(Published), subject());
    let (_, first) = answer_of(&app, empty_body(&tasks_uri(GROUP, "?pageSize=1"))).await;
    let token = first["nextPageCursor"].as_str().unwrap().to_owned();
    let cut = first["cut"].as_str().unwrap().to_owned();

    // Refused: not a signed cursor of this protocol at all.
    for bad in ["garbage", "2.", "2.0:0", "1.something"] {
        let (status, body) = answer_of(&app, empty_body(&tasks_uri(GROUP, &format!("?pageCursor={bad}")))).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{bad}");
        assert_eq!(body["error"]["code"], "CURSOR_FORMAT_INVALID", "{bad}: {body}");
    }

    // Refused: a MAC that does not verify under the deployment's key.
    let last = token.chars().last().unwrap();
    let flipped = format!("{}{}", &token[..token.len() - 1], if last == '0' { '1' } else { '0' });
    let (status, body) = answer_of(&app, empty_body(&tasks_uri(GROUP, &format!("?pageCursor={flipped}")))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "CURSOR_SIGNATURE_INVALID", "{body}");

    // Refused: another group never continues this subject's page.
    let (status, body) = answer_of(&app, empty_body(&tasks_uri(OTHER_GROUP, &format!("?pageCursor={token}")))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "CURSOR_BINDING_INVALID", "{body}");

    // Refused: a cursor only continues in the hands of its own subject.
    let other = stack(&f, Arc::new(Published), another_subject("user-002"));
    let (status, body) = answer_of(&other, empty_body(&tasks_uri(GROUP, &format!("?pageCursor={token}")))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "CURSOR_SUBJECT_MISMATCH", "{body}");

    // Refused: the cut was released — its retention is gone for good.
    let cut_document = format!("{}:group-cut:{}", common::layout().namespace_identity(), cut);
    f.model
        .mutate_json(&cut_document, WriteCondition::Any, JsonMutation::Delete, Expiry::Persistent)
        .await
        .unwrap();
    let (status, body) = answer_of(&app, empty_body(&tasks_uri(GROUP, &format!("?pageCursor={token}")))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "CURSOR_RELEASED", "{body}");
}

#[tokio::test]
async fn projections_are_only_served_when_the_host_configured_them() {
    let f = seeded_group(false).await;
    let app = stack(&f, Arc::new(Published), subject());
    let (status, body) = answer_of(&app, empty_body(&tasks_uri(GROUP, "?includeArtifacts=true"))).await;
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE, "{body}");
    assert_eq!(body["error"]["code"], "UNAVAILABLE");
    // Without projections the light rows still serve, off by default.
    let (status, page) = answer_of(&app, empty_body(&tasks_uri(GROUP, ""))).await;
    assert_eq!(status, StatusCode::OK, "{page}");
    assert_eq!(page["totalSize"], json!(3));
}

#[tokio::test]
async fn one_task_is_reached_only_through_its_own_group() {
    let f = seeded_group(true).await;
    let app = stack(&f, Arc::new(Published), subject());
    let tid_a = "s0042.g0000000000000001.live-a";

    let (status, task) = answer_of(&app, empty_body(&format!("{GROUPS_PREFIX}/{GROUP}/tasks/{tid_a}"))).await;
    assert_eq!(status, StatusCode::OK, "{task}");
    assert_eq!(task["id"], json!(tid_a));
    assert_eq!(task["contextId"], json!("s0042.g0000000000000001"));
    assert_eq!(task["status"]["state"], "TASK_STATE_WORKING");

    // A task is never reached through another group's entrance.
    let (status, body) = answer_of(&app, empty_body(&format!("{GROUPS_PREFIX}/{OTHER_GROUP}/tasks/{tid_a}"))).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "NOT_FOUND");

    // An unknown task id of this group is simply absent.
    let (status, body) = answer_of(
        &app,
        empty_body(&format!("{GROUPS_PREFIX}/{GROUP}/tasks/s0042.g0000000000000001.none")),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "NOT_FOUND");

    // The strict group boundary never answers a legacy-RPC session id.
    let (status, body) = answer_of(
        &app,
        empty_body(&format!("{GROUPS_PREFIX}/{GROUP}/tasks/s0042.7f3a9c.b21e")),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "NOT_FOUND");
}

#[tokio::test]
async fn an_authoritative_cancel_replay_answers_the_same_canceled_task() {
    let f = seeded_group(true).await;
    let tid_c = "s0042.g0000000000000003.canceled-c";
    let app = stack(&f, Arc::new(Published), subject());
    let (status, task) = answer_of(&app, empty_body(&format!("{GROUPS_PREFIX}/{GROUP}/tasks/{tid_c}"))).await;
    assert_eq!(status, StatusCode::OK, "{task}");
    assert_eq!(task["status"]["state"], "TASK_STATE_CANCELED");

    // Idempotent recovery: a repeated cancel replays the same final answer.
    for _ in 0..2 {
        let request = Request::post(format!("{GROUPS_PREFIX}/{GROUP}/tasks/{tid_c}:cancel"))
            .header("content-type", "application/json")
            .body(Body::empty())
            .unwrap();
        let (status, canceled) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::OK, "{canceled}");
        assert_eq!(canceled["id"], json!(tid_c));
        assert_eq!(canceled["status"]["state"], "TASK_STATE_CANCELED");
    }

    // A caller without grants never reaches the round.
    let denied = stack(&f, Arc::new(Unpublished), subject());
    let request = Request::post(format!("{GROUPS_PREFIX}/{GROUP}/tasks/{tid_c}:cancel"))
        .header("content-type", "application/json")
        .body(Body::empty())
        .unwrap();
    let (status, body) = answer_of(&denied, request).await;
    assert_eq!(status, StatusCode::FORBIDDEN);
    assert_eq!(body["error"]["code"], "PERMISSION_DENIED");
}

#[tokio::test]
async fn the_card_is_the_publication_and_only_the_publication() {
    let f = seeded_group(true).await;
    let app = stack(&f, Arc::new(Published), subject());
    let (status, card) = answer_of(&app, empty_body(&format!("{GROUPS_PREFIX}/{GROUP}/agent-card.json"))).await;
    assert_eq!(status, StatusCode::OK, "{card}");
    assert_eq!(card["name"], json!(GROUP));
    assert_eq!(
        card["supportedInterfaces"][0]["url"],
        json!(format!("https://gw.example{GROUPS_PREFIX}/{GROUP}"))
    );
    assert_eq!(card["capabilities"]["streaming"], json!(true));
    assert_eq!(card["capabilities"]["pushNotifications"], json!(false));
    assert_eq!(
        card["capabilities"]["extensions"],
        json!([{ "uri": "https://ext.example/x", "description": "enabled by request", "required": false }])
    );
    assert_eq!(card["defaultInputModes"], json!(["text/plain"]));
    assert_eq!(card["defaultOutputModes"], json!(["text/plain"]));

    // An unpublished group is not disclosed at all, with no anonymous card.
    let denied = stack(&f, Arc::new(Unpublished), subject());
    let (status, body) = answer_of(&denied, empty_body(&format!("{GROUPS_PREFIX}/{GROUP}/agent-card.json"))).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "NOT_FOUND");
}

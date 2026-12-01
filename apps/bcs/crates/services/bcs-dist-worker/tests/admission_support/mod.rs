//! Scripted ports and request fixtures shared by the strict-admission edge
//! suites: every GroupRoundRepoPort, SessionStorePort, NodeHistoryRepoPort, BlobStore
//! and InboxProducerPort answer comes from an explicit one-shot script.
#![allow(
    dead_code,
    unused_imports,
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "shared admission fixtures used by separate integration targets"
)]

// Re-export the fixtures' vocabulary so the two test binaries read the same.
pub use bcs_dist_model::*;
pub use bcs_service_api::port::repo::distributed::inbox::{
    AdmitOutcome, AdmitRequest, AppendAgentEvent, InboxProducerPort, StrictRoundIdentity,
    StrictRoundStage,
};
pub use bcs_service_api::port::repo::distributed::group_round::*;

use async_trait::async_trait;
pub use bcs_service_api::core::dist_admission::{
    GroupStartLookup, TaskAdmissionCommand, TaskAdmissionCoreService,
};
use bcs_service_api::port::dist_agent::FrozenSessionProposal;
use bcs_service_api::port::repo::distributed::{
    common::{IdempotentWrite, SessionOwnership, ShardOwner, StoreError},
    group_round::GroupRequestIdentity,
    node_history::{
        HistoryCut, HistoryPage, NodeHistoryEntry, NodeHistoryKey, NodeHistoryRepoPort,
        PinnedHistory,
    },
    result::BlobStorePort,
    ownership::ShardClaim,
    session::{
        AcquireOutcome, Checkpoint, CheckpointEnvelope, CommitOutcome, CommitRequest,
        CommitResolution, RecoveryMetadata, RecoveryUpdate, SessionStorePort,
        SessionTransferOutcome, TaskRunnerState,
    },
};
use bcs_dist_worker::WorkerTaskAdmission;
use std::{
    collections::{HashMap, VecDeque},
    num::NonZeroU64,
    sync::{Arc, Mutex},
};

pub const NOW: i64 = 1_794_371_200_000;

pub fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("t-ant".into()),
        principal: PrincipalId("bot:caller".into()),
    }
}

pub fn other_scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("t-other".into()),
        principal: PrincipalId("bot:caller".into()),
    }
}

pub fn group() -> GroupId {
    GroupId("editors".into())
}

/// A `g`-namespace session id: only the Group REST entrance derives this shape.
pub fn strict_sid(shard: u32) -> Sid {
    Sid(format!("s{shard:04}.g0123456789abcdef"))
}

pub fn mode_envelope(revision: &str) -> ModeConfigEnvelope {
    let payload = serde_json::json!({
        "workflow": {"definition_id": "wf", "revision": revision, "digest": "sha256:d0"},
        "definition": {"nodes": {}},
        "participants": [],
    });
    ModeConfigEnvelope {
        mode: CollaborationMode::StateMachine,
        mode_version: 1,
        revision: revision.into(),
        digest: bcs_dist_encoding::digest_json(&payload),
        payload: Payload::Inline(payload),
    }
}

pub fn spec(sid: &Sid) -> SessionSpec {
    spec_for(scope(), sid, SessionTarget::Group { group: group() }, mode_envelope("7"))
}

pub fn spec_for(
    scope: TaskScope,
    sid: &Sid,
    target: SessionTarget,
    envelope: ModeConfigEnvelope,
) -> SessionSpec {
    SessionSpec {
        schema_version: SESSION_SCHEMA_VERSION,
        sid: sid.clone(),
        shard: sid.shard().unwrap(),
        scope,
        target,
        mode_envelope: envelope,
        authorized_agents: vec![],
        limits: SessionLimits {
            max_queued_tasks: 4,
            max_task_steps: 32,
            task_timeout_millis: 600_000,
            max_inline_bytes: 65_536,
        },
        digest: Digest("sha256:spec".into()),
        created_at: TimestampMillis(NOW),
    }
}

pub fn std_inbox_record(scope: &TaskScope, sid: &Sid) -> AdmitRequest {
    AdmitRequest {
        scope: scope.clone(),
        input: InputEnvelope {
            schema_version: 1,
            sid: sid.clone(),
            tid: Tid(format!("{}.t1", sid.0)),
            input_id: InputId("in-seed".into()),
            business_digest: Digest("sha256:seed".into()),
            body: InputBody::User {
                payload: Payload::Inline(serde_json::json!("start")),
            },
        },
        create_session: None,
        create_task: None,
    }
}

pub fn accepted_round(
    scope: &TaskScope,
    sid: &Sid,
    generation: NonZeroU64,
    digest: Digest,
    deadline: TimestampMillis,
) -> GroupStartRequest {
    GroupStartRequest {
        input: RoundInput {
            schema_version: RoundSchemaVersion::V1,
            source: GroupRoundSource::GroupA2a,
            key: RoundKey {
                scope: scope.clone(),
                group: group(),
                sid: sid.clone(),
                tid: Tid(format!("{}.t1", sid.0)),
                generation,
            },
            ordered_parts: vec![RoundPart::Text { text: "hello".into() }],
            workflow_ref: WorkflowRef {
                definition_id: "wf".into(),
                revision: "7".into(),
                digest: Digest("sha256:d0".into()),
            },
            history_cut: BlobRef {
                key: "fsm-node-cuts:v1:seed".into(),
                digest: Digest("sha256:seedcut".into()),
            },
            execution_deadline: deadline,
        },
        request_id: RequestId("in-req-1".into()),
        request_digest: digest,
        normalization_ref: BlobRef {
            key: "group-round-norm:v1:seed".into(),
            digest: Digest("sha256:norm".into()),
        },
        return_configuration: serde_json::json!({"mode": "text"}),
    }
}

pub fn round_request(scope: &TaskScope, sid: &Sid, generation: NonZeroU64) -> GroupStartRequest {
    accepted_round(scope, sid, generation, Digest("sha256:old".into()), TimestampMillis(9_000))
}

pub fn proof(key: &RoundKey) -> TerminalProof {
    TerminalProof {
        schema_version: RoundSchemaVersion::V1,
        key: key.clone(),
        commit_id: CommitId("terminal:test".into()),
        commit_seq: CommitSeq(9),
        status: TerminalStatus::Completed,
        result_ref: BlobRef { key: "res/final".into(), digest: Digest("sha256:r".into()) },
        closure_ref: BlobRef { key: "closure:t".into(), digest: Digest("sha256:c".into()) },
    }
}

pub fn license(scope: &TaskScope, sid: &Sid, generation: NonZeroU64) -> StrictLicense {
    StrictLicense {
        schema_version: 1,
        scope: scope.clone(),
        group: group(),
        sid: sid.clone(),
        tid: Tid(format!("{}.t0", sid.0)),
        generation,
        request_id: "req-0".into(),
        request_digest: "sha256:old".into(),
        history_cut: None,
    }
}

pub fn envelope(license: Option<StrictLicense>, quarantined: bool) -> CheckpointEnvelope {
    CheckpointEnvelope {
        owner: ShardOwner {
            instance: Instance { node: "worker".into(), incarnation: "i-1".into() },
            epoch: WorkerEpoch(1),
        },
        checkpoint: Checkpoint {
            runner_state: license.map(|license| TaskRunnerState {
                tid: license.tid.clone(),
                state: RunnerState {
                    format_version: 1,
                    value: serde_json::json!({
                        "group_admission": serde_json::to_value(&license).unwrap()
                    }),
                },
            }),
            ..Checkpoint::empty()
        },
        recovery: RecoveryMetadata {
            takeover_streak: 0,
            last_attempt: None,
            quarantined,
            last_active_at: TimestampMillis(NOW),
        },
    }
}

pub fn canceled(sid: &Sid) -> TaskAdmissionCommand {
    TaskAdmissionCommand {
        received_at: None,
        input: InputEnvelope {
            schema_version: 1,
            sid: sid.clone(),
            tid: Tid(format!("{}.t1", sid.0)),
            input_id: InputId("in-cancel-1".into()),
            business_digest: Digest("sha256:cancel".into()),
            body: InputBody::Cancel {
                reason: Some("user asked".into()),
            },
        },
        start_task: false,
        create_session: None,
    }
}

pub fn command(payload: Payload) -> TaskAdmissionCommand {
    let sid = strict_sid(42);
    TaskAdmissionCommand {
        received_at: None,
        input: InputEnvelope {
            schema_version: 1,
            sid: sid.clone(),
            tid: Tid(format!("{}.t1", sid.0)),
            input_id: InputId("in-req-1".into()),
            business_digest: Digest("sha256:business".into()),
            body: InputBody::User { payload },
        },
        start_task: true,
        create_session: Some(FrozenSessionProposal {
            target: SessionTarget::Group { group: group() },
            mode_envelope: mode_envelope("7"),
            authorized_agents: vec![],
            limits: SessionLimits {
                max_queued_tasks: 4,
                max_task_steps: 32,
                task_timeout_millis: 600_000,
                max_inline_bytes: 65_536,
            },
        }),
    }
}

pub fn inline_command(parts: serde_json::Value) -> TaskAdmissionCommand {
    command(Payload::Inline(parts))
}

/// The parts of one user message the strict start expects: text plus data.
pub fn ok_parts() -> serde_json::Value {
    serde_json::json!({
        "parts": [
            {"text": "research this"},
            {"data": {"structured": true}},
        ]
    })
}

#[derive(Default)]
pub struct FakeInbox {
    /// One-shot lookup answers, drained in call order; an exhausted or empty
    /// queue answers `None` like a store with no record.
    pub lookups: Mutex<VecDeque<Option<AdmitRequest>>>,
    pub lookup_keys: Mutex<Vec<(TaskScope, InputId)>>,
    pub admit_script: Mutex<VecDeque<AdmitOutcome>>,
    pub admits: Mutex<Vec<AdmitRequest>>,
    pub stage_script: Mutex<VecDeque<StrictRoundStage>>,
    pub stages: Mutex<Vec<(AdmitRequest, StrictRoundIdentity, TaskScope)>>,
    pub cancel_script: Mutex<VecDeque<Result<AdmitOutcome, StoreError>>>,
    pub cancels: Mutex<Vec<AdmitRequest>>,
}

#[async_trait]
impl InboxProducerPort for FakeInbox {
    async fn lookup(
        &self,
        scope: &TaskScope,
        id: &InputId,
    ) -> Result<Option<AdmitRequest>, StoreError> {
        self.lookup_keys.lock().unwrap().push((scope.clone(), id.clone()));
        Ok(self.lookups.lock().unwrap().pop_front().flatten())
    }
    async fn admit(&self, request: AdmitRequest) -> Result<AdmitOutcome, StoreError> {
        let outcome = self.admit_script
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| AdmitOutcome::Accepted(AdmissionReceipt {
                sid: request.input.sid.clone(),
                tid: request.input.tid.clone(),
                input_id: request.input.input_id.clone(),
                business_digest: request.input.business_digest.clone(),
            }));
        self.admits.lock().unwrap().push(request);
        Ok(outcome)
    }
    async fn append_stream(&self, _: AppendAgentEvent) -> Result<InboxPos, StoreError> {
        Err(StoreError::NotApplied {
            code: "inbox_script_unsupported".into(),
        })
    }
    async fn admit_strict_cancel(
        &self,
        request: AdmitRequest,
    ) -> Result<AdmitOutcome, StoreError> {
        let outcome = self.cancel_script.lock().unwrap().pop_front().unwrap_or(Err(
            StoreError::NotApplied {
                code: "strict_cancel_not_active".into(),
            },
        ));
        self.cancels.lock().unwrap().push(request);
        outcome
    }
    async fn stage_strict_round(
        &self,
        request: AdmitRequest,
        round: StrictRoundIdentity,
    ) -> Result<StrictRoundStage, StoreError> {
        let scope = request.scope.clone();
        let stage = self
            .stage_script
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(StrictRoundStage::Staged);
        self.stages.lock().unwrap().push((request, round, scope));
        Ok(stage)
    }
}

pub struct FakeRounds {
    pub lookup_script: Mutex<VecDeque<GroupRequestRecord>>,
    pub lookup_identities: Mutex<Vec<Vec<String>>>,
    pub admit_script: Mutex<VecDeque<Result<Admission, StoreError>>>,
    pub admits: Mutex<Vec<GroupStartRequest>>,
    pub get_script: Mutex<VecDeque<Option<GroupRoundView>>>,
    pub gets: Mutex<Vec<RoundKey>>,
}

impl Default for FakeRounds {
    fn default() -> Self {
        Self {
            lookup_script: Mutex::new(VecDeque::new()),
            lookup_identities: Mutex::new(Vec::new()),
            admit_script: Mutex::new(VecDeque::new()),
            admits: Mutex::new(Vec::new()),
            get_script: Mutex::new(VecDeque::new()),
            gets: Mutex::new(Vec::new()),
        }
    }
}

#[async_trait]
impl GroupRoundRepoPort for FakeRounds {
    async fn lookup(
        &self,
        identity: &GroupRequestIdentity<'_>,
    ) -> Result<GroupRequestRecord, StoreError> {
        self.lookup_identities
            .lock()
            .unwrap()
            .push(identity.components().into_iter().map(str::to_owned).collect());
        Ok(self
            .lookup_script
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(GroupRequestRecord::Absent))
    }
    async fn admit(&self, request: &GroupStartRequest) -> Result<Admission, StoreError> {
        let outcome = self
            .admit_script
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(Ok(Admission::New { accepted: request.clone() }));
        self.admits.lock().unwrap().push(request.clone());
        outcome
    }
    async fn get(&self, key: &RoundKey) -> Result<Option<GroupRoundView>, StoreError> {
        self.gets.lock().unwrap().push(key.clone());
        Ok(self.get_script.lock().unwrap().pop_front().unwrap_or(None))
    }
    async fn commit_terminal(
        &self,
        round: &RoundKey,
        proof: &TerminalProof,
    ) -> Result<CommitSeq, StoreError> {
        let _ = (round, proof);
        Err(StoreError::NotApplied {
            code: "terminal_commit_unconfigured".into(),
        })
    }
}

#[derive(Default)]
pub struct FakeSessions {
    pub specs: Mutex<HashMap<String, SessionSpec>>,
    pub load_script: Mutex<VecDeque<Option<CheckpointEnvelope>>>,
    pub spec_reads: Mutex<Vec<Sid>>,
}

#[async_trait]
impl SessionStorePort for FakeSessions {
    async fn get_spec(&self, sid: &Sid) -> Result<Option<SessionSpec>, StoreError> {
        self.spec_reads.lock().unwrap().push(sid.clone());
        Ok(self.specs.lock().unwrap().get(&sid.0).cloned())
    }
    async fn acquire(
        &self,
        _: &Sid,
        _: &ShardClaim,
        _: Checkpoint,
    ) -> Result<AcquireOutcome, StoreError> {
        Err(StoreError::NotApplied { code: "sessions_script".into() })
    }
    async fn handoff_session(
        &self,
        _: &SessionOwnership,
        _: &ShardClaim,
        _: &RequestId,
    ) -> Result<SessionTransferOutcome, StoreError> {
        Err(StoreError::NotApplied { code: "sessions_script".into() })
    }
    async fn load(&self, _: &Sid) -> Result<Option<CheckpointEnvelope>, StoreError> {
        Ok(self.load_script.lock().unwrap().pop_front().unwrap_or(None))
    }
    async fn commit(&self, _: CommitRequest) -> Result<CommitOutcome, StoreError> {
        Err(StoreError::NotApplied { code: "sessions_script".into() })
    }
    async fn resolve_commit(
        &self,
        _: &SessionOwnership,
        _: &CommitId,
        _: &Digest,
    ) -> Result<CommitResolution, StoreError> {
        Err(StoreError::NotApplied { code: "sessions_script".into() })
    }
    async fn record_recovery_attempt(
        &self,
        _: &SessionOwnership,
        _: CommitSeq,
        _: RequestId,
    ) -> Result<RecoveryUpdate, StoreError> {
        Err(StoreError::NotApplied { code: "sessions_script".into() })
    }
}

#[derive(Default)]
pub struct FakeHistory {
    pub cuts: Mutex<Vec<NodeHistoryKey>>,
}

#[async_trait]
impl NodeHistoryRepoPort for FakeHistory {
    async fn committed_cut(&self, history: &NodeHistoryKey) -> Result<HistoryCut, StoreError> {
        self.cuts.lock().unwrap().push(history.clone());
        Ok(HistoryCut {
            history: history.clone(),
            boundary: 3,
            digest: Digest("sha256:cut-3".into()),
        })
    }
    async fn append_once(
        &self,
        _: &NodeHistoryKey,
        _: &InteractionId,
        _: &NodeHistoryEntry,
    ) -> Result<IdempotentWrite, StoreError> {
        Err(StoreError::NotApplied { code: "history_script".into() })
    }
    async fn read_at(
        &self,
        _: &NodeHistoryKey,
        _: &HistoryCut,
        _: &RoundBudgetProfile,
    ) -> Result<HistoryPage, StoreError> {
        Ok(HistoryPage { entries: vec![], truncated: false })
    }
    async fn freeze_node_input(
        &self,
        _: &RoundKey,
        _: &CorrelationKey,
        _: &HistoryCut,
        _: &RoundBudgetProfile,
    ) -> Result<PinnedHistory, StoreError> {
        Err(StoreError::NotApplied { code: "history_script".into() })
    }
    async fn load_node_input(
        &self,
        _: &RoundKey,
        _: &CorrelationKey,
        _: &HistoryCut,
        _: &RoundBudgetProfile,
    ) -> Result<PinnedHistory, StoreError> {
        Err(StoreError::NotApplied { code: "history_script".into() })
    }
    async fn release_node_input(
        &self,
        _: &RoundKey,
        _: &CorrelationKey,
    ) -> Result<IdempotentWrite, StoreError> {
        Err(StoreError::NotApplied { code: "history_script".into() })
    }
}

#[derive(Default)]
pub struct FakeBlobs {
    pub store: Mutex<HashMap<String, Vec<u8>>>,
    pub writes: Mutex<Vec<String>>,
}

#[async_trait]
impl BlobStorePort for FakeBlobs {
    async fn put_immutable(
        &self,
        identity: BlobRef,
        bytes: Vec<u8>,
    ) -> Result<IdempotentWrite, StoreError> {
        self.writes.lock().unwrap().push(identity.key.clone());
        let mut store = self.store.lock().unwrap();
        match store.get(&identity.key) {
            Some(existing) if existing != &bytes => Ok(IdempotentWrite::ContentConflict),
            Some(_) => Ok(IdempotentWrite::AlreadyApplied),
            None => {
                store.insert(identity.key, bytes);
                Ok(IdempotentWrite::Applied)
            }
        }
    }
    async fn get(&self, reference: &BlobRef) -> Result<Option<Vec<u8>>, StoreError> {
        Ok(self.store.lock().unwrap().get(&reference.key).cloned())
    }
}

pub struct Harness {
    pub inbox: Arc<FakeInbox>,
    pub rounds: Arc<FakeRounds>,
    pub sessions: Arc<FakeSessions>,
    pub history: Arc<FakeHistory>,
    pub blobs: Arc<FakeBlobs>,
}

impl Harness {
    pub fn new() -> Self {
        Self {
            inbox: Arc::new(FakeInbox::default()),
            rounds: Arc::new(FakeRounds::default()),
            sessions: Arc::new(FakeSessions::default()),
            history: Arc::new(FakeHistory::default()),
            blobs: Arc::new(FakeBlobs::default()),
        }
    }
    pub fn strict(&self) -> WorkerTaskAdmission {
        WorkerTaskAdmission::with_rounds(
            self.inbox.clone(),
            self.rounds.clone(),
            self.sessions.clone(),
            Arc::new(|| TimestampMillis(NOW)),
        )
        .with_node_history(self.history.clone(), self.blobs.clone())
        .unwrap()
    }
    pub fn strict_without_capture(&self) -> WorkerTaskAdmission {
        WorkerTaskAdmission::with_rounds(
            self.inbox.clone(),
            self.rounds.clone(),
            self.sessions.clone(),
            Arc::new(|| TimestampMillis(NOW)),
        )
    }
    /// The generic Worker wiring: no strict plane is configured at all.
    pub fn plain(&self) -> WorkerTaskAdmission {
        WorkerTaskAdmission::new(
            self.inbox.clone(),
            Arc::new(|| TimestampMillis(NOW)),
        )
    }
}

pub fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}

pub fn not_applied(code: &str) -> StoreError {
    StoreError::NotApplied { code: code.into() }
}

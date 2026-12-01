//! Scripted group ports and fixtures for the holder-fenced group calls.
//!
//! The rig's real partition board, holder fence and admission stay in place;
//! only the two ports a group call reaches — the licensed group agent client
//! and the node-history repo — plus the blob store are scripted here, so a
//! test decides exactly what the downstream answers and what history it
//! replays.
#![allow(
    dead_code,
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "test support"
)]

use crate::rig::*;
use async_trait::async_trait;
use bcs_dist_connector::{ConnectorEngine, ConnectorPorts, GroupDelivery};
use bcs_dist_encoding::{blob_reference, digest_fields, hex_of};
use bcs_dist_model::*;
use bcs_dist_store::version;
use bcs_service_api::port::dist_agent::{
    CancelOutcome, QueryOutcome, RemoteQuery, SendOutcome, StableSendRequest,
};
use bcs_service_api::port::dist_group_agent::{DistGroupAgentClientPort, GroupCallAuthority};
use bcs_service_api::port::repo::distributed::common::{IdempotentWrite, StoreError};
use bcs_service_api::port::repo::distributed::group_round::RoundBudgetProfile;
use bcs_service_api::port::repo::distributed::node_history::{
    CODE_NODE_INPUT_PIN_RELEASED, HistoryCut, HistoryManifest, HistoryPage, NodeHistoryEntry,
    NodeHistoryKind, NodeHistoryKey, NodeHistoryRepoPort, NodeHistoryRecord, PinnedHistory,
};
use bcs_service_api::port::repo::distributed::result::BlobStorePort;
use bcs_dist_store::codec::decode_inbox_entry;
use bcs_store_api::json::{JsonEdit, JsonMutation, JsonStorePlugin};
use bcs_store_api::stream::StreamId;
use bcs_store_api::{Expiry, WriteCondition, WriteOutcome};
use bcs_store_api::stream::StreamStorePlugin;
use bcs_store_api::zset::{ZAddMode, ZSetEntry, ZSetStorePlugin};
use serde_json::{Value, json};
use std::collections::VecDeque;
use std::num::{NonZeroU32, NonZeroU64};
use std::ops::Bound;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use tokio::sync::Notify;

/// Identity of the licensed round every group fixture uses: a strict group
/// session, its task `t07` and the node `research` of generation 1, attempt 1.
pub const GROUP_SID: &str = "s0042.g0123456789abcdef";
pub const GROUP_NODE: &str = "research";
pub const GROUP_AGENT: &str = "bot-research";
pub const GROUP_MANIFEST_KEY: &str = "fsm-node-cuts:v1:s0042.g0123456789abcdef:t07:1";

pub fn g_sid() -> Sid {
    Sid(GROUP_SID.into())
}

pub fn g_tid() -> Tid {
    Tid(format!("{GROUP_SID}.t07"))
}

pub fn g_did() -> Did {
    Did(format!("{}.fsm:1:{GROUP_NODE}:1", g_tid().0))
}

pub fn g_start_request_id() -> RequestId {
    bcs_dist_connector::identity::start_request_id(&g_did())
}

pub fn g_workflow() -> WorkflowRef {
    WorkflowRef {
        definition_id: "flow".into(),
        revision: "v1".into(),
        digest: Digest("sha256:frozen-flow-1".into()),
    }
}

pub fn g_round() -> RoundKey {
    RoundKey {
        scope: bcs_dist_test_runner::scope(),
        group: GroupId("editors".into()),
        sid: g_sid(),
        tid: g_tid(),
        generation: NonZeroU64::MIN,
    }
}

fn cut_digest(key: &NodeHistoryKey, boundary: u64) -> Digest {
    let fields: Vec<Vec<u8>> = key
        .components()
        .iter()
        .map(|field| field.as_bytes().to_vec())
        .chain([boundary.to_string().into_bytes()])
        .collect();
    let borrowed: Vec<&[u8]> = fields.iter().map(|field| field.as_slice()).collect();
    digest_fields(&borrowed)
}

pub fn g_history_key(node: &str) -> NodeHistoryKey {
    NodeHistoryKey {
        scope: bcs_dist_test_runner::scope(),
        group: GroupId("editors".into()),
        sid: g_sid(),
        workflow_ref: g_workflow(),
        node_id: CorrelationKey(node.into()),
    }
}

pub fn g_cut(node: &str, boundary: u64) -> HistoryCut {
    let history = g_history_key(node);
    HistoryCut {
        digest: cut_digest(&history, boundary),
        history,
        boundary,
    }
}

pub fn manifest_bytes(node: &str, boundary: u64) -> Vec<u8> {
    serde_json::to_vec(&HistoryManifest {
        round: g_round(),
        cuts: vec![g_cut(node, boundary)],
    })
    .unwrap()
}

/// The pin of the dispatch: what a delivered strict-round admission froze.
pub fn g_pin(query_by_task: bool, query_by_request: bool) -> DispatchHistory {
    DispatchHistory {
        query_by_task,
        query_by_request,
        agent: AgentId(GROUP_AGENT.into()),
        source: CorrelationKey(GROUP_NODE.into()),
        binding_version: BindingVersion("v1".into()),
        isolated_memory: true,
        round: g_round(),
        workflow: g_workflow(),
        cut_manifest: blob_reference(GROUP_MANIFEST_KEY, &manifest_bytes(GROUP_NODE, 2)),
    }
}

/// A group dispatch exactly as the Worker commits it: did, pool, binding and
/// pin all line up, so `drive_group` accepts it.
pub fn group_spec() -> DispatchSpec {
    group_spec_with_pin(g_pin(true, false))
}

pub fn group_spec_with_pin(pin: DispatchHistory) -> DispatchSpec {
    DispatchSpec {
        node_history: Some(pin),
        schema_version: 1,
        sid: g_sid(),
        tid: g_tid(),
        did: g_did(),
        source: CorrelationKey(GROUP_NODE.into()),
        attempt: 1,
        agent: AgentId(GROUP_AGENT.into()),
        pool: pool(),
        downstream_context: None,
        request: Payload::Inline(json!({"parts": [{"text": "review this"}]})),
        deadline: TimestampMillis(NOW + 300_000),
    }
}

/// One entry of the pinned history the scripted repo answers with.
#[derive(Clone)]
pub enum HistoryContent {
    /// Carried inline in the pin.
    Inline(Value),
    /// Held as an immutable blob the pin only references; `pinned_history`
    /// must resolve and digest-check it before the send.
    Stored(Value),
}

/// How the scripted node-history repo answers `load_node_input`.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum HistoryLoad {
    /// The frozen pin of the round.
    Pinned,
    /// A busy store; a temporary error that must be retried.
    Busy,
    /// The owning round finished and released the pin.
    Released,
    /// The history no longer decodes; a permanent refusal.
    Invalidated,
}

#[derive(Clone)]
pub struct GroupPlan {
    pub query_by_task: bool,
    pub query_by_request: bool,
    pub entries: Vec<HistoryContent>,
    pub load: HistoryLoad,
    pub not_sent_retries: u32,
}

impl Default for GroupPlan {
    fn default() -> Self {
        Self {
            query_by_task: true,
            query_by_request: false,
            entries: vec![
                HistoryContent::Inline(json!({"message": {"role": "user", "text": "prepare"}})),
                HistoryContent::Stored(json!({"message": {"role": "assistant", "text": "done"}})),
            ],
            load: HistoryLoad::Pinned,
            not_sent_retries: 1,
        }
    }
}

/// The pinned history a test plans, exactly as the repo hands it out: stored
/// entries stay by reference, so the Connector resolves them.
pub fn pinned_of(plan: &GroupPlan) -> PinnedHistory {
    let mut entries = Vec::new();
    for (i, content) in plan.entries.iter().enumerate() {
        let content = match content {
            HistoryContent::Inline(value) => Payload::Inline(value.clone()),
            HistoryContent::Stored(value) => {
                let bytes = serde_json::to_vec(value).unwrap();
                let key = format!("fsm-node-history/{GROUP_NODE}/{i}");
                Payload::Ref(blob_reference(&key, &bytes))
            }
        };
        entries.push(NodeHistoryRecord {
            interaction_id: InteractionId(format!("h-{}", i + 1)),
            entry: NodeHistoryEntry {
                round_generation: NonZeroU64::MIN,
                kind: NodeHistoryKind::NodeInput {
                    delivery: DeliveryState::Delivered,
                },
                content,
                round_outcome: None,
            },
        });
    }
    PinnedHistory {
        ordered_digest: ordered_digest(&entries),
        entries,
        truncated: false,
    }
}

fn ordered_digest(entries: &[NodeHistoryRecord]) -> Digest {
    let encoded: Vec<Vec<u8>> = entries
        .iter()
        .map(|record| serde_json::to_vec(record).unwrap())
        .collect();
    let borrowed: Vec<&[u8]> = encoded.iter().map(|bytes| bytes.as_slice()).collect();
    digest_fields(&borrowed)
}

/// The `SendProof` the Connector writes before the first group send,
/// computed exactly as `drive_group` does over the resolved pin.
pub fn g_send_proof(request: &Payload, resolved: &PinnedHistory) -> SendProof {
    let request_id = g_start_request_id();
    let context = format!("fsm-node:{}", request_id.0);
    let body = serde_json::to_vec(&(request, &context, resolved)).expect("the planned body encodes");
    SendProof {
        dedupe_domain: String::new(),
        guarantee_deadline: TimestampMillis(0),
        operation: ProofOperation::Start {
            request_id: request_id.clone(),
        },
        body_digest: digest_fields(&[b"fsm-start:v1", request_id.0.as_bytes(), &body]),
        config_digest: digest_fields(&[
            b"fsm-binding:v1",
            pool().0.as_bytes(),
            GROUP_AGENT.as_bytes(),
            b"v1",
            g_workflow().digest.0.as_bytes(),
        ]),
    }
}

/// What the scripted group client answers to one Start.
#[derive(Clone)]
pub enum GroupReply {
    Completed(Payload),
    Accepted,
    NotSent,
    Rejected(&'static str),
    Unknown,
}

#[derive(Default)]
pub struct ScriptedGroup {
    calls: Mutex<Vec<String>>,
    /// The full authority of every Start, for licensing assertions.
    pub authorities: Mutex<Vec<GroupCallAuthority>>,
    /// The pinned history each Start delivered, in order.
    pub histories: Mutex<Vec<PinnedHistory>>,
    /// Each Start request as handed over.
    pub requests: Mutex<Vec<StableSendRequest>>,
    starts: Mutex<VecDeque<Option<GroupReply>>>,
    /// Answers to queries; the last one repeats, an empty queue is Unavailable.
    queries: Mutex<VecDeque<QueryOutcome>>,
    /// Answers to cancels; an empty queue is OutcomeUnknown.
    cancels: Mutex<VecDeque<CancelOutcome>>,
    /// While set, the next `start` waits on the wire before answering.
    gate: Mutex<Option<tokio::sync::oneshot::Receiver<()>>>,
}

impl ScriptedGroup {
    pub fn on_start(&self, reply: GroupReply) {
        self.starts.lock().unwrap().push_back(Some(reply));
    }
    pub fn on_query(&self, outcome: QueryOutcome) {
        self.queries.lock().unwrap().push_back(outcome);
    }
    pub fn on_cancel(&self, outcome: CancelOutcome) {
        self.cancels.lock().unwrap().push_back(outcome);
    }
    pub fn calls(&self) -> Vec<String> {
        self.calls.lock().unwrap().clone()
    }
    pub fn count(&self, prefix: &str) -> usize {
        self.calls().iter().filter(|c| c.starts_with(prefix)).count()
    }
    /// Holds the next `start` on the wire until the returned sender fires.
    pub fn gate_next_start(&self) -> tokio::sync::oneshot::Sender<()> {
        let (tx, rx) = tokio::sync::oneshot::channel();
        *self.gate.lock().unwrap() = Some(rx);
        tx
    }
}

#[async_trait]
impl DistGroupAgentClientPort for ScriptedGroup {
    async fn start(
        &self,
        authority: &GroupCallAuthority,
        request: StableSendRequest,
        history: PinnedHistory,
    ) -> SendOutcome {
        self.calls.lock().unwrap().push(format!(
            "start {} node={}",
            request.request_id.0, authority.binding.source.0
        ));
        self.authorities.lock().unwrap().push(authority.clone());
        self.histories.lock().unwrap().push(history);
        self.requests.lock().unwrap().push(request.clone());
        let gate = self.gate.lock().unwrap().take();
        if let Some(gate) = gate {
            let _ = gate.await;
        }
        match self.starts.lock().unwrap().pop_front().flatten() {
            Some(GroupReply::Completed(result)) => SendOutcome::Completed { result },
            Some(GroupReply::Accepted) => SendOutcome::Accepted {
                remote: remote(),
                events: None,
            },
            Some(GroupReply::NotSent) => SendOutcome::NotSent {
                code: "connect_refused".into(),
            },
            Some(GroupReply::Rejected(code)) => SendOutcome::Rejected { code: code.into() },
            Some(GroupReply::Unknown) | None => SendOutcome::OutcomeUnknown {
                code: "timeout".into(),
            },
        }
    }
    async fn query(&self, authority: &GroupCallAuthority, query: RemoteQuery) -> QueryOutcome {
        let what = match &query {
            RemoteQuery::ByRequest(id) => format!("query_request {}", id.0),
            RemoteQuery::ByTask(task) => format!("query_task {}", task.task_id),
        };
        self.calls
            .lock()
            .unwrap()
            .push(format!("{what} node={}", authority.binding.source.0));
        let mut queue = self.queries.lock().unwrap();
        match queue.len() {
            0 => QueryOutcome::Unavailable {
                code: "unscripted".into(),
            },
            1 => queue.front().cloned().unwrap(),
            _ => queue.pop_front().unwrap(),
        }
    }
    async fn cancel(
        &self,
        authority: &GroupCallAuthority,
        _remote: &RemoteTaskRef,
        request_id: RequestId,
    ) -> CancelOutcome {
        self.calls.lock().unwrap().push(format!(
            "cancel {} node={}",
            request_id.0, authority.binding.source.0
        ));
        self.cancels
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(CancelOutcome::OutcomeUnknown {
                code: "unscripted".into(),
            })
    }
}

/// Scripted node history: answers `load_node_input` from the plan, verifies
/// the cut it was handed, and can hold one load on the wire so a test can
/// change the world mid-history or answer with the store's failure modes.
pub struct ScriptedHistory {
    round: RoundKey,
    node: CorrelationKey,
    cut: HistoryCut,
    mode: Mutex<HistoryLoad>,
    pub pinned: Mutex<PinnedHistory>,
    /// `(boundary of the cut)` of every load asked, in order.
    pub asked: Mutex<Vec<u64>>,
    hold: AtomicBool,
    held: Notify,
}

impl ScriptedHistory {
    #[allow(clippy::too_many_arguments, reason = "plain fixture data")]
    pub fn new(
        round: RoundKey,
        node: CorrelationKey,
        cut: HistoryCut,
        mode: HistoryLoad,
        pinned: PinnedHistory,
    ) -> Self {
        Self {
            round,
            node,
            cut,
            mode: Mutex::new(mode),
            pinned: Mutex::new(pinned),
            asked: Mutex::new(Vec::new()),
            hold: AtomicBool::new(false),
            held: Notify::new(),
        }
    }

    /// Holds every following `load_node_input` until `release_loads`.
    pub fn hold_loads(&self) {
        self.hold.store(true, Ordering::SeqCst);
    }

    pub fn release_loads(&self) {
        self.hold.store(false, Ordering::SeqCst);
        self.held.notify_waiters();
    }

    /// Replaces the content of one pinned entry (fixture corruption).
    pub fn replace_entry_content(&self, index: usize, content: Payload) {
        self.pinned.lock().unwrap().entries[index].entry.content = content;
    }
}

#[async_trait]
impl NodeHistoryRepoPort for ScriptedHistory {
    async fn committed_cut(&self, history: &NodeHistoryKey) -> Result<HistoryCut, StoreError> {
        let boundary = u64::try_from(self.pinned.lock().unwrap().entries.len()).unwrap_or(1);
        Ok(HistoryCut {
            digest: cut_digest(history, boundary),
            history: history.clone(),
            boundary,
        })
    }
    async fn append_once(
        &self,
        _history: &NodeHistoryKey,
        _interaction_id: &InteractionId,
        _entry: &NodeHistoryEntry,
    ) -> Result<IdempotentWrite, StoreError> {
        Ok(IdempotentWrite::Applied)
    }
    async fn read_at(
        &self,
        _history: &NodeHistoryKey,
        _cut: &HistoryCut,
        _budget: &RoundBudgetProfile,
    ) -> Result<HistoryPage, StoreError> {
        Ok(HistoryPage {
            entries: self.pinned.lock().unwrap().entries.clone(),
            truncated: false,
        })
    }
    async fn freeze_node_input(
        &self,
        _round: &RoundKey,
        _node: &CorrelationKey,
        _cut: &HistoryCut,
        _budget: &RoundBudgetProfile,
    ) -> Result<PinnedHistory, StoreError> {
        Ok(self.pinned.lock().unwrap().clone())
    }
    async fn load_node_input(
        &self,
        round: &RoundKey,
        node: &CorrelationKey,
        cut: &HistoryCut,
        _budget: &RoundBudgetProfile,
    ) -> Result<PinnedHistory, StoreError> {
        if *round != self.round || *node != self.node || cut.history.node_id != self.node {
            return Err(StoreError::Invalid {
                code: "fixture_history_binding".into(),
            });
        }
        if cut.digest != cut_digest(&cut.history, cut.boundary) {
            return Err(StoreError::Invalid {
                code: "fixture_history_cut_digest".into(),
            });
        }
        while self.hold.load(Ordering::SeqCst) {
            self.held.notified().await;
        }
        self.asked.lock().unwrap().push(cut.boundary);
        match *self.mode.lock().unwrap() {
            HistoryLoad::Pinned => Ok(self.pinned.lock().unwrap().clone()),
            HistoryLoad::Busy => Err(StoreError::NotApplied {
                code: "node_history_busy".into(),
            }),
            HistoryLoad::Released => Err(StoreError::NotApplied {
                code: CODE_NODE_INPUT_PIN_RELEASED.into(),
            }),
            HistoryLoad::Invalidated => Err(StoreError::Invalid {
                code: "node_history_corrupt".into(),
            }),
        }
    }
    async fn release_node_input(
        &self,
        _round: &RoundKey,
        _node: &CorrelationKey,
    ) -> Result<IdempotentWrite, StoreError> {
        Ok(IdempotentWrite::Applied)
    }
}

/// The in-memory blob store of the rig, wrapped so a test can fail or
/// conflict a chosen number of gets and puts (the Connector retries both).
#[derive(Default)]
pub struct FlakyBlobs {
    pub blobs: MemoryBlobs,
    get_fails: Mutex<VecDeque<StoreError>>,
    put_fails: Mutex<VecDeque<StoreError>>,
    conflicts: Mutex<usize>,
    /// Every `get`, whether it failed or not.
    pub gets: AtomicUsize,
    pub puts: AtomicUsize,
}

impl FlakyBlobs {
    /// The next `n` gets fail with `error`.
    pub fn fail_get(&self, n: usize, error: StoreError) {
        let mut fails = self.get_fails.lock().unwrap();
        for _ in 0..n {
            fails.push_back(error.clone());
        }
    }
    /// The next `n` puts fail with `error`.
    pub fn fail_put(&self, n: usize, error: StoreError) {
        let mut fails = self.put_fails.lock().unwrap();
        for _ in 0..n {
            fails.push_back(error.clone());
        }
    }
    /// The next `n` puts answer `ContentConflict` without storing.
    pub fn conflict_put(&self, n: usize) {
        *self.conflicts.lock().unwrap() += n;
    }
}

#[async_trait]
impl BlobStorePort for FlakyBlobs {
    async fn put_immutable(
        &self,
        identity: BlobRef,
        bytes: Vec<u8>,
    ) -> Result<IdempotentWrite, StoreError> {
        self.puts.fetch_add(1, Ordering::SeqCst);
        if *self.conflicts.lock().unwrap() > 0 {
            *self.conflicts.lock().unwrap() -= 1;
            return Ok(IdempotentWrite::ContentConflict);
        }
        if let Some(error) = self.put_fails.lock().unwrap().pop_front() {
            return Err(error);
        }
        BlobStorePort::put_immutable(&self.blobs, identity, bytes).await
    }
    async fn get(&self, reference: &BlobRef) -> Result<Option<Vec<u8>>, StoreError> {
        self.gets.fetch_add(1, Ordering::SeqCst);
        if let Some(error) = self.get_fails.lock().unwrap().pop_front() {
            return Err(error);
        }
        BlobStorePort::get(&self.blobs, reference).await
    }
}

/// One group dispatch around the rig's real partition board and admission.
pub struct GroupRig {
    pub rig: Rig,
    pub client: Arc<ScriptedGroup>,
    pub history: Arc<ScriptedHistory>,
    pub blobs: Arc<FlakyBlobs>,
    pub plan: GroupPlan,
}

impl GroupRig {
    pub async fn new(plan: GroupPlan) -> Self {
        let mut rig = Rig::new().await;
        rig.config.not_sent_retries = plan.not_sent_retries;
        // The session and task the licensed round admits into: the real inbox
        // producer refuses a dispatch whose session does not exist.
        let mut session = bcs_dist_test_runner::specification(g_sid());
        session.shard = bcs_dist_store::layout::KeyLayout::shard_of(&session.sid).unwrap();
        let task = bcs_dist_test_runner::metadata(&session, g_tid());
        use bcs_store_api::document::DocumentStorePlugin;
        rig.store
            .model
            .create_document(
                &layout().spec(&session.sid).unwrap(),
                &serde_json::to_value(&session).unwrap(),
            )
            .await
            .unwrap();
        rig.store
            .model
            .create_document(
                &layout().task(&task.tid).unwrap(),
                &serde_json::to_value(&task).unwrap(),
            )
            .await
            .unwrap();

        let blobs = FlakyBlobs::default();
        blobs
            .blobs
            .blobs
            .lock()
            .unwrap()
            .insert(GROUP_MANIFEST_KEY.into(), manifest_bytes(GROUP_NODE, 2));
        for (i, content) in plan.entries.iter().enumerate() {
            if let HistoryContent::Stored(value) = content {
                let bytes = serde_json::to_vec(value).unwrap();
                blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .insert(format!("fsm-node-history/{GROUP_NODE}/{i}"), bytes);
            }
        }
        let pinned = pinned_of(&plan);
        let history = Arc::new(ScriptedHistory::new(
            g_round(),
            CorrelationKey(GROUP_NODE.into()),
            g_cut(GROUP_NODE, plan.entries.len() as u64),
            plan.load,
            pinned,
        ));
        Self {
            rig,
            client: Arc::new(ScriptedGroup::default()),
            history,
            blobs: Arc::new(blobs),
            plan,
        }
    }

    pub fn ports(&self) -> ConnectorPorts {
        let mut ports = self.rig.ports();
        ports.blobs = self.blobs.clone();
        ports
    }

    /// The engine with the group delivery wired in; the rig's Direct agent
    /// stays reachable for assertions but must never be called.
    pub fn engine(&self) -> ConnectorEngine {
        ConnectorEngine::with_group_delivery(
            self.rig.config.clone(),
            self.ports(),
            GroupDelivery {
                client: self.client.clone(),
                history: self.history.clone(),
            },
        )
        .unwrap()
    }

    pub fn start(&self) -> Running {
        let engine = self.engine();
        let looped = engine.clone();
        let task = tokio::spawn(async move { looped.run().await });
        Running { engine, task }
    }

    pub async fn create_spec(&self, spec: DispatchSpec) -> bool {
        self.rig.worker.create_spec(spec).await
    }

    /// Creates the standard, valid group dispatch, with the query
    /// capabilities the plan names.
    pub async fn create(&self) -> bool {
        self.create_spec(group_spec_with_pin(g_pin(
            self.plan.query_by_task,
            self.plan.query_by_request,
        )))
        .await
    }

    pub async fn notify(&self) -> StreamId {
        self.rig.worker.notify_did(&g_did()).await
    }

    pub async fn doc(&self) -> Value {
        self.rig
            .store
            .model
            .get_json(&layout().disp(&g_did()).unwrap())
            .await
            .unwrap()
            .unwrap()
            .value
    }

    pub async fn phase(&self) -> String {
        match self
            .rig
            .store
            .model
            .get_json(&layout().disp(&g_did()).unwrap())
            .await
            .unwrap()
        {
            Some(doc) => doc.value["execution"]["phase"].as_str().unwrap_or("?").to_owned(),
            None => "missing".to_owned(),
        }
    }

    /// The session's inbox, as decoded agent events, oldest first.
    pub async fn events(&self) -> Vec<(InputEnvelope, AgentEvent)> {
        let key = layout().inbox(&g_sid()).unwrap();
        let page = match StreamStorePlugin::range(
            &self.rig.store.model,
            &key,
            Bound::Unbounded,
            Bound::Unbounded,
            NonZeroU32::new(500).unwrap(),
            false,
        )
        .await
        {
            Ok(page) => page,
            Err(_) => return Vec::new(),
        };
        page.entries
            .iter()
            .map(|entry| {
                let envelope = decode_inbox_entry(&g_sid(), &entry.fields).unwrap();
                let InputBody::Agent { event } = envelope.body.clone() else {
                    panic!("not an agent input");
                };
                (envelope, event)
            })
            .collect()
    }

    pub async fn kinds(&self) -> Vec<String> {
        self.events()
            .await
            .iter()
            .map(|(_, event)| kind_name(&event.kind).to_owned())
            .collect()
    }

    /// Replaces the stored execution with a hand-built one (the state a former
    /// holder left behind).
    pub async fn seed_execution(&self, execution: DispatchExecution) {
        self.patch_execution(|_| execution).await;
    }

    /// Patches the stored execution (reads, changes, writes at version + 1).
    pub async fn patch_execution(
        &self,
        change: impl FnOnce(&DispatchExecution) -> DispatchExecution,
    ) {
        let key = layout().disp(&g_did()).unwrap();
        let doc = self.rig.store.model.get_json(&key).await.unwrap().unwrap();
        let execution: DispatchExecution =
            serde_json::from_value(doc.value["execution"].clone()).unwrap();
        let execution = change(&execution);
        let outcome = self
            .rig
            .store
            .model
            .mutate_json(
                &key,
                WriteCondition::Newer(version::next(doc.version).unwrap()),
                JsonMutation::Patch(vec![JsonEdit::Set {
                    pointer: "/execution".into(),
                    value: serde_json::to_value(&execution).unwrap(),
                }]),
                Expiry::Preserve,
            )
            .await
            .unwrap();
        assert!(matches!(outcome, WriteOutcome::Applied { .. }), "patch raced");
    }

    /// Writes a cancel intent into the dispatch, as the Worker does.
    pub async fn cancel_request(&self, request_id: &str) {
        let key = layout().disp(&g_did()).unwrap();
        loop {
            let doc = self.rig.store.model.get_json(&key).await.unwrap().unwrap();
            let mut control: DispatchControlState =
                serde_json::from_value(doc.value["control"].clone()).unwrap();
            if control.cancel.is_some() {
                return;
            }
            control.cancel = Some(CancelIntent {
                request_id: RequestId(request_id.into()),
                reason: None,
            });
            let outcome = self
                .rig
                .store
                .model
                .mutate_json(
                    &key,
                    WriteCondition::Newer(version::next(doc.version).unwrap()),
                    JsonMutation::Patch(vec![JsonEdit::Set {
                        pointer: "/control".into(),
                        value: serde_json::to_value(&control).unwrap(),
                    }]),
                    Expiry::Preserve,
                )
                .await
                .unwrap();
            if matches!(outcome, WriteOutcome::Applied { .. }) {
                return;
            }
        }
    }

    /// Indexes the dispatch as a due verification of its partition, the way
    /// `hand_off_verification` does when a holder records uncertainty.
    pub async fn index_verification(&self) {
        let key = layout().partition_verification(&pool(), 0).unwrap();
        ZSetStorePlugin::add(
            &*self.rig.store,
            &key,
            &[ZSetEntry {
                member: g_did().0.clone(),
                score: NOW as f64,
            }],
            ZAddMode::Upsert,
        )
        .await
        .unwrap();
    }

    /// Writes the state of a holder that recorded its node's final answer and
    /// crashed before reporting or finishing it. The evidence is exactly what
    /// `remember_node_response` writes: a stable slot id plus an immutable
    /// content reference.
    pub async fn seed_interrupted_final(&self) {
        let answer = completed_answer();
        let verified = {
            let mut verified = answer.clone();
            verified["result_digest"] = json!("sha256:seeded");
            verified
        };
        let bytes = serde_json::to_vec(&verified).unwrap();
        let reference = blob_reference("", &bytes);
        let recorded = BlobRef {
            key: format!("fsm-node-response:v1:{}", hex_of(&reference.digest)),
            digest: reference.digest.clone(),
        };
        self.blobs
            .blobs
            .blobs
            .lock()
            .unwrap()
            .insert(recorded.key.clone(), bytes);
        let id = InteractionId(format!(
            "node-reply:{}",
            hex_of(&digest_fields(&[
                b"fsm-node-response:v1",
                g_did().0.as_bytes(),
                b"final"
            ]))
        ));
        let spec = group_spec();
        self.create().await;
        self.seed_execution(DispatchExecution {
            send_proof: Some(g_send_proof(&spec.request, &pinned_of(&self.plan))),
            node_input_delivery: Some(DeliveryState::Delivered),
            node_responses: vec![NodeResponseEvidence {
                id,
                kind: AgentEventKind::Final,
                content: recorded,
            }],
            verification: None,
            quarantined: None,
            holder: None,
            phase: DispatchPhase::Sending,
            remote: None,
            confirmed_input_through: None,
            cancellation: CancelObservation::NotSent,
            outcome: None,
        })
        .await;
    }
}

/// A complete bounded answer of the licensed node.
pub fn completed_answer() -> Value {
    json!({"state": "completed", "artifacts":[{"artifactId":"answer", "parts": [{"text": "review answer"}]}]})
}

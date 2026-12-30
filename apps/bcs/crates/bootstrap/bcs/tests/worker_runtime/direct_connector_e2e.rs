//! Dual-Connector E2E regression branches driven by `direct_worker_story.py`:
//! 1. Abnormal membership loss (`Renewal::Lost`) during a transient batch claim
//!    failure before partition handoff: old instance must stop claiming/retrying
//!    immediately, already-held call still completes, peer takes over and
//!    completes pending tasks.
//! 2. Large-batch command handoff covering both 4096 and 4097 boundaries
//!    (initial tail replay and steady-state `XREAD`): verifies `HandoffRequest`
//!    cursor continuity, inspects every actual `StreamId` returned to the
//!    successor to prove zero prefix re-read, and confirms fresh A2A requests
//!    complete normally over loopback HTTP.

use super::{assembly::Host, direct::loopback_peer::LoopbackHttpPeer};
use async_trait::async_trait;
use bcs_a2a_binding_api::dist::{DistAgentResolver, ResolvedAgent};
use bcs_app_a2a_delivery::dist_agent::A2aDistAgentClient;
use bcs_dist_connector::{ConnectorConfig, ConnectorEngine, ConnectorPorts, rules::DistConnectorRules};
use bcs_dist_connector_store::{DispatchBoardConfig, StoreDispatchQueue};
use bcs_dist_model::*;
use bcs_dist_projection::OutputProjectionService;
use bcs_dist_store::{
    budget::{ScanBudgetConfig, SharedScanBudget},
    command::{CommandStreams, encode_notification},
    coordination::CoordinationStore,
    dispatch::{DispatchConfig, DispatchStores, StoreDispatch},
    inbox::{Clock, InboxProducerConfig, StoreInboxProducer, SystemClock},
    layout::KeyLayout,
    version,
};
use bcs_dist_worker::{WorkerRuntime, WorkerTaskAdmission};
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::{
    core::dist_admission::{TaskAdmissionCommand, TaskAdmissionCoreService},
    port::{
        dist_agent::FrozenSessionProposal,
        dist_runtime::{DistPeerPort, DistRuntimeControlPort},
        repo::distributed::{
            common::{Page, PageRequest, StoreError},
            dispatch::{
                ClaimOutcome, CommandFeedPort, DispatchClaimRequest, DispatchControlPort,
                DispatchQueuePort, FirstStartCheck, ResumeOwnedDispatch,
            },
            ownership::{
                HandoffOutcome, HandoffRequest, Liveness, MemberRecord, MembershipLease,
                MembershipPort, Renewal, RuntimeRole, ShardLeasePort,
            },
        },
    },
    types::{
        a2a_bot::{A2aBinding, A2aInterface, A2aUpdateMode},
        dist_runtime::RuntimeError,
    },
};
use bcs_store_api::{
    Expiry, StoreCapability, StorePlugin, StoreResult, WriteCondition,
    json::{JsonMutation, JsonStorePlugin},
    stream::{
        AppendId, ClaimPage, GroupCreateOutcome, GroupStart, ReadOptions, StreamBatch, StreamEntry,
        StreamId, StreamPage, StreamRead, StreamStorePlugin, TrimPolicy, TrimResult,
    },
};
use bcs_test_support::store_model::Model;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashSet},
    num::NonZeroU32,
    ops::Bound,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{sync::Notify, task::JoinHandle};

struct StaticAgentResolver(String);

#[async_trait]
impl DistAgentResolver for StaticAgentResolver {
    async fn resolve(&self, _: &AgentId) -> Result<ResolvedAgent, String> {
        Ok(ResolvedAgent {
            interface: A2aInterface {
                url: self.0.clone(),
                tenant: None,
                protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: A2aUpdateMode::Stream,
            },
            bearer: None,
            extensions: vec![bcs_a2a_binding_api::delivery::DEDUP_EXTENSION.into()],
            required_extensions: vec![],
        })
    }
}

fn a2a_agent(agent_url: &str) -> Arc<A2aDistAgentClient> {
    let guard = OutboundUrlGuard::new(true, true);
    Arc::new(
        A2aDistAgentClient::new(
            Arc::new(StaticAgentResolver(agent_url.to_owned())),
            Arc::new(LoopbackHttpPeer(guard)),
        )
        .with_outbound_observer(bcs_dist_connector::observer::observe_outbound),
    )
}

fn one_partition() -> CommandStreams {
    CommandStreams::new(NonZeroU32::MIN)
}

fn dispatch_spec(pool: &PoolId, id: &str, text: &str) -> DispatchSpec {
    let sid = Sid(format!("s0000.{id}"));
    let tid = Tid(format!("s0000.{id}.t1"));
    let did = Did(format!("s0000.{id}.t1.agent.1"));
    DispatchSpec {
        hop: HopMetadata::default(),
        schema_version: DISPATCH_SCHEMA_VERSION,
        did,
        sid,
        tid,
        source: CorrelationKey(format!("src-{id}")),
        agent: AgentId("analyst".into()),
        pool: pool.clone(),
        attempt: 1,
        request: Payload::Inline(json!({"role": "ROLE_USER", "parts": [{"text": text}]})),
        downstream_context: None,
        deadline: TimestampMillis(SystemClock.now().0 + 60_000),
    }
}

async fn store_dispatch_doc(
    stores: &ScenarioStores,
    spec: &DispatchSpec,
) -> anyhow::Result<()> {
    let mut session = super::workload::specification(spec.sid.clone());
    session.shard = ShardId(0);
    session.target = SessionTarget::DirectAgent { agent: spec.agent.clone() };
    session.authorized_agents = vec![AuthorizedAgent { agent: spec.agent.clone() }];
    let admission = WorkerTaskAdmission::new(stores.inbox.clone(), Arc::new(|| SystemClock.now()));
    admission
        .admit(
            &session.scope,
            TaskAdmissionCommand {
                received_at: None,
                input: InputEnvelope {
                    hop: HopMetadata::default(),
                    schema_version: INBOX_SCHEMA_VERSION,
                    sid: spec.sid.clone(),
                    tid: spec.tid.clone(),
                    input_id: InputId(format!("in-{}", spec.did.0)),
                    business_digest: Digest(String::new()),
                    body: InputBody::User {
                        payload: spec.request.clone(),
                    },
                },
                create_session: Some(FrozenSessionProposal {
                    external_session: None,
                    target: session.target,
                    mode_envelope: session.mode_envelope,
                    authorized_agents: session.authorized_agents,
                    limits: session.limits,
                }),
                start_task: true,
            },
        )
        .await?;
    let key = stores.layout.disp(&spec.did)?;
    let view = DispatchView {
        spec: spec.clone(),
        control: DispatchControlState { cancel: None, pending_input: Vec::new() },
        execution: DispatchExecution {
            holder: None,
            phase: DispatchPhase::Created,
            remote: None,
            direct_message: None,
            rejected_input: None,
            confirmed_input_through: None,
            cancellation: CancelObservation::NotSent,
            outcome: None,
        },
    };
    let mut doc = serde_json::to_value(&view)?;
    doc["expires_at_ms"] = json!(0);
    doc["receipts"] = json!([]);
    doc["due"] = Value::Null;
    stores
        .model
        .mutate_json(&key, WriteCondition::Newer(version::CREATE), JsonMutation::Replace(doc), Expiry::Persistent)
        .await?;
    Ok(())
}

fn format_id(id: StreamId) -> String {
    format!("{}-{}", id.major, id.minor)
}

struct ScenarioStores {
    model: Arc<Model>,
    layout: KeyLayout,
    pool: PoolId,
    coordination: Arc<CoordinationStore>,
    partitions: Arc<CoordinationStore>,
    inbox: Arc<StoreInboxProducer>,
    dispatch: Arc<StoreDispatch>,
}

impl ScenarioStores {
    fn new(namespace: &str, pool_name: &str) -> anyhow::Result<Self> {
        let model = Arc::new(Model::default());
        let layout = KeyLayout::new("singlebox", namespace)?;
        let pool = PoolId(pool_name.into());
        let budget = Arc::new(SharedScanBudget::new(ScanBudgetConfig::default())?);
        let coordination = Arc::new(CoordinationStore::new(
            model.clone(), model.clone(), model.clone(), layout.clone(),
        )?);
        let partitions = Arc::new(
            CoordinationStore::new(model.clone(), model.clone(), model.clone(), layout.clone())?
                .with_partition_owners(pool.clone())?,
        );
        let inbox = Arc::new(StoreInboxProducer::new(
            budget.clone(),
            Arc::new(OutputProjectionService),
            model.clone(), model.clone(), model.clone(),
            layout.clone(),
            Arc::new(SystemClock),
            InboxProducerConfig::new(BackendId(namespace.into())),
        )?);
        let dispatch = Arc::new(StoreDispatch::new(
            DispatchStores {
                scan_budget: budget,
                documents: model.clone(),
                streams: model.clone(),
                index: model.clone(),
                membership: coordination.clone(),
            },
            layout.clone(),
            DispatchConfig { command_streams: one_partition(), ..Default::default() },
        )?);
        Ok(Self { model, layout, pool, coordination, partitions, inbox, dispatch })
    }

    fn queue(
        &self,
        stream: Arc<dyn StreamStorePlugin>,
        membership: Arc<dyn MembershipPort>,
        board: DispatchBoardConfig,
    ) -> anyhow::Result<Arc<StoreDispatchQueue>> {
        Ok(Arc::new(StoreDispatchQueue::new(
            self.model.clone(),
            self.model.clone(),
            stream,
            membership,
            self.partitions.clone(),
            self.layout.clone(),
            Arc::new(SystemClock),
            board,
        )?))
    }
}

#[derive(Default)]
struct RecordingPeers {
    engines: Mutex<Vec<ConnectorEngine>>,
    requests: Mutex<Vec<HandoffRequest>>,
}

#[async_trait]
impl DistPeerPort for RecordingPeers {
    async fn handoff(&self, target: &MemberRecord, request: HandoffRequest) -> Result<HandoffOutcome, RuntimeError> {
        self.requests.lock().unwrap().push(request.clone());
        let engines = self.engines.lock().unwrap().clone();
        for candidate in engines {
            if candidate.snapshot().await?.instance == target.instance {
                return candidate.accept_handoff(request).await;
            }
        }
        Err(RuntimeError { code: "peer_offline".into() })
    }
}

struct InstrumentedStreamStore {
    inner: Arc<Model>,
    hold_reads: AtomicBool,
    release: Notify,
    recording: AtomicBool,
    range_calls: AtomicUsize,
    read_ids: Mutex<Vec<StreamId>>,
}

impl InstrumentedStreamStore {
    fn new(inner: Arc<Model>) -> Self {
        Self {
            inner,
            hold_reads: AtomicBool::new(false),
            release: Notify::new(),
            recording: AtomicBool::new(false),
            range_calls: AtomicUsize::new(0),
            read_ids: Mutex::new(Vec::new()),
        }
    }

    fn start_recording(&self) {
        self.range_calls.store(0, Ordering::SeqCst);
        self.read_ids.lock().unwrap().clear();
        self.recording.store(true, Ordering::SeqCst);
    }
}

impl StorePlugin for InstrumentedStreamStore {
    fn supports(&self, capability: StoreCapability) -> bool {
        self.inner.supports(capability)
    }
}

#[async_trait]
impl StreamStorePlugin for InstrumentedStreamStore {
    async fn append(&self, key: &str, id: AppendId, fields: &BTreeMap<String, Vec<u8>>) -> StoreResult<StreamId> {
        self.inner.append(key, id, fields).await
    }
    async fn read(&self, reads: &[StreamRead], options: ReadOptions) -> StoreResult<Vec<StreamBatch>> {
        while self.hold_reads.load(Ordering::SeqCst) {
            self.release.notified().await;
        }
        let batches = self.inner.read(reads, options).await?;
        if self.recording.load(Ordering::SeqCst) {
            let mut recorded = self.read_ids.lock().unwrap();
            for batch in &batches {
                recorded.extend(batch.page.entries.iter().map(|entry| entry.id));
            }
        }
        Ok(batches)
    }
    async fn range(
        &self,
        key: &str,
        start: Bound<StreamId>,
        end: Bound<StreamId>,
        limit: NonZeroU32,
        reverse: bool,
    ) -> StoreResult<StreamPage> {
        if self.recording.load(Ordering::SeqCst) {
            self.range_calls.fetch_add(1, Ordering::SeqCst);
        }
        let page = self.inner.range(key, start, end, limit, reverse).await?;
        if self.recording.load(Ordering::SeqCst) {
            self.read_ids.lock().unwrap().extend(page.entries.iter().map(|entry| entry.id));
        }
        Ok(page)
    }
    async fn trim(&self, key: &str, policy: TrimPolicy) -> StoreResult<TrimResult> {
        self.inner.trim(key, policy).await
    }
    async fn create_group(&self, key: &str, group: &str, start: GroupStart) -> StoreResult<GroupCreateOutcome> {
        self.inner.create_group(key, group, start).await
    }
    async fn read_group(&self, key: &str, group: &str, consumer: &str, options: ReadOptions) -> StoreResult<Vec<StreamEntry>> {
        self.inner.read_group(key, group, consumer, options).await
    }
    async fn ack(&self, key: &str, group: &str, ids: &[StreamId]) -> StoreResult<u64> {
        self.inner.ack(key, group, ids).await
    }
    async fn claim_idle(
        &self,
        key: &str,
        group: &str,
        consumer: &str,
        min_idle: Duration,
        start: Option<StreamId>,
        limit: NonZeroU32,
    ) -> StoreResult<ClaimPage> {
        self.inner.claim_idle(key, group, consumer, min_idle, start, limit).await
    }
}

struct LossMembership {
    inner: Arc<CoordinationStore>,
    target_node: String,
    target_lease: Mutex<Option<MembershipLease>>,
    trigger_loss: AtomicBool,
    loss_delivered: AtomicBool,
    mark_dead: AtomicBool,
}

impl LossMembership {
    fn new(inner: Arc<CoordinationStore>, target_node: &str) -> Self {
        Self {
            inner,
            target_node: target_node.to_owned(),
            target_lease: Mutex::new(None),
            trigger_loss: AtomicBool::new(false),
            loss_delivered: AtomicBool::new(false),
            mark_dead: AtomicBool::new(false),
        }
    }
}

#[async_trait]
impl MembershipPort for LossMembership {
    async fn register(
        &self,
        instance: Instance,
        role: RuntimeRole,
        control_address: String,
        ttl: Duration,
    ) -> Result<MembershipLease, StoreError> {
        let lease = self.inner.register(instance, role, control_address, ttl).await?;
        if lease.instance.node == self.target_node {
            *self.target_lease.lock().unwrap() = Some(lease.clone());
        }
        Ok(lease)
    }
    async fn renew(&self, lease: &MembershipLease, ttl: Duration) -> Result<Renewal, StoreError> {
        if lease.instance.node == self.target_node && self.trigger_loss.load(Ordering::SeqCst) {
            self.loss_delivered.store(true, Ordering::SeqCst);
            return Ok(Renewal::Lost);
        }
        self.inner.renew(lease, ttl).await
    }
    async fn set_draining(&self, lease: &MembershipLease) -> Result<Renewal, StoreError> {
        self.inner.set_draining(lease).await
    }
    async fn retire(&self, lease: &MembershipLease) -> Result<(), StoreError> {
        self.inner.retire(lease).await
    }
    async fn liveness(&self, instance: &Instance) -> Result<Liveness, StoreError> {
        if instance.node == self.target_node && self.mark_dead.load(Ordering::SeqCst) {
            return Ok(Liveness::Dead);
        }
        self.inner.liveness(instance).await
    }
    async fn members(&self, role: RuntimeRole, page: PageRequest) -> Result<Page<MemberRecord>, StoreError> {
        let mut page = self.inner.members(role, page).await?;
        if self.mark_dead.load(Ordering::SeqCst) {
            page.items.retain(|m| m.instance.node != self.target_node);
        }
        Ok(page)
    }
}

struct LossTransientQueue {
    inner: Arc<StoreDispatchQueue>,
    membership: Arc<LossMembership>,
    fail_once: Mutex<HashSet<String>>,
    trigger_on: String,
    post_loss_claims: AtomicUsize,
}

impl LossTransientQueue {
    fn maybe_fail(&self, req: &DispatchClaimRequest) -> Result<(), StoreError> {
        if req.me.node == self.membership.target_node {
            if self.membership.loss_delivered.load(Ordering::SeqCst) {
                self.post_loss_claims.fetch_add(1, Ordering::SeqCst);
            }
            if self.fail_once.lock().unwrap().remove(&req.did.0) {
                if req.did.0 == self.trigger_on {
                    self.membership.trigger_loss.store(true, Ordering::SeqCst);
                }
                return Err(StoreError::OutcomeUnknown {
                    operation_id: format!("e2e-transient-claim-{}", req.did.0),
                });
            }
        }
        Ok(())
    }
}

#[async_trait]
impl DispatchQueuePort for LossTransientQueue {
    async fn notifications(&self, pool: PoolId, me: Instance) -> Result<Box<dyn CommandFeedPort>, StoreError> {
        self.inner.notifications(pool, me).await
    }
    fn command_partitions(&self) -> u32 {
        self.inner.command_partitions()
    }
    fn partition_of(&self, did: &Did) -> u32 {
        self.inner.partition_of(did)
    }
    async fn claim(&self, req: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> {
        self.maybe_fail(&req)?;
        self.inner.claim(req).await
    }
    async fn claim_with_start(
        &self,
        req: DispatchClaimRequest,
        start: &dyn FirstStartCheck,
    ) -> Result<ClaimOutcome, StoreError> {
        self.maybe_fail(&req)?;
        self.inner.claim_with_start(req, start).await
    }
    async fn resume_owned(&self, req: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> {
        self.inner.resume_owned(req).await
    }
    async fn held_in(&self, pool: &PoolId, partition: u32, limit: NonZeroU32) -> Result<Vec<Did>, StoreError> {
        self.inner.held_in(pool, partition, limit).await
    }
}

pub struct MembershipLossStage {
    dispatch: Arc<StoreDispatch>,
    partitions: Arc<CoordinationStore>,
    membership: Arc<LossMembership>,
    did_held: Did,
    did_a: Did,
    did_b: Did,
    peer_task: JoinHandle<Result<(), RuntimeError>>,
}

async fn wait_for<F, Fut>(what: &str, timeout: Duration, mut check: F) -> anyhow::Result<()>
where
    F: FnMut() -> Fut,
    Fut: std::future::Future<Output = anyhow::Result<bool>>,
{
    let deadline = tokio::time::Instant::now() + timeout;
    loop {
        if check().await? {
            return Ok(());
        }
        anyhow::ensure!(tokio::time::Instant::now() < deadline, "timed out waiting for: {what}");
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
}

async fn execution_json(dispatch: &StoreDispatch, did: &Did) -> anyhow::Result<Value> {
    let record = dispatch
        .get(did)
        .await?
        .ok_or_else(|| anyhow::anyhow!("dispatch {} missing", did.0))?;
    Ok(serde_json::to_value(record.view.execution)?)
}

fn spawn_connector(
    host: &Host,
    stores: &ScenarioStores,
    cfg: ConnectorConfig,
    queue: Arc<dyn DispatchQueuePort>,
    membership: Arc<dyn MembershipPort>,
    peers: Arc<RecordingPeers>,
    agent: Arc<A2aDistAgentClient>,
) -> anyhow::Result<(ConnectorEngine, JoinHandle<Result<(), RuntimeError>>)> {
    let engine = ConnectorEngine::new(
        cfg,
        ConnectorPorts {
            now: Arc::new(|| SystemClock.now()),
            queue,
            agent,
            membership,
            partitions: stores.partitions.clone(),
            peers: peers.clone(),
            inbox: stores.inbox.clone(),
            blobs: host.archive.clone(),
            rules: Arc::new(DistConnectorRules),
        },
    )?;
    peers.engines.lock().unwrap().push(engine.clone());
    let running = engine.clone();
    let task = tokio::spawn(async move { running.run().await });
    Ok((engine, task))
}

fn base_connector_config(node: &str, pool: &PoolId) -> ConnectorConfig {
    let mut cfg = ConnectorConfig::new(WorkerRuntime::fresh_instance(node.into()), pool.clone());
    cfg.control_address = format!("http://127.0.0.1/{node}");
    cfg.poll_interval = Duration::from_millis(20);
    cfg.receive_timeout = Duration::from_millis(20);
    cfg.ownership_interval = Duration::from_millis(30);
    cfg.handoff_reserve = Duration::from_secs(2);
    cfg
}

/// Branch 1, phase 1: start dual Connectors against the loopback HTTP Agent,
/// hold `loss-held` in flight, trigger `Renewal::Lost` during transient claim
/// failure on batch `[loss-retry-a, loss-retry-b]` before any partition move.
pub async fn membership_loss_stage(host: &mut Host, agent_url: &str) -> anyhow::Result<Value> {
    let stores = ScenarioStores::new("e2e-loss", "direct-loss-pool")?;
    let membership = Arc::new(LossMembership::new(stores.coordination.clone(), "conn-loss-a"));
    let stream_a = Arc::new(InstrumentedStreamStore::new(stores.model.clone()));
    let mut board = DispatchBoardConfig::new(BackendId("e2e-loss".into()), one_partition());
    board.read_block = Duration::from_millis(50);

    let spec_held = dispatch_spec(&stores.pool, "held", "loss-held");
    let spec_a = dispatch_spec(&stores.pool, "ra", "loss-retry-a");
    let spec_b = dispatch_spec(&stores.pool, "rb", "loss-retry-b");
    for spec in [&spec_held, &spec_a, &spec_b] {
        store_dispatch_doc(&stores, spec).await?;
    }

    let mut fail_once = HashSet::new();
    fail_once.insert(spec_a.did.0.clone());
    fail_once.insert(spec_b.did.0.clone());
    let queue_a = Arc::new(LossTransientQueue {
        inner: stores.queue(stream_a.clone(), membership.clone(), board.clone())?,
        membership: membership.clone(),
        fail_once: Mutex::new(fail_once),
        trigger_on: spec_a.did.0.clone(),
        post_loss_claims: AtomicUsize::new(0),
    });
    let queue_b = stores.queue(stores.model.clone(), membership.clone(), board)?;
    let peers = Arc::new(RecordingPeers::default());
    let agent = a2a_agent(agent_url);

    let mut cfg_a = base_connector_config("conn-loss-a", &stores.pool);
    cfg_a.membership_renew = Duration::from_millis(10);
    cfg_a.backoff_min = Duration::from_millis(40);
    let (_conn_a, task_a) = spawn_connector(
        host, &stores, cfg_a, queue_a.clone(), membership.clone(), peers.clone(), agent.clone(),
    )?;
    wait_for("conn-loss-a owns partition 0", Duration::from_secs(5), || async {
        Ok(stores.partitions.current(ShardId(0)).await?.is_some_and(|r| r.claim.owner.instance.node == "conn-loss-a"))
    })
    .await?;

    let mut cfg_b = base_connector_config("conn-loss-b", &stores.pool);
    cfg_b.candidate_backoff = Duration::from_millis(10);
    let (conn_b, peer_task) = spawn_connector(
        host, &stores, cfg_b, queue_b, membership.clone(), peers, agent,
    )?;
    wait_for("conn-loss-b ready", Duration::from_secs(5), || async {
        Ok(conn_b.snapshot().await?.ready)
    })
    .await?;

    let key = stores.layout.command(&stores.pool, 0)?;
    stores.model.append(&key, AppendId::Auto, &encode_notification(&spec_held.did, &spec_held.hop, "create")?).await?;
    wait_for("loss-held accepted", Duration::from_secs(5), || async {
        Ok(execution_json(&stores.dispatch, &spec_held.did).await?["phase"] == "accepted")
    })
    .await?;

    stream_a.hold_reads.store(true, Ordering::SeqCst);
    tokio::time::sleep(Duration::from_millis(60)).await;
    stores.model.append(&key, AppendId::Auto, &encode_notification(&spec_a.did, &spec_a.hop, "create")?).await?;
    stores.model.append(&key, AppendId::Auto, &encode_notification(&spec_b.did, &spec_b.hop, "create")?).await?;
    stream_a.hold_reads.store(false, Ordering::SeqCst);
    stream_a.release.notify_waiters();

    let run_result = tokio::time::timeout(Duration::from_secs(5), task_a)
        .await
        .map_err(|_| anyhow::anyhow!("conn-loss-a did not exit after Renewal::Lost"))??;
    let run_error = match run_result {
        Ok(()) => "ok".to_owned(),
        Err(err) => err.code,
    };
    tokio::time::sleep(Duration::from_millis(120)).await;

    let owner = stores.partitions.current(ShardId(0)).await?.map(|r| r.claim.owner.instance.node);
    let held_exec = execution_json(&stores.dispatch, &spec_held.did).await?;
    let retry_a_exec = execution_json(&stores.dispatch, &spec_a.did).await?;
    let retry_b_exec = execution_json(&stores.dispatch, &spec_b.did).await?;
    let post_loss_claims = queue_a.post_loss_claims.load(Ordering::SeqCst);

    host.connector_loss_stage = Some(MembershipLossStage {
        dispatch: stores.dispatch,
        partitions: stores.partitions,
        membership,
        did_held: spec_held.did,
        did_a: spec_a.did,
        did_b: spec_b.did,
        peer_task,
    });

    Ok(json!({
        "run_error": run_error,
        "post_loss_claims": post_loss_claims,
        "partition_owner_before_takeover": owner,
        "held_phase_after_loss": held_exec["phase"],
        "retry_a_phase_before_takeover": retry_a_exec["phase"],
        "retry_b_phase_before_takeover": retry_b_exec["phase"],
    }))
}

/// Branch 1, phase 2: after Python releases `loss-held`, verify it finishes on
/// the old instance, then mark the old instance Dead so the peer takes over
/// partition 0 and completes both `loss-retry-a` and `loss-retry-b`.
pub async fn membership_loss_finish(host: &mut Host) -> anyhow::Result<Value> {
    let stage = host
        .connector_loss_stage
        .take()
        .ok_or_else(|| anyhow::anyhow!("membership_loss_stage was not started"))?;
    let result = async {
        wait_for("loss-held completes after membership loss", Duration::from_secs(10), || async {
            Ok(execution_json(&stage.dispatch, &stage.did_held).await?["phase"] == "ended")
        })
        .await?;
        let held_exec = execution_json(&stage.dispatch, &stage.did_held).await?;

        stage.membership.mark_dead.store(true, Ordering::SeqCst);
        let lease_a = stage.membership.target_lease.lock().unwrap().clone();
        if let Some(lease) = lease_a {
            stage.membership.inner.retire(&lease).await?;
        }
        wait_for("conn-loss-b takes over partition 0", Duration::from_secs(10), || async {
            Ok(stage.partitions.current(ShardId(0)).await?.is_some_and(|r| r.claim.owner.instance.node == "conn-loss-b"))
        })
        .await?;
        wait_for("conn-loss-b completes loss-retry-a and loss-retry-b", Duration::from_secs(10), || async {
            let a = execution_json(&stage.dispatch, &stage.did_a).await?["phase"] == "ended";
            let b = execution_json(&stage.dispatch, &stage.did_b).await?["phase"] == "ended";
            Ok(a && b)
        })
        .await?;
        Ok::<_, anyhow::Error>(json!({
            "held_execution": held_exec,
            "peer_owner": stage.partitions.current(ShardId(0)).await?.map(|r| r.claim.owner.instance.node),
            "retry_a_execution": execution_json(&stage.dispatch, &stage.did_a).await?,
            "retry_b_execution": execution_json(&stage.dispatch, &stage.did_b).await?,
        }))
    }
    .await;
    stage.peer_task.abort();
    result
}

async fn append_backlog(
    model: &Model,
    key: &str,
    label: &str,
    backlog_count: u32,
    last_spec: &DispatchSpec,
) -> anyhow::Result<StreamId> {
    let hop = HopMetadata::default();
    for i in 1..backlog_count {
        let d = Did(format!("s0000.{label}n{i}.t1.agent.1"));
        model.append(key, AppendId::Auto, &encode_notification(&d, &hop, "create")?).await?;
    }
    Ok(model
        .append(key, AppendId::Auto, &encode_notification(&last_spec.did, &last_spec.hop, "create")?)
        .await?)
}

async fn run_large_batch_case(
    host: &Host,
    agent_url: &str,
    label: &str,
    backlog_count: u32,
    read_batch: u32,
    initial_tail_replay: u32,
    seed_first: bool,
) -> anyhow::Result<Value> {
    let stores = ScenarioStores::new(&format!("e2e-{label}"), &format!("direct-batch-{label}"))?;
    let key = stores.layout.command(&stores.pool, 0)?;

    let mut board = DispatchBoardConfig::new(BackendId(format!("e2e-{label}")), one_partition());
    board.read_block = Duration::from_millis(50);
    board.read_batch = NonZeroU32::new(read_batch).unwrap();
    board.initial_tail_replay = initial_tail_replay;

    let stream_a = Arc::new(InstrumentedStreamStore::new(stores.model.clone()));
    let stream_b = Arc::new(InstrumentedStreamStore::new(stores.model.clone()));
    let queue_a = stores.queue(stream_a.clone(), stores.coordination.clone(), board.clone())?;
    let queue_b = stores.queue(stream_b.clone(), stores.coordination.clone(), board)?;

    let last_spec = dispatch_spec(&stores.pool, &format!("{label}last"), &format!("batch-{label}-last"));
    store_dispatch_doc(&stores, &last_spec).await?;
    let mut last_handled_id = StreamId { major: 1, minor: 0 };
    if !seed_first {
        last_handled_id = append_backlog(&stores.model, &key, label, backlog_count, &last_spec).await?;
    }

    let peers = Arc::new(RecordingPeers::default());
    let agent = a2a_agent(agent_url);
    let node_a = format!("conn-{label}-a");
    let node_b = format!("conn-{label}-b");
    let mut cfg_a = base_connector_config(&node_a, &stores.pool);
    cfg_a.max_active_calls = backlog_count as usize + 16;
    let (conn_a, task_a) = spawn_connector(
        host, &stores, cfg_a, queue_a, stores.coordination.clone(), peers.clone(), agent.clone(),
    )?;
    wait_for("source connector owns partition 0", Duration::from_secs(5), || async {
        Ok(stores.partitions.current(ShardId(0)).await?.is_some_and(|r| r.claim.owner.instance.node == node_a))
    })
    .await?;

    let mut cfg_b = base_connector_config(&node_b, &stores.pool);
    cfg_b.max_active_calls = backlog_count as usize + 16;
    let (conn_b, task_b) = spawn_connector(
        host, &stores, cfg_b, queue_b, stores.coordination.clone(), peers.clone(), agent,
    )?;

    let result = async {
        wait_for("peer connector ready", Duration::from_secs(5), || async {
            Ok(conn_b.snapshot().await?.ready)
        })
        .await?;

        if seed_first {
            let init_spec = dispatch_spec(&stores.pool, &format!("{label}init"), &format!("batch-{label}-init"));
            store_dispatch_doc(&stores, &init_spec).await?;
            stores.model.append(&key, AppendId::Auto, &encode_notification(&init_spec.did, &init_spec.hop, "create")?).await?;
            wait_for("initial seed entry completed", Duration::from_secs(10), || async {
                Ok(execution_json(&stores.dispatch, &init_spec.did).await?["phase"] == "ended")
            })
            .await?;
            stream_a.hold_reads.store(true, Ordering::SeqCst);
            tokio::time::sleep(Duration::from_millis(60)).await;
            last_handled_id = append_backlog(&stores.model, &key, label, backlog_count, &last_spec).await?;
            stream_a.hold_reads.store(false, Ordering::SeqCst);
            stream_a.release.notify_waiters();
        }

        wait_for("last backlog dispatch completed on source", Duration::from_secs(15), || async {
            Ok(execution_json(&stores.dispatch, &last_spec.did).await?["phase"] == "ended")
        })
        .await?;

        stream_b.start_recording();
        let outcome = conn_a.drain(Duration::from_secs(6)).await?;
        let peer_owns_all = stores.partitions.current(ShardId(0)).await?.is_some_and(|r| r.claim.owner.instance.node == node_b);
        let handoff_cursor = peers.requests.lock().unwrap().last().and_then(|req| req.resume_cursor.clone());

        let after_spec = dispatch_spec(&stores.pool, &format!("{label}after"), &format!("batch-{label}-after"));
        store_dispatch_doc(&stores, &after_spec).await?;
        let after_id = stores.model.append(&key, AppendId::Auto, &encode_notification(&after_spec.did, &after_spec.hop, "create")?).await?;
        wait_for("post-handoff dispatch completed on peer", Duration::from_secs(10), || async {
            Ok(execution_json(&stores.dispatch, &after_spec.did).await?["phase"] == "ended")
        })
        .await?;

        let recorded_ids = stream_b.read_ids.lock().unwrap().clone();
        let reread_prefix: Vec<String> = recorded_ids.iter().filter(|id| **id <= last_handled_id).map(|id| format_id(*id)).collect();
        let after_ids: Vec<String> = recorded_ids.iter().filter(|id| **id > last_handled_id).map(|id| format_id(*id)).collect();

        Ok::<_, anyhow::Error>(json!({
            "backlog_count": backlog_count,
            "last_handled_id": format_id(last_handled_id),
            "handoff_outcome": format!("{outcome:?}"),
            "peer_owns_all": peer_owns_all,
            "handoff_resume_cursor": handoff_cursor,
            "peer_range_calls": stream_b.range_calls.load(Ordering::SeqCst),
            "peer_total_ids_read": recorded_ids.len(),
            "reread_prefix_count": reread_prefix.len(),
            "reread_prefix_sample": reread_prefix.into_iter().take(5).collect::<Vec<_>>(),
            "after_stream_id": format_id(after_id),
            "after_ids_read": after_ids,
            "after_execution": execution_json(&stores.dispatch, &after_spec.did).await?,
        }))
    }
    .await;
    task_a.abort();
    task_b.abort();
    result
}

/// Branch 2: exercise 4096 and 4097 backlog boundaries on a single partition
/// (both initial tail replay and steady-state `XREAD`), verifying handoff cursor
/// advancement, zero prefix re-read by actual stream IDs, and fresh request
/// completion over loopback HTTP.
pub async fn large_batch_handoff_e2e(host: &Host, agent_url: &str) -> anyhow::Result<Value> {
    Ok(json!({
        "tail_4096": run_large_batch_case(host, agent_url, "tail4096", 4_096, 4_096, 4_096, false).await?,
        "tail_4097": run_large_batch_case(host, agent_url, "tail4097", 4_097, 4_097, 4_097, false).await?,
        "live_4097": run_large_batch_case(host, agent_url, "live4097", 4_097, 4_097, 64, true).await?,
    }))
}

//! Explicit single-shard, in-process FSM assembly for host/provider acceptance.
//! Not mounted by normal server startup. Direct-only hosts use `dist_direct_a2a`.
use secrecy::ExposeSecret;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use bcs_dist_model::{BackendId, Instance, PoolId, ShardId, TimestampMillis};
use bcs_dist_projection::OutputProjectionService;
use bcs_dist_store::archive::DbArchiveStore;
use bcs_dist_store::budget::{ScanBudgetConfig, SharedScanBudget};
use bcs_dist_store::coordination::CoordinationStore;
use bcs_dist_store::dispatch::{DispatchConfig, DispatchStores, StoreDispatch};
use bcs_dist_store::group_admission::{GroupAdmissionConfig, StoreGroupRoundAdmission};
use bcs_dist_a2a_output::JsonProjectionValidator;
use bcs_dist_store::group_artifact::GroupArtifactStore;
use bcs_dist_store::inbox::{Clock, InboxProducerConfig, StoreInboxProducer, SystemClock};
use bcs_dist_store::layout::KeyLayout;
use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedConfig, TaskFeedStores};
use bcs_service_api::port::dist_agent::DistAgentClientPort;
use bcs_service_api::port::dist_group_agent::DistGroupAgentClientPort;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::group_round::RoundBudgetProfile;
use bcs_service_api::port::repo::distributed::ownership::{ShardClaim, ShardLeasePort};
use bcs_service_api::port::repo::distributed::result::ArchiveBudget;
use bcs_store_api::{
    document::DocumentStorePlugin, json::JsonStorePlugin, kv::KvStorePlugin,
    lease::LeaseStorePlugin, stream::StreamStorePlugin, zset::ZSetStorePlugin,
};

use crate::config::GroupA2aConfig;

/// Startup-grade assembly errors. `Startup` variants are operator-facing
/// failures: process start must not continue with the surface half-alive.
#[derive(Debug, thiserror::Error)]
pub enum GroupA2aWiringError {
    #[error("group A2A surface is not mounted: {0}")]
    NotMounted(&'static str),
    #[error("group A2A startup failure: {0}")]
    Startup(&'static str),
    #[error("group A2A assembly failed: {code}")]
    Assembly { code: String },
}

/// The persistent-provider seam (P): every durable role of the joint
/// assembly reads and writes through these plugin ports. The OSS tree ships
/// no certified persistent implementation of the coordination plane yet —
/// P development and certification are out of scope for this delivery —
/// so a production deployment that enables the surface fails here at
/// startup instead of degrading to an in-memory role.
pub struct GroupA2aProvider {
    pub kv: Arc<dyn KvStorePlugin>,
    pub documents: Arc<dyn DocumentStorePlugin>,
    /// The dispatch plane's document view (`DocumentStorePlugin` plus the
    /// JSON store capability the dispatch directory requires).
    pub dispatch_documents: Arc<dyn bcs_dist_store::dispatch::DispatchDocuments>,
    pub zset: Arc<dyn ZSetStorePlugin>,
    pub streams: Arc<dyn StreamStorePlugin>,
    pub leases: Arc<dyn LeaseStorePlugin>,
    /// The queue-plane JSON store (command-stream hints of the dispatch
    /// board). Same concrete provider object as `documents`.
    pub queue_json: Arc<dyn JsonStorePlugin>,
}

/// Host-supplied roles the composition root injects (never exposed to
/// handlers): the real group directory, the D0 host-registered grant
/// policy, the downstream A2A agent transport, and the Worker peer
/// transport of cross-worker handoff.
pub struct GroupA2aHost {
    pub directory: Arc<dyn bcs_service_api::port::dist_agent::DistSessionDirectoryPort>,
    pub policy: Arc<dyn bcs_service_api::application::dist_gateway::GroupGrantService>,
    pub downstream: Arc<dyn DistGroupAgentClientPort>,
    pub direct: Arc<dyn DistAgentClientPort>,
    pub connector_peers: Arc<dyn bcs_service_api::port::dist_runtime::DistWorkerPeerPort>,
    /// Worker peer transport of `DistWorkerPeerPort` handoffs. Same-process
    /// wiring registers the in-process peer map; a production cross-process
    /// transport is part of the blocked(P) delivery.
    pub peers: Arc<dyn bcs_service_api::port::dist_runtime::DistWorkerPeerPort>,
}

/// Real, same-process handles of the joint roles for acceptance vectors.
/// Every field is a production service assembled over the injected
/// provider ports; crash/takeover vectors operate on these roles.
pub struct GroupA2aRoles {
    pub coordination: Arc<CoordinationStore>,
    /// The shared scan budget every durable scanning role co-owns: joint
    /// rebuilds (workers, supervisors) must register on this identity.
    pub scan_budget: Arc<SharedScanBudget>,
    pub inbox: Arc<StoreInboxProducer>,
    pub feed: Arc<StoreTaskFeed>,
    pub dispatch: Arc<StoreDispatch>,
    pub queue: Arc<bcs_dist_connector_store::StoreDispatchQueue>,
    pub archive: Arc<DbArchiveStore>,
    pub node_history: Arc<bcs_dist_store::node_history::DbNodeHistoryStore>,
    pub artifacts: Arc<GroupArtifactStore>,
    /// The strict licensed admit/get seam, bound to the shard lease and
    /// rebound on rotation (crash takeovers). All call sites use the
    /// `GroupRoundRepoPort` surface.
    pub rounds: Arc<dyn GroupRoundRepoPort>,
    /// The concrete binding behind `rounds` (held for the leaser registry
    /// a host extends when it spawns successor Workers).
    pub rounds_binding: Arc<RebindingRoundAdmission>,
    /// The mounted strict-round admission seam of the Gateway
    /// (`with_rounds`) plus the licensed admit entry the group surface uses.
    pub gateway_admission: Arc<bcs_dist_worker::WorkerTaskAdmission>,
    pub runtime: Arc<bcs_dist_worker::WorkerRuntime>,
    pub processor: Arc<bcs_dist_worker::WorkerProcessor>,
    /// `None` while the Supervisor is disabled — the crash-recovery control
    /// group the acceptance vectors require to fail. The pass state is
    /// owned (the supervisor's visit cycle is sequential by design), so
    /// the host heartbeat locks the joint drive.
    pub supervisor:
        Option<Arc<tokio::sync::Mutex<bcs_dist_worker::supervisor::DispatchSupervisor>>>,
    pub connector: bcs_dist_connector::ConnectorEngine,
    /// The shared reader of the listing and task-read surfaces: the
    /// signed-cursor store (production `cursor_secret` plumbing).
    pub reader: Arc<bcs_dist_gateway_store::StoreTaskReader>,
    pub gateway: Arc<bcs_app_dist_gateway::DistGateway>,
    pub directory: Arc<dyn bcs_service_api::port::dist_agent::DistSessionDirectoryPort>,
    pub policy: Arc<dyn bcs_service_api::application::dist_gateway::GroupGrantService>,
    pub downstream: Arc<dyn DistGroupAgentClientPort>,
    pub shards: Vec<ShardId>,
    /// The coordination-plane layout: session-spec keys (`layout.spec(sid)`)
    /// are where a published group's durable session document is seeded.
    pub layout: KeyLayout,
}

impl std::fmt::Debug for GroupA2aRoles {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("GroupA2aRoles")
    }
}

/// The mounted joint assembly: roles plus the REST/SSE router of the
/// published FSM-group surface (T8 wire contract).
pub struct GroupA2aAssembly {
    pub roles: GroupA2aRoles,
    pub router: axum::Router,
}

impl std::fmt::Debug for GroupA2aAssembly {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("GroupA2aAssembly")
    }
}

fn assembly_err(e: impl std::fmt::Display) -> GroupA2aWiringError {
    GroupA2aWiringError::Assembly {
        code: e.to_string(),
    }
}

/// Same-process opt-in assembly (the reusable acceptance harness of the
/// companion target). Builds the real joint roles over injected provider
/// ports with the SQLite archive provider; the same-process result is
/// functional evidence only and never replaces the blocked(P) evidence.
///
/// Seams the assembly mounts (plan T9 lineage):
/// - the signed-cursor listing (`cursor_secret` plumbing, fail-closed
///   while unset) of the T8 public surface, over the shared reader;
/// - the strict `with_rounds` licensed admit/get on the Gateway admission
///   and the Worker's round license consumption;
/// - the Dispatch Supervisor behind `[group_a2a] supervisor_enabled`
///   (`None` while disabled);
/// - independent group Card discovery and explicit group operation authority.
pub async fn assemble_inprocess(
    config: &GroupA2aConfig,
    provider: GroupA2aProvider,
    host: GroupA2aHost,
    archive_dir: PathBuf,
) -> Result<GroupA2aAssembly, GroupA2aWiringError> {
    if !config.enabled {
        return Err(GroupA2aWiringError::NotMounted("group_a2a disabled"));
    }
    let namespace = config.namespace.as_str();
    let layout = KeyLayout::new("bcs", namespace).map_err(assembly_err)?;
    let shards = config
        .shards
        .iter()
        .map(|id| ShardId(*id))
        .collect::<Vec<_>>();
    // Single-shard scope: the strict round admission binding follows ONE
    // shard record (config `shards[0]`); a multi-shard `[group_a2a]` needs
    // one assembly per shard — the host mounts those separately (P-time).
    if shards.len() != 1 {
        return Err(GroupA2aWiringError::Startup(
            "group A2A assembly currently serves exactly one shard: `[group_a2a].shards` must have one id",
        ));
    }
    bcs_dist_store::group_admission::open_group_request_namespace(
        provider.documents.as_ref(),
        &layout,
        shards[0],
    )
    .await
    .map_err(assembly_err)?;
    let scan_budget =
        Arc::new(SharedScanBudget::new(ScanBudgetConfig::default()).map_err(assembly_err)?);
    let coordination = Arc::new(
        CoordinationStore::new(
            provider.documents.clone(),
            provider.leases.clone(),
            provider.zset.clone(),
            layout.clone(),
        )
        .map_err(assembly_err)?,
    );
    let inbox_clock: Arc<dyn Clock> = Arc::new(SystemClock);
    let backend = BackendId(namespace.to_string());
    let inbox = Arc::new(
        StoreInboxProducer::new(
            scan_budget.clone(),
            Arc::new(OutputProjectionService),
            provider.documents.clone(),
            provider.zset.clone(),
            provider.streams.clone(),
            layout.clone(),
            inbox_clock.clone(),
            InboxProducerConfig::new(backend.clone()),
        )
        .map_err(assembly_err)?,
    );
    // Result/Blob durability: the existing SQLite provider + migration
    // chain, one file per store role.
    let archive_db = sqlite_at(&archive_dir, "archive.sqlite").await?;
    let node_history = Arc::new(
        bcs_dist_store::node_history::DbNodeHistoryStore::new(archive_db.clone())
            .map_err(assembly_err)?,
    );
    let archive = Arc::new(
        DbArchiveStore::new(archive_db, provider.documents.clone(), layout.clone())
            .map_err(assembly_err)?,
    );
    let artifacts_db = sqlite_at(&archive_dir, "artifacts.sqlite").await?;
    let artifacts = Arc::new(
        GroupArtifactStore::new(
            artifacts_db,
            provider.documents.clone(),
            layout.clone(),
            Arc::new(JsonProjectionValidator),
            ArchiveBudget {
                version: 1,
                profile: RoundBudgetProfile::v1(),
            },
        )
        .map_err(assembly_err)?.with_publication_blobs(archive.clone()),
    );
    let feed = Arc::new(
        StoreTaskFeed::new(
            TaskFeedStores {
                documents: provider.documents.clone(),
                streams: provider.streams.clone(),
                index: provider.zset.clone(),
                blobs: archive.clone(),
                results: archive.clone(),
            },
            Arc::new(OutputProjectionService),
            layout.clone(),
            TaskFeedConfig::default(),
        )
        .map_err(assembly_err)?,
    );
    let dispatch = Arc::new(
        StoreDispatch::new(
            DispatchStores {
                scan_budget: scan_budget.clone(),
                documents: provider.dispatch_documents.clone(),
                streams: provider.streams.clone(),
                index: provider.zset.clone(),
                membership: coordination.clone(),
            },
            layout.clone(),
            DispatchConfig::default(),
        )
        .map_err(assembly_err)?,
    );
    let pool = PoolId(namespace.to_string());
    let partitions = Arc::new(
        CoordinationStore::new(
            provider.documents.clone(),
            provider.leases.clone(),
            provider.zset.clone(),
            layout.clone(),
        )
        .and_then(|s| s.with_partition_owners(pool.clone()))
        .map_err(assembly_err)?,
    );
    let queue = Arc::new(
        bcs_dist_connector_store::StoreDispatchQueue::new(
            provider.queue_json.clone(),
            provider.zset.clone(),
            provider.streams.clone(),
            coordination.clone(),
            partitions.clone(),
            layout.clone(),
            inbox_clock.clone(),
            bcs_dist_connector_store::DispatchBoardConfig::new(
                backend.clone(),
                DispatchConfig::default().command_streams,
            ),
        )
        .map_err(assembly_err)?,
    );
    // Shared reader of the gateway: the legacy TaskReaderPort and the T8
    // GroupListingPort over one store, with the production cursor-secret
    // plumbing (fail-closed while unset — the store's own gate).
    let mut reader_config = bcs_dist_gateway_store::GatewayStoreConfig::new(backend);
    reader_config.cursor_signing_key = config
        .cursor_signing_key
        .as_ref()
        .map(|secret| secret.expose_secret().as_bytes().to_vec());
    let reader = Arc::new(
        bcs_dist_gateway_store::StoreTaskReader::with_group_archives(
            provider.documents.clone(),
            provider.zset.clone(),
            provider.streams.clone(),
            archive.clone(),
            layout.clone(),
            reader_config,
            (artifacts.clone(), feed.clone()),
        )
        .and_then(|reader| reader.with_group_projections(provider.kv.clone(), bcs_dist_worker::WorkerOutputReader::frozen_snapshot_formatter(archive.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter))))
        .map_err(assembly_err)?,
    );
    // The Worker: real runtime (heartbeat, lease, peer handoff) plus the
    // real processor over the strict-round spine.
    let runtime = bcs_dist_worker::WorkerRuntime::start(
        format!("{namespace}-worker"),
        format!("http://{namespace}-worker.example.invalid"),
        bcs_dist_worker::WorkerConfig {
            shards: shards.clone(),
            heartbeat_interval: Duration::from_millis(50),
            lease_ttl: Duration::from_secs(1),
            request_timeout: Duration::from_millis(200),
            exit_margin: Duration::from_millis(5),
            check_interval: Duration::from_millis(5),
            candidate_backoff: Duration::from_millis(5),
            max_active_sessions: 8,
            max_acquires_per_tick: 4,
            max_shards_per_tick: 1,
            page_size: 128,
            ..bcs_dist_worker::WorkerConfig::default()
        },
        coordination.clone(),
        coordination.clone(),
        coordination.clone(),
        inbox.clone(),
        inbox.clone(),
        host.peers.clone(),
        Arc::new(|_| Ok(bcs_service_api::port::repo::distributed::session::Checkpoint::empty())),
    )
    .await
    .map_err(|e| assembly_err(e.code))?;
    // The shard claim the strict round admission shares: a real
    // leader-of-shard claim owned by the runtime above. The strict
    // admission must share that claim or every CAS would fence.
    let claim = shard_claim(&coordination, &runtime, &shards[0]).await?;
    // The claim-rebinding wrapper (plan T9): the underlying admission pins
    // its construction claim, so lease rotation (a successor Worker's fresh
    // epoch after a crash) fences it. The wrapper rebuilds the binding
    // against the current shard record; durable licenses never move.
    let rebinding_build = {
        let coordination = coordination.clone();
        let inbox = inbox.clone();
        let documents = provider.documents.clone();
        let layout = layout.clone();
        let inbox_clock = inbox_clock.clone();
        let artifacts = artifacts.clone();
        let node_history = node_history.clone();
        let archive = archive.clone();
        move |claim: ShardClaim| {
            StoreGroupRoundAdmission::with_artifacts(
                coordination.clone(),
                inbox.clone(),
                documents.clone(),
                claim,
                layout.clone(),
                GroupAdmissionConfig::default(),
                inbox_clock.clone(),
                artifacts.clone(),
            )
            .map(|rounds| rounds.with_node_history(node_history.clone(), archive.clone()))
            .map_err(|e| GroupA2aWiringError::Assembly {
                code: e.to_string(),
            })
        }
    };
    let rebinding_first = rebinding_build(claim).map_err(assembly_err)?;
    let rounds_binding = Arc::new(RebindingRoundAdmission {
        coordination: coordination.clone(),
        shard: shards[0],
        leasers: std::sync::Mutex::new(std::collections::BTreeSet::from_iter(std::iter::once((
            runtime.instance().node.clone(),
            runtime.instance().incarnation.clone(),
        )))),
        state: tokio::sync::RwLock::new(Arc::new(rebinding_first)),
        rebuild: Box::new(rebinding_build),
    });
    let rounds: Arc<dyn GroupRoundRepoPort> = rounds_binding.clone();
    // The strict seam (plan T9 wiring item b): the Gateway admission and
    // the Worker processor both consume the same licensed round repo.
    let gateway_admission = Arc::new(
        bcs_dist_worker::WorkerTaskAdmission::with_rounds(
            inbox.clone(),
            rounds.clone(),
            coordination.clone(),
            Arc::new(now_ms),
        )
        .with_node_history(node_history.clone(), archive.clone())
        .map_err(assembly_err)?,
    );
    let processor = Arc::new(
        bcs_dist_worker::WorkerProcessor::new(
            runtime.clone(),
            bcs_dist_worker::ProcessorPorts {
                scan_budget: scan_budget.clone(),
                control: coordination.clone(),
                admission: Arc::new(bcs_dist_store::inbox::StoreAdmissionControl::new(
                    (*inbox).clone(),
                    feed.clone(),
                )),
                // The real strict-FSM reducer (plan T5): decisions, not a
                // script.
                runner: Arc::new(bcs_dist_worker::RunnerRegistry::new(
                    bcs_dist_runner_fsm::FsmReducerRunner::d0(),
                )),
                projection: Arc::new(OutputProjectionService),
                tasks: feed.clone(),
                output: feed.clone(),
                blobs: archive.clone(),
                results: archive.clone(),
                dispatch: dispatch.clone(),
                now: Arc::new(now_ms),
            },
            bcs_dist_worker::ProcessorConfig::default(),
            pool.clone(),
        )
        .map_err(assembly_err)?
        .with_group_rounds(rounds.clone(), artifacts.clone(), node_history.clone()),
    );
    let supervisor = if config.supervisor_enabled {
        Some(Arc::new(tokio::sync::Mutex::new(
            bcs_dist_worker::supervisor::DispatchSupervisor::new(
                bcs_dist_worker::supervisor::SupervisorPorts {
                    dispatch: dispatch.clone(),
                    sessions: coordination.clone(),
                    inbox: inbox.clone(),
                    membership: coordination.clone(),
                    scan_budget: scan_budget.clone(),
                    now: Arc::new(now_ms),
                },
                bcs_dist_worker::supervisor::SupervisorConfig {
                    shards: shards.clone(),
                    ..bcs_dist_worker::supervisor::SupervisorConfig::default()
                },
            )
            .map_err(assembly_err)?,
        )))
    } else {
        None
    };
    // The Connector: real engine over the queue, the inbox, the injected
    // downstream transport and the verification-lane backoff ceiling from
    // the config (T16 residual seam: wired here, bounded by validation).
    let connector_instance = Instance {
        node: format!("{namespace}-connector"),
        incarnation: uuid::Uuid::new_v4().to_string(),
    };
    let mut connector_config = bcs_dist_connector::config::ConnectorConfig::new(
        connector_instance.clone(),
        PoolId(namespace.to_string()),
    );
    if config.verification_backoff_max_ms < connector_config.backoff_min.as_millis() as u64 {
        return Err(GroupA2aWiringError::Startup(
            "group verification backoff below minimum",
        ));
    }
    connector_config.backoff_max = Duration::from_millis(config.verification_backoff_max_ms);
    // Membership registrations must be reachable to be accepted: an
    // http(s) control address is a hard requirement of the lease ladder.
    connector_config.control_address = format!("http://{namespace}-connector.example.invalid");
    let connector = bcs_dist_connector::ConnectorEngine::with_group_delivery(
        connector_config,
        bcs_dist_connector::config::ConnectorPorts {
            now: Arc::new(now_ms),
            queue: queue.clone(),
            inbox: inbox.clone(),
            agent: host.direct,
            partitions,
            peers: host.connector_peers,
            membership: coordination.clone(),
            blobs: archive.clone(),

            rules: Arc::new(bcs_dist_connector::rules::DistConnectorRules),
        },
        bcs_dist_connector::GroupDelivery {
            history: node_history.clone(),
            client: host.downstream.clone(),
        },
    )
    .map_err(|e| assembly_err(e.code))?;
    // The public application surface (T8): the DistGateway service family
    // plus the read-only Card discovery, over the host's directory and D0
    // policy.
    let core = bcs_dist_gateway::DistGatewayCore::new(
        gateway_admission.clone(),
        Arc::new(bcs_dist_worker::WorkerOutputReader::new(
            reader.clone(),
            archive.clone(),
            Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        )),
        coordination.clone(),
    );
    // Only the licensed REST surface is mounted in this single-shard namespace.
    let gateway = Arc::new(
        bcs_app_dist_gateway::DistGateway::new(
            Arc::new(core),
            host.directory.clone(),
            bcs_app_dist_gateway::DistGatewayConfig::new(1),
        )
        .map_err(assembly_err)?,
    );
    let strict = Arc::new(bcs_app_dist_gateway::GroupGateway::new(
        gateway.clone(),
        host.policy.clone(),
        reader.clone(),
        shards[0],
    ));
    let discovery = Arc::new(bcs_app_dist_gateway::GroupDiscovery::new(
        host.directory.clone(),
        host.policy.clone(),
        bcs_app_dist_gateway::GroupDiscoveryConfig::default(),
    ));
    let http_config = bcs_dist_gateway_http::GatewayHttpConfig::new(config.public_url.clone());
    let router = bcs_dist_gateway_http::group_router(strict, discovery, http_config);
    Ok(GroupA2aAssembly {
        roles: GroupA2aRoles {
            coordination,
            scan_budget,
            inbox,
            feed,
            dispatch,
            queue,
            archive,
            node_history,
            artifacts,
            rounds,
            rounds_binding,
            gateway_admission,
            runtime,
            processor,
            supervisor,
            connector,
            reader,
            gateway,
            directory: host.directory,
            policy: host.policy,
            downstream: host.downstream,
            shards,
            layout,
        },
        router,
    })
}

fn now_ms() -> TimestampMillis {
    SystemClock.now()
}

/// The joint admission binding that follows shard-lease rotation
/// (plan T9: "owner 交接后接续扫描"). `StoreGroupRoundAdmission` pins the
/// shard claim of its construction and the checkpoint acquire fences
/// against the CURRENT holder, so when the lease ladder rotates — a
/// successor Worker claims with a fresh epoch after a crash — the
/// pinned binding fences (`strict_session_fenced`). This wrapper owns
/// the binding: it rebuilds the underlying admission against the
/// current shard record and retries the operation once. All durable
/// state (request rows, licenses, checkpoints, cold proofs) is shared
/// and untouched — only the in-process binding moves.
pub struct RebindingRoundAdmission {
    coordination: Arc<CoordinationStore>,
    /// The one shard this binding follows: `[group_a2a.shards[0]]` (the
    /// assembly validates the single-shard scope up front, so this is
    /// captured once and never guessed).
    shard: ShardId,
    /// Worker incarnations of THIS host that may hold the shard lease. A
    /// record held by anyone else fences the admit out — this host never
    /// rides a foreign epoch.
    leasers: std::sync::Mutex<std::collections::BTreeSet<(String, String)>>,
    state: tokio::sync::RwLock<Arc<StoreGroupRoundAdmission>>,
    rebuild: Box<
        dyn Fn(ShardClaim) -> Result<StoreGroupRoundAdmission, GroupA2aWiringError> + Send + Sync,
    >,
}

impl RebindingRoundAdmission {
    /// Registers one more Worker incarnation of this host as a legal shard
    /// lessee (a successor spawning after a crash of the previous holder).
    pub fn register_leaser(&self, instance: &bcs_dist_model::Instance) {
        self.leasers
            .lock()
            .expect("rebind leasers")
            .insert((instance.node.clone(), instance.incarnation.clone()));
    }
    async fn rebind(&self) -> Result<(), StoreError> {
        let mut state = self.state.write().await;
        let record = self
            .coordination
            .current(self.shard)
            .await
            .map_err(|e| StoreError::NotApplied {
                code: e.to_string(),
            })?
            .ok_or_else(|| StoreError::NotApplied {
                code: "shard_unclaimed".into(),
            })?;
        // Holder verification: the binding only follows a lease this host
        // actually holds. A claim by an unregistered holder (a foreign
        // process or a misconfigured duplicate) fences the admit out — the
        // caller sees the original `strict_session_fenced` error and
        // never writes round state under someone else's epoch.
        let ours = self.leasers.lock().expect("rebind leasers").contains(&(
            record.claim.owner.instance.node.clone(),
            record.claim.owner.instance.incarnation.clone(),
        ));
        if !ours {
            return Err(StoreError::NotApplied {
                code: "strict_session_fenced".into(),
            });
        }
        let rebuilt = (self.rebuild)(record.claim).map_err(|e| StoreError::NotApplied {
            code: e.to_string(),
        })?;
        *state = Arc::new(rebuilt);
        Ok(())
    }
}

use bcs_dist_model::{Admission, CommitSeq, RoundKey, TerminalProof};
use bcs_service_api::port::repo::distributed::group_round::{
    GroupRequestIdentity, GroupRequestRecord, GroupRoundRepoPort, GroupRoundView, GroupStartRequest,
};

fn is_fenced(error: &StoreError) -> bool {
    matches!(
        error,
        StoreError::NotApplied { code } if code == "strict_session_fenced"
    )
}

#[async_trait::async_trait]
impl GroupRoundRepoPort for RebindingRoundAdmission {
    async fn lookup(
        &self,
        identity: &GroupRequestIdentity<'_>,
    ) -> Result<GroupRequestRecord, StoreError> {
        let outer = self.state.read().await.clone();
        match outer.lookup(identity).await {
            Err(error) if is_fenced(&error) => {
                self.rebind().await?;
                self.state.read().await.clone().lookup(identity).await
            }
            other => other,
        }
    }
    async fn admit(&self, request: &GroupStartRequest) -> Result<Admission, StoreError> {
        let outer = self.state.read().await.clone();
        match outer.admit(request).await {
            Err(error) if is_fenced(&error) => {
                self.rebind().await?;
                self.state.read().await.clone().admit(request).await
            }
            other => other,
        }
    }
    async fn get(&self, key: &RoundKey) -> Result<Option<GroupRoundView>, StoreError> {
        let outer = self.state.read().await.clone();
        match outer.get(key).await {
            Err(error) if is_fenced(&error) => {
                self.rebind().await?;
                self.state.read().await.clone().get(key).await
            }
            other => other,
        }
    }
    async fn commit_terminal(
        &self,
        round: &RoundKey,
        proof: &TerminalProof,
    ) -> Result<CommitSeq, StoreError> {
        let outer = self.state.read().await.clone();
        match outer.commit_terminal(round, proof).await {
            Err(error) if is_fenced(&error) => {
                self.rebind().await?;
                self.state
                    .read()
                    .await
                    .clone()
                    .commit_terminal(round, proof)
                    .await
            }
            other => other,
        }
    }
}

async fn sqlite_at(
    dir: &PathBuf,
    file: &str,
) -> Result<Arc<dyn bcs_db_api::DbPlugin>, GroupA2aWiringError> {
    let path = dir.join(file);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| assembly_err(format!("archive_dir_create:{e}")))?;
    }
    let db = Arc::new(
        bcs_db_local::LocalSqliteDbPlugin::new_file(&path)
            .map_err(|e| assembly_err(format!("sqlite_open:{e}")))?,
    );
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .map_err(|e| assembly_err(format!("sqlite_migrate:{e}")))?;
    Ok(db)
}

/// The strict round admission must share the runtime's own shard claim or
/// every CAS would fence. Settling the lease ladder is real wall-clock
/// time, so the poll sleeps in bounded real intervals.
async fn shard_claim(
    coordination: &CoordinationStore,
    runtime: &bcs_dist_worker::WorkerRuntime,
    shard: &ShardId,
) -> Result<bcs_service_api::port::repo::distributed::ownership::ShardClaim, GroupA2aWiringError> {
    for _ in 0..400 {
        if let Some(record) = coordination.current(*shard).await.map_err(assembly_err)?
            && record.claim.owner.instance == *runtime.instance()
        {
            return Ok(record.claim);
        }
        runtime
            .tick()
            .await
            .map_err(|e| assembly_err(format!("worker_tick:{e}")))?;
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    Err(GroupA2aWiringError::Startup(
        "worker runtime did not claim its shard; the strict round admission \
         cannot share a claim that does not exist",
    ))
}

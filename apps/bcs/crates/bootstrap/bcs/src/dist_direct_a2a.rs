//! Distributed Direct A2A composition for hosts providing the shared stores.
//! Mount the Gateway router behind the host's authenticated GatewayCaller layer.
//! Production admission also requires the host's content interception/audit
//! integration before Inbox admission, for both initial messages and replies.
//! This assembly does not install that policy. Use a Direct-only namespace.
mod directory;
pub use directory::DirectSessionDirectory;
use crate::dist_agent_registry::RegisteredAgentResolver;
use bcs_a2a_http::{dist_agent::A2aDistAgentClient, grpc_mesh::GrpcMeshConfig};
use bcs_app_dist_gateway::{DistGateway, DistGatewayConfig};
use bcs_direct_a2a_runner::DirectA2aRunner;
use bcs_dist_connector::{
    ConnectorConfig, ConnectorEngine, ConnectorPorts, rules::DistConnectorRules,
};
use bcs_dist_connector_store::StoreDispatchQueue;
use bcs_dist_gateway::DistGatewayCore;
use bcs_dist_gateway_http::GatewayHttpConfig;
use bcs_dist_model::*;
use bcs_dist_projection::OutputProjectionService;
use bcs_dist_store::{
    archive::DbArchiveStore,
    budget::SharedScanBudget,
    coordination::CoordinationStore,
    dispatch::StoreDispatch,
    inbox::{Clock, StoreAdmissionControl, StoreInboxProducer, SystemClock},
    task_feed::StoreTaskFeed,
};
use bcs_dist_worker::supervisor::{DispatchSupervisor, SupervisorConfig, SupervisorPorts};
use bcs_dist_worker::{
    ProcessorConfig, ProcessorPorts, RunnerRegistry, WorkerConfig, WorkerOutputReader,
    WorkerProcessor, WorkerRuntime, WorkerTaskAdmission,
};
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::{
    BotRegistryCoreService,
    application::dist_gateway::GatewayError,
    port::dist_agent::DistSessionAuthorizerPort,
    port::dist_runtime::{DistPeerPort, DistWorkerPeerPort},
    port::repo::distributed::{budget::ScanBudgetPort, ownership::ShardLeasePort, session::Checkpoint},
    types::dist_runtime::RuntimeError,
};
use std::sync::Arc;

/// Construct these providers over the same cluster/namespace and shared SQL archive.
pub struct DirectA2aStores {
    pub coordination: Arc<CoordinationStore>,
    pub inbox: Arc<StoreInboxProducer>,
    pub feed: Arc<StoreTaskFeed>,
    pub archive: Arc<DbArchiveStore>,
}

impl DirectA2aStores {
    /// The Direct directory checks targets and builds configuration. The host
    /// must supply its authorization interface; no policy is installed here.
    /// Do not expose this router to production traffic until the host supplies
    /// its production authorizer and content interception/audit integration.
    pub fn gateway(
        &self,
        authorizer: Arc<dyn DistSessionAuthorizerPort>,
        tenant: TenantId,
        limits: SessionLimits,
        config: DistGatewayConfig,
        http: GatewayHttpConfig,
    ) -> Result<axum::Router, GatewayError> {
        let admission =
            WorkerTaskAdmission::new(self.inbox.clone(), Arc::new(|| SystemClock.now()));
        let output = WorkerOutputReader::new(
            self.feed.clone(),
            self.archive.clone(),
            Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        );
        let core = DistGatewayCore::new(
            Arc::new(admission),
            Arc::new(output),
            self.coordination.clone(),
        );
        let app = DistGateway::new(
            Arc::new(core),
            Arc::new(DirectSessionDirectory::new(authorizer, tenant, limits)),
            config,
        )?;
        Ok(bcs_dist_gateway_http::router(Arc::new(app), http))
    }

    /// Supply one coordination store per Worker incarnation over the shared backend.
    pub async fn worker(
        &self,
        node: String,
        control_address: String,
        config: WorkerConfig,
        processor: ProcessorConfig,
        dispatch_pool: PoolId,
        make_peers: impl FnOnce(&Instance) -> Result<Arc<dyn DistWorkerPeerPort>, RuntimeError>,
        budget: Arc<SharedScanBudget>,
        dispatch: Arc<StoreDispatch>,
    ) -> Result<(Arc<WorkerRuntime>, WorkerProcessor, DispatchSupervisor), RuntimeError> {
        let bind_error = |e: bcs_service_api::port::repo::distributed::common::StoreError| {
            RuntimeError { code: e.to_string() }
        };
        let inbox = Arc::new((*self.inbox).clone()
            .with_session_store(self.coordination.clone()).map_err(bind_error)?);
        let feed = Arc::new((*self.feed).clone()
            .with_confirmed_working_commits(self.coordination.clone()).map_err(bind_error)?);
        let dispatch = Arc::new((*dispatch).clone()
            .with_session_store(self.coordination.clone()).map_err(bind_error)?);
        let supervisor = DispatchSupervisor::new(
            SupervisorPorts {
                dispatch: dispatch.clone(),
                sessions: self.coordination.clone(),
                inbox: inbox.clone(),
                membership: self.coordination.clone(),
                scan_budget: budget.clone(),
                now: Arc::new(|| SystemClock.now()),
            },
            SupervisorConfig {
                shards: config.shards.clone(),
                concurrency: budget.profile().io_slots,
                ..Default::default()
            },
        )
        .map_err(|e| RuntimeError {
            code: e.to_string(),
        })?;
        let runtime = WorkerRuntime::start_with_peer_factory(
            node,
            control_address,
            config,
            self.coordination.clone(),
            self.coordination.clone(),
            self.coordination.clone(),
            inbox.clone(),
            inbox.clone(),
            make_peers,
            Arc::new(|_| Ok(Checkpoint::empty())),
        )
        .await?;
        let ports = ProcessorPorts {
            runner: Arc::new(RunnerRegistry::new(DirectA2aRunner)),
            projection: Arc::new(OutputProjectionService),
            control: self.coordination.clone(),
            scan_budget: budget,
            admission: Arc::new(StoreAdmissionControl::new(
                (*inbox).clone(),
                feed.clone(),
            )),
            tasks: feed.clone(),
            output: feed,
            blobs: self.archive.clone(),
            results: self.archive.clone(),
            dispatch,
            now: Arc::new(|| SystemClock.now()),
        };
        let processor = WorkerProcessor::new(runtime.clone(), ports, processor, dispatch_pool)?;
        Ok((runtime, processor, supervisor))
    }

    /// `partitions` must be the partition owner store `queue` was built with
    /// (a `CoordinationStore` built `with_partition_owners(config.pool)` over
    /// the same backends), so the engine's partition claims and the queue's
    /// ownership checks read the same records. `peers` reaches other
    /// Connectors' control endpoints for the drain handoff.
    #[allow(clippy::too_many_arguments, reason = "one argument per Connector port")]
    pub fn connector(
        &self,
        config: ConnectorConfig,
        queue: Arc<StoreDispatchQueue>,
        partitions: Arc<dyn ShardLeasePort>,
        peers: Arc<dyn DistPeerPort>,
        registry: Arc<dyn BotRegistryCoreService>,
        guard: OutboundUrlGuard,
        grpc: Option<GrpcMeshConfig>,
    ) -> Result<ConnectorEngine, RuntimeError> {
        let client = A2aDistAgentClient::new(
            Arc::new(RegisteredAgentResolver::new(registry)),
            guard,
            grpc,
        );
        ConnectorEngine::new(
            config,
            ConnectorPorts {
                now: Arc::new(|| SystemClock.now()),
                queue,
                agent: Arc::new(client),
                membership: self.coordination.clone(),
                partitions,
                peers,
                inbox: self.inbox.clone(),
                blobs: self.archive.clone(),
                rules: Arc::new(DistConnectorRules),
            },
        )
    }
}

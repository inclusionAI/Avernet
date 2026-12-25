use super::workload::{Runner, initial};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_dist_projection::OutputProjectionService;
use bcs_dist_store::{
    archive::DbArchiveStore, budget::*, coordination::CoordinationStore, dispatch::*, inbox::*,
    layout::KeyLayout, task_feed::*,
};
use bcs_dist_worker::{supervisor::*, *};
use bcs_service_api::{
    port::{
        dist_runtime::*,
        repo::distributed::ownership::*,
    },
    types::dist_runtime::*,
};
use bcs_test_support::store_model::{IO_MEASUREMENT_STAGE, Model};
use std::{
    collections::BTreeMap,
    path::Path,
    sync::{Arc, Mutex, Weak},
    time::Duration,
};
/// In-process peer channel of the story's Connectors: a partition offer goes
/// straight to the target engine's control port.
#[derive(Default)]
pub struct ConnectorPeers(pub Mutex<Vec<bcs_dist_connector::ConnectorEngine>>);
#[async_trait]
impl DistPeerPort for ConnectorPeers {
    async fn handoff(&self, target: &MemberRecord, request: HandoffRequest) -> Result<HandoffOutcome, RuntimeError> {
        let engines: Vec<_> = self.0.lock().unwrap().clone();
        for candidate in engines {
            if DistRuntimeControlPort::snapshot(&candidate).await?.instance == target.instance {
                return DistRuntimeControlPort::accept_handoff(&candidate, request).await;
            }
        }
        Err(RuntimeError { code: "peer_offline".into() })
    }
}
#[derive(Default)]
struct Peers(Mutex<BTreeMap<String, Weak<WorkerRuntime>>>);
#[async_trait]
impl DistPeerPort for Peers {
    async fn handoff(
        &self,
        target: &MemberRecord,
        request: HandoffRequest,
    ) -> Result<HandoffOutcome, RuntimeError> {
        let runtime = self
            .0
            .lock()
            .unwrap()
            .get(&target.instance.incarnation)
            .and_then(Weak::upgrade)
            .ok_or(RuntimeError {
                code: "peer_offline".into(),
            })?;
        bcs_service_api::application::dist_runtime::DistWorkerRuntimeService::accept_handoff(
            &bcs_app_dist_runtime::WorkerRuntimeApplication::new(runtime),
            request.from.owner.instance.clone(),
            request,
        )
        .await
    }
}
#[async_trait]
impl DistWorkerPeerPort for Peers {
    async fn source_done(
        &self,
        target: &MemberRecord,
        source: Instance,
        claim: ShardClaim,
        id: RequestId,
    ) -> Result<bool, RuntimeError> {
        let runtime = self
            .0
            .lock()
            .unwrap()
            .get(&target.instance.incarnation)
            .and_then(Weak::upgrade)
            .ok_or(RuntimeError {
                code: "peer_offline".into(),
            })?;
        bcs_service_api::application::dist_runtime::DistWorkerRuntimeService::handoff_done(
            &bcs_app_dist_runtime::WorkerRuntimeApplication::new(runtime),
            source,
            claim,
            id,
        )
        .await
    }
}
pub struct Worker {
    pub activity: Arc<Mutex<super::observers::ActivityLog>>,
    pub runtime: Arc<WorkerRuntime>,
    pub processor: Arc<WorkerProcessor>,
    pub stopped: bool,
}
/// Only the send-permit Store clock is advanced: the actor and Worker keep wall time.
#[derive(Default)]
pub struct SendPermitClock(pub std::sync::atomic::AtomicI64);
impl Clock for SendPermitClock {
    fn now(&self) -> TimestampMillis {
        TimestampMillis(SystemClock.now().0.saturating_add(self.0.load(std::sync::atomic::Ordering::SeqCst)))
    }
}
pub struct Host {
    shard: ShardId,
    pub model: Arc<Model>,
    pub layout: KeyLayout,
    pub inbox: Arc<StoreInboxProducer>,
    pub feed: Arc<StoreTaskFeed>,
    pub gateway_followers: FollowBudget,
    pub archive: Arc<DbArchiveStore>,
    pub coordination: Arc<CoordinationStore>,
    pub dispatch: Arc<StoreDispatch>,
    pub queue: bcs_dist_connector_store::StoreDispatchQueue,
    pub send_permit_clock: Arc<SendPermitClock>,
    /// Connector partition owner records (one pool's worth; the story's
    /// dispatches share one pool).
    pub partitions: Arc<CoordinationStore>,
    /// The Direct story's Connectors, in start order, reachable by each
    /// other through this channel.
    pub connectors: Arc<ConnectorPeers>,
    pub runner: Arc<Runner>,
    pub workers: Vec<Worker>,
    pub supervisor: DispatchSupervisor,
    pub(super) budget: Arc<SharedScanBudget>,
    peers: Arc<Peers>,
}
impl Host {
    pub fn direct_stores(&self) -> bcs::dist_direct_a2a::DirectA2aStores {
        bcs::dist_direct_a2a::DirectA2aStores {
            coordination: self.coordination.clone(), inbox: self.inbox.clone(),
            feed: self.feed.clone(), archive: self.archive.clone(),
        }
    }

    pub async fn new(path: &Path, direct: bool) -> Self {
        let shard = ShardId(if direct { 0 } else { 1 });
        let model = Arc::new(Model::default());
        let layout = KeyLayout::new("singlebox", "worker-mock").unwrap();
        let budget = Arc::new(SharedScanBudget::new(ScanBudgetConfig::default()).unwrap());
        let coordination = Arc::new(
            CoordinationStore::new(model.clone(), model.clone(), model.clone(), layout.clone())
                .unwrap(),
        );
        let inbox = Arc::new(
            StoreInboxProducer::new(
                budget.clone(),
                Arc::new(OutputProjectionService),
                model.clone(),
                model.clone(),
                model.clone(),
                layout.clone(),
                Arc::new(SystemClock),
                InboxProducerConfig::new(BackendId("singlebox-memory-mock".into())),
            )
            .unwrap(),
        );
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new_file(path).unwrap());
        bcs_db_migrations::run_sqlite_migrations(db.as_ref())
            .await
            .unwrap();
        let archive = Arc::new(DbArchiveStore::new(db, model.clone(), layout.clone()).unwrap());
        let feed = Arc::new(
            StoreTaskFeed::new(
                TaskFeedStores {
                    documents: model.clone(),
                    streams: model.clone(),
                    blobs: archive.clone(),
                    results: archive.clone(),
                },
                Arc::new(OutputProjectionService),
                layout.clone(),
                TaskFeedConfig::default(),
            )
            .unwrap(),
        );
        let partitions = Arc::new(
            CoordinationStore::new(model.clone(), model.clone(), model.clone(), layout.clone())
                .unwrap()
                .with_partition_owners(PoolId(if direct { "direct-pool" } else { "fixture-pool" }.into()))
                .unwrap(),
        );
        let send_permit_clock = Arc::new(SendPermitClock::default());
        let queue = bcs_dist_connector_store::StoreDispatchQueue::new(
            model.clone(),
            model.clone(),
            model.clone(),
            coordination.clone(),
            partitions.clone(),
            layout.clone(),
            send_permit_clock.clone(),
            bcs_dist_connector_store::DispatchBoardConfig::new(
                BackendId(layout.namespace_identity()),
                DispatchConfig::default().command_streams,
            ),
        )
        .unwrap();
        let dispatch = Arc::new(
            StoreDispatch::new(
                DispatchStores {
                    scan_budget: budget.clone(),
                    documents: model.clone(),
                    streams: model.clone(),
                    index: model.clone(),
                    membership: coordination.clone(),
                },
                layout.clone(),
                DispatchConfig::default(),
            )
            .unwrap(),
        );
        let supervisor = DispatchSupervisor::new(
            SupervisorPorts {
                dispatch: dispatch.clone(),
                sessions: coordination.clone(),
                inbox: inbox.clone(),
                membership: coordination.clone(),
                scan_budget: budget.clone(),
                now: Arc::new(|| SystemClock.now()),
            },
            SupervisorConfig {
                shards: vec![shard],
                ..Default::default()
            },
        )
        .unwrap();
        let mut host = Self {
            shard,
            model,
            layout,
            inbox,
            feed,
            gateway_followers: FollowBudget::new(1).unwrap(),
            archive,
            coordination,
            queue,
            send_permit_clock,
            partitions,
            connectors: Arc::new(ConnectorPeers::default()),
            dispatch,
            runner: Arc::new(Runner::default()),
            workers: vec![],
            supervisor,
            budget,
            peers: Arc::new(Peers::default()),
        };
        if direct {
            let peers = host.peers.clone();
            let (runtime, processor, supervisor) = host.direct_stores().worker(
                "worker-direct".into(), "http://worker-direct.example.test".into(),
                Self::worker_config(shard),
                ProcessorConfig { cancel_grace: Duration::from_secs(2), ..Default::default() },
                PoolId("direct-pool".into()),
                move |_| Ok(peers), host.budget.clone(), host.dispatch.clone(),
            ).await.unwrap();
            let activity = super::observers::worker(&runtime);
            host.workers.push(Worker { activity, runtime, processor: Arc::new(processor), stopped: false });
            host.supervisor = supervisor;
        } else {
            host.add_worker("worker-a").await;
        }
        host
    }
    fn worker_config(shard: ShardId) -> WorkerConfig {
        WorkerConfig {
            shards: vec![shard],
            heartbeat_interval: Duration::from_millis(50),
            lease_ttl: Duration::from_secs(1),
            request_timeout: Duration::from_millis(200),
            exit_margin: Duration::from_millis(5),
            check_interval: Duration::from_millis(5),
            candidate_backoff: Duration::from_millis(5),
            max_active_sessions: 8,
            max_acquires_per_tick: 4,
            max_shards_per_tick: 1,
            ..Default::default()
        }
    }
    pub async fn add_worker(&mut self, name: &str) {
        let coordination = Arc::new(
            CoordinationStore::new(
                self.model.clone(),
                self.model.clone(),
                self.model.clone(),
                self.layout.clone(),
            )
            .unwrap(),
        );
        let inbox = Arc::new((*self.inbox).clone()
            .with_session_store(coordination.clone()).unwrap());
        let feed = Arc::new((*self.feed).clone()
            .with_confirmed_working_commits(coordination.clone()).unwrap());
        let dispatch = Arc::new((*self.dispatch).clone()
            .with_session_store(coordination.clone()).unwrap());
        let runtime = WorkerRuntime::start(
            name.into(),
            format!("http://{name}.example.test"),
            Self::worker_config(self.shard),
            coordination.clone(),
            coordination.clone(),
            coordination.clone(),
            inbox.clone(),
            inbox.clone(),
            self.peers.clone(),
            Arc::new(|_| Ok(initial())),
        )
        .await
        .unwrap();
        // The companion wires the default observer the same way the overlay
        // runtimes do, so the public runtime exercises its own event paths.
        let activity = super::observers::worker(&runtime);
        self.peers.0.lock().unwrap().insert(
            runtime.instance().incarnation.clone(),
            Arc::downgrade(&runtime),
        );
        let processor = WorkerProcessor::new(
            runtime.clone(),
            ProcessorPorts {
                scan_budget: self.budget.clone(),
                runner: self.runner.clone(),
                projection: Arc::new(OutputProjectionService),
                tasks: feed.clone(),
                output: feed,
                blobs: self.archive.clone(),
                results: self.archive.clone(),
                dispatch,
                now: Arc::new(|| SystemClock.now()),
            },
            ProcessorConfig::default(),
            PoolId("fixture-pool".into()),
        )
        .unwrap();
        self.workers.push(Worker {
            activity, runtime,
            processor: Arc::new(processor),
            stopped: false,
        });
    }
    pub async fn tick(&mut self, count: u64) -> anyhow::Result<Vec<String>> {
        let mut processor_errors = vec![];
        for _ in 0..count.min(500) {
            self.model.advance(Duration::from_millis(2));
            for worker in &mut self.workers {
                if worker.stopped {
                    continue;
                }
                worker.runtime.heartbeat().await?;
                worker.runtime.tick().await?;
                if let Err(error) = IO_MEASUREMENT_STAGE.scope("processor", worker.processor.tick()).await {
                    processor_errors.push(error.code);
                }
            }
            let report = self.supervisor.tick().await;
            if !report.failure_reasons.is_empty() {
                tracing::warn!(
                    failures = report.failures,
                    reasons = ?report.failure_reasons,
                    "supervisor phase failed; the durable job remains pending for retry"
                );
            }
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
        Ok(processor_errors)
    }
}

impl Host {
    /// Drive real graceful handoff while both processors keep serving ticks.
    /// Both Workers share this process's mock; no Store restart is involved.
    pub async fn handoff_cycle(&mut self) -> anyhow::Result<serde_json::Value> {
        use bcs_service_api::application::dist_runtime::DistWorkerRuntimeService;
        use std::sync::atomic::{AtomicBool, Ordering};
        let source_index = self.workers.len() - 1;
        let source = self.workers[source_index].runtime.clone();
        let source_processor = self.workers[source_index].processor.clone();
        self.add_worker("worker-handoff-target").await;
        let target = self.workers.last().unwrap().runtime.clone();
        let processor = self.workers.last().unwrap().processor.clone();
        let ready_until = tokio::time::Instant::now() + Duration::from_secs(5);
        while !DistRuntimeControlPort::snapshot(target.as_ref())
            .await?
            .ready
        {
            anyhow::ensure!(
                tokio::time::Instant::now() < ready_until,
                "handoff target did not become ready"
            );
            let errors = self.tick(5).await?;
            anyhow::ensure!(
                errors.is_empty(),
                "processor failed before handoff: {errors:?}"
            );
        }
        let before = self.coordination.current(ShardId(1)).await?.unwrap();
        let finished = AtomicBool::new(false);
        let application = bcs_app_dist_runtime::WorkerRuntimeApplication::new(source.clone());
        let (drained, driven) = tokio::join!(
            async {
                let result = application.drain(Duration::from_secs(2)).await;
                finished.store(true, Ordering::SeqCst);
                result
            },
            async {
                let mut errors = vec![];
                while !finished.load(Ordering::SeqCst) {
                    // Drain fences new rounds, but the embedding processor must
                    // keep completing recovery and committed effects on source.
                    // Its attempts to read/start new work are expected to fail.
                    if let Err(error) = source_processor.tick().await
                        && error.code != "worker_not_ready"
                    {
                        errors.push(format!("source: {}", error.code));
                    }
                    if let Err(error) = target.heartbeat().await {
                        errors.push(error.code);
                    }
                    if let Err(error) = target.tick().await {
                        errors.push(error.code);
                    }
                    if let Err(error) = processor.tick().await {
                        errors.push(error.code);
                    }
                    tokio::time::sleep(Duration::from_millis(2)).await;
                }
                errors
            },
        );
        self.workers[source_index].stopped = true;
        anyhow::ensure!(driven.is_empty(), "handoff processors failed: {driven:?}");
        let after = self.coordination.current(ShardId(1)).await?.unwrap();
        Ok(
            serde_json::json!({"outcome":format!("{:?}",drained?),"previous_owner":before.claim.owner.instance,"owner":after.claim.owner.instance,"target":target.instance(),"handoff_recorded":after.handoff.is_some()}),
        )
    }
}

//! Regression tests for membership loss during batch notification retries.
//!
//! When a Connector receives `Renewal::Lost` while a batch of notifications
//! `[A, B]` hits transient claim errors (before the partition moves to another
//! owner), the lost instance must not retry or start any new Agent call after
//! losing membership, while already-held calls continue to completion and the
//! peer takes over pending dispatches once the old instance becomes Dead.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use async_trait::async_trait;
use bcs_dist_connector::ConnectorEngine;
use bcs_dist_model::*;
use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
use bcs_service_api::port::repo::distributed::common::{Page, PageRequest, StoreError};
use bcs_service_api::port::repo::distributed::dispatch::*;
use bcs_service_api::port::repo::distributed::ownership::*;
use bcs_store_api::json::JsonStorePlugin;
use bcs_store_api::stream::{
    AppendId, ClaimPage, GroupCreateOutcome, GroupStart, ReadOptions, StreamBatch, StreamEntry,
    StreamId, StreamPage, StreamRead, StreamStorePlugin, TrimPolicy, TrimResult,
};
use bcs_store_api::{StoreCapability, StorePlugin, StoreResult};
use rig::*;
use std::collections::{BTreeMap, HashSet};
use std::num::NonZeroU32;
use std::ops::Bound;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::Notify;

/// Wraps `Members` so `conn-03` can be told to receive `Renewal::Lost` on its
/// next heartbeat while still staying non-`Dead` until `mark_dead` is flipped
/// (so partition 0 has not been handed over or failed over yet).
struct LossControllableMembers {
    inner: Arc<Members>,
    target_node: String,
    trigger_loss: AtomicBool,
    loss_delivered: AtomicBool,
    loss_notified: Notify,
}

impl LossControllableMembers {
    fn new(inner: Arc<Members>, target_node: &str) -> Self {
        Self {
            inner,
            target_node: target_node.to_owned(),
            trigger_loss: AtomicBool::new(false),
            loss_delivered: AtomicBool::new(false),
            loss_notified: Notify::new(),
        }
    }
}

#[async_trait]
impl MembershipPort for LossControllableMembers {
    async fn register(
        &self,
        instance: Instance,
        role: RuntimeRole,
        control_address: String,
        ttl: Duration,
    ) -> Result<MembershipLease, StoreError> {
        self.inner.register(instance, role, control_address, ttl).await
    }

    async fn renew(
        &self,
        lease: &MembershipLease,
        ttl: Duration,
    ) -> Result<Renewal, StoreError> {
        if lease.instance.node == self.target_node && self.trigger_loss.load(Ordering::SeqCst) {
            self.loss_delivered.store(true, Ordering::SeqCst);
            self.loss_notified.notify_waiters();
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
        self.inner.liveness(instance).await
    }

    async fn members(
        &self,
        role: RuntimeRole,
        page: PageRequest,
    ) -> Result<Page<MemberRecord>, StoreError> {
        self.inner.members(role, page).await
    }
}

/// Gates `stream.read` briefly so two notifications `[A, B]` are guaranteed to
/// arrive in one `XREAD` batch.
struct GatedStreamStore {
    inner: Arc<Recorder>,
    hold_reads: AtomicBool,
    release: Notify,
}

impl StorePlugin for GatedStreamStore {
    fn supports(&self, capability: StoreCapability) -> bool {
        self.inner.supports(capability)
    }
}

#[async_trait]
impl StreamStorePlugin for GatedStreamStore {
    async fn append(
        &self,
        key: &str,
        id: AppendId,
        fields: &BTreeMap<String, Vec<u8>>,
    ) -> StoreResult<StreamId> {
        self.inner.append(key, id, fields).await
    }
    async fn read(
        &self,
        reads: &[StreamRead],
        options: ReadOptions,
    ) -> StoreResult<Vec<StreamBatch>> {
        while self.hold_reads.load(Ordering::SeqCst) {
            self.release.notified().await;
        }
        self.inner.read(reads, options).await
    }
    async fn range(
        &self,
        key: &str,
        start: Bound<StreamId>,
        end: Bound<StreamId>,
        limit: NonZeroU32,
        reverse: bool,
    ) -> StoreResult<StreamPage> {
        self.inner.range(key, start, end, limit, reverse).await
    }
    async fn trim(&self, key: &str, policy: TrimPolicy) -> StoreResult<TrimResult> {
        self.inner.trim(key, policy).await
    }
    async fn create_group(
        &self,
        key: &str,
        group: &str,
        start: GroupStart,
    ) -> StoreResult<GroupCreateOutcome> {
        self.inner.create_group(key, group, start).await
    }
    async fn read_group(
        &self,
        key: &str,
        group: &str,
        consumer: &str,
        options: ReadOptions,
    ) -> StoreResult<Vec<StreamEntry>> {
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

/// Injects one transient claim failure per target dispatch (`did_a`, `did_b`)
/// for `conn-03`. On `did_a`'s first claim failure, arms `Renewal::Lost` so the
/// heartbeat fires during `did_a`'s retry sleep (`did_a` consumes `inner.stop`),
/// and counts any claim attempt made by `conn-03` after `Renewal::Lost` was
/// delivered.
struct TransientBatchFailQueue {
    inner: Arc<dyn DispatchQueuePort>,
    members: Arc<LossControllableMembers>,
    fail_once_dids: Mutex<HashSet<String>>,
    trigger_on_did: String,
    post_loss_claims: AtomicUsize,
}

#[async_trait]
impl DispatchQueuePort for TransientBatchFailQueue {
    async fn notifications(
        &self,
        pool: PoolId,
        me: Instance,
    ) -> Result<Box<dyn CommandFeedPort>, StoreError> {
        self.inner.notifications(pool, me).await
    }

    fn command_partitions(&self) -> u32 {
        self.inner.command_partitions()
    }

    fn partition_of(&self, did: &Did) -> u32 {
        self.inner.partition_of(did)
    }

    async fn claim(&self, req: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> {
        self.maybe_inject_failure(&req)?;
        self.inner.claim(req).await
    }

    async fn claim_with_start(
        &self,
        req: DispatchClaimRequest,
        start: &dyn FirstStartCheck,
    ) -> Result<ClaimOutcome, StoreError> {
        self.maybe_inject_failure(&req)?;
        self.inner.claim_with_start(req, start).await
    }

    async fn resume_owned(&self, req: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> {
        self.inner.resume_owned(req).await
    }

    async fn held_in(
        &self,
        pool: &PoolId,
        partition: u32,
        limit: NonZeroU32,
    ) -> Result<Vec<Did>, StoreError> {
        self.inner.held_in(pool, partition, limit).await
    }
}

impl TransientBatchFailQueue {
    fn maybe_inject_failure(&self, req: &DispatchClaimRequest) -> Result<(), StoreError> {
        if req.me.node == self.members.target_node {
            if self.members.loss_delivered.load(Ordering::SeqCst) {
                self.post_loss_claims.fetch_add(1, Ordering::SeqCst);
            }
            let should_fail = self.fail_once_dids.lock().unwrap().remove(&req.did.0);
            if should_fail {
                if req.did.0 == self.trigger_on_did {
                    self.members.trigger_loss.store(true, Ordering::SeqCst);
                }
                return Err(StoreError::OutcomeUnknown {
                    operation_id: format!("transient-claim-{}", req.did.0),
                });
            }
        }
        Ok(())
    }
}

#[tokio::test]
async fn membership_loss_stops_batch_retry_while_held_call_completes() {
    let mut rig = Rig::new().await;
    let raw_members = Arc::new(Members::default());
    let members = Arc::new(LossControllableMembers::new(raw_members.clone(), "conn-03"));
    rig.membership = members.clone();

    let d_held = did(); // matches `disp_key()` used by `ScriptedAgent::log`
    let d_a = Did("s0042.7f3a9c.b21e.n10.a1".into());
    let d_b = Did("s0042.7f3a9c.b21e.n11.a1".into());
    rig.worker.create_spec(dispatch_spec(&d_held)).await;
    rig.worker.create_spec(dispatch_spec(&d_a)).await;
    rig.worker.create_spec(dispatch_spec(&d_b)).await;

    let gated_stream = Arc::new(GatedStreamStore {
        inner: rig.store.clone(),
        hold_reads: AtomicBool::new(false),
        release: Notify::new(),
    });
    let owners = Arc::new(rig.owners.clone());
    let base_queue = Arc::new(
        bcs_dist_connector_store::StoreDispatchQueue::new(
            rig.store.clone(),
            rig.store.clone(),
            gated_stream.clone(),
            members.clone(),
            owners.clone(),
            layout(),
            Arc::new(FixedClock(NOW)),
            rig.board_config(),
        )
        .unwrap(),
    );
    let mut fail_once = HashSet::new();
    fail_once.insert(d_a.0.clone());
    fail_once.insert(d_b.0.clone());
    let queue = Arc::new(TransientBatchFailQueue {
        inner: base_queue,
        members: members.clone(),
        fail_once_dids: Mutex::new(fail_once),
        trigger_on_did: d_a.0.clone(),
        post_loss_claims: AtomicUsize::new(0),
    });

    // Start conn-03 (owns partition 0) with fast membership renewal and retry backoff.
    let mut cfg_a = rig.config.clone();
    cfg_a.me = instance("conn-03");
    cfg_a.membership_renew = Duration::from_millis(10);
    cfg_a.backoff_min = Duration::from_millis(40);
    cfg_a.ownership_interval = Duration::from_millis(30);
    let mut ports_a = rig.ports();
    ports_a.membership = members.clone();
    ports_a.queue = queue.clone();
    let conn_a = ConnectorEngine::new(cfg_a, ports_a).unwrap();
    let run_a = conn_a.clone();
    let task_a = tokio::spawn(async move { run_a.run().await });
    until("conn-03 owns partition 0", || async {
        rig.owners
            .current(ShardId(0))
            .await
            .unwrap()
            .is_some_and(|r| r.claim.owner.instance.node == "conn-03")
    })
    .await;

    // Start peer conn-07 (owns nothing until conn-03 becomes Dead).
    let mut cfg_b = rig.config.clone();
    cfg_b.me = instance("conn-07");
    cfg_b.control_address = "http://conn-07.example.test:8080".into();
    cfg_b.ownership_interval = Duration::from_millis(30);
    cfg_b.candidate_backoff = Duration::from_millis(10);
    let mut ports_b = rig.ports();
    ports_b.membership = members.clone();
    ports_b.queue = Arc::new(queue_owned(
        &rig.store,
        members.clone(),
        owners.clone(),
        rig.board_config(),
    ));
    let conn_b = ConnectorEngine::new(cfg_b, ports_b).unwrap();
    let run_b = conn_b.clone();
    let task_b = tokio::spawn(async move { run_b.run().await });
    until("conn-07 ready", || async { conn_b.snapshot().await.unwrap().ready }).await;

    // Step 1: Establish an already-held call (`d_held`) on conn-03.
    let held_events = rig.agent.start_stream();
    rig.worker.notify_did(&d_held).await;
    until("d_held accepted by conn-03", || async {
        rig.store
            .model
            .get_json(&layout().disp(&d_held).unwrap())
            .await
            .unwrap()
            .unwrap()
            .value["execution"]["phase"]
            == "accepted"
    })
    .await;
    assert_eq!(rig.agent.count("start"), 1, "only d_held should have started");

    // Step 2: Queue `[d_a, d_b]` as a single batch while partition 0 is still owned
    // by conn-03 (not Dead, not handed off).
    rig.agent.on_start(Reply::Completed(Payload::Inline(
        serde_json::json!({"state": "completed"}),
    )));
    rig.agent.on_start(Reply::Completed(Payload::Inline(
        serde_json::json!({"state": "completed"}),
    )));
    gated_stream.hold_reads.store(true, Ordering::SeqCst);
    // Let any active read cycle finish and park at the gate before appending both.
    tokio::time::sleep(Duration::from_millis(30)).await;
    rig.worker.notify_did(&d_a).await;
    rig.worker.notify_did(&d_b).await;
    gated_stream.hold_reads.store(false, Ordering::SeqCst);
    gated_stream.release.notify_waiters();

    // Wait for conn-03 to exit with `membership_lost` (and give any buggy retry
    // enough time to finish so reproduction is deterministic).
    let outcome_a = tokio::time::timeout(Duration::from_secs(3), task_a)
        .await
        .expect("conn-03 must exit after Renewal::Lost")
        .unwrap();
    assert_eq!(outcome_a.unwrap_err().code, "membership_lost");
    tokio::time::sleep(Duration::from_millis(80)).await;

    // Partition 0 still names conn-03 (not handed off / not Dead yet).
    assert_eq!(
        rig.owners
            .current(ShardId(0))
            .await
            .unwrap()
            .unwrap()
            .claim
            .owner
            .instance
            .node,
        "conn-03"
    );

    // Assert old instance made NO new claim or retry after Renewal::Lost,
    // d_a and d_b remained `created`, and Agent received 0 extra `start` calls.
    let phase_of = |d: &Did| {
        let store = rig.store.clone();
        let key = layout().disp(d).unwrap();
        async move {
            store
                .model
                .get_json(&key)
                .await
                .unwrap()
                .unwrap()
                .value["execution"]["phase"]
                .as_str()
                .unwrap()
                .to_owned()
        }
    };
    assert_eq!(
        phase_of(&d_b).await,
        "created",
        "d_b must remain Created after membership loss; calls={:?}",
        rig.agent.calls()
    );
    assert_eq!(
        phase_of(&d_a).await,
        "created",
        "d_a must remain Created after membership loss; calls={:?}",
        rig.agent.calls()
    );
    assert_eq!(
        rig.agent.count("start"),
        1,
        "only the pre-loss held call d_held may have called Agent::start; calls={:?}",
        rig.agent.calls()
    );
    assert_eq!(
        queue.post_loss_claims.load(Ordering::SeqCst),
        0,
        "lost instance must not attempt claims after Renewal::Lost"
    );

    // Step 3: Already-held call `d_held` must still finish cleanly.
    held_events.send(final_event()).unwrap();
    until("d_held completes after membership loss", || async {
        phase_of(&d_held).await == "ended"
    })
    .await;

    // Step 4: Mark conn-03 Dead (lease expired); peer conn-07 takes over
    // partition 0 and executes both pending dispatches `d_a` and `d_b`.
    raw_members.kill("conn-03");
    until("conn-07 takes over partition 0", || async {
        rig.owners
            .current(ShardId(0))
            .await
            .unwrap()
            .is_some_and(|r| r.claim.owner.instance.node == "conn-07")
    })
    .await;
    until("conn-07 completes d_a and d_b", || async {
        phase_of(&d_a).await == "ended" && phase_of(&d_b).await == "ended"
    })
    .await;
    assert_eq!(rig.agent.count("start"), 3, "peer should start both d_a and d_b");

    task_b.abort();
}

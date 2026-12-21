//! Ownership rounds over many partitions against owner records that take a
//! fixed time per call: bounded overlap, cold claim, takeover and drain.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use async_trait::async_trait;
use bcs_dist_connector::ConnectorEngine;
use bcs_dist_model::*;
use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
use bcs_service_api::port::repo::distributed::common::{Page, PageRequest, StoreError};
use bcs_service_api::port::repo::distributed::ownership::*;
use rig::*;
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const PARTITIONS: u32 = 64;

/// Counts the calls in flight for as long as their futures exist.
#[derive(Default)]
struct Flight {
    now: AtomicUsize,
    peak: AtomicUsize,
}
struct InFlight<'a>(&'a Flight);
impl Flight {
    fn enter(&self) -> InFlight<'_> {
        let now = self.now.fetch_add(1, Ordering::SeqCst) + 1;
        self.peak.fetch_max(now, Ordering::SeqCst);
        InFlight(self)
    }
}
impl Drop for InFlight<'_> {
    fn drop(&mut self) {
        self.0.now.fetch_sub(1, Ordering::SeqCst);
    }
}

/// The rig's owner records, `delay` away for every read and claim.
struct SlowOwners {
    inner: MemoryOwners,
    delay: Duration,
    flight: Flight,
    currents: AtomicUsize,
    claims: AtomicUsize,
}
impl SlowOwners {
    fn new(rig: &Rig, delay: Duration) -> Arc<Self> {
        Arc::new(Self {
            inner: rig.owners.clone(),
            delay,
            flight: Flight::default(),
            currents: AtomicUsize::new(0),
            claims: AtomicUsize::new(0),
        })
    }
}
#[async_trait]
impl ShardLeasePort for SlowOwners {
    async fn claim(&self, request: ClaimShard) -> Result<LeaseClaim, StoreError> {
        let _flight = self.flight.enter();
        self.claims.fetch_add(1, Ordering::SeqCst);
        tokio::time::sleep(self.delay).await;
        self.inner.claim(request).await
    }
    async fn current(&self, shard: ShardId) -> Result<Option<ShardRecord>, StoreError> {
        let _flight = self.flight.enter();
        self.currents.fetch_add(1, Ordering::SeqCst);
        tokio::time::sleep(self.delay).await;
        self.inner.current(shard).await
    }
    async fn handoff(&self, request: HandoffRequest) -> Result<HandoffOutcome, StoreError> {
        self.inner.handoff(request).await
    }
    async fn source_done(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.source_done(target, id).await
    }
    async fn clear_handoff(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.clear_handoff(target, id).await
    }
}

/// The rig's membership with slow, counted liveness lookups.
struct SlowLiveness {
    inner: Arc<Members>,
    delay: Duration,
    lookups: Mutex<BTreeMap<String, usize>>,
}
#[async_trait]
impl MembershipPort for SlowLiveness {
    async fn register(
        &self,
        instance: Instance,
        role: RuntimeRole,
        control_address: String,
        ttl: Duration,
    ) -> Result<MembershipLease, StoreError> {
        self.inner.register(instance, role, control_address, ttl).await
    }
    async fn renew(&self, lease: &MembershipLease, ttl: Duration) -> Result<Renewal, StoreError> {
        self.inner.renew(lease, ttl).await
    }
    async fn set_draining(&self, lease: &MembershipLease) -> Result<Renewal, StoreError> {
        self.inner.set_draining(lease).await
    }
    async fn retire(&self, lease: &MembershipLease) -> Result<(), StoreError> {
        self.inner.retire(lease).await
    }
    async fn liveness(&self, instance: &Instance) -> Result<Liveness, StoreError> {
        *self.lookups.lock().unwrap().entry(instance.node.clone()).or_default() += 1;
        tokio::time::sleep(self.delay).await;
        self.inner.liveness(instance).await
    }
    async fn members(&self, role: RuntimeRole, page: PageRequest) -> Result<Page<MemberRecord>, StoreError> {
        self.inner.members(role, page).await
    }
}

struct Started {
    engine: ConnectorEngine,
    task: tokio::task::JoinHandle<Result<(), bcs_service_api::types::dist_runtime::RuntimeError>>,
}
impl Drop for Started {
    fn drop(&mut self) {
        self.task.abort();
    }
}

fn start(rig: &Rig, owners: &Arc<SlowOwners>, membership: Option<Arc<dyn MembershipPort>>) -> Started {
    let mut ports = rig.ports();
    ports.partitions = owners.clone();
    if let Some(membership) = membership {
        ports.membership = membership;
    }
    let engine = ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let looped = engine.clone();
    Started { engine, task: tokio::spawn(async move { looped.run().await }) }
}

fn owned(rig: &Rig, node: &str) -> usize {
    (0..PARTITIONS).filter(|p| rig.owners.owner(*p) == Some(instance(node))).count()
}

/// Time from the first owner read until `conn-03` owns every partition.
async fn cold_claim(concurrency: usize, delay: Duration) -> (Duration, Arc<SlowOwners>) {
    let mut rig = Rig::new().await;
    rig.partitions = PARTITIONS;
    rig.config.ownership_concurrency = concurrency;
    let owners = SlowOwners::new(&rig, delay);
    let running = start(&rig, &owners, None);
    until("the first owner read", || async { owners.currents.load(Ordering::SeqCst) > 0 }).await;
    let started = Instant::now();
    until("owns every partition", || async { owned(&rig, "conn-03") == PARTITIONS as usize }).await;
    let elapsed = started.elapsed();
    drop(running);
    (elapsed, owners)
}

#[tokio::test]
async fn a_cold_pool_is_claimed_several_times_faster_than_one_call_at_a_time() {
    let delay = Duration::from_millis(5);
    let (serial, one) = cold_claim(1, delay).await;
    let (concurrent, sixteen) = cold_claim(16, delay).await;
    assert_eq!(one.flight.peak.load(Ordering::SeqCst), 1);
    assert_eq!(sixteen.flight.peak.load(Ordering::SeqCst), 16, "the overlap is bounded by the setting");
    // One read and one claim per partition, whatever the overlap.
    assert_eq!(one.claims.load(Ordering::SeqCst), PARTITIONS as usize);
    assert_eq!(sixteen.claims.load(Ordering::SeqCst), PARTITIONS as usize);
    // 64 x 2 calls of 5 ms one at a time; four groups of sixteen otherwise.
    assert!(serial >= Duration::from_millis(600), "{serial:?}");
    assert!(concurrent * 4 <= serial, "serial {serial:?}, concurrent {concurrent:?}");
}

#[tokio::test]
async fn a_dead_owners_partitions_are_taken_over_with_one_liveness_lookup_and_fenced_claims() {
    let mut rig = Rig::new().await;
    rig.partitions = PARTITIONS;
    let members = Arc::new(Members::default());
    rig.membership = members.clone();
    for partition in 0..PARTITIONS {
        rig.owners.set(partition, &instance("conn-07"), 3);
    }
    members
        .register(instance("conn-07"), RuntimeRole::Connector, "http://conn-07.example.test:8080".into(), Duration::from_secs(3))
        .await
        .unwrap();
    let delay = Duration::from_millis(10);
    let owners = SlowOwners::new(&rig, delay);
    let liveness = Arc::new(SlowLiveness { inner: members.clone(), delay, lookups: Mutex::default() });
    let _running = start(&rig, &owners, Some(liveness.clone()));

    // A live owner is never displaced, and each round asks about it once.
    until("three rounds", || async { owners.currents.load(Ordering::SeqCst) >= 3 * PARTITIONS as usize }).await;
    assert_eq!(owners.claims.load(Ordering::SeqCst), 0);
    assert_eq!(owned(&rig, "conn-07"), PARTITIONS as usize);
    let rounds = owners.currents.load(Ordering::SeqCst).div_ceil(PARTITIONS as usize);
    let lookups = liveness.lookups.lock().unwrap()["conn-07"];
    assert!(lookups <= rounds, "{lookups} lookups in {rounds} rounds of {PARTITIONS} partitions");

    members.kill("conn-07");
    until("taken over", || async { owned(&rig, "conn-03") == PARTITIONS as usize }).await;
    assert_eq!(owners.claims.load(Ordering::SeqCst), PARTITIONS as usize, "one claim per partition");
    for record in rig.owners.records.lock().unwrap().values() {
        assert_eq!(record.claim.owner.epoch, WorkerEpoch(4), "each claim carried the epoch it read");
    }
    assert_eq!(owners.flight.peak.load(Ordering::SeqCst), 16);
}

#[tokio::test]
async fn a_drain_during_a_round_stops_new_claims_and_leaves_no_call_running() {
    let mut rig = Rig::new().await;
    rig.partitions = PARTITIONS;
    let owners = SlowOwners::new(&rig, Duration::from_millis(40));
    let running = start(&rig, &owners, None);
    until("the first group is claiming", || async { owners.claims.load(Ordering::SeqCst) > 0 }).await;

    let _ = running.engine.drain(Duration::from_millis(400)).await.unwrap();
    let (currents, claims) = (owners.currents.load(Ordering::SeqCst), owners.claims.load(Ordering::SeqCst));
    assert!(claims <= 32, "{claims} claims: the round went on after the drain began");
    assert!(currents < PARTITIONS as usize, "{currents} owner reads: every partition was still visited");
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert_eq!(owners.flight.now.load(Ordering::SeqCst), 0);
    assert_eq!(owners.claims.load(Ordering::SeqCst), claims, "a claim started after the drain");
    assert_eq!(owners.currents.load(Ordering::SeqCst), currents);
}

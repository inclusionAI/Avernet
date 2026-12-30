//! Ownership rounds against a coordination store with a fixed delay per call
//! (virtual time): bounded overlap, cold acquisition and takeover.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "runtime timing assertions"
)]
mod support;
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_dist_store::coordination::CoordinationStore;
use bcs_dist_worker::{HrwIdentity, WorkerConfig, WorkerRuntime, rank_candidates};
use bcs_service_api::port::{dist_runtime::DistRuntimeControlPort, repo::distributed::{common::*, ownership::*}};
use std::{
    collections::BTreeMap,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use support::*;
use tokio::time::Instant;

/// One store round trip.
const RTT: Duration = Duration::from_millis(25);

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

/// Owner records and membership of the real store, one `RTT` away.
struct Remote {
    store: Arc<CoordinationStore>,
    flight: Flight,
    currents: AtomicUsize,
    claims: AtomicUsize,
    member_pages: AtomicUsize,
    member_delay: Duration,
    fail_members: AtomicBool,
    fail_current: AtomicBool,
    unknown_owner: AtomicBool,
    /// Liveness lookups per foreign node.
    lookups: Mutex<BTreeMap<String, usize>>,
}
impl Remote {
    fn new(world: &World) -> Arc<Self> {
        Self::with_member_delay(world, Duration::ZERO)
    }
    fn with_member_delay(world: &World, member_delay: Duration) -> Arc<Self> {
        Arc::new(Self {
            store: world.store.clone(),
            flight: Flight::default(),
            currents: AtomicUsize::new(0),
            claims: AtomicUsize::new(0),
            member_pages: AtomicUsize::new(0),
            member_delay,
            fail_members: AtomicBool::default(),
            fail_current: AtomicBool::default(),
            unknown_owner: AtomicBool::default(),
            lookups: Mutex::default(),
        })
    }
    fn calls(&self) -> usize {
        self.currents.load(Ordering::SeqCst) + self.claims.load(Ordering::SeqCst)
    }
    async fn owner(&self, shard: u32) -> Option<ShardClaim> {
        self.store.current(ShardId(shard)).await.unwrap().map(|record| record.claim)
    }
    async fn owned_by(&self, instance: &Instance, shards: u32) -> usize {
        let mut owned = 0;
        for shard in 0..shards {
            owned += usize::from(self.owner(shard).await.is_some_and(|claim| claim.owner.instance == *instance));
        }
        owned
    }
}
#[async_trait]
impl ShardLeasePort for Remote {
    async fn claim(&self, request: ClaimShard) -> Result<LeaseClaim, StoreError> {
        let _flight = self.flight.enter();
        self.claims.fetch_add(1, Ordering::SeqCst);
        tokio::time::sleep(RTT).await;
        self.store.claim(request).await
    }
    async fn current(&self, shard: ShardId) -> Result<Option<ShardRecord>, StoreError> {
        let _flight = self.flight.enter();
        self.currents.fetch_add(1, Ordering::SeqCst);
        tokio::time::sleep(RTT).await;
        if self.fail_current.load(Ordering::SeqCst) {
            return Err(StoreError::NotApplied { code: "owner_read".into() });
        }
        self.store.current(shard).await
    }
    async fn handoff(&self, request: HandoffRequest) -> Result<HandoffOutcome, StoreError> {
        self.store.handoff(request).await
    }
    async fn source_done(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.store.source_done(target, id).await
    }
    async fn clear_handoff(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.store.clear_handoff(target, id).await
    }
}
#[async_trait]
impl MembershipPort for Remote {
    async fn register(
        &self,
        instance: Instance,
        role: RuntimeRole,
        address: String,
        ttl: Duration,
    ) -> Result<MembershipLease, StoreError> {
        self.store.register(instance, role, address, ttl).await
    }
    async fn renew(&self, lease: &MembershipLease, ttl: Duration) -> Result<Renewal, StoreError> {
        self.store.renew(lease, ttl).await
    }
    async fn set_draining(&self, lease: &MembershipLease) -> Result<Renewal, StoreError> {
        self.store.set_draining(lease).await
    }
    async fn retire(&self, lease: &MembershipLease) -> Result<(), StoreError> {
        self.store.retire(lease).await
    }
    async fn liveness(&self, instance: &Instance) -> Result<Liveness, StoreError> {
        *self.lookups.lock().unwrap().entry(instance.node.clone()).or_default() += 1;
        let _flight = self.flight.enter();
        tokio::time::sleep(RTT).await;
        if self.unknown_owner.load(Ordering::SeqCst) {
            return Ok(Liveness::Unknown);
        }
        self.store.liveness(instance).await
    }
    async fn members(&self, role: RuntimeRole, page: PageRequest) -> Result<Page<MemberRecord>, StoreError> {
        let _flight = self.flight.enter();
        self.member_pages.fetch_add(1, Ordering::SeqCst);
        if !self.member_delay.is_zero() {
            tokio::time::sleep(self.member_delay).await;
        }
        if self.fail_members.load(Ordering::SeqCst) {
            return Err(StoreError::NotApplied { code: "member_index".into() });
        }
        self.store.members(role, page).await
    }
}

fn config(shards: u32, concurrency: usize) -> WorkerConfig {
    WorkerConfig {
        shards: (0..shards).map(ShardId).collect(),
        ownership_concurrency: concurrency,
        ..WorkerConfig::default()
    }
}

async fn worker(world: &World, remote: &Arc<Remote>, name: &str, config: WorkerConfig) -> Arc<WorkerRuntime> {
    let runtime = WorkerRuntime::start(
        name.into(),
        format!("http://{name}.example.test:8080"),
        config,
        remote.clone(),
        remote.clone(),
        world.sessions.clone(),
        Arc::new(Inbox(world.data.clone())),
        world.scheduling.clone(),
        world.peers.clone(),
        Arc::new(|_| Ok(initial())),
    )
    .await
    .unwrap();
    world.peers.workers.lock().unwrap().insert(name.into(), runtime.clone());
    runtime
}

/// Lets the startup wait pass without scanning: only heartbeats.
async fn ready(workers: &[&Arc<WorkerRuntime>]) {
    for _ in 0..4 {
        tokio::time::advance(Duration::from_secs(1)).await;
        for worker in workers {
            worker.heartbeat().await.unwrap();
        }
    }
}

/// Ticks until `worker` owns every shard; returns the ticks and the time used.
async fn acquire_all(worker: &Arc<WorkerRuntime>, remote: &Remote, shards: u32) -> (usize, Duration) {
    let started = Instant::now();
    for tick in 1..=200 {
        let began = Instant::now();
        worker.tick().await.unwrap();
        if remote.owned_by(worker.instance(), shards).await == shards as usize {
            return (tick, started.elapsed());
        }
        // The runtime's own pacing: one tick per `check_interval`.
        tokio::time::sleep_until(began + Duration::from_millis(500)).await;
    }
    panic!("the shards were not acquired");
}

#[tokio::test(start_paused = true)]
async fn a_cold_cell_of_128_shards_is_acquired_in_one_tick_within_the_bound() {
    let world = World::new();
    let remote = Remote::new(&world);
    let w = worker(&world, &remote, "a", config(128, 16)).await;
    ready(&[&w]).await;

    let (ticks, elapsed) = acquire_all(&w, &remote, 128).await;
    assert_eq!(ticks, 1, "128 shards need {ticks} ticks");
    // Eight groups of sixteen, each one owner read and one claim.
    assert!(elapsed <= Duration::from_millis(500), "{elapsed:?}");
    assert_eq!(remote.flight.peak.load(Ordering::SeqCst), 16);
    assert_eq!(remote.currents.load(Ordering::SeqCst), 128);
    assert_eq!(remote.claims.load(Ordering::SeqCst), 128);
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
    for shard in 0..128 {
        assert_eq!(remote.owner(shard).await.unwrap().owner.epoch, WorkerEpoch(1));
    }
}

#[tokio::test(start_paused = true)]
async fn shared_discovery_does_not_spend_the_cold_scan_extension_budget() {
    let world = World::new();
    let delay = Duration::from_millis(400);
    let remote = Remote::with_member_delay(&world, delay);
    let w = worker(&world, &remote, "a", config(128, 16)).await;
    ready(&[&w]).await;

    let (ticks, elapsed) = acquire_all(&w, &remote, 128).await;
    assert_eq!(ticks, 1);
    assert!(elapsed <= delay + Duration::from_millis(500), "{elapsed:?}");
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
}

#[tokio::test(start_paused = true)]
async fn a_claim_waiting_on_discovery_can_extend_a_mixed_round() {
    let world = World::new();
    let remote = Remote::with_member_delay(&world, Duration::from_millis(150));
    let cfg = WorkerConfig { max_shards_per_tick: 4, ..config(8, 2) };
    let w = worker(&world, &remote, "a", cfg).await;
    ready(&[&w]).await;
    // Shards 1..=3 finish before discovery for shard 0 returns.
    for shard in 1..=3 {
        let request = ClaimShard {
            shard: ShardId(shard),
            me: w.instance().clone(),
            expected_epoch: None,
            request_id: RequestId(format!("initial-{shard}")),
        };
        assert!(matches!(world.store.claim(request).await.unwrap(), LeaseClaim::Claimed(_)));
    }
    w.tick().await.unwrap();
    assert_eq!(remote.owned_by(w.instance(), 8).await, 8);
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
    assert_eq!(remote.currents.load(Ordering::SeqCst), 8);
    assert_eq!(remote.flight.peak.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn cancelling_and_draining_during_discovery_leave_no_claims() {
    let world = World::new();
    let remote = Remote::with_member_delay(&world, Duration::from_millis(150));
    let w = worker(&world, &remote, "a", config(32, 16)).await;
    ready(&[&w]).await;

    assert!(tokio::time::timeout(RTT * 2, w.tick()).await.is_err());
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
    assert_eq!(remote.flight.now.load(Ordering::SeqCst), 0);
    let (scan, drain) = tokio::join!(w.tick(), async {
        tokio::time::sleep(RTT * 2).await;
        assert_eq!(remote.member_pages.load(Ordering::SeqCst), 2);
        w.drain(Duration::from_secs(2)).await
    });
    scan.unwrap();
    drain.unwrap();
    assert_eq!(remote.flight.now.load(Ordering::SeqCst), 0);
    assert_eq!(remote.claims.load(Ordering::SeqCst), 0);
}

#[tokio::test(start_paused = true)]
async fn concurrent_acquisition_is_several_times_faster_than_one_call_at_a_time() {
    let mut elapsed = Vec::new();
    for concurrency in [1, 16] {
        let world = World::new();
        let remote = Remote::new(&world);
        let w = worker(&world, &remote, "a", config(128, concurrency)).await;
        ready(&[&w]).await;
        let (_, took) = acquire_all(&w, &remote, 128).await;
        assert_eq!(remote.flight.peak.load(Ordering::SeqCst), concurrency);
        elapsed.push(took);
    }
    let (serial, concurrent) = (elapsed[0], elapsed[1]);
    // 128 x 2 round trips one at a time is 6.4 s before any tick pacing.
    assert!(serial >= Duration::from_millis(6400), "{serial:?}");
    assert!(concurrent * 10 <= serial, "serial {serial:?}, concurrent {concurrent:?}");
}

#[tokio::test(start_paused = true)]
async fn a_cold_cell_of_1024_shards_converges_in_a_few_ticks() {
    let world = World::new();
    let remote = Remote::new(&world);
    let w = worker(&world, &remote, "a", config(1024, 16)).await;
    ready(&[&w]).await;

    let (ticks, elapsed) = acquire_all(&w, &remote, 1024).await;
    // 1024 x 2 round trips at sixteen in flight is 3.2 s of store time.
    assert!(ticks <= 8, "{ticks} ticks");
    assert!(elapsed <= Duration::from_secs(5), "{elapsed:?}");
    assert_eq!(remote.flight.peak.load(Ordering::SeqCst), 16);
    assert!(w.snapshot().await.unwrap().ready, "the lease stayed valid throughout");
}

#[tokio::test(start_paused = true)]
async fn healthy_ownership_reads_only_the_per_tick_shard_budget() {
    let world = World::new();
    let remote = Remote::new(&world);
    let w = worker(&world, &remote, "a", config(128, 16)).await;
    ready(&[&w]).await;
    acquire_all(&w, &remote, 128).await;

    let (currents, claims) = (remote.currents.load(Ordering::SeqCst), remote.claims.load(Ordering::SeqCst));
    remote.fail_members.store(true, Ordering::SeqCst);
    for tick in 1..=3 {
        tokio::time::advance(Duration::from_millis(500)).await;
        w.tick().await.unwrap();
        assert_eq!(remote.currents.load(Ordering::SeqCst) - currents, 32 * tick);
        assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1, "only the cold tick lists members");
    }
    assert_eq!(remote.claims.load(Ordering::SeqCst), claims);
}

#[tokio::test(start_paused = true)]
async fn failed_owner_reads_do_not_trigger_discovery() {
    let world = World::new();
    let remote = Remote::new(&world);
    let w = worker(&world, &remote, "a", config(32, 16)).await;
    ready(&[&w]).await;
    remote.fail_current.store(true, Ordering::SeqCst);
    assert_eq!(w.tick().await.unwrap_err().code, "store_not_applied");
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 0);
    assert_eq!(remote.claims.load(Ordering::SeqCst), 0);
}

#[tokio::test(start_paused = true)]
async fn discovery_failure_is_shared_without_blocking_owned_recovery_and_retried_next_tick() {
    let world = World::new();
    let remote = Remote::with_member_delay(&world, RTT);
    let mut cfg = config(24, 16);
    cfg.shards.push(ShardId(42));
    let w = worker(&world, &remote, "a", cfg).await;
    world.claim("a").await;
    world.pending(&sid()).await;
    ready(&[&w]).await;

    remote.fail_members.store(true, Ordering::SeqCst);
    assert_eq!(w.tick().await.unwrap_err().code, "store_not_applied");
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
    assert_eq!(remote.claims.load(Ordering::SeqCst), 0);
    assert!(w.acquired_sessions().unwrap().iter().any(|s| s.ownership.sid == sid()));

    remote.fail_members.store(false, Ordering::SeqCst);
    w.tick().await.unwrap();
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 2);
    assert_eq!(remote.owned_by(w.instance(), 24).await, 24);
}

#[tokio::test(start_paused = true)]
async fn an_empty_candidate_page_is_shared_and_the_next_round_resumes_the_cursor() {
    let world = World::new();
    let remote = Remote::new(&world);
    let lease = world.store.register(
        instance("a"), RuntimeRole::Worker, "http://a.example.test:8080".into(), Duration::from_secs(60),
    ).await.unwrap();
    world.store.set_draining(&lease).await.unwrap();
    let cfg = WorkerConfig { page_size: 1, max_member_pages: 1, ..config(32, 16) };
    let w = worker(&world, &remote, "z", cfg).await;
    ready(&[&w]).await;

    w.tick().await.unwrap();
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
    assert_eq!(remote.claims.load(Ordering::SeqCst), 0);
    w.tick().await.unwrap();
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 2);
    assert_eq!(remote.owned_by(w.instance(), 32).await, 32);
}

#[tokio::test(start_paused = true)]
async fn a_dead_owners_shards_are_taken_over_with_one_liveness_lookup() {
    let world = World::new();
    let remote = Remote::new(&world);
    let old = instance("old");
    let lease = world
        .store
        .register(old.clone(), RuntimeRole::Worker, "http://old.example.test:8080".into(), Duration::from_secs(3600))
        .await
        .unwrap();
    for shard in 0..64 {
        let request = ClaimShard {
            shard: ShardId(shard),
            me: old.clone(),
            expected_epoch: None,
            request_id: RequestId(format!("initial-{shard}")),
        };
        assert!(matches!(world.store.claim(request).await.unwrap(), LeaseClaim::Claimed(_)));
    }
    let w = worker(&world, &remote, "a", config(64, 16)).await;
    ready(&[&w]).await;

    // Recheck the live owner each round, without listing candidates.
    for tick in 1..=2 {
        w.tick().await.unwrap();
        assert_eq!(remote.lookups.lock().unwrap()[&old.node], tick);
        assert_eq!(remote.member_pages.load(Ordering::SeqCst), 0);
    }
    assert_eq!(remote.claims.load(Ordering::SeqCst), 0);
    assert_eq!(remote.owned_by(&old, 64).await, 64);
    world.store.retire(&lease).await.unwrap();
    remote.unknown_owner.store(true, Ordering::SeqCst);
    w.tick().await.unwrap();
    assert_eq!(remote.lookups.lock().unwrap()[&old.node], 3);
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 0);
    assert_eq!(remote.claims.load(Ordering::SeqCst), 0);

    remote.unknown_owner.store(false, Ordering::SeqCst);
    tokio::time::advance(Duration::from_millis(500)).await;
    let (ticks, _) = acquire_all(&w, &remote, 64).await;
    assert_eq!(ticks, 1);
    assert_eq!(remote.lookups.lock().unwrap()[&old.node], 4, "one more lookup for the takeover round");
    assert_eq!(remote.member_pages.load(Ordering::SeqCst), 1);
    for shard in 0..64 {
        // Each takeover is fenced by the epoch it read.
        assert_eq!(remote.owner(shard).await.unwrap().owner.epoch, WorkerEpoch(2));
    }
}

#[tokio::test(start_paused = true)]
async fn two_workers_split_a_cold_cell_by_hrw_rank_without_conflicts() {
    let world = World::new();
    let remote = Remote::new(&world);
    let a = worker(&world, &remote, "a", config(128, 16)).await;
    let b = worker(&world, &remote, "b", config(128, 16)).await;
    ready(&[&a, &b]).await;

    // Both scan at the same time. Rank 0 claims at once; rank 1 would wait
    // `candidate_backoff` and then finds the shard owned.
    for _ in 0..3 {
        let (left, right) = tokio::join!(a.tick(), b.tick());
        left.unwrap();
        right.unwrap();
        tokio::time::advance(Duration::from_millis(500)).await;
    }
    let instances = [a.instance().clone(), b.instance().clone()];
    for shard in 0..128 {
        let best = rank_candidates(ShardId(shard), &instances, HrwIdentity::Node).remove(0);
        let claim = remote.owner(shard).await.unwrap();
        assert_eq!(claim.owner.instance, best, "shard {shard}");
        assert_eq!(claim.owner.epoch, WorkerEpoch(1));
    }
    assert_eq!(remote.claims.load(Ordering::SeqCst), 128, "no shard was claimed twice");
}

#[tokio::test(start_paused = true)]
async fn a_cancelled_scan_leaves_no_call_running() {
    let world = World::new();
    let remote = Remote::new(&world);
    let w = worker(&world, &remote, "a", config(128, 16)).await;
    ready(&[&w]).await;

    tokio::select! {
        _ = w.tick() => panic!("the scan finished"),
        // In the middle of the second group's owner reads.
        _ = tokio::time::sleep(Duration::from_millis(60)) => {}
    }
    assert_eq!(remote.flight.now.load(Ordering::SeqCst), 0, "the dropped tick still has calls in flight");
    let calls = remote.calls();
    assert!(calls <= 48, "{calls} calls before cancellation");
    tokio::time::sleep(Duration::from_secs(2)).await;
    assert_eq!(remote.calls(), calls, "a detached task kept claiming");

    // The scan resumes where the cursors stand and still acquires everything.
    w.heartbeat().await.unwrap();
    acquire_all(&w, &remote, 128).await;
}

#[tokio::test(start_paused = true)]
async fn a_drain_during_the_scan_stops_new_claims() {
    let world = World::new();
    let remote = Remote::new(&world);
    let w = worker(&world, &remote, "a", config(128, 16)).await;
    ready(&[&w]).await;

    let scanning = {
        let w = w.clone();
        tokio::spawn(async move { w.tick().await })
    };
    tokio::time::sleep(Duration::from_millis(60)).await;
    let draining = {
        let w = w.clone();
        tokio::spawn(async move {
            w.drain(Duration::from_secs(2)).await
        })
    };
    // The drain flag is set before it waits for the scan.
    tokio::time::sleep(Duration::from_millis(1)).await;
    let claims = remote.claims.load(Ordering::SeqCst);
    let _ = scanning.await.unwrap();
    assert!(
        remote.claims.load(Ordering::SeqCst) <= claims + 16,
        "claims were still started after the drain began"
    );
    assert!(remote.currents.load(Ordering::SeqCst) <= 64, "new shards were selected after the drain began");
    draining.await.unwrap().unwrap();
}

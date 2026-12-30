#![allow(clippy::unwrap_used, reason = "controlled-latency runtime diagnostic")]
mod support;

use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_dist_worker::{WorkerConfig, WorkerRuntime};
use bcs_service_api::port::repo::distributed::{common::*, inbox::*, ownership::*};
use std::{sync::{Arc, Mutex, atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering}}, time::Duration};
use support::*;

struct SlowOwners {
    inner: Arc<bcs_dist_store::coordination::CoordinationStore>,
    millis: AtomicU64,
    reads: AtomicUsize,
    active: AtomicUsize,
    peak: AtomicUsize,
    hang_first: AtomicBool,
    fail_clear: AtomicBool,
}
struct ReadGuard<'a>(&'a AtomicUsize);
impl Drop for ReadGuard<'_> {
    fn drop(&mut self) { self.0.fetch_sub(1, Ordering::SeqCst); }
}
impl SlowOwners {
    fn new(inner: Arc<bcs_dist_store::coordination::CoordinationStore>) -> Self {
        Self { inner, millis: AtomicU64::new(0), reads: AtomicUsize::new(0),
            active: AtomicUsize::new(0), peak: AtomicUsize::new(0), hang_first: AtomicBool::new(false), fail_clear: AtomicBool::new(false) }
    }
}
#[async_trait]
impl ShardLeasePort for SlowOwners {
    async fn current(&self, shard: ShardId) -> Result<Option<ShardRecord>, StoreError> {
        self.reads.fetch_add(1, Ordering::SeqCst);
        let active = self.active.fetch_add(1, Ordering::SeqCst) + 1;
        let _guard = ReadGuard(&self.active);
        self.peak.fetch_max(active, Ordering::SeqCst);
        if shard == ShardId(0) && self.hang_first.load(Ordering::SeqCst) {
            tokio::time::sleep(Duration::from_secs(10)).await;
        }
        let delay = self.millis.load(Ordering::SeqCst);
        if delay != 0 { tokio::time::sleep(Duration::from_millis(delay)).await; }
        self.inner.current(shard).await
    }
    async fn claim(&self, request: ClaimShard) -> Result<LeaseClaim, StoreError> {
        self.inner.claim(request).await
    }
    async fn handoff(&self, request: HandoffRequest) -> Result<HandoffOutcome, StoreError> {
        self.inner.handoff(request).await
    }
    async fn source_done(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.source_done(target, id).await
    }
    async fn clear_handoff(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        if self.fail_clear.load(Ordering::SeqCst) {
            return Err(StoreError::NotApplied { code: "cleanup_unavailable".into() });
        }
        self.inner.clear_handoff(target, id).await
    }
}
struct SlowInbox {
    inner: Inbox,
    millis: AtomicU64,
    visits: Mutex<Vec<ShardId>>,
}
#[async_trait]
impl InboxConsumerPort for SlowInbox {
    async fn open(&self, shard: ShardId) -> Result<Box<dyn ShardFeedPort>, StoreError> {
        self.inner.open(shard).await
    }
    async fn has_unconsumed(&self, sid: &Sid, after: Option<&InboxPos>) -> Result<bool, StoreError> {
        self.inner.has_unconsumed(sid, after).await
    }
    async fn confirm_committed(&self, delivery: &DeliveryReceipt, proof: &CommitReceipt) -> Result<(), StoreError> {
        self.inner.confirm_committed(delivery, proof).await
    }
    async fn trim_committed(&self, proof: &CommitReceipt) -> Result<(), StoreError> {
        self.inner.trim_committed(proof).await
    }
    async fn enumerate_pending(&self, shard: ShardId, page: PageRequest) -> Result<Page<Sid>, StoreError> {
        self.visits.lock().unwrap().push(shard);
        let delay = self.millis.load(Ordering::SeqCst);
        if delay != 0 { tokio::time::sleep(Duration::from_millis(delay)).await; }
        self.inner.enumerate_pending(shard, page).await
    }
}

// Diagnostic only: delays are at repository-port boundaries, not a claim to model
// every native store round trip. Startup/acquisition/membership remain fast so
// the measured difference isolates the ownership and pending scan scheduling.
#[tokio::test(start_paused = true)]
#[ignore = "run explicitly with --ignored --nocapture to compare scan latency"]
async fn measure_discovery_with_1024_shards_and_one_third_owned() {
    for (owner_ms, pending_ms) in [(0, 0), (110, 0), (0, 110), (110, 110)] {
        let world = World::new();
        let owners = Arc::new(SlowOwners::new(world.store.clone()));
        let inbox = Arc::new(SlowInbox {
            inner: Inbox(world.data.clone()), millis: AtomicU64::new(0), visits: Mutex::default(),
        });
        let runtime = WorkerRuntime::start(
            "me".into(), "http://me.example.test".into(),
            WorkerConfig { shards: (0..1024).map(ShardId).collect(), ..WorkerConfig::default() },
            world.store.clone(), owners.clone(), world.sessions.clone(), inbox.clone(),
            world.scheduling.clone(), world.peers.clone(), Arc::new(|_| Ok(initial())),
        ).await.unwrap();
        let other = instance("other");
        world.store.register(other.clone(), RuntimeRole::Worker, "http://other.example.test".into(), Duration::from_secs(3)).await.unwrap();
        for shard in 0..1024 {
            let outcome = world.store.claim(ClaimShard {
                shard: ShardId(shard),
                me: if shard < 342 { runtime.instance().clone() } else { other.clone() },
                expected_epoch: None, request_id: RequestId(format!("seed-{shard}")),
            }).await.unwrap();
            assert!(matches!(outcome, LeaseClaim::Claimed(_)));
        }
        tokio::time::advance(Duration::from_secs(3)).await;
        for _ in 0..32 { runtime.tick().await.unwrap(); }
        // Newly pending immediately after this shard's visit is the adverse
        // cursor position, not an artificially favorable first page.
        let target = *inbox.visits.lock().unwrap().last().unwrap();
        let sid = Sid(format!("s{:04}.latency", target.0));
        world.pending(&sid).await;
        inbox.visits.lock().unwrap().clear();
        owners.reads.store(0, Ordering::SeqCst);
        owners.millis.store(owner_ms, Ordering::SeqCst);
        inbox.millis.store(pending_ms, Ordering::SeqCst);
        let heartbeat = {
            let runtime = runtime.clone();
            tokio::spawn(async move {
                loop {
                    tokio::time::sleep(Duration::from_millis(500)).await;
                    runtime.heartbeat().await.unwrap();
                }
            })
        };
        let start = tokio::time::Instant::now();
        let mut ticks = 0;
        tokio::time::timeout(Duration::from_secs(180), async {
            loop {
                runtime.tick().await.unwrap();
                ticks += 1;
                if runtime.acquired_sessions().unwrap().iter().any(|s| s.ownership.sid == sid) { break; }
                tokio::time::sleep(Duration::from_millis(500)).await;
            }
        }).await.unwrap();
        println!("owner_ms={owner_ms} pending_ms={pending_ms} ticks={ticks} owner_reads={} pending_pages={} discovery_ms={}",
            owners.reads.load(Ordering::SeqCst), inbox.visits.lock().unwrap().len(), start.elapsed().as_millis());
        heartbeat.abort();
        assert!(heartbeat.await.unwrap_err().is_cancelled());
    }
}

async fn ready_runtime() -> (World, Arc<WorkerRuntime>, Arc<SlowOwners>) {
    ready_runtime_with_budget(32).await
}

async fn ready_runtime_with_budget(max_shards_per_tick: usize) -> (World, Arc<WorkerRuntime>, Arc<SlowOwners>) {
    let world = World::new();
    let owners = Arc::new(SlowOwners::new(world.store.clone()));
    let runtime = WorkerRuntime::start(
        "me".into(), "http://me.example.test".into(),
        // The overlap bound is a setting; these tests pin it at two.
        WorkerConfig { shards: (0..8).map(ShardId).collect(), max_shards_per_tick, ownership_concurrency: 2, ..WorkerConfig::default() },
        world.store.clone(), owners.clone(), world.sessions.clone(), Arc::new(Inbox(world.data.clone())),
        world.scheduling.clone(), world.peers.clone(), Arc::new(|_| Ok(initial())),
    ).await.unwrap();
    for shard in 0..8 {
        assert!(matches!(world.store.claim(ClaimShard {
            shard: ShardId(shard), me: runtime.instance().clone(), expected_epoch: None,
            request_id: RequestId(format!("seed-{shard}")),
        }).await.unwrap(), LeaseClaim::Claimed(_)));
    }
    tokio::time::advance(Duration::from_secs(3)).await;
    for _ in 0..8usize.div_ceil(max_shards_per_tick) { runtime.tick().await.unwrap(); }
    owners.reads.store(0, Ordering::SeqCst);
    owners.peak.store(0, Ordering::SeqCst);
    owners.millis.store(110, Ordering::SeqCst);
    (world, runtime, owners)
}

#[tokio::test(start_paused = true)]
async fn owner_reads_overlap_without_unbounded_fanout() {
    let (_, runtime, owners) = ready_runtime().await;
    let start = tokio::time::Instant::now();
    runtime.tick().await.unwrap();
    assert_eq!(owners.reads.load(Ordering::SeqCst), 8, "every selected shard must still be inspected");
    assert_eq!(owners.active.load(Ordering::SeqCst), 0);
    assert_eq!(owners.peak.load(Ordering::SeqCst), 2, "owner requests may overlap only up to ownership_concurrency");
    assert!(start.elapsed() < Duration::from_millis(600), "owner reads remained serial: {:?}", start.elapsed());
}

#[tokio::test(start_paused = true)]
async fn timed_out_owner_read_does_not_skip_sibling_discovery() {
    let (world, runtime, owners) = ready_runtime().await;
    let sid = Sid("s0007.after-hung-owner".into());
    world.pending(&sid).await;
    owners.hang_first.store(true, Ordering::SeqCst);
    let start = tokio::time::Instant::now();
    assert!(runtime.tick().await.is_err());
    assert!(runtime.acquired_sessions().unwrap().iter().any(|s| s.ownership.sid == sid));
    assert_eq!(owners.reads.load(Ordering::SeqCst), 8);
    assert_eq!(owners.active.load(Ordering::SeqCst), 0);
    assert!(owners.peak.load(Ordering::SeqCst) <= 2);
    assert!(start.elapsed() < Duration::from_secs(1));
}

#[tokio::test(start_paused = true)]
async fn canceled_owner_window_drops_reads_and_next_tick_resumes() {
    let (world, runtime, owners) = ready_runtime().await;
    assert!(tokio::time::timeout(Duration::from_millis(55), runtime.tick()).await.is_err());
    assert_eq!(owners.active.load(Ordering::SeqCst), 0, "canceled reads must not detach");
    let sid = Sid("s0000.after-cancellation".into());
    world.pending(&sid).await;
    runtime.tick().await.unwrap();
    assert!(runtime.acquired_sessions().unwrap().iter().any(|s| s.ownership.sid == sid));
    assert!(owners.peak.load(Ordering::SeqCst) <= 2);
}

#[tokio::test(start_paused = true)]
async fn odd_owner_budget_remains_bounded_and_rotates_past_the_first_window() {
    let (world, runtime, owners) = ready_runtime_with_budget(3).await;
    let sid = Sid("s0007.after-small-budget".into());
    world.pending(&sid).await;
    for round in 1..=3 {
        runtime.tick().await.unwrap();
        assert_eq!(owners.reads.load(Ordering::SeqCst), round * 3);
        assert_eq!(owners.active.load(Ordering::SeqCst), 0);
    }
    assert_eq!(owners.peak.load(Ordering::SeqCst), 2);
    assert!(runtime.acquired_sessions().unwrap().iter().any(|s| s.ownership.sid == sid));
}

#[tokio::test(start_paused = true)]
async fn repeated_handoff_cleanup_failure_does_not_starve_sibling_claim() {
    let world = World::new();
    let owners = Arc::new(SlowOwners::new(world.store.clone()));
    owners.fail_clear.store(true, Ordering::SeqCst);
    let runtime = WorkerRuntime::start(
        "me".into(), "http://me.example.test".into(),
        WorkerConfig { shards: vec![ShardId(0), ShardId(1)], ..WorkerConfig::default() },
        world.store.clone(), owners.clone(), world.sessions.clone(), Arc::new(Inbox(world.data.clone())),
        world.scheduling.clone(), world.peers.clone(), Arc::new(|_| Ok(initial())),
    ).await.unwrap();
    let source = instance("source");
    world.store.register(source.clone(), RuntimeRole::Worker, "http://source.example.test".into(), Duration::from_secs(3)).await.unwrap();
    let LeaseClaim::Claimed(from) = world.store.claim(ClaimShard {
        shard: ShardId(0), me: source, expected_epoch: None, request_id: RequestId("seed-handoff".into()),
    }).await.unwrap() else { panic!("seed claim rejected") };
    assert!(matches!(world.store.handoff(HandoffRequest {
        request_id: RequestId("first-shard-handoff".into()), from,
        target: runtime.instance().clone(), grace: Duration::from_secs(5), resume_cursor: None,
    }).await.unwrap(), HandoffOutcome::Accepted(_)));
    tokio::time::advance(Duration::from_secs(3)).await;
    for _ in 0..3 {
        assert_eq!(runtime.tick().await.unwrap_err().code, "store_not_applied");
        tokio::time::advance(Duration::from_millis(500)).await;
    }
    let claim = world.store.current(ShardId(1)).await.unwrap();
    assert!(claim.is_some(), "failed cleanup of shard 0 starved the sibling claim");
    assert_eq!(claim.unwrap().claim.owner.instance, *runtime.instance());
    assert_eq!(owners.active.load(Ordering::SeqCst), 0);
}

struct FailedForeignLiveness {
    inner: Arc<bcs_dist_store::coordination::CoordinationStore>,
    failures: AtomicUsize,
}
#[async_trait]
impl MembershipPort for FailedForeignLiveness {
    async fn register(&self, instance: Instance, role: RuntimeRole, address: String, ttl: Duration) -> Result<MembershipLease, StoreError> {
        self.inner.register(instance, role, address, ttl).await
    }
    async fn renew(&self, lease: &MembershipLease, ttl: Duration) -> Result<Renewal, StoreError> {
        self.inner.renew(lease, ttl).await
    }
    async fn set_draining(&self, lease: &MembershipLease) -> Result<Renewal, StoreError> {
        self.inner.set_draining(lease).await
    }
    async fn retire(&self, lease: &MembershipLease) -> Result<(), StoreError> { self.inner.retire(lease).await }
    async fn members(&self, role: RuntimeRole, page: PageRequest) -> Result<Page<MemberRecord>, StoreError> {
        self.inner.members(role, page).await
    }
    async fn liveness(&self, instance: &Instance) -> Result<Liveness, StoreError> {
        if instance.node == "foreign" {
            self.failures.fetch_add(1, Ordering::SeqCst);
            return Err(StoreError::NotApplied { code: "liveness_unavailable".into() });
        }
        self.inner.liveness(instance).await
    }
}

#[tokio::test(start_paused = true)]
async fn failed_foreign_liveness_is_memoized_without_stealing_or_starving_sibling() {
    let world = World::new();
    let membership = Arc::new(FailedForeignLiveness { inner: world.store.clone(), failures: AtomicUsize::new(0) });
    let runtime = WorkerRuntime::start(
        "me".into(), "http://me.example.test".into(),
        WorkerConfig { shards: vec![ShardId(0), ShardId(1), ShardId(2)], ..WorkerConfig::default() },
        membership.clone(), world.store.clone(), world.sessions.clone(), Arc::new(Inbox(world.data.clone())),
        world.scheduling.clone(), world.peers.clone(), Arc::new(|_| Ok(initial())),
    ).await.unwrap();
    let foreign = instance("foreign");
    world.store.register(foreign.clone(), RuntimeRole::Worker, "http://foreign.example.test".into(), Duration::from_secs(3)).await.unwrap();
    for shard in [0, 2] {
        assert!(matches!(world.store.claim(ClaimShard {
            shard: ShardId(shard), me: foreign.clone(), expected_epoch: None,
            request_id: RequestId(format!("seed-foreign-{shard}")),
        }).await.unwrap(), LeaseClaim::Claimed(_)));
    }
    tokio::time::advance(Duration::from_secs(3)).await;
    for _ in 0..3 {
        assert_eq!(runtime.tick().await.unwrap_err().code, "store_not_applied");
        tokio::time::advance(Duration::from_millis(500)).await;
    }
    assert_eq!(membership.failures.load(Ordering::SeqCst), 3, "one failed lookup per foreign instance per tick");
    for shard in [0, 2] {
        assert_eq!(world.store.current(ShardId(shard)).await.unwrap().unwrap().claim.owner.instance, foreign);
    }
    let claim = world.store.current(ShardId(1)).await.unwrap();
    assert!(claim.is_some(), "foreign liveness failure starved sibling claim");
    assert_eq!(claim.unwrap().claim.owner.instance, *runtime.instance());
}

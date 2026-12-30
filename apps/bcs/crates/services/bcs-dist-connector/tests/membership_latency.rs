//! Controlled timing regressions; not evidence of a particular provider outage.
#![allow(clippy::unwrap_used, reason = "test assertions")]
mod rig;

use async_trait::async_trait;
use bcs_dist_connector::ConnectorEngine;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::*, dispatch::*, ownership::*};
use std::{num::NonZeroU32, sync::{Arc, Mutex, atomic::{AtomicUsize, Ordering}}, time::Duration};
use tokio::time::Instant;

struct TimedMembership {
    expires: Mutex<Instant>,
    renewals: AtomicUsize,
}
#[async_trait]
impl MembershipPort for TimedMembership {
    async fn register(&self, instance: Instance, _: RuntimeRole, _: String, ttl: Duration) -> Result<MembershipLease, StoreError> {
        *self.expires.lock().unwrap() = Instant::now() + ttl;
        Ok(MembershipLease { instance })
    }
    async fn renew(&self, _: &MembershipLease, ttl: Duration) -> Result<Renewal, StoreError> {
        let started = Instant::now();
        let attempt = self.renewals.fetch_add(1, Ordering::SeqCst);
        if attempt == 1 {
            tokio::time::sleep(Duration::from_millis(500)).await;
            return Err(StoreError::OutcomeUnknown { operation_id: "one-renewal-outage".into() });
        }
        tokio::time::sleep(Duration::from_millis(220)).await;
        let mut expires = self.expires.lock().unwrap();
        if Instant::now() >= *expires { return Ok(Renewal::Lost); }
        *expires = started + ttl;
        Ok(Renewal::Renewed)
    }
    async fn set_draining(&self, _: &MembershipLease) -> Result<Renewal, StoreError> { Ok(Renewal::Renewed) }
    async fn retire(&self, _: &MembershipLease) -> Result<(), StoreError> { Ok(()) }
    async fn liveness(&self, _: &Instance) -> Result<Liveness, StoreError> { Ok(Liveness::Unknown) }
    async fn members(&self, _: RuntimeRole, _: PageRequest) -> Result<Page<MemberRecord>, StoreError> {
        Ok(Page { items: vec![], next: None })
    }
}
struct IdleQueue;
struct IdleFeed;
#[async_trait]
impl CommandFeedPort for IdleFeed {
    fn assign(&mut self, _: &[PartitionAssignment]) {}
    async fn receive(&mut self, _: NonZeroU32, timeout: Duration) -> Result<Vec<CommandDelivery>, StoreError> {
        // The blocking-read timeout does not include all surrounding provider IO.
        tokio::time::sleep(timeout + Duration::from_millis(220)).await;
        Ok(vec![])
    }
}
#[async_trait]
impl DispatchQueuePort for IdleQueue {
    fn command_partitions(&self) -> u32 { 1 }
    fn partition_of(&self, _: &Did) -> u32 { 0 }
    async fn held_in(&self, _: &PoolId, _: u32, _: NonZeroU32) -> Result<Vec<Did>, StoreError> { Ok(vec![]) }
    async fn claim(&self, _: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> { Ok(ClaimOutcome::NotFound) }
    async fn resume_owned(&self, _: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> { Ok(ClaimOutcome::NotFound) }
    async fn notifications(&self, _: PoolId, _: Instance) -> Result<Box<dyn CommandFeedPort>, StoreError> {
        Ok(Box::new(IdleFeed))
    }
}

#[tokio::test(start_paused = true)]
async fn slow_idle_reads_and_one_failed_renewal_do_not_expire_a_healthy_connector() {
    let mut rig = rig::Rig::new().await;
    rig.config.receive_timeout = Duration::from_secs(1);
    rig.config.membership_ttl = Duration::from_secs(3);
    rig.config.membership_renew = Duration::from_secs(1);
    let membership = Arc::new(TimedMembership { expires: Mutex::new(Instant::now()), renewals: AtomicUsize::new(0) });
    let mut ports = rig.ports();
    ports.membership = membership.clone();
    ports.queue = Arc::new(IdleQueue);
    let engine = ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let result = tokio::time::timeout(Duration::from_secs(8), engine.run()).await;
    assert!(result.is_err(), "queue wait starved renewal: {result:?}");
    assert!(membership.renewals.load(Ordering::SeqCst) >= 6, "renewals must continue independently of reads");
}

#[tokio::test]
async fn zero_renewal_interval_is_rejected_before_starting_a_timer() {
    let mut rig = rig::Rig::new().await;
    rig.config.membership_renew = Duration::ZERO;
    let result = ConnectorEngine::new(rig.config.clone(), rig.ports());
    assert!(matches!(result, Err(error) if error.code == "connector_config_invalid"));
}

struct BatchQueue {
    claims: Arc<AtomicUsize>,
    handled: Arc<AtomicUsize>,
}
struct BatchFeed {
    first: bool,
    handled: Arc<AtomicUsize>,
}
#[async_trait]
impl CommandFeedPort for BatchFeed {
    fn assign(&mut self, assignments: &[PartitionAssignment]) {
        assert_eq!(assignments.len(), 1);
        assert_eq!(assignments[0].partition(), 0);
    }
    async fn receive(&mut self, max: NonZeroU32, timeout: Duration) -> Result<Vec<CommandDelivery>, StoreError> {
        if self.first {
            self.first = false;
            assert!(max.get() >= 32);
            return Ok((0..32).map(|n| CommandDelivery {
                hop: Default::default(), compensation: false, redelivered: false,
                did: Did(format!("s0042.slow-claim-{n}")), backend: BackendId("test".into()),
                consumer_generation: "test-generation".into(), opaque: format!("p0:1-{n}"),
            }).collect());
        }
        tokio::time::sleep(timeout).await;
        Ok(vec![])
    }
    fn mark_handled(&mut self, _: &CommandDelivery) -> Option<(ShardClaim, String)> {
        self.handled.fetch_add(1, Ordering::SeqCst);
        None
    }
}
#[async_trait]
impl DispatchQueuePort for BatchQueue {
    fn command_partitions(&self) -> u32 { 1 }
    fn partition_of(&self, _: &Did) -> u32 { 0 }
    async fn held_in(&self, _: &PoolId, _: u32, _: NonZeroU32) -> Result<Vec<Did>, StoreError> { Ok(vec![]) }
    async fn claim(&self, _: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> {
        tokio::time::sleep(Duration::from_millis(110)).await;
        self.claims.fetch_add(1, Ordering::SeqCst);
        Ok(ClaimOutcome::NotFound)
    }
    async fn resume_owned(&self, _: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> { Ok(ClaimOutcome::NotFound) }
    async fn notifications(&self, _: PoolId, _: Instance) -> Result<Box<dyn CommandFeedPort>, StoreError> {
        Ok(Box::new(BatchFeed { first: true, handled: self.handled.clone() }))
    }
}

#[tokio::test(start_paused = true)]
async fn processing_a_slow_hint_batch_does_not_starve_membership_renewal() {
    let mut rig = rig::Rig::new().await;
    rig.config.receive_timeout = Duration::from_secs(1);
    rig.config.membership_ttl = Duration::from_secs(3);
    rig.config.membership_renew = Duration::from_secs(1);
    let membership = Arc::new(TimedMembership { expires: Mutex::new(Instant::now()), renewals: AtomicUsize::new(0) });
    let queue = Arc::new(BatchQueue { claims: Arc::new(AtomicUsize::new(0)), handled: Arc::new(AtomicUsize::new(0)) });
    let mut ports = rig.ports();
    ports.membership = membership.clone();
    ports.queue = queue.clone();
    let engine = ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let result = tokio::time::timeout(Duration::from_secs(8), engine.run()).await;
    assert!(result.is_err(), "hint handling starved renewal: {result:?}");
    assert_eq!(queue.claims.load(Ordering::SeqCst), 32);
    assert_eq!(queue.handled.load(Ordering::SeqCst), 32);
    assert!(membership.renewals.load(Ordering::SeqCst) >= 6);
}

struct DrainRaceMembership {
    first_renewal: AtomicUsize,
    entered: tokio::sync::Notify,
    release: tokio::sync::Semaphore,
    draining: tokio::sync::Notify,
}
#[async_trait]
impl MembershipPort for DrainRaceMembership {
    async fn register(&self, instance: Instance, _: RuntimeRole, _: String, _: Duration) -> Result<MembershipLease, StoreError> { Ok(MembershipLease { instance }) }
    async fn renew(&self, _: &MembershipLease, _: Duration) -> Result<Renewal, StoreError> {
        if self.first_renewal.fetch_add(1, Ordering::SeqCst) == 0 {
            self.entered.notify_one();
            let _permit = self.release.acquire().await.unwrap();
            return Ok(Renewal::Lost);
        }
        Ok(Renewal::Renewed)
    }
    async fn set_draining(&self, _: &MembershipLease) -> Result<Renewal, StoreError> {
        self.draining.notify_one();
        Ok(Renewal::Renewed)
    }
    async fn retire(&self, _: &MembershipLease) -> Result<(), StoreError> { Ok(()) }
    async fn liveness(&self, _: &Instance) -> Result<Liveness, StoreError> { Ok(Liveness::Alive) }
    async fn members(&self, _: RuntimeRole, _: PageRequest) -> Result<Page<MemberRecord>, StoreError> { Ok(Page { items: vec![], next: None }) }
}
struct GatedClaim {
    inner: Arc<dyn DispatchQueuePort>,
    entered: tokio::sync::Notify,
    release: tokio::sync::Semaphore,
    completed: AtomicUsize,
}
#[async_trait]
impl DispatchQueuePort for GatedClaim {
    fn command_partitions(&self) -> u32 { self.inner.command_partitions() }
    fn partition_of(&self, did: &Did) -> u32 { self.inner.partition_of(did) }
    async fn held_in(&self, pool: &PoolId, partition: u32, limit: NonZeroU32) -> Result<Vec<Did>, StoreError> {
        self.inner.held_in(pool, partition, limit).await
    }
    async fn claim(&self, request: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> {
        self.entered.notify_one();
        let _permit = self.release.acquire().await.unwrap();
        let result = self.inner.claim(request).await;
        self.completed.fetch_add(1, Ordering::SeqCst);
        result
    }
    async fn resume_owned(&self, request: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> { self.inner.resume_owned(request).await }
    async fn notifications(&self, pool: PoolId, me: Instance) -> Result<Box<dyn CommandFeedPort>, StoreError> { self.inner.notifications(pool, me).await }
}

#[tokio::test(start_paused = true)]
async fn renewal_lost_after_drain_starts_does_not_cancel_the_in_flight_claim() {
    use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
    use bcs_service_api::types::dist_runtime::DrainOutcome;
    let mut rig = rig::Rig::new().await;
    let membership = Arc::new(DrainRaceMembership {
        first_renewal: AtomicUsize::new(0), entered: tokio::sync::Notify::new(),
        release: tokio::sync::Semaphore::new(0), draining: tokio::sync::Notify::new(),
    });
    rig.membership = membership.clone();
    rig.worker.create().await;
    rig.worker.notify().await;
    let mut ports = rig.ports();
    let queue = Arc::new(GatedClaim { inner: ports.queue.clone(), entered: tokio::sync::Notify::new(),
        release: tokio::sync::Semaphore::new(0), completed: AtomicUsize::new(0) });
    ports.queue = queue.clone();
    let engine = ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let runner = engine.clone();
    let run = tokio::spawn(async move { runner.run().await });
    queue.entered.notified().await;
    membership.entered.notified().await;
    let drainer = engine.clone();
    let drain = tokio::spawn(async move { drainer.drain(Duration::from_secs(2)).await });
    membership.draining.notified().await;
    membership.release.add_permits(1);
    for _ in 0..5 { tokio::task::yield_now().await; }
    assert!(!run.is_finished(), "late renewal loss canceled a claim that drain was waiting for");
    queue.release.add_permits(1);
    assert!(run.await.unwrap().is_ok());
    // With partition ownership, a drain without a live peer leaves its
    // partition for takeover after retirement; that is not a completed handoff.
    assert!(matches!(drain.await.unwrap().unwrap(), DrainOutcome::DeadlineReached { remaining: 1 }));
    assert_eq!(queue.completed.load(Ordering::SeqCst), 1);
    assert_eq!(rig.phase().await, "claimed");
    assert_eq!(rig.agent.count("start"), 0, "draining must refuse the newly claimed actor");
}

/// Membership that answers `Lost` to a renewal arriving after the lease
/// expired, and records every call.
#[derive(Default)]
struct ExpiringMembership {
    expires: Mutex<Option<Instant>>,
    renewals: AtomicUsize,
    retired: AtomicUsize,
    lost: AtomicUsize,
    /// Every renewal from now on answers `Lost`.
    lose: std::sync::atomic::AtomicBool,
}
#[async_trait]
impl MembershipPort for ExpiringMembership {
    async fn register(&self, instance: Instance, _: RuntimeRole, _: String, ttl: Duration) -> Result<MembershipLease, StoreError> {
        *self.expires.lock().unwrap() = Some(Instant::now() + ttl);
        Ok(MembershipLease { instance })
    }
    async fn renew(&self, _: &MembershipLease, ttl: Duration) -> Result<Renewal, StoreError> {
        self.renewals.fetch_add(1, Ordering::SeqCst);
        let mut expires = self.expires.lock().unwrap();
        if self.lose.load(Ordering::SeqCst) || expires.is_none_or(|at| Instant::now() >= at) {
            self.lost.fetch_add(1, Ordering::SeqCst);
            return Ok(Renewal::Lost);
        }
        *expires = Some(Instant::now() + ttl);
        Ok(Renewal::Renewed)
    }
    async fn set_draining(&self, _: &MembershipLease) -> Result<Renewal, StoreError> { Ok(Renewal::Renewed) }
    async fn retire(&self, _: &MembershipLease) -> Result<(), StoreError> {
        self.retired.fetch_add(1, Ordering::SeqCst);
        *self.expires.lock().unwrap() = None;
        Ok(())
    }
    async fn liveness(&self, _: &Instance) -> Result<Liveness, StoreError> { Ok(Liveness::Unknown) }
    async fn members(&self, _: RuntimeRole, _: PageRequest) -> Result<Page<MemberRecord>, StoreError> {
        Ok(Page { items: vec![], next: None })
    }
}

/// A queue whose feed takes `open` to open (one consumer group per
/// partition over a slow store), then opens or fails.
struct SlowOpenQueue {
    open: Duration,
    fail: bool,
    opened: tokio::sync::Notify,
    entered: tokio::sync::Notify,
}
#[async_trait]
impl DispatchQueuePort for SlowOpenQueue {
    fn command_partitions(&self) -> u32 { 1 }
    fn partition_of(&self, _: &Did) -> u32 { 0 }
    async fn held_in(&self, _: &PoolId, _: u32, _: NonZeroU32) -> Result<Vec<Did>, StoreError> { Ok(vec![]) }
    async fn claim(&self, _: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> { Ok(ClaimOutcome::NotFound) }
    async fn resume_owned(&self, _: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> { Ok(ClaimOutcome::NotFound) }
    async fn notifications(&self, _: PoolId, _: Instance) -> Result<Box<dyn CommandFeedPort>, StoreError> {
        self.entered.notify_one();
        tokio::time::sleep(self.open).await;
        self.opened.notify_one();
        if self.fail {
            return Err(StoreError::NotApplied { code: "store_not_applied".into() });
        }
        Ok(Box::new(IdleFeed))
    }
}

fn slow_open(rig: &mut rig::Rig, open: Duration, fail: bool) -> (ConnectorEngine, Arc<ExpiringMembership>, Arc<SlowOpenQueue>) {
    rig.config.receive_timeout = Duration::from_secs(1);
    rig.config.membership_ttl = Duration::from_secs(3);
    rig.config.membership_renew = Duration::from_secs(1);
    let membership = Arc::new(ExpiringMembership::default());
    let queue = Arc::new(SlowOpenQueue {
        open, fail, opened: tokio::sync::Notify::new(), entered: tokio::sync::Notify::new(),
    });
    let mut ports = rig.ports();
    ports.membership = membership.clone();
    ports.queue = queue.clone();
    (ConnectorEngine::new(rig.config.clone(), ports).unwrap(), membership, queue)
}

/// Opening the feed takes longer than the registration's lifetime (128
/// consumer groups over a cross-region store). The heartbeat must already be
/// renewing, or the first renewal finds the registration expired and `run`
/// ends with `membership_lost` on every restart.
#[tokio::test(start_paused = true)]
async fn a_feed_slower_to_open_than_the_membership_ttl_keeps_the_registration() {
    use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
    let mut rig = rig::Rig::new().await;
    let (engine, membership, queue) = slow_open(&mut rig, Duration::from_secs(5), false);
    let runner = engine.clone();
    let run = tokio::spawn(async move { runner.run().await });
    queue.opened.notified().await;
    let renewed_while_opening = membership.renewals.load(Ordering::SeqCst);
    // Well past the feed open and several lifetimes: still running and alive
    // (with renewals starting only after the open, the first one finds the
    // registration expired and `run` ends with `membership_lost`).
    tokio::time::sleep(Duration::from_secs(10)).await;
    assert!(!run.is_finished(), "run ended: {:?}", run.await);
    assert_eq!(membership.lost.load(Ordering::SeqCst), 0, "the registration never expired");
    assert!(renewed_while_opening >= 4, "renewed while the feed opened: {renewed_while_opening}");
    assert!(engine.snapshot().await.unwrap().ready, "ready once the feed is open");
    run.abort();
}

/// A feed that fails to open after the heartbeat started: `run` fails and
/// the heartbeat stops (the registration then expires on its own), with no
/// renewal task left behind.
#[tokio::test(start_paused = true)]
async fn a_feed_that_fails_to_open_stops_the_heartbeat() {
    use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
    let mut rig = rig::Rig::new().await;
    let (engine, membership, _queue) = slow_open(&mut rig, Duration::from_secs(5), true);
    let result = engine.run().await;
    assert!(matches!(&result, Err(error) if error.code == "command_feed_unavailable"), "{result:?}");
    let renewals = membership.renewals.load(Ordering::SeqCst);
    assert!(renewals >= 4, "renewed while the feed opened");
    assert!(!engine.snapshot().await.unwrap().ready);
    tokio::time::sleep(Duration::from_secs(10)).await;
    assert_eq!(membership.renewals.load(Ordering::SeqCst), renewals, "no renewal after run failed");
    assert_eq!(membership.retired.load(Ordering::SeqCst), 0, "a failed start does not retire; the lease expires");
}

/// A drain arriving while the feed opens: the heartbeat keeps the
/// registration alive until the drain retires it, `run` ends `Ok` without
/// ever reporting ready, and nothing renews afterwards.
#[tokio::test(start_paused = true)]
async fn a_drain_while_the_feed_opens_retires_and_stops_the_heartbeat() {
    use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
    let mut rig = rig::Rig::new().await;
    let (engine, membership, queue) = slow_open(&mut rig, Duration::from_secs(5), false);
    let runner = engine.clone();
    let run = tokio::spawn(async move { runner.run().await });
    queue.entered.notified().await;
    tokio::time::sleep(Duration::from_millis(1500)).await;
    let drain = engine.drain(Duration::from_secs(8)).await;
    assert!(drain.is_ok(), "{drain:?}");
    assert!(run.await.unwrap().is_ok());
    assert_eq!(membership.lost.load(Ordering::SeqCst), 0, "alive until retired");
    assert_eq!(membership.retired.load(Ordering::SeqCst), 1);
    let snapshot = engine.snapshot().await.unwrap();
    assert!(!snapshot.ready && snapshot.draining);
    let renewals = membership.renewals.load(Ordering::SeqCst);
    assert!(renewals >= 4, "renewed while the drain waited for the feed");
    tokio::time::sleep(Duration::from_secs(10)).await;
    assert_eq!(membership.renewals.load(Ordering::SeqCst), renewals, "no renewal after retire");
}

/// A drain, then a lost registration, both while the feed opens: the drain
/// wins (`run` is `Ok` after a drain), as it does inside the main loop.
#[tokio::test(start_paused = true)]
async fn a_registration_lost_after_a_drain_during_the_feed_open_still_ends_ok() {
    use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
    let mut rig = rig::Rig::new().await;
    let (engine, membership, queue) = slow_open(&mut rig, Duration::from_secs(5), false);
    let runner = engine.clone();
    let run = tokio::spawn(async move { runner.run().await });
    queue.entered.notified().await;
    tokio::time::sleep(Duration::from_millis(1500)).await;
    let drainer = engine.clone();
    let drain = tokio::spawn(async move { drainer.drain(Duration::from_secs(8)).await });
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert!(engine.snapshot().await.unwrap().draining);
    membership.lose.store(true, Ordering::SeqCst);
    tokio::time::sleep(Duration::from_millis(1500)).await;
    assert!(membership.lost.load(Ordering::SeqCst) >= 1, "a renewal found the registration lost during the open");
    assert!(!run.is_finished(), "the feed is still opening");
    let result = run.await.unwrap();
    assert!(result.is_ok(), "a drain takes precedence over a later loss: {result:?}");
    assert!(drain.await.unwrap().is_ok());
    assert!(!engine.snapshot().await.unwrap().ready);
}

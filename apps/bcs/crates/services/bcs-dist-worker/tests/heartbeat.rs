#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "runtime timing assertions"
)]
mod support;
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_dist_worker::{WorkerConfig, WorkerRuntime};
use bcs_service_api::{
    port::dist_runtime::DistRuntimeControlPort,
    port::repo::distributed::{common::*, inbox::ReadLimits, ownership::*},
};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use support::*;
struct SlowMembers {
    store: Arc<bcs_dist_store::coordination::CoordinationStore>,
    renewals: AtomicUsize,
    probes: AtomicUsize,
    fail_renew: AtomicBool,
    pages: AtomicUsize,
}
#[async_trait]
impl MembershipPort for SlowMembers {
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
        self.renewals.fetch_add(1, Ordering::SeqCst);
        if self.fail_renew.swap(false, Ordering::SeqCst) {
            return Err(StoreError::OutcomeUnknown { operation_id: "injected_renew".into() });
        }
        self.store.renew(lease, ttl).await
    }
    async fn set_draining(&self, lease: &MembershipLease) -> Result<Renewal, StoreError> {
        self.store.set_draining(lease).await
    }
    async fn retire(&self, lease: &MembershipLease) -> Result<(), StoreError> {
        self.store.retire(lease).await
    }
    async fn liveness(&self, instance: &Instance) -> Result<Liveness, StoreError> {
        self.probes.fetch_add(1, Ordering::SeqCst);
        self.store.liveness(instance).await
    }
    async fn members(
        &self,
        _role: RuntimeRole,
        _page: PageRequest,
    ) -> Result<Page<MemberRecord>, StoreError> {
        self.pages.fetch_add(1, Ordering::SeqCst);
        tokio::time::sleep(Duration::from_millis(400)).await;
        Ok(Page {
            items: vec![],
            next: Some(PageToken("next".into())),
        })
    }
}
#[tokio::test(start_paused = true)]
async fn successful_slow_scan_does_not_starve_heartbeats() {
    let world = World::new();
    let members = Arc::new(SlowMembers {
        store: world.store.clone(),
        renewals: AtomicUsize::new(0),
        probes: AtomicUsize::new(0),
        fail_renew: AtomicBool::new(false),
        pages: AtomicUsize::new(0),
    });
    let runtime = WorkerRuntime::start(
        "slow".into(),
        "http://slow.example.test:8080".into(),
        WorkerConfig {
            shards: vec![ShardId(42)],
            max_member_pages: 16,
            ..WorkerConfig::default()
        },
        members.clone(),
        world.store.clone(),
        world.store.clone(),
        Arc::new(Inbox(world.data.clone())),
        world.scheduling.clone(),
        world.peers.clone(),
        Arc::new(|_| Ok(initial())),
    )
    .await
    .unwrap();
    let (stop, receiver) = tokio::sync::watch::channel(false);
    let task = {
        let runtime = runtime.clone();
        tokio::spawn(async move { runtime.run(receiver).await })
    };
    tokio::time::sleep(Duration::from_secs(6)).await;
    assert!(members.pages.load(Ordering::SeqCst) >= 4);
    assert!(members.renewals.load(Ordering::SeqCst) >= 5);
    assert!(runtime.snapshot().await.unwrap().ready);
    stop.send(true).unwrap();
    task.await.unwrap().unwrap();
}

#[tokio::test(start_paused = true)]
async fn inbox_polls_reuse_renewal_and_only_a_new_renewal_restores_readiness() {
    let world = World::new();
    let members = Arc::new(SlowMembers {
        store: world.store.clone(),
        renewals: AtomicUsize::new(0),
        probes: AtomicUsize::new(0),
        fail_renew: AtomicBool::new(false),
        pages: AtomicUsize::new(0),
    });
    let runtime = WorkerRuntime::start(
        "a".into(), "http://a.example.test:8080".into(),
        WorkerConfig { shards: vec![ShardId(42)], max_member_pages: 1, ..WorkerConfig::default() },
        members.clone(), world.store.clone(), world.sessions.clone(),
        Arc::new(Inbox(world.data.clone())), world.scheduling.clone(), world.peers.clone(),
        Arc::new(|_| Ok(initial())),
    ).await.unwrap();
    world.peers.workers.lock().unwrap().insert("a".into(), runtime.clone());
    world.claim("a").await;
    warm(std::slice::from_ref(&runtime)).await;
    let limits = ReadLimits {
        max_sessions: std::num::NonZeroU32::MIN,
        max_entries: std::num::NonZeroU32::MIN,
        max_bytes: std::num::NonZeroU32::new(1024).unwrap(),
    };
    let poll = || runtime.read_inputs(ShardId(42), limits.clone(), Duration::ZERO);
    let probes = members.probes.load(Ordering::SeqCst);
    poll().await.unwrap();
    poll().await.unwrap();
    assert_eq!(members.probes.load(Ordering::SeqCst), probes, "no self liveness reads per Inbox poll");

    tokio::time::advance(Duration::from_secs(1)).await;
    members.fail_renew.store(true, Ordering::SeqCst);
    assert_eq!(runtime.heartbeat().await.unwrap_err().code, "membership_unknown");
    // The registration is still visible in the store. That is not a renewal receipt.
    assert!(!runtime.snapshot().await.unwrap().ready);
    assert_eq!(poll().await.unwrap_err().code, "worker_not_ready");
    tokio::time::advance(Duration::from_secs(1)).await;
    runtime.heartbeat().await.unwrap();
    poll().await.unwrap();
    tokio::time::advance(Duration::from_secs(3)).await;
    assert_eq!(poll().await.unwrap_err().code, "worker_not_ready", "local TTL also stops the fast path");
}

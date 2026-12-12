#![allow(clippy::unwrap_used, reason = "controlled recovery fixtures")]
mod support;

use bcs_dist_model::*;
use bcs_dist_worker::WorkerConfig;
use bcs_service_api::port::repo::distributed::session::SessionStorePort;
use std::time::Duration;
use support::*;

#[tokio::test(start_paused = true)]
async fn historical_name_without_checkpoint_does_not_create_one() {
    let w = World::new();
    let r = w.worker("repair").await;
    w.claim("repair").await;
    w.pending(&sid()).await;
    w.data.empty.lock().unwrap().insert(sid());
    warm(&[r.clone()]).await;
    assert!(w.sessions.acquire_calls.lock().unwrap().is_empty());
    assert!(w.store.load(&sid()).await.unwrap().is_none());
    // A first input can arrive after a quiet probe without a wake or a client retry.
    w.data.empty.lock().unwrap().remove(&sid());
    tokio::time::advance(Duration::from_secs(1)).await;
    r.tick().await.unwrap();
    assert_eq!(r.acquired_sessions().unwrap()[0].ownership.sid, sid());
}

#[tokio::test(start_paused = true)]
async fn full_capacity_does_not_pin_page_or_hide_a_resident_missed_wake() {
    let w = World::new();
    let r = w
        .worker_with_config(
            "repair",
            WorkerConfig {
                shards: vec![ShardId(42)],
                max_active_sessions: 1,
                page_size: 1,
                max_acquires_per_tick: 1,
                ..Default::default()
            },
        )
        .await;
    w.claim("repair").await;
    let cold = Sid("s0042.zz".into());
    w.pending(&sid()).await;
    w.pending(&cold).await;
    warm(&[r.clone()]).await;
    let owner = r.acquired_sessions().unwrap()[0].ownership.clone();
    r.recovery_completed(&owner).await.unwrap();
    w.data.probes.lock().unwrap().clear();
    for _ in 0..5 {
        tokio::time::advance(Duration::from_secs(1)).await;
        r.tick().await.unwrap();
    }
    let probes = w.data.probes.lock().unwrap();
    for expected in [sid(), cold] {
        assert!(
            probes.iter().any(|(s, _)| *s == expected),
            "missing repair probe for {expected:?}: {probes:?}"
        );
    }
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
}

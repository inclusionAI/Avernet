#![allow(clippy::unwrap_used, reason = "deterministic recovery fixtures")]
#[path = "../../tests/support/mod.rs"]
mod support;
use super::*;
use std::{
    sync::{Arc, atomic::Ordering},
    time::Duration,
};
use support::{World, sid, warm};
use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
use bcs_service_api::port::repo::distributed::budget::{ScanBudgetPort, ScanClass};
use bcs_dist_store::budget::{ScanBudgetConfig, SharedScanBudget};

impl WorkerRuntime {
    async fn wake_for_test(&self, shard: ShardId, sid: &Sid) -> Result<bool, RuntimeError> {
        let Some(claim) = self.state()?.shards.get(&shard).cloned() else {
            return Ok(false);
        };
        self.acquire_woken(&flight::Hint {
            sid: sid.clone(),
            claim,
            received: Instant::now(),
        })
        .await
    }
}

#[tokio::test(start_paused = true)]
async fn idle_shard_read_count_over_thirty_virtual_minutes() {
    for (seconds, expected) in [(1, 1800), (120, 15)] {
        let world = World::new();
        world.data.sid_wakes.store(true, Ordering::SeqCst);
        world.data.simulate_idle.store(true, Ordering::SeqCst);
        let worker = world.worker_with_config("idle", crate::WorkerConfig {
            shards: vec![ShardId(42)],
            wake_block: Some(Duration::from_secs(seconds)),
            wake_timeout: Some(Duration::from_secs(seconds + 7)),
            ..Default::default()
        }).await;
        warm(std::slice::from_ref(&worker)).await;
        let (_stop, stopped) = tokio::sync::watch::channel(false);
        let listener = tokio::spawn({
            let worker = worker.clone();
            async move { worker.listen_shards(stopped).await }
        });
        // Count requests started in the half-open window, excluding the next boundary.
        for _ in 0..1799 {
            tokio::time::sleep(Duration::from_secs(1)).await;
            worker.heartbeat().await.unwrap();
        }
        tokio::time::sleep(Duration::from_millis(999)).await;
        assert_eq!(world.data.wake_waits.lock().unwrap().len(), expected);
        listener.abort();
        assert!(listener.await.unwrap_err().is_cancelled());
    }
}

#[tokio::test(start_paused = true)]
async fn long_wake_survives_heartbeats_backs_off_and_aborts_on_claim_loss() {
    let world = World::new();
    world.data.sid_wakes.store(true, Ordering::SeqCst);
    let block = Duration::from_secs(120);
    let config = crate::WorkerConfig {
        shards: vec![ShardId(42)],
        wake_block: Some(block),
        wake_timeout: Some(Duration::from_secs(127)),
        ..Default::default()
    };
    let worker = world.worker_with_config("listener", config).await;
    warm(std::slice::from_ref(&worker)).await;
    let (_stop, stopped) = tokio::sync::watch::channel(false);
    let listener = tokio::spawn({
        let worker = worker.clone();
        async move { worker.listen_shards(stopped).await }
    });
    let waits = || world.data.wake_waits.lock().unwrap().clone();
    for _ in 0..120 {
        tokio::time::sleep(Duration::from_secs(1)).await;
        worker.heartbeat().await.unwrap();
    }
    assert_eq!(waits(), [block]);
    world.data.wake_release.notify_one();
    tokio::time::sleep(Duration::from_millis(5)).await;
    assert_eq!(waits(), [block, block]);
    world.data.wake_release.notify_one();
    tokio::time::sleep(Duration::from_millis(90)).await;
    assert_eq!(waits().len(), 2);
    tokio::time::sleep(Duration::from_millis(20)).await;
    assert_eq!(waits().len(), 3);
    let old = worker.state().unwrap().shards.remove(&ShardId(42)).unwrap();
    tokio::time::sleep(worker.config.check_interval * 2).await;
    assert_eq!(world.data.wake_inflight.load(Ordering::SeqCst), 0);
    worker.heartbeat().await.unwrap();
    worker.state().unwrap().shards.insert(old.shard, old);
    tokio::time::sleep(worker.config.check_interval * 2).await;
    assert_eq!(waits().len(), 4);
    assert_eq!(world.data.wake_inflight.load(Ordering::SeqCst), 1);
    listener.abort();
    assert!(listener.await.unwrap_err().is_cancelled());
}

#[tokio::test(start_paused = true)]
async fn cold_wake_acquires_before_the_scan_finishes() {
    let w = World::new();
    let r = w.worker("wake").await;
    warm(std::slice::from_ref(&r)).await;
    w.pending(&sid()).await;
    let _scanning = r.tick_guard.lock().await;
    timeout(
        Duration::from_millis(1),
        r.wake_for_test(ShardId(42), &sid()),
    )
    .await
    .unwrap()
    .unwrap();
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
    assert!(r.state().unwrap().retries.is_empty());
}

#[tokio::test(start_paused = true)]
async fn duplicate_hint_cannot_delay_a_store_retry() {
    let w = World::new();
    let r = w.worker("wake").await;
    warm(std::slice::from_ref(&r)).await;
    w.pending(&sid()).await;
    w.data.unknown_probe.store(true, Ordering::SeqCst);
    assert!(!r.wake_for_test(ShardId(42), &sid()).await.unwrap());
    w.data.unknown_probe.store(false, Ordering::SeqCst);
    let scheduled = r.state().unwrap().retries[&sid()].due;
    tokio::time::advance(Duration::from_millis(100)).await;
    assert!(!r.wake_for_test(ShardId(42), &sid()).await.unwrap());
    r.prioritize(ShardId(42)).unwrap();
    assert_eq!(r.state().unwrap().retries[&sid()].due, scheduled);
    assert_eq!(w.data.probes.lock().unwrap().len(), 1);
    tokio::time::sleep_until(scheduled).await;
    // A pending retry must independently recheck the hint (no page required).
    r.resolve_acquisitions().await.unwrap();
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
}

#[tokio::test(start_paused = true)]
async fn scan_and_wakes_merge_while_another_sid_advances_before_scan_completion() {
    let world = World::new();
    world.data.sid_wakes.store(true, Ordering::SeqCst);
    let worker = world
        .worker_with_config(
            "scan",
            crate::WorkerConfig {
                shards: vec![ShardId(42)],
                request_timeout: Duration::from_millis(1500),
                ..Default::default()
            },
        )
        .await;
    warm(std::slice::from_ref(&worker)).await;
    let original = sid();
    let sibling = Sid("s0042.sibling".into());
    world.pending(&original).await;
    tokio::time::advance(worker.config.check_interval).await;
    *world.data.pause_probe.sid.lock().unwrap() = Some(original.clone());
    let mut scan = Box::pin(worker.tick());
    assert!(futures::poll!(&mut scan).is_pending());
    assert_eq!(world.data.probes.lock().unwrap().len(), 1);
    let mut other_scan = Box::pin(worker.tick());
    assert!(futures::poll!(&mut other_scan).is_pending());
    world.pending(&sibling).await;
    for _ in 0..100 {
        worker
            .enqueue_cold(ShardId(42), original.clone(), Instant::now())
            .unwrap();
        worker
            .enqueue_cold(ShardId(42), sibling.clone(), Instant::now())
            .unwrap();
    }
    assert_eq!(worker.state().unwrap().cold.queue.len(), 1);
    worker.drive_cold_batch().await.unwrap();
    assert_eq!(
        *world.sessions.acquire_calls.lock().unwrap(),
        vec![sibling.clone()]
    );
    assert!(worker.tick_guard.try_lock().is_err());
    tokio::time::advance(Duration::from_secs(1)).await;
    worker.heartbeat().await.unwrap();
    world.data.pause_probe.resume.notify_one();
    scan.await.unwrap();
    other_scan.await.unwrap();
    assert_eq!(
        *world.sessions.acquire_calls.lock().unwrap(),
        vec![sibling, original]
    );
    assert_eq!(worker.state().unwrap().cold.in_progress(), 0);
}

#[tokio::test(start_paused = true)]
async fn wake_after_quiet_read_gets_one_recheck() {
    let world = World::new();
    world.data.sid_wakes.store(true, Ordering::SeqCst);
    let worker = world.worker("recheck").await;
    warm(std::slice::from_ref(&worker)).await;
    let target = sid();
    world.pending(&target).await;
    world.data.empty.lock().unwrap().insert(target.clone());
    *world.data.pause_probe.sid.lock().unwrap() = Some(target.clone());
    let mut probing = Box::pin(worker.wake_for_test(ShardId(42), &target));
    assert!(futures::poll!(&mut probing).is_pending());
    world.data.empty.lock().unwrap().clear();
    for _ in 0..100 {
        worker
            .enqueue_cold(ShardId(42), target.clone(), Instant::now())
            .unwrap();
    }
    world.data.pause_probe.resume.notify_one();
    probing.await.unwrap();
    let signals = worker.take_signals(10).unwrap();
    assert_eq!(signals.len(), 1);
    let (shard, target, received) = signals.into_iter().next().unwrap();
    worker
        .enqueue_cold(shard, target.clone(), received)
        .unwrap();
    worker.drive_cold_batch().await.unwrap();
    assert_eq!(*world.sessions.acquire_calls.lock().unwrap(), vec![target]);
    assert_eq!(world.data.probes.lock().unwrap().len(), 2);
}

#[tokio::test(start_paused = true)]
async fn canceled_acquire_keeps_the_frozen_write_and_yields_its_visit() {
    let world = World::new();
    let worker = world.worker_with_capacity("cancel", 1).await;
    warm(std::slice::from_ref(&worker)).await;
    let target = sid();
    world.pending(&target).await;
    *world.sessions.pause_acquire.sid.lock().unwrap() = Some(target.clone());
    let mut pending = Box::pin(worker.wake_for_test(ShardId(42), &target));
    assert!(futures::poll!(&mut pending).is_pending());
    tokio::time::advance(worker.config.check_interval).await;
    worker.resolve_acquisitions().await.unwrap();
    assert_eq!(world.sessions.acquire_calls.lock().unwrap().len(), 1);
    drop(pending);
    {
        let state = worker.state().unwrap();
        assert_eq!(state.cold.in_progress(), 0);
        assert!(matches!(
            state.acquisitions[&target].stage,
            AcquisitionStage::Acquire {
                uncertain: true,
                ..
            }
        ));
    }
    world
        .sessions
        .spec_unavailable
        .store(true, Ordering::SeqCst);
    worker.resolve_acquisitions().await.unwrap();
    assert_eq!(world.sessions.acquire_calls.lock().unwrap().len(), 2);
    assert_eq!(worker.acquired_sessions().unwrap().len(), 1);
    assert!(worker.state().unwrap().acquisitions.is_empty());
}

#[tokio::test(start_paused = true)]
async fn only_one_contender_can_reserve_the_last_slot_after_spec_reads() {
    let world = World::new();
    let worker = world.worker_with_capacity("capacity", 1).await;
    warm(std::slice::from_ref(&worker)).await;
    let first = sid();
    let last = Sid("s0042.last".into());
    world.pending(&first).await;
    world.pending(&last).await;
    *world.sessions.pause_spec.sid.lock().unwrap() = Some(first.clone());
    let mut slow = Box::pin(worker.wake_for_test(ShardId(42), &first));
    assert!(futures::poll!(&mut slow).is_pending());
    assert!(!worker.wake_for_test(ShardId(42), &last).await.unwrap());
    world.sessions.pause_spec.resume.notify_one();
    assert!(slow.await.unwrap());
    assert_eq!(*world.sessions.acquire_calls.lock().unwrap(), vec![last]);
    assert_eq!(worker.state().unwrap().sessions.len(), 1);
}

#[tokio::test(start_paused = true)]
async fn observe_returning_after_claim_loss_cannot_install() {
    let world = World::new();
    let worker = world.worker("ownership").await;
    warm(std::slice::from_ref(&worker)).await;
    let target = sid();
    world.pending(&target).await;
    *world.scheduling.pause_observe.sid.lock().unwrap() = Some(target.clone());
    let mut pending = Box::pin(worker.wake_for_test(ShardId(42), &target));
    assert!(futures::poll!(&mut pending).is_pending());
    worker.state().unwrap().shards.remove(&ShardId(42));
    world.scheduling.pause_observe.resume.notify_one();
    pending.await.unwrap();
    assert!(worker.acquired_sessions().unwrap().is_empty());
    assert!(worker.state().unwrap().acquisitions.is_empty());
    assert_eq!(world.sessions.released.lock().unwrap().len(), 1);
}

#[tokio::test(start_paused = true)]
async fn drain_waits_for_independent_visit_before_handoff() {
    let world = World::new();
    let source = world.worker("source").await;
    let target = world.worker("target").await;
    world.claim("source").await;
    warm(&[source.clone(), target.clone()]).await;
    let session = sid();
    world.pending(&session).await;
    *world.sessions.pause_acquire.sid.lock().unwrap() = Some(session.clone());
    let mut pending = Box::pin(source.wake_for_test(ShardId(42), &session));
    assert!(futures::poll!(&mut pending).is_pending());
    let mut draining = Box::pin(source.drain(Duration::from_secs(3)));
    assert!(futures::poll!(&mut draining).is_pending());
    assert!(world.peers.requests.lock().unwrap().is_empty());
    let other = Sid("s0042.other".into());
    world.pending(&other).await;
    source.wake_for_test(ShardId(42), &other).await.unwrap();
    assert_eq!(world.data.probes.lock().unwrap().len(), 1);
    world.sessions.pause_acquire.resume.notify_one();
    pending.await.unwrap();
    assert_eq!(draining.await.unwrap(), DrainOutcome::Drained);
    assert_eq!(world.sessions.acquire_calls.lock().unwrap().len(), 1);
    assert!(world.scheduling.observed.lock().unwrap().is_empty());
    assert!(source.acquired_sessions().unwrap().is_empty());
    assert_eq!(
        world
            .store
            .current(ShardId(42))
            .await
            .unwrap()
            .unwrap()
            .claim
            .owner
            .instance,
        *target.instance()
    );
}

#[tokio::test(start_paused = true)]
async fn late_observation_after_retirement_cannot_repopulate_sessions() {
    let world = World::new();
    let worker = world.worker("retire").await;
    warm(std::slice::from_ref(&worker)).await;
    let target = sid();
    world.pending(&target).await;
    *world.scheduling.pause_observe.sid.lock().unwrap() = Some(target.clone());
    let mut pending = Box::pin(worker.wake_for_test(ShardId(42), &target));
    assert!(futures::poll!(&mut pending).is_pending());
    let result = worker
        .quiesce_and_retire(Duration::from_millis(40))
        .await
        .unwrap();
    assert!(matches!(result, DrainOutcome::DeadlineReached { remaining } if remaining > 0));
    world.scheduling.pause_observe.resume.notify_one();
    assert_eq!(pending.await.unwrap_err().code, "session_visit_expired");
    assert!(worker.acquired_sessions().unwrap().is_empty());
    assert_eq!(worker.state().unwrap().cold.in_progress(), 0);
}

#[tokio::test(start_paused = true)]
async fn diagnosis_and_recovery_cannot_release_the_same_reservation_twice() {
    let world = World::new();
    let worker = world.worker("diagnostic").await;
    warm(std::slice::from_ref(&worker)).await;
    let target = sid();
    world.pending(&target).await;
    let spec = worker.sessions.get_spec(&target).await.unwrap().unwrap();
    let claim = worker.state().unwrap().shards[&ShardId(42)].clone();
    worker.state().unwrap().acquisitions.insert(
        target.clone(),
        Acquisition {
            spec: Arc::new(spec),
            spec_load: Duration::ZERO,
            claim: claim.clone(),
            stage: AcquisitionStage::Diagnostic {
                code: "store_invalid".into(),
            },
            started: Instant::now(),
            retry_at: Instant::now(),
        },
    );
    let scan = worker.tick_guard.lock().await;
    let visit = worker
        .begin_visit(&target, &claim, VisitKind::Retry)
        .unwrap()
        .unwrap();
    worker.diagnose_pending(&target, &claim).await.unwrap();
    assert!(world.sessions.release_calls.lock().unwrap().is_empty());
    drop(visit);
    world
        .sessions
        .release_unavailable
        .store(true, Ordering::SeqCst);
    assert_eq!(
        worker
            .diagnose_pending(&target, &claim)
            .await
            .unwrap_err()
            .code,
        "store_not_applied"
    );
    world
        .sessions
        .release_unavailable
        .store(false, Ordering::SeqCst);
    worker.diagnose_pending(&target, &claim).await.unwrap();
    assert_eq!(world.sessions.release_calls.lock().unwrap().len(), 1);
    tokio::time::advance(worker.config.check_interval).await;
    assert_eq!(
        worker
            .diagnose_pending(&target, &claim)
            .await
            .unwrap_err()
            .code,
        "store_invalid"
    );
    drop(scan);
    worker.resolve_acquisitions().await.unwrap();
    assert_eq!(world.sessions.released.lock().unwrap().len(), 1);
    worker.prioritize(claim.shard).unwrap();
    let state = worker.state().unwrap();
    let retry = &state.retries[&target];
    assert_eq!(retry.reason, RetryReason::Diagnostic);
    assert_eq!(retry.due - Instant::now(), Duration::from_secs(30));
}

#[tokio::test(start_paused = true)]
async fn cold_wakes_share_the_discovery_rate_but_not_scan_slots() {
    let world = World::new();
    let worker = world.worker("budget").await;
    warm(std::slice::from_ref(&worker)).await;
    let budget = Arc::new(
        SharedScanBudget::new(ScanBudgetConfig {
            io_slots: 1,
            ..Default::default()
        })
        .unwrap(),
    );
    *worker.scan_budget.lock().unwrap() = Some(budget.clone());
    let scan = worker.begin_session_scan().unwrap().unwrap();
    assert!(worker.begin_session_scan().unwrap().is_none());
    let first = sid();
    let other = Sid("s0042.budget".into());
    world.pending(&first).await;
    world.pending(&other).await;
    *world.data.pause_probe.sid.lock().unwrap() = Some(first.clone());
    let mut slow = Box::pin(worker.wake_for_test(ShardId(42), &first));
    assert!(futures::poll!(&mut slow).is_pending());
    assert_eq!(budget.io_in_use(), Some(1));
    assert_eq!(worker.cold_slots.available_permits(), 15);
    assert!(budget.claim(ScanClass::Discovery, 0, 62).unwrap());
    assert!(!worker.wake_for_test(ShardId(42), &other).await.unwrap());
    assert_eq!(
        worker.state().unwrap().retries[&other].reason,
        RetryReason::Budget
    );
    assert_eq!(world.data.probes.lock().unwrap().len(), 1);
    drop(slow);
    assert_eq!(worker.cold_slots.available_permits(), 16);
    assert_eq!(budget.io_in_use(), Some(1));
    drop(scan);
    assert_eq!(worker.state().unwrap().cold.in_progress(), 0);
    assert!(!worker.wake_for_test(ShardId(42), &first).await.unwrap());
    assert_eq!(budget.io_in_use(), Some(0));
    assert_eq!(world.data.probes.lock().unwrap().len(), 1);
    tokio::time::advance(worker.config.check_interval).await;
    worker.resolve_acquisitions().await.unwrap();
    assert_eq!(worker.acquired_sessions().unwrap().len(), 2);
    assert_eq!(budget.io_in_use(), Some(0));
}

#[tokio::test(start_paused = true)]
async fn sixteen_cold_acquisitions_share_a_runtime_and_refill_one_slot_at_a_time() {
    let world = World::new();
    world.data.sid_wakes.store(true, Ordering::SeqCst);
    let worker = world.worker_with_capacity("burst", 32).await;
    warm(std::slice::from_ref(&worker)).await;
    let budget = Arc::new(
        SharedScanBudget::new(ScanBudgetConfig {
            pool_size: 8,
            io_slots: 2,
            ..Default::default()
        })
        .unwrap(),
    );
    *worker.scan_budget.lock().unwrap() = Some(budget.clone());
    let _scans = [budget.try_io().unwrap(), budget.try_io().unwrap()];
    let (stop, receiver) = tokio::sync::watch::channel(false);
    let pause = &world.sessions.pause_acquire;
    let exercise = async {
        for index in 0..17 {
            let target = Sid(format!("s0042.cold-{index}"));
            world.pending(&target).await;
            *pause.sid.lock().unwrap() = Some(target.clone());
            worker
                .enqueue_cold(ShardId(42), target, Instant::now())
                .unwrap();
            if index < 16 {
                pause.entered.notified().await;
            }
        }
        worker.drive_cold_batch().await.unwrap();
        assert_eq!(worker.state().unwrap().cold.queue.len(), 1);
        assert_eq!(world.sessions.acquire_calls.lock().unwrap().len(), 16);
        assert_eq!(worker.cold_slots.available_permits(), 0);
        pause.resume.notify_one();
        pause.entered.notified().await;
        assert_eq!(worker.acquired_sessions().unwrap().len(), 1);
        assert_eq!(worker.state().unwrap().cold.in_progress(), 16);
        assert!(worker.state().unwrap().retries.is_empty());
        pause.resume.notify_waiters();
        while worker.acquired_sessions().unwrap().len() < 17 {
            tokio::time::sleep(Duration::from_millis(1)).await;
        }
        stop.send(true).unwrap();
    };
    let (result, ()) = timeout(Duration::from_millis(100), async {
        tokio::join!(worker.run_cold_wakes(receiver), exercise)
    })
    .await
    .unwrap();
    result.unwrap();
    assert_eq!(worker.cold_slots.available_permits(), 16);
    assert_eq!(world.data.probes.lock().unwrap().len(), 17);
    assert_eq!(world.sessions.acquire_calls.lock().unwrap().len(), 17);
}

#[tokio::test(start_paused = true)]
async fn queue_overflow_is_bounded_and_discovery_recovers_the_omitted_sid() {
    let world = World::new();
    world.data.sid_wakes.store(true, Ordering::SeqCst);
    let worker = world.worker_with_capacity("overflow", 2).await;
    warm(std::slice::from_ref(&worker)).await;
    for name in ["quiet", "other", "missing"] {
        let target = Sid(format!("s0042.{name}"));
        world.pending(&target).await;
        if name != "missing" {
            world.data.empty.lock().unwrap().insert(target.clone());
        }
        worker
            .enqueue_cold(ShardId(42), target, Instant::now())
            .unwrap();
    }
    assert_eq!(worker.state().unwrap().cold.queue.len(), 2);
    worker.drive_cold_batch().await.unwrap();
    worker.drive_cold_batch().await.unwrap();
    assert!(world.sessions.acquire_calls.lock().unwrap().is_empty());
    tokio::time::advance(worker.config.check_interval).await;
    worker.tick().await.unwrap();
    assert_eq!(
        *world.sessions.acquire_calls.lock().unwrap(),
        vec![Sid("s0042.missing".into())]
    );
}

#[tokio::test(start_paused = true)]
async fn unknown_acquisitions_count_toward_the_full_worker_limit() {
    let world = World::new();
    let worker = world.worker_with_capacity("capacity", 128).await;
    warm(std::slice::from_ref(&worker)).await;
    for index in 0..128 {
        let target = Sid(format!("s0042.load-{index}"));
        world.pending(&target).await;
        if index >= 120 {
            world
                .sessions
                .failed_acquires
                .lock()
                .unwrap()
                .insert(target.clone(), true);
            assert_eq!(
                worker
                    .wake_for_test(ShardId(42), &target)
                    .await
                    .unwrap_err()
                    .code,
                "session_acquire_unknown"
            );
        } else {
            assert!(!worker.wake_for_test(ShardId(42), &target).await.unwrap());
        }
    }
    world.pending(&sid()).await;
    assert!(worker.wake_for_test(ShardId(42), &sid()).await.unwrap());
    let state = worker.state().unwrap();
    assert_eq!((state.sessions.len(), state.acquisitions.len()), (120, 8));
    assert_eq!(world.sessions.acquire_calls.lock().unwrap().len(), 128);
}

#[tokio::test(start_paused = true)]
async fn expired_visit_cannot_clear_its_same_epoch_successor() {
    let world = World::new();
    let worker = world.worker("identity").await;
    warm(std::slice::from_ref(&worker)).await;
    let target = sid();
    let claim = worker.state().unwrap().shards[&ShardId(42)].clone();
    let old = worker
        .begin_visit(&target, &claim, VisitKind::Wake)
        .unwrap()
        .unwrap();
    worker.state().unwrap().cold = Default::default();
    let current = worker
        .begin_visit(&target, &claim, VisitKind::Wake)
        .unwrap()
        .unwrap();
    assert!(old.state().is_err());
    drop(old);
    assert_eq!(current.state().unwrap().cold.in_progress(), 1);
    drop(current);
    assert_eq!(worker.state().unwrap().cold.in_progress(), 0);
}

#[tokio::test(start_paused = true)]
async fn eviction_requires_confirmed_cold_work_in_current_shard() {
    let w = World::new();
    let r = w.worker_with_capacity("wake", 1).await;
    w.pending(&sid()).await;
    warm(std::slice::from_ref(&r)).await;
    let cold = Sid("s0042.zz".into());
    w.pending(&cold).await;
    w.data.empty.lock().unwrap().insert(cold.clone());
    let shard = ShardId(42);
    assert!(!r.wake_for_test(shard, &cold).await.unwrap());
    w.data.empty.lock().unwrap().remove(&cold);
    w.data.unknown_probe.store(true, Ordering::SeqCst);
    assert!(!r.wake_for_test(shard, &cold).await.unwrap());
    assert!(r.state().unwrap().retries.contains_key(&cold));
    w.data.unknown_probe.store(false, Ordering::SeqCst);
    tokio::time::advance(r.config.check_interval).await;
    assert!(!r.wake_for_test(ShardId(7), &cold).await.unwrap());
    assert!(!r.wake_for_test(shard, &sid()).await.unwrap());
    assert!(r.wake_for_test(shard, &cold).await.unwrap());
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
    // Once a slot is free the return value is false, not an eviction request.
    let owner = r.acquired_sessions().unwrap().pop().unwrap().ownership;
    r.recovery_completed(&owner).await.unwrap();
    r.release_session(&owner).await.unwrap();
    let (one, two) = tokio::join!(r.wake_for_test(shard, &cold), r.wake_for_test(shard, &cold));
    assert!(!one.unwrap() && !two.unwrap());
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid(), cold]);
}

#[tokio::test(start_paused = true)]
async fn future_deadline_schedules_one_named_wake_from_the_committed_position() {
    let w = World::new();
    w.data.sid_wakes.store(true, Ordering::SeqCst);
    let r = w.worker("timer").await;
    let claim = w.claim("timer").await;
    warm(std::slice::from_ref(&r)).await;
    let start = Instant::now();
    r.install_recovery_clock(Arc::new(move || {
        TimestampMillis(start.elapsed().as_millis() as i64)
    }))
    .unwrap();
    w.pending(&sid()).await;
    w.data.empty.lock().unwrap().insert(sid());
    let position = InboxPos {
        sid: sid(),
        token: ReplayToken {
            backend: BackendId("fixture".into()),
            generation: LogGeneration("1".into()),
            value: "42".into(),
        },
    };
    let mut checkpoint = Checkpoint::empty();
    checkpoint.consumed = Some(position.clone());
    checkpoint.deadlines.push(Deadline {
        at: TimestampMillis(120),
        id: DeadlineId("deadline".into()),
        kind: DeadlineKind::Task {
            tid: Tid("t".into()),
        },
    });
    let AcquireOutcome::Acquired(seed) = w.store.acquire(&sid(), &claim, checkpoint).await.unwrap()
    else {
        panic!("seed")
    };
    w.store.release_local(&seed.ownership).await.unwrap();
    assert!(!r.wake_for_test(claim.shard, &sid()).await.unwrap());
    assert_eq!(
        *w.data.probes.lock().unwrap(),
        vec![(sid(), Some(position))]
    );
    assert!(w.sessions.acquire_calls.lock().unwrap().is_empty());
    let (stop, rx) = tokio::sync::watch::channel(false);
    let timer = tokio::spawn({
        let r = r.clone();
        async move { r.run_cold_timers(rx).await }
    });
    tokio::task::yield_now().await;
    tokio::time::advance(Duration::from_millis(119)).await;
    assert!(r.take_signals(4).unwrap().is_empty());
    tokio::time::advance(Duration::from_millis(1)).await;
    tokio::task::yield_now().await;
    assert_eq!(r.take_signals(4).unwrap(), vec![(claim.shard, sid(), Instant::now())]);
    assert!(!r.wake_for_test(claim.shard, &sid()).await.unwrap());
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
    assert_eq!(
        w.data.probes.lock().unwrap().len(),
        1,
        "due obligation needs no Inbox probe"
    );
    stop.send(true).unwrap();
    timer.await.unwrap().unwrap();
}

#[tokio::test(start_paused = true)]
async fn settled_consumed_only_head_is_quiet_but_a_different_head_still_owes_ack() {
    use bcs_dist_store::layout::KeyLayout;
    use bcs_store_api::document::DocumentStorePlugin;
    let w = World::new();
    let r = w.worker_with_capacity("repair", 1).await;
    w.pending(&sid()).await;
    warm(std::slice::from_ref(&r)).await;
    let mut envelope = r.acquired_sessions().unwrap().pop().unwrap().envelope;
    let cold = Sid("s0042.other".into());
    w.pending(&cold).await;
    w.data.empty.lock().unwrap().insert(cold.clone());
    let pos = InboxPos {
        sid: cold.clone(),
        token: ReplayToken {
            backend: BackendId("fixture".into()),
            generation: LogGeneration("1".into()),
            value: "42".into(),
        },
    };
    let head = SettledHead {
        source_commit: CommitSeq(1),
        commit_id: CommitId("committed".into()),
        content_digest: Digest("digest".into()),
    };
    envelope.checkpoint.commit_seq = head.source_commit;
    envelope.checkpoint.consumed = Some(pos.clone());
    envelope.checkpoint.outbox = Some(CommittedBatch {
        commit_id: head.commit_id.clone(),
        source_commit: head.source_commit,
        content_digest: head.content_digest.clone(),
        effects: vec![],
        created_at: None,
    });
    let key = KeyLayout::new("test", "runtime")
        .unwrap()
        .ckpt(&cold)
        .unwrap();
    w.model
        .create_document(&key, &serde_json::to_value(envelope).unwrap())
        .await
        .unwrap();
    *w.scheduling.settled.lock().unwrap() = Some(head.clone());
    w.data.probes.lock().unwrap().clear();
    assert!(!r.wake_for_test(ShardId(42), &cold).await.unwrap());
    assert_eq!(
        *w.data.probes.lock().unwrap(),
        vec![(cold.clone(), Some(pos))]
    );
    *w.scheduling.settled.lock().unwrap() = Some(SettledHead {
        commit_id: CommitId("not-this-batch".into()),
        ..head
    });
    assert!(r.wake_for_test(ShardId(42), &cold).await.unwrap());
    assert_eq!(w.data.probes.lock().unwrap().len(), 1);
    assert_eq!(*w.sessions.acquire_calls.lock().unwrap(), vec![sid()]);
}

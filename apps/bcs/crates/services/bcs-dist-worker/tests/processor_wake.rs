#![allow(clippy::unwrap_used, reason = "controlled event scheduling fixtures")]
mod lifecycle_support;
mod processor_support;
mod support;

use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{dispatch::DispatchControlPort, session::TaskPhase};
use lifecycle_support::{Mode, Runner, dispatch_id, session};
use processor_support::Fixture;
use std::{sync::atomic::Ordering, time::Duration};

#[tokio::test(start_paused = true)]
async fn live_wake_dispatches_while_a_scan_and_a_second_tick_are_blocked() {
    let runner = Runner::new(Mode::Wait);
    let fixture = Fixture::new(runner.clone()).await;
    fixture.consumer.event_driven.store(true, Ordering::SeqCst);
    fixture.warm().await;
    let slow = session();
    let blocked = fixture.admit_for(slow.clone(), "scanned").await;
    *fixture.consumer.pause_probe.sid.lock().unwrap() = Some(slow.sid);
    tokio::time::advance(Duration::from_millis(500)).await;
    let mut scan = Box::pin(fixture.runtime.tick());
    assert!(futures::poll!(&mut scan).is_pending());
    assert!(fixture.consumer.pause_probe.sid.lock().unwrap().is_none());
    let mut fast = session();
    fast.sid = Sid("s0001.live".into());
    let live = fixture.admit_for(fast, "wake").await;
    let (stop, receiver) = tokio::sync::watch::channel(false);
    let exercise = async {
        tokio::time::timeout(Duration::from_millis(450), async {
            while fixture
                .dispatch
                .get(&dispatch_id(&live))
                .await
                .unwrap()
                .is_none()
            {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .unwrap();
        assert!(
            fixture
                .dispatch
                .get(&dispatch_id(&blocked))
                .await
                .unwrap()
                .is_none()
        );
        assert_eq!(runner.calls(), 1);
        stop.send(true).unwrap();
    };
    let (result, ()) = tokio::join!(fixture.processor.run(receiver), exercise);
    result.unwrap();
    fixture.consumer.pause_probe.resume.notify_one();
    scan.await.unwrap();
    assert_eq!(fixture.runtime.acquired_sessions().unwrap().len(), 1);
}

#[tokio::test(start_paused = true)]
async fn blocked_cold_probe_does_not_delay_hot_input_or_another_cold_sid() {
    let runner = Runner::new(Mode::Wait);
    let fixture = Fixture::new(runner.clone()).await;
    fixture.consumer.event_driven.store(true, Ordering::SeqCst);
    let first = fixture.admit_for(session(), "resident").await;
    fixture.warm().await;
    for _ in 0..40 {
        fixture.processor.tick().await.unwrap();
    }
    assert!(
        fixture
            .dispatch
            .get(&dispatch_id(&first))
            .await
            .unwrap()
            .is_some()
    );
    let mut slow = session();
    slow.sid = Sid("s0001.slow".into());
    let mut fast = session();
    fast.sid = Sid("s0001.fast".into());
    *fixture.consumer.pause_probe.sid.lock().unwrap() = Some(slow.sid.clone());
    let blocked = fixture.admit_for(slow, "cold-blocked").await;
    let (stop, receiver) = tokio::sync::watch::channel(false);
    let exercise = async {
        tokio::time::timeout(
            Duration::from_secs(2),
            fixture.consumer.pause_probe.entered.notified(),
        )
        .await
        .unwrap();
        let queued = fixture.admit_for(session(), "hot-again").await;
        let sibling = fixture.admit_for(fast, "cold-sibling").await;
        tokio::time::timeout(Duration::from_millis(450), async {
            loop {
                let hot = fixture
                    .checkpoint()
                    .await
                    .tasks
                    .iter()
                    .any(|task| task.tid == queued && task.phase == TaskPhase::Queued);
                if hot
                    && fixture
                        .dispatch
                        .get(&dispatch_id(&sibling))
                        .await
                        .unwrap()
                        .is_some()
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .unwrap();
        assert!(
            fixture
                .dispatch
                .get(&dispatch_id(&blocked))
                .await
                .unwrap()
                .is_none()
        );
        fixture.consumer.pause_probe.resume.notify_one();
        tokio::time::timeout(Duration::from_secs(1), async {
            while fixture
                .dispatch
                .get(&dispatch_id(&blocked))
                .await
                .unwrap()
                .is_none()
            {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .unwrap();
        assert_eq!(runner.calls(), 3);
        stop.send(true).unwrap();
    };
    let (result, ()) = tokio::join!(fixture.processor.run(receiver), exercise);
    result.unwrap();
}

#[tokio::test(start_paused = true)]
async fn delayed_input_wakes_a_resident_session_without_revisiting_its_sibling() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    f.consumer.event_driven.store(true, Ordering::SeqCst);
    let a = session();
    let mut b = a.clone();
    b.sid = Sid("s0001.sibling".into());
    let first = f.admit_for(a.clone(), "first").await;
    let sibling = f.admit_for(b.clone(), "sibling").await;
    f.warm().await;
    let (stop, rx) = tokio::sync::watch::channel(false);
    let work = f.processor.run(rx);
    let exercise = async {
        tokio::time::timeout(Duration::from_secs(15), async {
            loop {
                if f.dispatch
                    .get(&dispatch_id(&first))
                    .await
                    .unwrap()
                    .is_some()
                    && f.dispatch
                        .get(&dispatch_id(&sibling))
                        .await
                        .unwrap()
                        .is_some()
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        // Both SIDs have drained, but are still waiting for an Agent. Advance
        // well past the old 50ms release tick, below reconciliation cadence.
        tokio::time::sleep(Duration::from_millis(100)).await;
        let releases = f.sessions.release_calls.load(Ordering::SeqCst);
        let reads = f.consumer.targeted_reads.lock().unwrap().len();
        tokio::time::sleep(Duration::from_millis(150)).await;
        assert_eq!(f.sessions.release_calls.load(Ordering::SeqCst), releases);
        assert_eq!(f.consumer.targeted_reads.lock().unwrap().len(), reads);
        let second = f.admit_for(a.clone(), "second").await;
        tokio::time::timeout(Duration::from_secs(5), async {
            loop {
                let cp = f.checkpoint().await;
                if cp
                    .tasks
                    .iter()
                    .any(|task| task.tid == second && task.phase == TaskPhase::Queued)
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        assert_eq!(
            runner.calls(),
            2,
            "queued message does not start a third Agent"
        );
        assert!(
            f.dispatch
                .get(&dispatch_id(&second))
                .await
                .unwrap()
                .is_none()
        );
        assert_eq!(f.sessions.release_calls.load(Ordering::SeqCst), releases);
        let after = f.consumer.targeted_reads.lock().unwrap();
        assert!(after[reads..].contains(&a.sid));
        assert!(
            !after[reads..].contains(&b.sid),
            "sibling not targeted by A's wake"
        );
        stop.send(true).unwrap();
    };
    let (result, ()) = tokio::join!(work, exercise);
    result.unwrap();
}

#[tokio::test(start_paused = true)]
async fn committed_coverage_recovers_a_lost_wake_for_a_resident_sid() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    f.consumer.event_driven.store(true, Ordering::SeqCst);
    f.consumer.discard_wakes.store(true, Ordering::SeqCst);
    let first = f.admit_for(session(), "first").await;
    f.warm().await;
    let (stop, rx) = tokio::sync::watch::channel(false);
    let exercise = async {
        tokio::time::timeout(Duration::from_secs(15), async {
            loop {
                if f.dispatch
                    .get(&dispatch_id(&first))
                    .await
                    .unwrap()
                    .is_some()
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        tokio::time::sleep(Duration::from_millis(250)).await;
        let second = f.admit_for(session(), "lost-wake").await;
        tokio::time::timeout(Duration::from_secs(10), async {
            loop {
                if f.checkpoint()
                    .await
                    .tasks
                    .iter()
                    .any(|t| t.tid == second && t.phase == TaskPhase::Queued)
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(25)).await;
            }
        })
        .await
        .unwrap();
        assert_eq!(runner.calls(), 1);
        assert!(
            f.dispatch
                .get(&dispatch_id(&second))
                .await
                .unwrap()
                .is_none()
        );
        assert_eq!(f.sessions.release_calls.load(Ordering::SeqCst), 0);
        stop.send(true).unwrap();
    };
    let (result, ()) = tokio::join!(f.processor.run(rx), exercise);
    result.unwrap();
}

#[tokio::test(start_paused = true)]
async fn capacity_pressure_parks_waiter_and_recovers_its_next_input() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::with_reader_limits(runner.clone(), 8, 1, 16).await;
    f.consumer.event_driven.store(true, Ordering::SeqCst);
    let a = session();
    let mut b = a.clone();
    b.sid = Sid("s0001.pressure".into());
    let first = f.admit_for(a.clone(), "first").await;
    f.warm().await;
    let (stop, rx) = tokio::sync::watch::channel(false);
    let exercise = async {
        tokio::time::timeout(Duration::from_secs(10), async {
            while f
                .dispatch
                .get(&dispatch_id(&first))
                .await
                .unwrap()
                .is_none()
            {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        tokio::time::sleep(Duration::from_millis(250)).await;
        let other = f.admit_for(b, "pressure").await;
        tokio::time::timeout(Duration::from_secs(10), async {
            while f
                .dispatch
                .get(&dispatch_id(&other))
                .await
                .unwrap()
                .is_none()
            {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        assert!(f.sessions.release_calls.load(Ordering::SeqCst) >= 1);
        let queued = f.admit_for(a, "queued-after-eviction").await;
        tokio::time::timeout(Duration::from_secs(10), async {
            loop {
                if f.checkpoint()
                    .await
                    .tasks
                    .iter()
                    .any(|task| task.tid == queued && task.phase == TaskPhase::Queued)
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        assert_eq!(runner.calls(), 2);
        assert!(
            f.dispatch
                .get(&dispatch_id(&queued))
                .await
                .unwrap()
                .is_none()
        );
        stop.send(true).unwrap();
    };
    let (result, ()) = tokio::join!(f.processor.run(rx), exercise);
    result.unwrap();
}

#![allow(clippy::expect_used, reason = "test assertions")]

use super::*;
use crate::{CellOverride, Confirmation, Phase, RoutingPolicy, RoutingState, RoutingUpdate};

fn switch_a_to_b(policy: &RoutingPolicy) -> Result<(RoutingState, RoutingState, RoutingState)> {
    let initial = RoutingState::initial();
    let set = |expected_revision, phase, confirmations| RoutingUpdate {
        expected_revision,
        overrides: BTreeMap::from([(
            "site-a".into(),
            CellOverride {
                from: "site-a".into(),
                to: "site-b".into(),
                phase,
                draining_secs: 0,
            },
        )]),
        confirmations,
        min_gen: BTreeMap::new(),
    };
    let draining = policy.apply(
        &initial,
        &set(0, Phase::Draining, BTreeMap::new()),
        1_000,
        "fixture",
    )?;
    let active = policy.apply(
        &draining,
        &set(
            1,
            Phase::Active,
            BTreeMap::from([("site-a".into(), Confirmation::Planned)]),
        ),
        1_000,
        "fixture",
    )?;
    Ok((initial, draining, active))
}

#[test]
fn only_the_retained_source_grant_can_finish_during_drain() -> Result<()> {
    use super::super::CellGrant;

    let policy = RoutingPolicy::new(["site-a", "site-b"])?;
    let (initial, draining, active) = switch_a_to_b(&policy)?;
    let home = RoutingSnapshot::loaded(
        policy.clone(),
        initial,
        Instant::now(),
        Duration::from_secs(1),
    );
    let grant = home.write_grant("site-a", "site-a").expect("home grant");
    let past = Instant::now() - Duration::from_secs(2);
    let expired = RoutingSnapshot::loaded(
        policy.clone(),
        draining.clone(),
        past,
        Duration::from_secs(1),
    );
    let draining = RoutingSnapshot::loaded(
        policy.clone(),
        draining,
        Instant::now(),
        Duration::from_secs(1),
    );
    assert!(draining.may_finish_write("site-a", &grant));
    assert!(!expired.may_finish_write("site-a", &grant));
    assert_eq!(draining.write_grant("site-a", "site-a"), None);
    assert_eq!(draining.write_grant("site-a", "site-b"), None);
    let stale = CellGrant {
        min_gen: 2,
        ..grant.clone()
    };
    assert!(!draining.may_finish_write("site-a", &stale));
    let active = RoutingSnapshot::loaded(policy, active, Instant::now(), Duration::from_secs(1));
    assert!(!active.may_finish_write("site-a", &grant));
    Ok(())
}

#[tokio::test]
async fn missed_intermediate_transfer_revokes_even_when_the_cell_is_local_again() -> Result<()> {
    let policy = RoutingPolicy::new(["site-a", "site-b"])?;
    let (initial, _, active) = switch_a_to_b(&policy)?;
    let home = policy.apply(
        &active,
        &RoutingUpdate {
            expected_revision: 2,
            overrides: BTreeMap::from([(
                "site-a".into(),
                CellOverride {
                    from: "site-b".into(),
                    to: "site-a".into(),
                    phase: Phase::Active,
                    draining_secs: 0,
                },
            )]),
            confirmations: BTreeMap::from([("site-a".into(), Confirmation::SourceIsolated)]),
            min_gen: BTreeMap::new(),
        },
        1_000,
        "fixture",
    )?;
    let (updates, route) = watch::channel(RoutingSnapshot::loaded(
        policy.clone(),
        initial,
        Instant::now(),
        Duration::from_secs(5),
    ));
    let (shutdown, stop) = watch::channel(false);
    let (events, mut read) = tokio::sync::mpsc::unbounded_channel();
    let worker = tokio::spawn(supervise("site-a", route, stop, move |process| {
        let events = events.clone();
        async move {
            events.send((process.grant().revision, Exit::Run))?;
            events.send((process.grant().revision, process.exiting().await))?;
            Ok(None)
        }
    }));
    let deadline = Duration::from_secs(2);
    assert_eq!(
        tokio::time::timeout(deadline, read.recv()).await?,
        Some((0, Exit::Run))
    );
    updates.send_replace(RoutingSnapshot::loaded(
        policy,
        home,
        Instant::now(),
        Duration::from_secs(5),
    ));
    assert_eq!(
        tokio::time::timeout(deadline, read.recv()).await?,
        Some((0, Exit::Cancel))
    );
    assert_eq!(
        tokio::time::timeout(deadline, read.recv()).await?,
        Some((3, Exit::Run))
    );
    shutdown.send_replace(true);
    worker.await??;
    Ok(())
}

#[tokio::test]
async fn target_opens_only_active_cells_and_cancels_on_expiry() -> Result<()> {
    let policy = RoutingPolicy::new(["site-a", "site-b", "site-c"])?;
    let (_, draining, active) = switch_a_to_b(&policy)?;
    let (routing, route) = watch::channel(RoutingSnapshot::cold(policy.clone()));
    let (_shutdown, stop) = watch::channel(false);
    let (events, mut read) = tokio::sync::mpsc::unbounded_channel();
    let process = tokio::spawn(supervise(
        "site-b",
        route,
        stop,
        move |process: CellProcess| {
            let events = events.clone();
            async move {
                events.send((process.cell().to_owned(), Exit::Run))?;
                let exit = process.exiting().await;
                events.send((process.cell().to_owned(), exit))?;
                Ok(None)
            }
        },
    ));
    assert!(
        tokio::time::timeout(Duration::from_millis(30), read.recv())
            .await
            .is_err()
    );

    routing.send_replace(RoutingSnapshot::loaded(
        policy.clone(),
        draining,
        Instant::now(),
        Duration::from_secs(10),
    ));
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), read.recv()).await?,
        Some(("site-b".into(), Exit::Run))
    );
    assert!(
        tokio::time::timeout(Duration::from_millis(30), read.recv())
            .await
            .is_err()
    );
    routing.send_replace(RoutingSnapshot::loaded(
        policy,
        active,
        Instant::now(),
        Duration::from_millis(300),
    ));
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), read.recv()).await?,
        Some(("site-a".into(), Exit::Run))
    );
    let mut cancelled = BTreeSet::new();
    for _ in 0..2 {
        let (cell, exit) = tokio::time::timeout(Duration::from_secs(2), read.recv())
            .await?
            .expect("running cell should report cancellation");
        assert_eq!(exit, Exit::Cancel);
        cancelled.insert(cell);
    }
    assert_eq!(cancelled, BTreeSet::from(["site-a".into(), "site-b".into()]));
    process.abort();
    Ok(())
}

#[tokio::test]
async fn source_retires_then_cancels_if_its_retirement_grant_ends() -> Result<()> {
    let policy = RoutingPolicy::new(["site-a", "site-b", "site-c"])?;
    let (initial, draining, active) = switch_a_to_b(&policy)?;
    let (updates, route) = watch::channel(RoutingSnapshot::loaded(
        policy.clone(),
        initial,
        Instant::now(),
        Duration::from_secs(2),
    ));
    let (shutdown, stop) = watch::channel(false);
    let (events, mut read) = tokio::sync::mpsc::unbounded_channel();
    let draining_revision = draining.revision;
    let worker = tokio::spawn(supervise("site-a", route, stop, move |process| {
        let events = events.clone();
        async move {
            events.send("started")?;
            let retired = events.clone();
            let source = &process;
            let result = process
                .run(
                    pending(),
                    async { panic!("cross-zone removal must never roll to a peer") },
                    async move {
                        assert_eq!(source.routing_revision(), Some(draining_revision));
                        retired.send("retiring").unwrap();
                        pending().await
                    },
                )
                .await?;
            assert!(result.is_none());
            events.send("cancelled")?;
            Ok(result)
        }
    }));
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), read.recv()).await?,
        Some("started")
    );
    updates.send_replace(RoutingSnapshot::loaded(
        policy.clone(),
        draining,
        Instant::now(),
        Duration::from_secs(2),
    ));
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), read.recv()).await?,
        Some("retiring")
    );
    updates.send_replace(RoutingSnapshot::loaded(
        policy,
        active,
        Instant::now(),
        Duration::from_secs(2),
    ));
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), read.recv()).await?,
        Some("cancelled")
    );
    shutdown.send_replace(true);
    assert_eq!(worker.await??, Some(DrainOutcome::Drained));
    Ok(())
}

#[test]
fn peer_scope_uses_the_exact_cell_and_zone() {
    let scope = PeerScope::new("site-a", "site-b");
    assert!(scope.matches_address("http://10.0.0.1:123/cells/site-a/zones/site-b"));
    assert!(!scope.matches_address("http://10.0.0.1:123/cells/site-b/zones/site-b"));
    assert!(!scope.matches_address("http://10.0.0.1:123/cells/site-a/zones/site-a"));
    assert!(!scope.matches_address("http://10.0.0.1:123"));
    assert_eq!(
        PeerScope::split_path("/cells/site-a/zones/site-b/internal/worker/wake"),
        Some(("site-a", "site-b", "/internal/worker/wake"))
    );
}

#[tokio::test]
async fn pod_shutdown_keeps_processing_until_drain_completes() -> Result<()> {
    use tokio::sync::oneshot;

    let policy = RoutingPolicy::new(["site-a"])?;
    let (_routing, route) = watch::channel(RoutingSnapshot::loaded(
        policy,
        RoutingState::initial(),
        Instant::now(),
        Duration::from_secs(10),
    ));
    let (shutdown, stop) = watch::channel(false);
    let supervisor = supervise("site-a", route, stop, |process| {
        let shutdown = shutdown.clone();
        async move {
            let (drain_started, wait_for_drain) = oneshot::channel();
            let (settled, wait_for_settlement) = oneshot::channel();
            process
                .run(
                    async move {
                        shutdown.send_replace(true);
                        let _ = wait_for_drain.await;
                        let _ = settled.send(());
                        pending().await
                    },
                    async move {
                        let _ = drain_started.send(());
                        wait_for_settlement.await.map_err(|_| RuntimeError {
                            code: "processor_dropped_before_settlement".into(),
                        })?;
                        Ok(DrainOutcome::Drained)
                    },
                    async { panic!("Pod shutdown must roll the owned Cell") },
                )
                .await
        }
    });
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), supervisor).await??,
        Some(DrainOutcome::Drained)
    );
    Ok(())
}

#![allow(clippy::expect_used, clippy::unwrap_used, reason = "test assertions")]

use super::*;
use crate::{CellOverride, Confirmation, Phase, RoutingPolicy, RoutingState, RoutingUpdate};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use std::sync::Mutex as StdMutex;

struct Fake;

#[async_trait]
impl DistGatewayService for Fake {
    async fn submit(&self, _: &GatewayCaller, _: SubmitInput) -> Result<AdmissionReceipt, GatewayError> {
        Err(GatewayError::NotFound)
    }
    async fn get_task(&self, _: &GatewayCaller, _: &SessionTarget, _: &Tid) -> Result<TaskView, GatewayError> {
        Err(GatewayError::NotFound)
    }
    async fn subscribe(&self, _: &GatewayCaller, _: SubscribeTask) -> Result<TaskSubscription, GatewayError> {
        Err(GatewayError::NotFound)
    }
    async fn wait_task(&self, _: &GatewayCaller, _: WaitTask) -> Result<TaskView, GatewayError> {
        Err(GatewayError::NotFound)
    }
    async fn cancel(&self, _: &GatewayCaller, _: CancelTask) -> Result<AdmissionReceipt, GatewayError> {
        Err(GatewayError::NotFound)
    }
}

const SESSION_A: &str = "s0042.cell-a_7f3a9c1234567890";
const TASK_A: &str = "s0042.cell-a_7f3a9c1234567890.a1b2c3d4e5f60708";

fn policy() -> RoutingPolicy {
    RoutingPolicy::new(["cell-a", "cell-b"]).expect("policy")
}

fn loaded(state: &RoutingState) -> RoutingSnapshot {
    RoutingSnapshot::loaded(policy(), state.clone(), Instant::now(), Duration::from_secs(30))
}

fn transfer(
    state: &RoutingState,
    cell: &str,
    from: &str,
    to: &str,
    phase: Phase,
    confirmation: Option<Confirmation>,
) -> RoutingState {
    let update = RoutingUpdate {
        expected_revision: state.revision,
        overrides: BTreeMap::from([(
            cell.to_owned(),
            CellOverride { from: from.into(), to: to.into(), phase, draining_secs: 0 },
        )]),
        confirmations: confirmation.into_iter().map(|value| (cell.to_owned(), value)).collect(),
        min_gen: BTreeMap::new(),
    };
    policy().apply(state, &update, 0, "test").expect("valid transfer")
}

fn origin() -> Url {
    Url::parse("http://127.0.0.1:9").expect("origin")
}

type Builds = Arc<StdMutex<Vec<(String, CellGrant)>>>;

fn dispatcher_with(
    config: CellDispatcherConfig,
    routes: watch::Receiver<RoutingSnapshot>,
) -> (Arc<CellDispatcher>, Builds) {
    let builds = Builds::default();
    let dispatcher = CellDispatcher::spawn(config, routes, {
        let builds = builds.clone();
        move |cell, grant| {
            builds.lock().expect("builds").push((cell, grant));
            async { Ok(Arc::new(Fake) as CellService) }
        }
    })
    .expect("dispatcher");
    (dispatcher, builds)
}

fn dispatcher(zone: &str, routes: watch::Receiver<RoutingSnapshot>) -> (Arc<CellDispatcher>, Builds) {
    let remotes = ["cell-a", "cell-b"]
        .into_iter()
        .filter(|remote| *remote != zone)
        .map(|remote| (remote.to_owned(), origin()))
        .collect();
    dispatcher_with(CellDispatcherConfig::new(zone, zone, remotes), routes)
}

fn cell(name: &str) -> CellHint {
    CellHint::Cell(name.to_owned())
}

async fn local(dispatcher: &CellDispatcher, hint: &CellHint) -> CellLease {
    match dispatcher.resolve(hint, Hop::Client).await {
        Ok(CellDispatch::Local(lease)) => lease,
        Ok(CellDispatch::Remote(remote)) => panic!("expected local, got remote {remote:?}"),
        Err(error) => panic!("expected local, got {error}"),
    }
}

async fn drain_idle(dispatcher: &CellDispatcher, cell: &str) -> bool {
    dispatcher.gate(cell).await.try_write().is_ok()
}

#[tokio::test(start_paused = true)]
async fn writing_signal_lasts_until_lease_drop_and_precedes_stopped() {
    let state = RoutingState::initial();
    let (route, read) = watch::channel(loaded(&state));
    let (tx, mut events) = tokio::sync::mpsc::unbounded_channel();
    let observer = CellObserver::new(move |_, activity| { let _ = tx.send(activity); });
    let dispatcher = CellDispatcher::spawn_observed(
        CellDispatcherConfig::new("cell-a", "cell-a", BTreeMap::new()), read,
        Some(observer), |_, _| async { Ok(Arc::new(Fake) as CellService) },
    ).unwrap();
    let lease = local(&dispatcher, &cell("cell-a")).await;
    let Some(CellActivity::Waiting(id)) = events.recv().await else { panic!("missing wait") };
    assert_eq!(events.recv().await, Some(CellActivity::WaitEnded { id, timeout: false }));
    assert_eq!(events.recv().await, Some(CellActivity::Writing(id)));
    route.send_replace(loaded(&transfer(&state, "cell-a", "cell-a", "cell-b", Phase::Draining, None)));
    assert!(matches!(events.recv().await, Some(CellActivity::Draining { .. })));
    assert!(events.try_recv().is_err());
    drop(lease);
    assert_eq!(events.recv().await, Some(CellActivity::Released(id)));
    assert!(matches!(events.recv().await, Some(CellActivity::Stopped { .. })));
}

#[test]
fn hints_come_from_cell_encoded_ids() {
    assert_eq!(CellHint::from_ids(None, None), Ok(CellHint::Home { trusted: None }));
    assert_eq!(CellHint::from_ids(Some(SESSION_A), None), Ok(cell("cell-a")));
    assert_eq!(
        CellHint::from_ids(Some("s0042.cell-b_7f3a9c1234567890"), Some(TASK_A)),
        Ok(cell("cell-a")),
        "a task id takes precedence over the context id"
    );
    for legacy in ["s0042.7f3a9c1234567890", "not-an-id"] {
        assert_eq!(CellHint::from_ids(Some(legacy), None), Err(InvalidIdentity));
    }
    assert_eq!(CellHint::from_ids(None, Some(SESSION_A)), Err(InvalidIdentity), "a task id needs a nonce");
}

#[tokio::test]
async fn shares_one_service_per_cell_and_grant() {
    let (_route, read) = watch::channel(loaded(&RoutingState::initial()));
    let (dispatcher, builds) = dispatcher("cell-a", read);
    assert!(dispatcher.is_ready());
    let first = local(&dispatcher, &cell("cell-a")).await;
    let second = local(&dispatcher, &cell("cell-a")).await;
    let home = local(&dispatcher, &CellHint::Home { trusted: None }).await;
    assert!(Arc::ptr_eq(first.service(), second.service()));
    assert!(Arc::ptr_eq(first.service(), home.service()));
    assert_eq!(home.cell(), "cell-a");
    assert_eq!(first.grant(), &CellGrant { owner: "cell-a".into(), revision: 0, min_gen: 1 });
    assert_eq!(builds.lock().expect("builds").len(), 1);
}

#[tokio::test]
async fn rebuilds_the_service_when_the_grant_changes() {
    let initial = RoutingState::initial();
    let taken = transfer(&initial, "cell-a", "cell-a", "cell-b", Phase::Active, Some(Confirmation::SourceIsolated));
    let returned = transfer(&taken, "cell-a", "cell-b", "cell-a", Phase::Active, Some(Confirmation::SourceIsolated));
    let (route, read) = watch::channel(loaded(&initial));
    let (dispatcher, builds) = dispatcher("cell-a", read);
    let before = local(&dispatcher, &cell("cell-a")).await;
    route.send_replace(loaded(&returned));
    let after = local(&dispatcher, &cell("cell-a")).await;
    assert!(!Arc::ptr_eq(before.service(), after.service()));
    let builds = builds.lock().expect("builds");
    assert_eq!(builds.len(), 2);
    assert_eq!(builds[1].1, CellGrant { owner: "cell-a".into(), revision: 2, min_gen: 3 });
}

#[tokio::test]
async fn a_lease_holds_the_drain_until_it_is_dropped() {
    let initial = RoutingState::initial();
    let draining = transfer(&initial, "cell-a", "cell-a", "cell-b", Phase::Draining, None);
    let (route, read) = watch::channel(loaded(&initial));
    let (dispatcher, _) = dispatcher("cell-a", read);
    let lease = local(&dispatcher, &cell("cell-a")).await;
    assert!(!drain_idle(&dispatcher, "cell-a").await);

    route.send_replace(loaded(&draining));
    // Admitted work may finish under the old grant while the Cell drains.
    assert_eq!(lease.run(async { 7 }).await.expect("still admitted"), 7);
    assert!(!drain_idle(&dispatcher, "cell-a").await);
    // New requests already go to the destination.
    match dispatcher.resolve(&cell("cell-a"), Hop::Client).await {
        Ok(CellDispatch::Remote(remote)) => assert_eq!(remote.zone, "cell-b"),
        _ => panic!("a draining Cell routes new requests to its destination"),
    }
    drop(lease);
    assert!(drain_idle(&dispatcher, "cell-a").await);
}

#[tokio::test]
async fn activation_elsewhere_revokes_a_running_call() {
    let initial = RoutingState::initial();
    let draining = transfer(&initial, "cell-a", "cell-a", "cell-b", Phase::Draining, None);
    let active = transfer(&draining, "cell-a", "cell-a", "cell-b", Phase::Active, Some(Confirmation::Planned));
    let (route, read) = watch::channel(loaded(&initial));
    let (dispatcher, _) = dispatcher("cell-a", read);
    let lease = local(&dispatcher, &cell("cell-a")).await;
    let (entered, started) = tokio::sync::oneshot::channel();
    let call = tokio::spawn(async move {
        lease
            .run(async move {
                entered.send(()).ok();
                std::future::pending::<()>().await
            })
            .await
    });
    started.await.expect("call started");
    route.send_replace(loaded(&draining));
    tokio::task::yield_now().await;
    assert!(!call.is_finished(), "the call may finish during its own drain");
    route.send_replace(loaded(&active));
    let outcome = tokio::time::timeout(Duration::from_secs(2), call).await.expect("revoked").expect("task");
    assert!(matches!(outcome, Err(CellUnavailable::Revoked)));
    assert!(drain_idle(&dispatcher, "cell-a").await, "a revoked call releases the drain");
}

#[tokio::test]
async fn routes_remote_cells_to_their_zone_once() {
    let (_route, read) = watch::channel(loaded(&RoutingState::initial()));
    let (dispatcher, builds) = dispatcher("cell-b", read.clone());
    match dispatcher.resolve(&cell("cell-a"), Hop::Client).await {
        Ok(CellDispatch::Remote(remote)) => {
            assert_eq!(remote, RemoteCell { cell: "cell-a".into(), zone: "cell-a".into(), origin: origin() });
        }
        _ => panic!("expected a remote Cell"),
    }
    assert!(matches!(
        dispatcher.resolve(&cell("cell-a"), Hop::Peer).await,
        Err(CellUnavailable::PeerLoop)
    ));
    let (isolated, _) = dispatcher_with(CellDispatcherConfig::new("cell-b", "cell-b", BTreeMap::new()), read);
    assert!(matches!(
        isolated.resolve(&cell("cell-a"), Hop::Client).await,
        Err(CellUnavailable::ForwardingDisabled)
    ));
    assert!(builds.lock().expect("builds").is_empty());
}

#[tokio::test]
async fn a_draining_destination_waits_for_activation() {
    let initial = RoutingState::initial();
    let draining = transfer(&initial, "cell-a", "cell-a", "cell-b", Phase::Draining, None);
    let active = transfer(&draining, "cell-a", "cell-a", "cell-b", Phase::Active, Some(Confirmation::Planned));
    let (route, read) = watch::channel(loaded(&draining));
    let (dispatcher, builds) = dispatcher("cell-b", read);
    let waiting = tokio::spawn({
        let dispatcher = dispatcher.clone();
        async move { local(&dispatcher, &cell("cell-a")).await.grant().clone() }
    });
    tokio::time::sleep(Duration::from_millis(30)).await;
    assert!(!waiting.is_finished());
    assert!(builds.lock().expect("builds").is_empty(), "no service before activation");
    route.send_replace(loaded(&active));
    let grant = tokio::time::timeout(Duration::from_secs(2), waiting).await.expect("admitted").expect("task");
    assert_eq!(grant.owner, "cell-b");
    assert_eq!(builds.lock().expect("builds").len(), 1);
}

#[tokio::test]
async fn a_drain_that_outlasts_the_readiness_wait_is_refused() {
    let draining = transfer(&RoutingState::initial(), "cell-a", "cell-a", "cell-b", Phase::Draining, None);
    let (_route, read) = watch::channel(loaded(&draining));
    let mut config = CellDispatcherConfig::new("cell-b", "cell-b", BTreeMap::new());
    config.readiness_wait = Duration::from_millis(20);
    let (dispatcher, _) = dispatcher_with(config, read);
    assert!(matches!(
        dispatcher.resolve(&cell("cell-a"), Hop::Client).await,
        Err(CellUnavailable::Draining)
    ));
}

#[tokio::test]
async fn cold_unknown_and_closed_routing_is_refused() {
    let (route, read) = watch::channel(RoutingSnapshot::cold(policy()));
    let (dispatcher, _) = dispatcher("cell-a", read);
    assert!(!dispatcher.is_ready());
    assert!(matches!(dispatcher.resolve(&cell("cell-a"), Hop::Client).await, Err(CellUnavailable::NotReady)));
    route.send_replace(loaded(&RoutingState::initial()));
    assert!(dispatcher.is_ready());
    assert!(matches!(dispatcher.resolve(&cell("cell-z"), Hop::Client).await, Err(CellUnavailable::Unroutable)));
    drop(route);
    assert!(!dispatcher.is_ready());
    assert!(matches!(dispatcher.resolve(&cell("cell-a"), Hop::Client).await, Err(CellUnavailable::RoutingClosed)));
}

#[tokio::test]
async fn a_failed_build_is_reported_and_retried() {
    let (_route, read) = watch::channel(loaded(&RoutingState::initial()));
    let attempts = Arc::new(StdMutex::new(0));
    let dispatcher = CellDispatcher::spawn(CellDispatcherConfig::new("cell-a", "cell-a", BTreeMap::new()), read, {
        let attempts = attempts.clone();
        move |_, _| {
            let first = {
                let mut attempts = attempts.lock().expect("attempts");
                *attempts += 1;
                *attempts == 1
            };
            async move {
                anyhow::ensure!(!first, "store unavailable");
                Ok(Arc::new(Fake) as CellService)
            }
        }
    })
    .expect("dispatcher");
    assert!(matches!(dispatcher.resolve(&cell("cell-a"), Hop::Client).await, Err(CellUnavailable::Build(_))));
    local(&dispatcher, &cell("cell-a")).await;
    assert_eq!(*attempts.lock().expect("attempts"), 2);
}

#[tokio::test]
async fn a_trusted_home_is_used_only_while_writable_here() {
    let initial = RoutingState::initial();
    let adopted = transfer(&initial, "cell-b", "cell-b", "cell-a", Phase::Active, Some(Confirmation::SourceIsolated));
    let (route, read) = watch::channel(loaded(&initial));
    let (dispatcher, _) = dispatcher("cell-a", read);
    let trusted = CellHint::Home { trusted: Some("cell-b".into()) };
    assert_eq!(local(&dispatcher, &trusted).await.cell(), "cell-a");
    route.send_replace(loaded(&adopted));
    assert_eq!(local(&dispatcher, &trusted).await.cell(), "cell-b");
}

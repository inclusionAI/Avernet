//! Protocol-neutral Cell dispatch for the inbound adapters of a Gateway.
//!
//! # Terms
//!
//! - A **Cell** is one storage keyspace (`bcn:v1:<cell>:<namespace>:...`)
//!   holding the Inboxes, dispatches and task data of a set of sessions. Every
//!   session and task id names its Cell: `s0042.cell-a_7f3a9c1234567890`
//!   belongs to Cell `cell-a`.
//! - A **zone** is one deployment location with its own Gateways, Workers and
//!   Connectors. Zone names and Cell names come from the same list
//!   ([`RoutingPolicy`](crate::RoutingPolicy)): zone `cell-a` is the home of
//!   Cell `cell-a`, but a Cell can be moved to another zone.
//! - The **routing snapshot** ([`RoutingSnapshot`]) is this process's
//!   short-lived copy of the routing state: which zone a Cell's requests go
//!   to, and which zone may write it.
//! - A **grant** ([`CellGrant`]) identifies one ownership period of one Cell:
//!   the zone that may write it and the routing revision that handed it over.
//!   It changes only when the Cell is activated in a zone, so two periods of
//!   the same owner (before and after a round trip) have different grants.
//!
//! # What the dispatcher does
//!
//! One [`CellDispatcher`] per Gateway process. Every inbound adapter (HTTP,
//! gRPC, ...) turns a request into a [`CellHint`] and calls
//! [`CellDispatcher::resolve`], so all adapters share:
//!
//! - **one Cell service per `(Cell, grant)`**, built by the deployment's
//!   factory only once this zone may write the Cell, and replaced when the
//!   grant changes, so a Cell that comes back never reuses the service of a
//!   previous ownership period;
//! - **one drain lock per Cell**, a read/write lock: every local request holds
//!   it shared, and when the Cell starts draining away from this zone a
//!   watcher takes it exclusively, then logs "Gateway Cell stopped writes".
//!   That log line tells the operator every write admitted here has finished.
//!
//! [`CellDispatcher::resolve`] answers with one of:
//!
//! - [`CellDispatch::Local`]: a [`CellLease`] holding the Cell's service and a
//!   shared hold on its drain lock. Hold the lease while the call can write and
//!   run the call through [`CellLease::run`], which ends it when the grant is
//!   revoked. For a streaming call, drop the lease once the write and the
//!   subscription have been made: delivering events only reads.
//! - [`CellDispatch::Remote`]: the zone that owns the Cell and its Gateway
//!   origin. The adapter forwards there over one authenticated peer hop.
//! - [`CellUnavailable`]: the request cannot be served now; adapters answer
//!   "retry later" (HTTP 503).

use crate::{CellActivity, CellObserver};
mod identity;
#[cfg(test)]
mod tests;

use std::{
    collections::BTreeMap,
    fmt,
    future::Future,
    sync::{Arc, Weak},
    time::Duration,
};

use anyhow::{Result, ensure};
use bcs_service_api::application::dist_gateway::DistGatewayService;
use futures::future::BoxFuture;
use tokio::{
    sync::{Mutex, OnceCell, OwnedRwLockReadGuard, RwLock, watch},
    time::{Instant, sleep_until, timeout_at},
};
use url::Url;

use crate::{CellGrant, RoutingSnapshot};

pub use identity::{InvalidIdentity, cell_of_identity};

/// The application service that serves one Cell under one grant. The
/// deployment's factory builds it with stores that write the Cell's keyspace
/// under that grant's write generation.
pub type CellService = Arc<dyn DistGatewayService>;

/// The deployment's factory: builds the service of a Cell (first argument) for
/// one exact grant.
type BuildCell = dyn Fn(String, CellGrant) -> BoxFuture<'static, Result<CellService>> + Send + Sync;

const DEFAULT_READINESS_WAIT: Duration = Duration::from_secs(8);

/// Deployment inputs of a Cell dispatcher.
///
/// Example, a Gateway in zone `cell-a` of a two-zone deployment:
///
/// ```text
/// local_zone:     "cell-a"
/// home_cell:      "cell-a"
/// remote_origins: { "cell-b": https://gw-b.example }
/// readiness_wait: 8 s
/// ```
#[derive(Debug, Clone)]
pub struct CellDispatcherConfig {
    /// The zone this Gateway process runs in, e.g. `cell-a`. Every routing
    /// decision compares the zone the snapshot names for a Cell with this
    /// value: equal means "serve here", different means "forward". It must be
    /// one of the routing policy's zones.
    pub local_zone: String,
    /// The Cell given to a new session, i.e. a request that names no session
    /// or task. Usually the same name as `local_zone`, but configured
    /// separately: the zone says where this process runs, the home Cell says
    /// where its new sessions live. If the home Cell is currently owned by
    /// another zone, new sessions are forwarded there.
    pub home_cell: String,
    /// Gateway origin of each remote zone, keyed by zone name. A request for a
    /// Cell owned by a zone missing here fails with
    /// [`CellUnavailable::ForwardingDisabled`]. Each value must be a bare
    /// `http`/`https` origin (no user, password, path, query or fragment): the
    /// path and query come from the forwarded request.
    pub remote_origins: BTreeMap<String, Url>,
    /// Longest a local request waits for write permission and the drain lock.
    /// While a Cell moves to this zone, requests are held here until the
    /// operator activates it; after this long they fail with
    /// [`CellUnavailable::Draining`]. Default 8 s.
    pub readiness_wait: Duration,
}

impl CellDispatcherConfig {
    /// A config with the default readiness wait.
    pub fn new(
        local_zone: impl Into<String>,
        home_cell: impl Into<String>,
        remote_origins: BTreeMap<String, Url>,
    ) -> Self {
        Self {
            local_zone: local_zone.into(),
            home_cell: home_cell.into(),
            remote_origins,
            readiness_wait: DEFAULT_READINESS_WAIT,
        }
    }
}

/// Checks that every value of `remote_origins` is a bare HTTP(S) origin such as
/// `https://gw-b.example`. All paths and query strings come from the forwarded
/// request, not the map.
pub fn validate_forward_origins(origins: &BTreeMap<String, Url>) -> Result<()> {
    for origin in origins.values() {
        ensure!(
            matches!(origin.scheme(), "http" | "https")
                && origin.has_host()
                && origin.username().is_empty()
                && origin.password().is_none()
                && origin.path() == "/"
                && origin.query().is_none()
                && origin.fragment().is_none(),
            "Cell Gateway destination must be an HTTP origin"
        );
    }
    Ok(())
}

/// What a request says about its Cell. Built by the inbound adapter, usually
/// with [`CellHint::from_ids`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CellHint {
    /// The request names no session or task: it starts a new session, which
    /// needs a Cell to live in.
    ///
    /// `trusted` is a Cell suggested by a trusted ingress, for deployments
    /// where one Gateway zone writes several Cells and the ingress (for
    /// example a load balancer that knows the tenant) picks among them.
    ///
    /// - `None`: the usual case. Adapters build it from [`CellHint::from_ids`]
    ///   and leave it `None`; the new session goes to the configured
    ///   [`home_cell`](CellDispatcherConfig::home_cell).
    /// - `Some(cell)`: set by an adapter only after it has authenticated the
    ///   ingress (the HTTP adapter asks the deployment's `HomeCellResolver`,
    ///   which also strips the headers so a client cannot forge them). The
    ///   suggestion is used only while this zone can write `cell`; otherwise
    ///   it is ignored and `home_cell` is used. So a trusted ingress can pick
    ///   among this zone's writable Cells, but can never cause a write in a
    ///   Cell owned by another zone.
    Home { trusted: Option<String> },
    /// The Cell named by the request's session or task id, e.g. `cell-a` for
    /// task `s0042.cell-a_7f3a9c1234567890.n1`.
    Cell(String),
}

impl CellHint {
    /// The hint of an A2A request from its context (session) and task ids.
    ///
    /// - A task id takes precedence over a context id.
    /// - Neither means a new session: `Home { trusted: None }`.
    /// - An id that does not name a valid Cell (a legacy id without a Cell
    ///   prefix, for example) is [`InvalidIdentity`], answered as HTTP 400.
    pub fn from_ids(context_id: Option<&str>, task_id: Option<&str>) -> Result<Self, InvalidIdentity> {
        let (identity, task) = match (task_id, context_id) {
            (Some(task), _) => (task, true),
            (None, Some(context)) => (context, false),
            (None, None) => return Ok(Self::Home { trusted: None }),
        };
        cell_of_identity(identity, task).map(Self::Cell).ok_or(InvalidIdentity)
    }
}

/// How a request reached this Gateway.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hop {
    /// Directly from a client or ingress.
    Client,
    /// Over an authenticated hop from another zone's Gateway. It is never
    /// forwarded again.
    Peer,
}

/// Where a request is served.
pub enum CellDispatch {
    /// This zone owns the Cell: call the lease's service here.
    Local(CellLease),
    /// Another zone owns the Cell: forward the request there once.
    Remote(RemoteCell),
}

/// A Cell owned by another zone, and that zone's Gateway origin.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RemoteCell {
    /// The Cell the request is for, e.g. `cell-a`.
    pub cell: String,
    /// The zone the routing snapshot sends the Cell's requests to, e.g.
    /// `cell-b`.
    pub zone: String,
    /// That zone's Gateway origin, from
    /// [`remote_origins`](CellDispatcherConfig::remote_origins).
    pub origin: Url,
}

/// Admission to write one locally owned Cell under one grant.
///
/// While a lease lives it holds the Cell's drain lock shared, so the drain
/// watcher (and its "stopped writes" log) waits until every lease is dropped.
/// Drop it as soon as the call can no longer write.
pub struct CellLease {
    /// The Cell's service, built for exactly `grant`.
    service: CellService,
    /// The Cell the request was admitted to.
    cell: String,
    /// The grant the request was admitted under.
    grant: CellGrant,
    /// The routing snapshot channel, used to notice revocation.
    routes: watch::Receiver<RoutingSnapshot>,
    /// Shared hold on the Cell's drain lock, released on drop.
    _activity: Option<crate::activity::Guard>,
    _admitted: OwnedRwLockReadGuard<()>,
}

impl CellLease {
    /// The service to call. It writes under [`CellLease::grant`].
    pub fn service(&self) -> &CellService {
        &self.service
    }

    /// The Cell the request was admitted to.
    pub fn cell(&self) -> &str {
        &self.cell
    }

    /// The grant the request was admitted under.
    pub fn grant(&self) -> &CellGrant {
        &self.grant
    }

    /// Completes once the routing snapshot no longer lets work admitted under
    /// this grant finish: another zone was activated, or the snapshot expired.
    pub fn revoked(&self) -> impl Future<Output = ()> + Send + 'static {
        revoked(self.routes.clone(), self.cell.clone(), self.grant.clone())
    }

    /// Runs `call` unless the grant is revoked first; then `call` is dropped.
    pub async fn run<F: Future>(&self, call: F) -> Result<F::Output, CellUnavailable> {
        tokio::select! {
            biased;
            () = self.revoked() => Err(CellUnavailable::Revoked),
            output = call => Ok(output),
        }
    }
}

/// Why a request cannot be served now. Every case is retryable: adapters
/// answer "retry later" (HTTP 503), and a client that retries reaches the
/// Cell once routing has settled.
#[derive(Debug)]
#[non_exhaustive]
pub enum CellUnavailable {
    /// The routing snapshot source has stopped.
    RoutingClosed,
    /// The routing snapshot is cold or expired.
    NotReady,
    /// The snapshot does not route this Cell.
    Unroutable,
    /// The Cell is owned remotely and no origin is configured for its zone.
    ForwardingDisabled,
    /// The Cell is owned remotely and the request already came from a peer.
    PeerLoop,
    /// The Cell did not become writable here, or its drain lock was not
    /// available, before the readiness wait ended.
    Draining,
    /// Ownership moved to another zone while the request waited.
    Moved,
    /// The grant was revoked before or while the request ran.
    Revoked,
    /// The Cell's service could not be built.
    Build(anyhow::Error),
}

impl fmt::Display for CellUnavailable {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::RoutingClosed => f.write_str("Cell routing stopped"),
            Self::NotReady => f.write_str("Cell routing snapshot is not fresh"),
            Self::Unroutable => f.write_str("Cell is not routed"),
            Self::ForwardingDisabled => f.write_str("no Gateway origin for the owning zone"),
            Self::PeerLoop => f.write_str("forwarded request is owned by another zone"),
            Self::Draining => f.write_str("Cell is not writable here yet"),
            Self::Moved => f.write_str("Cell ownership moved"),
            Self::Revoked => f.write_str("Cell write grant revoked"),
            Self::Build(error) => write!(f, "Cell service unavailable: {error}"),
        }
    }
}

impl std::error::Error for CellUnavailable {}

/// The cached service of one Cell for one grant.
struct Bundle {
    /// The grant the service was (or is being) built for.
    grant: CellGrant,
    /// Built at most once, by the first request that needs it. Concurrent
    /// requests wait for that one build; a failed build is retried by the next
    /// request.
    service: OnceCell<CellService>,
}

/// Cell routing shared by every inbound adapter of a Gateway process.
pub struct CellDispatcher {
    /// [`CellDispatcherConfig::local_zone`].
    zone: String,
    /// [`CellDispatcherConfig::home_cell`].
    home_cell: String,
    /// [`CellDispatcherConfig::remote_origins`], keyed by zone name.
    remotes: BTreeMap<String, Url>,
    /// [`CellDispatcherConfig::readiness_wait`].
    readiness_wait: Duration,
    /// The process's routing snapshots.
    routes: watch::Receiver<RoutingSnapshot>,
    /// The deployment's factory for Cell services.
    build: Box<BuildCell>,
    /// Service cache, keyed by Cell name (`"cell-a"`): the service built for
    /// the Cell's current grant in this zone. An entry is replaced when a
    /// request arrives under a different grant, and removed by the observer
    /// once this zone may no longer start writes under that grant (the Cell
    /// started draining away, or was activated elsewhere), so a Cell that comes back
    /// after a move gets a freshly built service. Leases already handed out
    /// keep their own `Arc` and are not affected.
    bundles: Mutex<BTreeMap<String, Arc<Bundle>>>,
    /// Drain locks, keyed by Cell name (`"cell-a"`). Each local request holds
    /// its Cell's lock shared for the life of its [`CellLease`]; the drain
    /// watcher takes it exclusively to learn that every admitted request has
    /// finished. Created on first use and kept: one per Cell, never per grant,
    /// so a watcher also waits for requests admitted under an older grant.
    in_flight: Mutex<BTreeMap<String, Arc<RwLock<()>>>>,
    observer: Option<CellObserver>,
}

impl CellDispatcher {
    /// Creates the dispatcher and starts its observer task on the current
    /// Tokio runtime.
    ///
    /// - `routes`: the process's routing snapshots, from
    ///   [`subscribe`](crate::subscribe).
    /// - `build(cell, grant)`: the deployment's factory. It is called only once
    ///   this zone may write `cell`, at most once per `(cell, grant)` that
    ///   succeeds, and receives the exact grant, so a reopened Cell never
    ///   reuses a previous writer.
    ///
    /// Fails if a remote origin is not a bare HTTP(S) origin. The observer
    /// stops once the dispatcher is dropped or `routes` closes.
    pub fn spawn<F, Fut>(
        config: CellDispatcherConfig,
        routes: watch::Receiver<RoutingSnapshot>,
        build: F,
    ) -> Result<Arc<Self>>
    where
        F: Fn(String, CellGrant) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<CellService>> + Send + 'static,
    {
        Self::spawn_observed(config, routes, None, build)
    }

    /// Install signals before the first routing view can be applied.
    pub fn spawn_observed<F, Fut>(
        config: CellDispatcherConfig,
        routes: watch::Receiver<RoutingSnapshot>,
        observer: Option<CellObserver>,
        build: F,
    ) -> Result<Arc<Self>>
    where
        F: Fn(String, CellGrant) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<CellService>> + Send + 'static,
    {
        validate_forward_origins(&config.remote_origins)?;
        let dispatcher = Arc::new(Self {
            zone: config.local_zone,
            home_cell: config.home_cell,
            remotes: config.remote_origins,
            readiness_wait: config.readiness_wait,
            routes: routes.clone(),
            build: Box::new(move |cell, grant| Box::pin(build(cell, grant))),
            bundles: Mutex::default(),
            in_flight: Mutex::default(),
            observer,
        });
        tokio::spawn(Self::observe(Arc::downgrade(&dispatcher), routes));
        Ok(dispatcher)
    }

    /// [`CellDispatcherConfig::local_zone`].
    pub fn local_zone(&self) -> &str {
        &self.zone
    }

    /// [`CellDispatcherConfig::home_cell`].
    pub fn home_cell(&self) -> &str {
        &self.home_cell
    }

    /// [`CellDispatcherConfig::remote_origins`], keyed by zone name.
    pub fn remote_origins(&self) -> &BTreeMap<String, Url> {
        &self.remotes
    }

    /// `true` while the routing snapshot is fresh: the readiness signal of
    /// every inbound adapter.
    pub fn is_ready(&self) -> bool {
        self.routes.has_changed().is_ok() && self.routes.borrow().fresh()
    }

    /// Decides where a request is served.
    ///
    /// 1. Pick the Cell: the hint's Cell, or the home Cell for a new session.
    /// 2. Ask the snapshot which zone the Cell's requests go to. None: the
    ///    snapshot is stale ([`CellUnavailable::NotReady`]) or the Cell is
    ///    unknown ([`CellUnavailable::Unroutable`]).
    /// 3. Another zone: [`CellDispatch::Remote`], unless the request already
    ///    came over a peer hop ([`CellUnavailable::PeerLoop`], so two zones
    ///    with disagreeing snapshots cannot bounce it) or that zone has no
    ///    origin ([`CellUnavailable::ForwardingDisabled`]).
    /// 4. This zone: wait, up to the readiness wait, until this zone may write
    ///    the Cell. That wait is what holds requests while a Cell is moving
    ///    here and still draining from its previous zone.
    /// 5. Take the drain lock shared, read this zone's grant, and get or build
    ///    the service for exactly that grant.
    /// 6. Return a [`CellLease`] if the grant is still current.
    pub async fn resolve(&self, hint: &CellHint, hop: Hop) -> Result<CellDispatch, CellUnavailable> {
        let local = self.zone.as_str();
        let view = self.routes.borrow().clone();
        let cell = match hint {
            CellHint::Home { trusted } => self.home_of(&view, trusted.as_deref()),
            CellHint::Cell(cell) => cell.as_str(),
        };
        if self.routes.has_changed().is_err() {
            return Err(CellUnavailable::RoutingClosed);
        }
        let Some(target) = view.target(cell) else {
            return Err(if view.fresh() { CellUnavailable::Unroutable } else { CellUnavailable::NotReady });
        };
        if target != local {
            if hop == Hop::Peer {
                return Err(CellUnavailable::PeerLoop);
            }
            let origin = self.remotes.get(target).ok_or(CellUnavailable::ForwardingDisabled)?;
            return Ok(CellDispatch::Remote(RemoteCell {
                cell: cell.to_owned(),
                zone: target.to_owned(),
                origin: origin.clone(),
            }));
        }
        let mut changes = self.routes.clone();
        let deadline = Instant::now() + self.readiness_wait;
        let mut activity = self.observer.as_ref().map(|o| o.waiting(cell));
        // Keep only the outcome: the snapshot guard must not live across an await.
        let waited = timeout_at(
            deadline,
            changes.wait_for(|view| view.can_write(cell, local) || view.target(cell) != Some(local)),
        )
        .await
        .map(|view| view.map(|view| (view.can_write(cell, local), view.fresh())));
        match waited {
            Err(_) => {
                if let Some(guard) = &mut activity { guard.timeout = true; }
                return Err(if self.routes.borrow().fresh() {
                    CellUnavailable::Draining
                } else {
                    CellUnavailable::NotReady
                });
            }
            Ok(Err(_)) => return Err(CellUnavailable::RoutingClosed),
            Ok(Ok((false, fresh))) => {
                return Err(if fresh { CellUnavailable::Moved } else { CellUnavailable::NotReady });
            }
            Ok(Ok((true, _))) => {}
        }
        let gate = self.gate(cell).await;
        let admitted = timeout_at(deadline, gate.read_owned())
            .await
            .map_err(|_| {
                if let Some(guard) = &mut activity { guard.timeout = true; }
                CellUnavailable::Draining
            })?;
        if let Some(guard) = &mut activity { guard.acquired(); }
        let grant = self
            .routes
            .borrow()
            .write_grant(cell, local)
            .ok_or(CellUnavailable::Revoked)?;
        let service = tokio::select! {
            biased;
            () = revoked(self.routes.clone(), cell.to_owned(), grant.clone()) => {
                return Err(CellUnavailable::Revoked);
            }
            built = timeout_at(deadline, self.bundle(cell, &grant)) => match built {
                Ok(Ok(service)) => service,
                Ok(Err(error)) => {
                    tracing::warn!(%error, %cell, "Cell Gateway bundle unavailable");
                    return Err(CellUnavailable::Build(error));
                }
                Err(_) => {
                    tracing::warn!(%cell, "Cell Gateway bundle timed out");
                    return Err(CellUnavailable::Build(anyhow::anyhow!("timed out")));
                }
            },
        };
        if !self.routes.borrow().may_finish_write(cell, &grant) {
            return Err(CellUnavailable::Revoked);
        }
        Ok(CellDispatch::Local(CellLease {
            service,
            cell: cell.to_owned(),
            grant,
            routes: self.routes.clone(),
            _activity: activity,
            _admitted: admitted,
        }))
    }

    /// The drain lock of `cell`, created on first use.
    async fn gate(&self, cell: &str) -> Arc<RwLock<()>> {
        self.in_flight
            .lock()
            .await
            .entry(cell.to_owned())
            .or_default()
            .clone()
    }

    /// The service of `cell` for exactly `grant`: cached, or built now. A
    /// cached service of another grant is replaced, never reused.
    async fn bundle(&self, cell: &str, grant: &CellGrant) -> Result<CellService> {
        let bundle = {
            let mut cache = self.bundles.lock().await;
            let bundle = cache.entry(cell.to_owned()).or_insert_with(|| {
                Arc::new(Bundle {
                    grant: grant.clone(),
                    service: OnceCell::new(),
                })
            });
            if bundle.grant != *grant {
                *bundle = Arc::new(Bundle {
                    grant: grant.clone(),
                    service: OnceCell::new(),
                });
            }
            bundle.clone()
        };
        bundle
            .service
            .get_or_try_init(|| (self.build)(cell.to_owned(), grant.clone()))
            .await
            .cloned()
    }

    /// The Cell of a new session: the trusted suggestion if this zone can
    /// write it, else the configured home Cell.
    fn home_of<'a>(&'a self, view: &RoutingSnapshot, trusted: Option<&'a str>) -> &'a str {
        // A trusted origin may select one of several locally writable Cells.
        // It cannot cause a write in a Cell owned by another zone.
        trusted
            .filter(|cell| view.can_write(cell, &self.zone))
            .unwrap_or(self.home_cell.as_str())
    }

    /// The background task started by [`CellDispatcher::spawn`]. On every
    /// snapshot change it:
    ///
    /// - drops cached services whose grant this zone no longer holds (leases
    ///   already handed out keep theirs and may finish);
    /// - on each new revision, logs the Cells this zone may write and, for
    ///   every Cell draining away from this zone, spawns a watcher that takes
    ///   the drain lock exclusively, i.e. waits for every admitted request to
    ///   drop its lease, then logs "Gateway Cell stopped writes" if that
    ///   revision is still current.
    async fn observe(dispatcher: Weak<Self>, mut changes: watch::Receiver<RoutingSnapshot>) {
        let mut seen = None;
        loop {
            {
                let Some(dispatcher) = dispatcher.upgrade() else { return };
                let view = changes.borrow_and_update().clone();
                let revision = view.revision().filter(|_| view.fresh());
                dispatcher.bundles.lock().await.retain(|cell, bundle| {
                    view.write_grant(cell, &dispatcher.zone).as_ref() == Some(&bundle.grant)
                });
                if revision != seen {
                    seen = revision;
                    let local = view.writable_cells(&dispatcher.zone);
                    tracing::info!(?revision, zone = %dispatcher.zone, ?local, "Gateway Cell view applied");
                    for cell in view.draining_cells(&dispatcher.zone) {
                        let observer = dispatcher.observer.clone();
                        if let Some(o) = &observer { o.emit(&cell, CellActivity::Draining { revision }); }
                        let gate = dispatcher.gate(&cell).await;
                        let routes = changes.clone();
                        let zone = dispatcher.zone.clone();
                        tokio::spawn(async move {
                            let _idle = gate.write().await;
                            let view = routes.borrow();
                            if view.revision() == revision
                                && view.draining_cells(&zone).contains(&cell)
                            {
                                tracing::info!(?revision, zone = %zone, %cell, "Gateway Cell stopped writes");
                                if let Some(o) = &observer { o.emit(&cell, CellActivity::Stopped { revision }); }
                            } else if let Some(o) = &observer {
                                o.emit(&cell, CellActivity::Revoked { revision });
                            }
                        });
                    }
                }
            }
            if changes.changed().await.is_err() {
                return;
            }
        }
    }
}

/// Completes once the snapshot no longer lets work admitted under `grant`
/// finish in `cell`: another zone was activated, the snapshot expired, or the
/// routing channel closed. Wakes on every snapshot change and at each
/// snapshot's expiry time.
async fn revoked(mut changes: watch::Receiver<RoutingSnapshot>, cell: String, grant: CellGrant) {
    loop {
        let deadline = {
            let view = changes.borrow_and_update();
            if !view.may_finish_write(&cell, &grant) {
                return;
            }
            view.expires_at()
        };
        let Some(deadline) = deadline else { return };
        tokio::select! {
            _ = sleep_until(deadline) => {}
            result = changes.changed() => if result.is_err() { return },
        }
    }
}

//! Protocol-neutral Cell dispatch for the inbound adapters of a Gateway.
//!
//! One [`CellDispatcher`] per Gateway process observes the routing snapshot,
//! keeps one [`DistGatewayService`] per `(Cell, grant)` and a drain lock per
//! Cell. Every inbound adapter (HTTP, RPC, ...) resolves a request through it,
//! so all of them share the same services and the same drain:
//!
//! - [`CellDispatch::Local`]: a [`CellLease`] holding the Cell's service and a
//!   read guard on its drain lock. Hold the lease while the call can write and
//!   run the call through [`CellLease::run`], which ends it when the grant is
//!   revoked. For a streaming call, drop the lease once the write and the
//!   subscription have been made: delivering events only reads.
//! - [`CellDispatch::Remote`]: the zone that owns the Cell and its Gateway
//!   origin. The adapter forwards there over one authenticated peer hop.
//!
//! While a Cell drains away from this zone, its drain watcher waits for every
//! lease of that Cell to be dropped before logging that the Cell stopped writes.
//! The factory is called only once this Gateway may write the Cell.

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

/// The application service that serves one Cell under one grant.
pub type CellService = Arc<dyn DistGatewayService>;

type BuildCell = dyn Fn(String, CellGrant) -> BoxFuture<'static, Result<CellService>> + Send + Sync;

const DEFAULT_READINESS_WAIT: Duration = Duration::from_secs(8);

/// Deployment inputs of a Cell dispatcher. The default home cell and the
/// local hosting zone are separate identities.
#[derive(Debug, Clone)]
pub struct CellDispatcherConfig {
    pub local_zone: String,
    /// The Cell of a new session that names none.
    pub home_cell: String,
    /// Gateway origin of each remote zone requests may be forwarded to.
    pub remote_origins: BTreeMap<String, Url>,
    /// Longest a local request waits for write permission and the drain lock.
    pub readiness_wait: Duration,
}

impl CellDispatcherConfig {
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

/// Each remote endpoint must identify a configured HTTP(S) origin. All paths
/// and query strings come from the forwarded request, not the map.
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

/// What a request says about its Cell.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CellHint {
    /// No identity: a new session. A trusted ingress may name the home Cell;
    /// it is used only while this zone can write it.
    Home { trusted: Option<String> },
    /// The Cell named by the request's session or task id.
    Cell(String),
}

impl CellHint {
    /// The hint of an A2A request from its context and task ids. A task id
    /// takes precedence; neither means a new session.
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
    Local(CellLease),
    Remote(RemoteCell),
}

/// A Cell owned by another zone, and that zone's Gateway origin.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RemoteCell {
    pub cell: String,
    pub zone: String,
    pub origin: Url,
}

/// Admission to write one locally owned Cell under one grant. The Cell's drain
/// waits until every lease is dropped.
pub struct CellLease {
    service: CellService,
    cell: String,
    grant: CellGrant,
    routes: watch::Receiver<RoutingSnapshot>,
    _admitted: OwnedRwLockReadGuard<()>,
}

impl CellLease {
    pub fn service(&self) -> &CellService {
        &self.service
    }

    pub fn cell(&self) -> &str {
        &self.cell
    }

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

/// Why a request cannot be served now. Every case is retryable.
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

struct Bundle {
    grant: CellGrant,
    service: OnceCell<CellService>,
}

/// Cell routing shared by every inbound adapter of a Gateway process.
pub struct CellDispatcher {
    zone: String,
    home_cell: String,
    remotes: BTreeMap<String, Url>,
    readiness_wait: Duration,
    routes: watch::Receiver<RoutingSnapshot>,
    build: Box<BuildCell>,
    bundles: Mutex<BTreeMap<String, Arc<Bundle>>>,
    in_flight: Mutex<BTreeMap<String, Arc<RwLock<()>>>>,
}

impl CellDispatcher {
    /// Starts observing `routes`. The factory receives the exact write grant,
    /// so a reopened Cell never reuses a previous writer.
    pub fn spawn<F, Fut>(
        config: CellDispatcherConfig,
        routes: watch::Receiver<RoutingSnapshot>,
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
        });
        tokio::spawn(Self::observe(Arc::downgrade(&dispatcher), routes));
        Ok(dispatcher)
    }

    pub fn local_zone(&self) -> &str {
        &self.zone
    }

    pub fn home_cell(&self) -> &str {
        &self.home_cell
    }

    pub fn remote_origins(&self) -> &BTreeMap<String, Url> {
        &self.remotes
    }

    /// `true` while the routing snapshot is fresh: the readiness signal of
    /// every inbound adapter.
    pub fn is_ready(&self) -> bool {
        self.routes.has_changed().is_ok() && self.routes.borrow().fresh()
    }

    /// Decides where a request is served. A local request waits up to the
    /// readiness wait for write permission and the Cell's drain lock.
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
        // Keep only the outcome: the snapshot guard must not live across an await.
        let waited = timeout_at(
            deadline,
            changes.wait_for(|view| view.can_write(cell, local) || view.target(cell) != Some(local)),
        )
        .await
        .map(|view| view.map(|view| (view.can_write(cell, local), view.fresh())));
        match waited {
            Err(_) => {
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
            .map_err(|_| CellUnavailable::Draining)?;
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
            _admitted: admitted,
        }))
    }

    async fn gate(&self, cell: &str) -> Arc<RwLock<()>> {
        self.in_flight
            .lock()
            .await
            .entry(cell.to_owned())
            .or_default()
            .clone()
    }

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

    fn home_of<'a>(&'a self, view: &RoutingSnapshot, trusted: Option<&'a str>) -> &'a str {
        // A trusted origin may select one of several locally writable Cells.
        // It cannot cause a write in a Cell owned by another zone.
        trusted
            .filter(|cell| view.can_write(cell, &self.zone))
            .unwrap_or(self.home_cell.as_str())
    }

    // Existing leases may finish without the cache entry. During drain, wait
    // until admitted calls have released their leases before reporting.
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

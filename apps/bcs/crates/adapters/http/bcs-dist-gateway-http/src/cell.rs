//! Cell routing at the HTTP boundary. Store and runner construction stays with
//! the deployment. No factory is called until this Gateway can admit the Cell.

use std::{
    collections::BTreeMap,
    future::Future,
    sync::{Arc, Weak},
    time::Duration,
};

use anyhow::Result;
use axum::{
    Router,
    body::{Body, to_bytes},
    extract::{Request, State},
    http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode},
    response::{IntoResponse, Response},
    routing::get,
};
use bcs_cell_runtime::{CellGrant, RoutingSnapshot};
use futures::future::BoxFuture;
use tokio::{
    sync::{Mutex, OnceCell, RwLock, watch},
    time::{Instant, sleep_until, timeout_at},
};
use tower::ServiceExt;
use url::Url;

use crate::{
    cell_proxy::{Forwarder, ForwardingConfig, validate_forward_origins},
    request::{self, CellRoute},
};

const READINESS_WAIT: Duration = Duration::from_secs(8);

/// The ingress adapter authenticates and removes its inbound routing metadata.
/// Authenticated metadata can be relayed only on a Gateway's trusted hop.
pub struct TrustedHomeCell {
    pub cell: String,
    pub relay: Option<(HeaderName, HeaderValue)>,
}

/// A deployment-specific resolver for new sessions with no pinned identity.
pub trait HomeCellResolver: Send + Sync {
    /// Remove the origin and authentication material from the request, then
    /// return an origin only if it came from a trusted ingress or Gateway.
    fn take_trusted_origin(
        &self,
        headers: &mut HeaderMap,
        trusted_peer: bool,
    ) -> Option<TrustedHomeCell>;
}

/// Deployment inputs for a direct-agent Cell Gateway. The default home cell
/// and the local hosting zone are separate identities.
pub struct CellGatewayConfig {
    local_zone: String,
    home_cell: String,
    remote_origins: BTreeMap<String, Url>,
    forwarding: ForwardingConfig,
    /// Largest body buffered for local dispatch or forwarding. Use the inner HTTP router's limit.
    pub max_message_bytes: usize,
    pub home_resolver: Option<Arc<dyn HomeCellResolver>>,
}

impl CellGatewayConfig {
    pub fn new(
        local_zone: impl Into<String>,
        home_cell: impl Into<String>,
        remote_origins: BTreeMap<String, Url>,
        forwarding: ForwardingConfig,
    ) -> Self {
        Self {
            local_zone: local_zone.into(),
            home_cell: home_cell.into(),
            remote_origins,
            forwarding,
            max_message_bytes: crate::DEFAULT_MAX_MESSAGE_BYTES,
            home_resolver: None,
        }
    }
}

type BuildCell = dyn Fn(String, CellGrant) -> BoxFuture<'static, Result<Router>> + Send + Sync;

struct Bundle {
    grant: CellGrant,
    router: OnceCell<Router>,
}

struct CellGateway {
    max_message_bytes: usize,
    zone: String,
    home_cell: String,
    routes: watch::Receiver<RoutingSnapshot>,
    remotes: BTreeMap<String, Url>,
    forwarder: Forwarder,
    home_resolver: Option<Arc<dyn HomeCellResolver>>,
    build: Box<BuildCell>,
    bundles: Mutex<BTreeMap<String, Arc<Bundle>>>,
    in_flight: Mutex<BTreeMap<String, Arc<RwLock<()>>>>,
}

impl CellGateway {
    async fn gate(&self, cell: &str) -> Arc<RwLock<()>> {
        self.in_flight
            .lock()
            .await
            .entry(cell.to_owned())
            .or_default()
            .clone()
    }

    async fn bundle(&self, cell: &str, grant: &CellGrant) -> Result<Router> {
        let bundle = {
            let mut cache = self.bundles.lock().await;
            let bundle = cache.entry(cell.to_owned()).or_insert_with(|| {
                Arc::new(Bundle {
                    grant: grant.clone(),
                    router: OnceCell::new(),
                })
            });
            if bundle.grant != *grant {
                *bundle = Arc::new(Bundle {
                    grant: grant.clone(),
                    router: OnceCell::new(),
                });
            }
            bundle.clone()
        };
        bundle
            .router
            .get_or_try_init(|| (self.build)(cell.to_owned(), grant.clone()))
            .await
            .cloned()
    }

    fn resolve_home<'a>(
        &'a self,
        view: &RoutingSnapshot,
        origin: Option<&'a TrustedHomeCell>,
    ) -> &'a str {
        // A trusted origin may select one of several locally writable Cells.
        // It cannot cause a write in a Cell owned by another zone.
        origin
            .filter(|origin| view.can_write(&origin.cell, &self.zone))
            .map_or(self.home_cell.as_str(), |origin| origin.cell.as_str())
    }

    // Existing readers may finish without the cache entry. During drain, wait
    // until admitted RPCs have released their request guards before reporting.
    async fn observe(app: Weak<Self>, mut changes: watch::Receiver<RoutingSnapshot>) {
        let mut seen = None;
        loop {
            {
                let Some(app) = app.upgrade() else { return };
                let view = changes.borrow_and_update().clone();
                let revision = view.revision().filter(|_| view.fresh());
                app.bundles.lock().await.retain(|cell, bundle| {
                    view.write_grant(cell, &app.zone).as_ref() == Some(&bundle.grant)
                });
                if revision != seen {
                    seen = revision;
                    let local = view.writable_cells(&app.zone);
                    tracing::info!(?revision, zone = %app.zone, ?local, "Gateway Cell view applied");
                    for cell in view.draining_cells(&app.zone) {
                        let guard = app.gate(&cell).await;
                        let routes = changes.clone();
                        let zone = app.zone.clone();
                        tokio::spawn(async move {
                            let _idle = guard.write().await;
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

/// Wrap the direct-agent routes in a Cell-aware Gateway. The factory receives
/// the exact write grant so a reopened Cell never reuses a previous writer.
pub fn cell_router<F, Fut>(
    config: CellGatewayConfig,
    routes: watch::Receiver<RoutingSnapshot>,
    build: F,
) -> Result<Router>
where
    F: Fn(String, CellGrant) -> Fut + Send + Sync + 'static,
    Fut: Future<Output = Result<Router>> + Send + 'static,
{
    validate_forward_origins(&config.remote_origins)?;
    let app = Arc::new(CellGateway {
        max_message_bytes: config.max_message_bytes,
        zone: config.local_zone,
        home_cell: config.home_cell,
        routes: routes.clone(),
        remotes: config.remote_origins,
        forwarder: Forwarder::new(config.forwarding)?,
        home_resolver: config.home_resolver,
        build: Box::new(move |cell, grant| Box::pin(build(cell, grant))),
        bundles: Mutex::default(),
        in_flight: Mutex::default(),
    });
    tokio::spawn(CellGateway::observe(Arc::downgrade(&app), routes));
    Ok(Router::new()
        .route("/healthz", get(|| async { StatusCode::OK }))
        .route(
            "/readyz",
            get(|State(app): State<Arc<CellGateway>>| async move {
                if app.routes.has_changed().is_ok() && app.routes.borrow().fresh() {
                    StatusCode::OK
                } else {
                    StatusCode::SERVICE_UNAVAILABLE
                }
            }),
        )
        // The inner adapter owns Path extraction.
        .fallback(dispatch)
        .with_state(app))
}

fn is_data_plane_path(method: &Method, path: &str) -> bool {
    let Some(target) = path.strip_prefix("/a2a/agents/") else {
        return false;
    };
    let agent = match *method {
        Method::POST => target,
        Method::GET => match target.strip_suffix("/.well-known/agent-card.json") {
            Some(agent) => agent,
            None => return false,
        },
        _ => return false,
    };
    !agent.is_empty() && !agent.contains('/')
}

async fn dispatch(State(app): State<Arc<CellGateway>>, request: Request) -> Response {
    if !is_data_plane_path(request.method(), request.uri().path()) {
        return StatusCode::NOT_FOUND.into_response();
    }
    let (mut parts, body) = request.into_parts();
    let Ok(forwarded) = app
        .forwarder
        .incoming_zone(&mut parts.headers, &app.zone, &app.remotes)
    else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    let trusted_origin = app
        .home_resolver
        .as_ref()
        .and_then(|resolver| resolver.take_trusted_origin(&mut parts.headers, forwarded));
    let Ok(body) = to_bytes(body, app.max_message_bytes).await else {
        return StatusCode::PAYLOAD_TOO_LARGE.into_response();
    };
    let (route, streaming) = request::classify_for_cell(&body);
    let local = &app.zone;
    let view = app.routes.borrow().clone();
    let cell = match &route {
        CellRoute::Home => app.resolve_home(&view, trusted_origin.as_ref()),
        CellRoute::Cell(cell) => cell,
        CellRoute::InvalidIdentity => {
            return (
                StatusCode::BAD_REQUEST,
                "A2A identity requires a Cell prefix",
            )
                .into_response();
        }
    };
    if app.routes.has_changed().is_err() {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    }
    let Some(target) = view.target(cell) else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    if target != local {
        let Some(origin) = app.remotes.get(target).filter(|_| !forwarded) else {
            return StatusCode::SERVICE_UNAVAILABLE.into_response();
        };
        let relay = if matches!(route, CellRoute::Home) {
            trusted_origin.and_then(|origin| origin.relay)
        } else {
            None
        };
        return app
            .forwarder
            .forward(
                origin,
                local,
                parts.method,
                &parts.uri,
                &parts.headers,
                body,
                streaming,
                relay,
            )
            .await
            .unwrap_or_else(|_| StatusCode::BAD_GATEWAY.into_response());
    }
    let mut changes = app.routes.clone();
    let deadline = Instant::now() + READINESS_WAIT;
    let permitted = timeout_at(
        deadline,
        changes.wait_for(|view| view.can_write(cell, local) || view.target(cell) != Some(local)),
    )
    .await
    .ok()
    .and_then(Result::ok)
    .is_some_and(|view| view.can_write(cell, local));
    if !permitted {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    }
    let gate = app.gate(cell).await;
    let Ok(_request_guard) = timeout_at(deadline, gate.read()).await else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    let Some(grant) = app.routes.borrow().write_grant(cell, local) else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    let run = async {
        let router = timeout_at(deadline, app.bundle(cell, &grant)).await??;
        if !app.routes.borrow().may_finish_write(cell, &grant) {
            return Ok(StatusCode::SERVICE_UNAVAILABLE.into_response());
        }
        let response = router
            .oneshot(Request::from_parts(parts, Body::from(body)))
            .await?;
        Ok::<_, anyhow::Error>(response)
    };
    tokio::select! {
        biased;
        _ = revoked(changes, cell, &grant) => StatusCode::SERVICE_UNAVAILABLE.into_response(),
        result = run => match result {
            Ok(response) => response,
            Err(error) => {
                tracing::warn!(%error, %cell, "Cell Gateway bundle unavailable");
                StatusCode::SERVICE_UNAVAILABLE.into_response()
            }
        },
    }
}

async fn revoked(mut changes: watch::Receiver<RoutingSnapshot>, cell: &str, grant: &CellGrant) {
    loop {
        let deadline = {
            let view = changes.borrow_and_update();
            if !view.may_finish_write(cell, grant) {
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

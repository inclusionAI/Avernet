//! Cell routing at the HTTP boundary: the HTTP front end of a shared
//! [`CellDispatcher`]. Store and service construction stays with the
//! deployment, behind the dispatcher's factory.

use std::sync::Arc;

use axum::{
    Extension, Json, Router,
    body::{Body, to_bytes},
    extract::{DefaultBodyLimit, Path, Request, State, rejection::JsonRejection},
    http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use bcs_cell_runtime::{CellDispatch, CellDispatcher, CellHint, CellService, Hop};
use tower::ServiceExt;

use crate::{
    AppState, GatewayCaller, GatewayEvent, GatewayHttpConfig, GatewayObserver,
    cell_proxy::CellForwarder,
    request::{self, CellRequest, RpcRequest},
    rpc,
};

/// The home Cell a trusted ingress chose for a new session.
///
/// Some deployments put an ingress (a load balancer or API gateway that knows
/// the tenant) in front of the Gateways and let it pick which Cell a new
/// session lives in, through headers the deployment defines. Only the
/// deployment can authenticate those headers, so it does so in a
/// [`HomeCellResolver`] and hands the result over as this value. It becomes
/// [`CellHint::Home`]'s `trusted` suggestion.
pub struct TrustedHomeCell {
    /// The suggested Cell, e.g. `cell-b`. Used only while this zone can write
    /// it; otherwise the dispatcher's home Cell is used instead.
    pub cell: String,
    /// A header to send along if the new session is forwarded to another
    /// zone, so that zone's Gateway can make the same choice. It is sent only
    /// over the authenticated peer hop, and only for a new session.
    pub relay: Option<(HeaderName, HeaderValue)>,
}

/// A deployment hook that reads the ingress's home-Cell headers of a request.
///
/// Called once per data-plane request, before routing. It must remove the
/// headers it understands from `headers` in every case, trusted or not, so a
/// client cannot pass forged ones further. `trusted_peer` is `true` when the
/// request came over an authenticated peer hop from another zone's Gateway,
/// whose relayed header may then be accepted.
pub trait HomeCellResolver: Send + Sync {
    /// Remove the origin and authentication material from the request, then
    /// return an origin only if it came from a trusted ingress or Gateway.
    fn take_trusted_origin(
        &self,
        headers: &mut HeaderMap,
        trusted_peer: bool,
    ) -> Option<TrustedHomeCell>;
}

/// HTTP inputs of a Cell Gateway. Zones, the home cell and remote origins
/// belong to the [`CellDispatcher`]; the peer credential to the
/// [`CellForwarder`].
pub struct CellGatewayConfig {
    /// Direct-agent adapter settings. Its `max_message_bytes` also bounds the
    /// body buffered for Cell routing and forwarding.
    pub http: GatewayHttpConfig,
    /// Optional; without it, new sessions always go to the dispatcher's home
    /// Cell.
    pub home_resolver: Option<Arc<dyn HomeCellResolver>>,
}

impl CellGatewayConfig {
    pub fn new(http: GatewayHttpConfig) -> Self {
        Self { http, home_resolver: None }
    }
}

/// The service of the Cell a request was admitted to, passed from
/// [`route_to_cell`] to the inner handler as a request extension.
#[derive(Clone)]
struct AdmittedCell(CellService, GatewayObserver);

/// State of the outer router.
struct CellGateway {
    /// Largest request body buffered for routing; larger is 413.
    max_message_bytes: usize,
    /// Shared with the process's other inbound adapters.
    dispatcher: Arc<CellDispatcher>,
    /// Shared with the process's other inbound adapters.
    forwarder: CellForwarder,
    home_resolver: Option<Arc<dyn HomeCellResolver>>,
    /// The inner router that runs the A2A handlers once a request has been
    /// admitted to a local Cell.
    direct: Router,
}

/// Direct-agent routes over a shared Cell dispatcher:
///
/// - `POST /a2a/agents/{target}`: A2A JSON-RPC, served by the Cell its
///   identity names (or the home cell), locally or by the owning zone;
/// - `GET /healthz`, and `GET /readyz` while the routing snapshot is fresh.
///
/// This router does not serve agent cards.
/// Other inbound adapters may share `dispatcher` and `forwarder`: they then
/// use the same Cell services and the same drain.
pub fn cell_router(
    config: CellGatewayConfig,
    dispatcher: Arc<CellDispatcher>,
    forwarder: CellForwarder,
) -> Router {
    let limit = config.http.max_message_bytes;
    // The inner adapter owns Path extraction and the JSON-RPC handling.
    let direct = Router::new()
        .route("/a2a/agents/{target}", post(admitted_rpc))
        .with_state(Arc::new(config.http))
        .layer(DefaultBodyLimit::max(limit));
    let app = Arc::new(CellGateway {
        max_message_bytes: limit,
        dispatcher,
        forwarder,
        home_resolver: config.home_resolver,
        direct,
    });
    Router::new()
        .route("/healthz", get(|| async { StatusCode::OK }))
        .route(
            "/readyz",
            get(|State(app): State<Arc<CellGateway>>| async move {
                if app.dispatcher.is_ready() {
                    StatusCode::OK
                } else {
                    StatusCode::SERVICE_UNAVAILABLE
                }
            }),
        )
        .fallback(route_to_cell)
        .with_state(app)
}

/// The inner A2A JSON-RPC handler, run with the admitted Cell's service. A
/// request that reaches it without one (not routed through
/// [`route_to_cell`]) is refused.
async fn admitted_rpc(
    admitted: Option<Extension<AdmittedCell>>,
    State(config): State<Arc<GatewayHttpConfig>>,
    path: Path<String>,
    caller: Option<Extension<GatewayCaller>>,
    headers: HeaderMap,
    body: Result<Json<RpcRequest>, JsonRejection>,
) -> Response {
    let Some(Extension(AdmittedCell(gateway, observer))) = admitted else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    let state = AppState { gateway, direct: true, config };
    rpc::admitted(state, path.0, caller, headers, body, observer).await
}

/// Only direct-agent RPC requests enter Cell routing.
fn is_direct_rpc(method: &Method, path: &str) -> bool {
    method == Method::POST && path.strip_prefix("/a2a/agents/")
        .is_some_and(|agent| !agent.is_empty() && !agent.contains('/'))
}

/// The entry point of every request except `/healthz` and `/readyz`:
///
/// 1. Anything but a direct-agent RPC request is 404.
/// 2. Remove the peer hop headers: with the right peer token the request is
///    [`Hop::Peer`] and must name a known remote zone (otherwise 503); without
///    it, it is [`Hop::Client`]. Then let the deployment take its home-Cell
///    headers.
/// 3. Buffer the body (over the limit: 413) and read its ids into a
///    [`CellHint`] (an id with no Cell: 400).
/// 4. Ask the dispatcher where it is served (refused: 503), then forward it
///    (transport failure: 502) or run it here under the lease (revoked: 503).
async fn route_to_cell(State(app): State<Arc<CellGateway>>, request: Request) -> Response {
    if !is_direct_rpc(request.method(), request.uri().path()) {
        return StatusCode::NOT_FOUND.into_response();
    }
    let (mut parts, body) = request.into_parts();
    let observer = parts.extensions.remove::<GatewayObserver>().unwrap_or_default();
    if let Some(agent) = parts.uri.path().strip_prefix("/a2a/agents/") {
        observer.emit(GatewayEvent::Agent(agent));
    }
    let Ok(hop) = app.forwarder.incoming_zone(&mut parts.headers) else {
        observer.emit(GatewayEvent::Unavailable);
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    let trusted_origin = app
        .home_resolver
        .as_ref()
        .and_then(|resolver| resolver.take_trusted_origin(&mut parts.headers, hop == Hop::Peer));
    let Ok(body) = to_bytes(body, app.max_message_bytes).await else {
        return StatusCode::PAYLOAD_TOO_LARGE.into_response();
    };
    let (hint, streaming) = match request::classify_for_cell(&body, &observer) {
        Ok(CellRequest::ListTasks { id, jsonrpc, args }) => {
            let error = rpc::validate_envelope(parts.extensions.get::<GatewayCaller>(), &jsonrpc, &parts.headers)
                .err()
                .unwrap_or_else(|| (StatusCode::OK, rpc::list_tasks_error(args)));
            return rpc::error_response(&observer, error.0, id, &error.1);
        }
        Ok(CellRequest::Route(CellHint::Home { .. }, streaming)) => (CellHint::Home {
            trusted: trusted_origin.as_ref().map(|origin| origin.cell.clone()),
        }, streaming),
        Ok(CellRequest::Route(hint, streaming)) => (hint, streaming),
        Err(error) => return (StatusCode::BAD_REQUEST, error.to_string()).into_response(),
    };
    match observer.resolve(&app.dispatcher, &hint, hop).await {
        Err(_) => {
            tracing::debug!("Cell Gateway request refused");
            StatusCode::SERVICE_UNAVAILABLE.into_response()
        }
        Ok(CellDispatch::Remote(remote)) => {
            let relay = if matches!(hint, CellHint::Home { .. }) {
                trusted_origin.and_then(|origin| origin.relay)
            } else {
                None
            };
            app.forwarder
                .forward_http(&remote, parts.method, &parts.uri, &parts.headers, body, streaming, relay, observer)
                .await
                .unwrap_or_else(|_| StatusCode::BAD_GATEWAY.into_response())
        }
        Ok(CellDispatch::Local(lease)) => {
            parts.extensions.insert(AdmittedCell(lease.service().clone(), observer.clone()));
            let request = Request::from_parts(parts, Body::from(body));
            // The lease, and with it the Cell's drain, ends when the handler
            // has answered: every write is done by then. An SSE body that
            // follows only reads.
            lease
                .run(serve(app.direct.clone(), request))
                .await
                .unwrap_or_else(|_| {
                    observer.emit(GatewayEvent::Unavailable);
                    StatusCode::SERVICE_UNAVAILABLE.into_response()
                })
        }
    }
}

async fn serve(router: Router, request: Request) -> Response {
    match router.oneshot(request).await {
        Ok(response) => response,
        Err(never) => match never {},
    }
}

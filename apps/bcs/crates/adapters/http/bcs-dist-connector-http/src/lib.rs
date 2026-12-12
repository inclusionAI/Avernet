//! Connector peer route. Mount only behind a host policy that binds an exact
//! node/incarnation as an Instance extension. The host must authenticate the
//! peer or restrict access to mutually trusted Connectors before accepting a
//! declared instance. Requests without a bound instance are rejected.
use axum::{
    Extension, Json, Router,
    extract::{DefaultBodyLimit, State},
    http::StatusCode,
    routing::post,
};
use bcs_dist_model::Instance;
use bcs_service_api::application::dist_runtime::{
    DistConnectorRuntimeService, HandoffOutcome, HandoffRequest,
};
use std::sync::Arc;
fn caller(peer: Option<Extension<Instance>>) -> Result<Instance, StatusCode> {
    peer.map(|x| x.0).ok_or(StatusCode::UNAUTHORIZED)
}
/// The Connector's peer route: a draining Connector offers one of its
/// command partitions (`HttpPeer::connector` calls it). Explicit composition
/// only: no default mount or fallback authentication.
pub fn connector_router(service: Arc<dyn DistConnectorRuntimeService>) -> Router {
    Router::new()
        .route("/internal/bcn/connector/handoff", post(connector_handoff))
        .layer(DefaultBodyLimit::max(16_384))
        .with_state(service)
}
async fn connector_handoff(
    State(service): State<Arc<dyn DistConnectorRuntimeService>>,
    peer: Option<Extension<Instance>>,
    Json(body): Json<HandoffRequest>,
) -> Result<Json<HandoffOutcome>, StatusCode> {
    service
        .accept_handoff(caller(peer)?, body)
        .await
        .map(Json)
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)
}

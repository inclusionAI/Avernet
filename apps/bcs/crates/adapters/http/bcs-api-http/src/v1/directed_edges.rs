//! Provider-authenticated routes: intentionally no Gateway Principal/invite middleware.
//! Authentication is performed by the application service using Provider-admin only.
use axum::{extract::{Path, State, rejection::PathRejection}, http::HeaderMap, Json, Router, routing::{get, post}, Extension};
use bcs_network_tracing::HttpServerTraceId;
use bcs_service_api::application::v1::{ApplicationError, directed_edge::DirectedEdgeRequest};
use bcs_service_api::application::v1::directed_edge::{DirectedEdgeAction, DirectedEdgeState};
use serde::Serialize;
use bcs_edge_log_context::{EdgeLogContext, with_edge_log_context};
use super::common::{ApiState, Envelope, RequestId, ErrorResponse, application_error_response, bearer_token, invalid_request};

pub(crate) fn router() -> Router<ApiState> {
    Router::new()
        .route("/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}", get(query).put(grant))
        .route("/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}/revoke", post(revoke))
}

#[derive(Serialize)]
pub struct EdgeResponse {
    from_bot_id: String,
    to_bot_id: String,
    env: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    effective: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    status: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    outcome: Option<&'static str>,
}

async fn execute(state: ApiState, ids: Result<Path<(String, String)>, PathRejection>, headers: HeaderMap,
    trace: Option<Extension<HttpServerTraceId>>, action: DirectedEdgeAction,
) -> Result<Json<Envelope<EdgeResponse>>, ErrorResponse> {
    let request_id = RequestId::from_headers(&headers);
    let Path(ids) = ids.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let token = bearer_token(&headers).map_err(|error| application_error_response(&request_id, error))?;
    let service = state.directed_edge_service.as_ref().ok_or_else(|| application_error_response(
        &request_id, ApplicationError::internal("Directed relationship service is not configured")))?;
    let context = EdgeLogContext {
        request_id: Some(request_id.0.clone()),
        trace_id: trace.map(|Extension(id)| id.0).filter(|id| !id.is_empty()),
        subject: None,
    };
    let result = with_edge_log_context(context, service.execute(DirectedEdgeRequest {
        provider_admin_token: token.to_owned(), from_bot_id: ids.0.clone(), to_bot_id: ids.1.clone(),
    }, action)).await.map_err(|e| application_error_response(&request_id, e))?;
    let querying = action == DirectedEdgeAction::Get;
    Ok(Json(Envelope::success(20_000, "OK", EdgeResponse {
        from_bot_id: ids.0, to_bot_id: ids.1, env: result.env,
        effective: querying.then_some(result.state == DirectedEdgeState::Approved),
        status: (!querying).then_some(result.state.as_str()),
        outcome: result.outcome.map(|o| o.as_str()),
    }, request_id.0)))
}

pub async fn query(State(state): State<ApiState>, ids: Result<Path<(String, String)>, PathRejection>, headers: HeaderMap,
    trace: Option<Extension<HttpServerTraceId>>,
) -> Result<Json<Envelope<EdgeResponse>>, ErrorResponse> {
    execute(state, ids, headers, trace, DirectedEdgeAction::Get).await
}
pub async fn grant(State(state): State<ApiState>, ids: Result<Path<(String, String)>, PathRejection>, headers: HeaderMap,
    trace: Option<Extension<HttpServerTraceId>>,
) -> Result<Json<Envelope<EdgeResponse>>, ErrorResponse> {
    execute(state, ids, headers, trace, DirectedEdgeAction::Grant).await
}
pub async fn revoke(State(state): State<ApiState>, ids: Result<Path<(String, String)>, PathRejection>, headers: HeaderMap,
    trace: Option<Extension<HttpServerTraceId>>,
) -> Result<Json<Envelope<EdgeResponse>>, ErrorResponse> {
    execute(state, ids, headers, trace, DirectedEdgeAction::Revoke).await
}

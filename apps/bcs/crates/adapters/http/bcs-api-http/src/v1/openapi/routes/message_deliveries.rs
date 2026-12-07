//! Queue status/cancellation transport. Session/message authorization belongs
//! to the application and is repeated for every requested message.
use std::sync::Arc;

use axum::{
    Json, Router,
    routing::{get, post},
    extract::{Path, Query, State, rejection::{JsonRejection, PathRejection, QueryRejection}},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use crate::v1::common::{ErrorResponse, RequestId, application_error_response, invalid_request, with_response_trace_id};
use bcs_service_api::{CallerContext, MessageFlowService, ServiceError, ServiceResult};
use bcs_service_api::application::v1::ApplicationError;
use bcs_service_api::application::message_delivery::{
    CancelMessageDeliveryCommand, DeliveryStatusQuery,
};
use serde::{Deserialize, Serialize};

/// Delivery uses the group-chat credential contract (Bot token or Human identity),
/// not the generic v1 Principal boundary. The host supplies its existing verifier.
#[async_trait::async_trait]
pub trait MessageDeliveryCallerResolver: Send + Sync {
    async fn resolve(&self, headers: &HeaderMap, uri: &Uri) -> Result<CallerContext, ApplicationError>;
}

#[derive(Clone)]
struct DeliveryState {
    flow: Arc<dyn MessageFlowService>,
    callers: Arc<dyn MessageDeliveryCallerResolver>,
}

pub fn message_delivery_router(
    flow: Arc<dyn MessageFlowService>,
    callers: Arc<dyn MessageDeliveryCallerResolver>,
) -> Router {
    Router::new()
        .route("/openapi/v1/collaboration/messages/{message_id}/deliveries", get(list_for_message))
        .route("/openapi/v1/collaboration/sessions/{session_id}/message-deliveries/query", post(query))
        .route("/openapi/v1/collaboration/messages/{message_id}/deliveries/{delivery_id}/cancel", post(cancel_one))
        .route("/openapi/v1/collaboration/messages/{message_id}/deliveries/{delivery_id}/resolve", post(resolve_one))
        .route("/openapi/v1/collaboration/messages/{message_id}/deliveries/cancel", post(cancel_message))
        .route_layer(axum::middleware::from_fn(with_response_trace_id))
        .with_state(DeliveryState { flow, callers })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SessionScope {
    session_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct BatchQuery {
    #[serde(default)]
    message_ids: Vec<String>,
    #[serde(default)]
    client_msg_id: Option<String>,
}

fn extract<T>(value: Result<T, impl IntoResponse>, id: &RequestId) -> Result<T, ErrorResponse> {
    value.map_err(|error| {
        if error.into_response().status() == StatusCode::PAYLOAD_TOO_LARGE {
            application_error_response(
                id,
                ApplicationError::payload_too_large("payload_too_large", "Request body too large"),
            )
        } else {
            invalid_request(id, "Invalid delivery request")
        }
    })
}

async fn caller(
    state: &DeliveryState,
    headers: &HeaderMap,
    uri: &Uri,
    id: &RequestId,
) -> Result<CallerContext, ErrorResponse> {
    state.callers.resolve(headers, uri).await.map_err(|error| application_error_response(id, error))
}

fn delivery_result<T: Serialize>(result: ServiceResult<T>, id: &RequestId) -> Response {
    match result {
        Ok(data) => Json(data).into_response(),
        Err(error) => delivery_error(error, id),
    }
}

fn delivery_error(error: ServiceError, id: &RequestId) -> Response {
    let public = match &error {
        ServiceError::Unauthorized(_) => ApplicationError::Unauthenticated,
        ServiceError::Forbidden(_) => ApplicationError::forbidden("Forbidden"),
        ServiceError::SessionNotFound(_) => ApplicationError::not_found("session_not_found", "Session not found"),
        ServiceError::GroupNotFound(_) => ApplicationError::not_found("group_not_found", "Group not found"),
        ServiceError::InvalidOperation { .. } => ApplicationError::invalid("invalid_request", "Invalid delivery request"),
        ServiceError::Conflict(_) => ApplicationError::conflict("conflict", "Delivery state conflict"),
        _ => ApplicationError::unavailable("service_unavailable", "Message delivery unavailable"),
    };
    // The public body stays minimal, but the internal deny
    // classification is NEVER dropped server-side: the reasons
    // are a fixed vocabulary (no message content, no
    // credentials), and together with the request id they are
    // the only way to tell WHICH gate rejected a production
    // request behind the uniform 403 body.
    let response = application_error_response(id, public).into_response();
    let status = response.status();
    if status.is_server_error() {
        tracing::warn!(request_id = %id.0, status = %status, reason = ?error, "message deliveries request failed");
    } else {
        tracing::info!(request_id = %id.0, status = %status, reason = ?error, "message deliveries request rejected");
    }
    response
}

async fn list_for_message(
    State(state): State<DeliveryState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<SessionScope>, QueryRejection>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path(message_id) = extract(path, &id)?;
    let Query(scope) = extract(query, &id)?;
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.flow.query_message_deliveries(DeliveryStatusQuery {
        caller, session_id: scope.session_id, message_ids: vec![message_id], client_msg_id: None,
    }).await;
    Ok(delivery_result(result, &id))
}

async fn query(
    State(state): State<DeliveryState>,
    path: Result<Path<String>, PathRejection>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<BatchQuery>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path(session_id) = extract(path, &id)?;
    let Json(query) = extract(body, &id)?;
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.flow.query_message_deliveries(DeliveryStatusQuery {
        caller, session_id, message_ids: query.message_ids, client_msg_id: query.client_msg_id,
    }).await;
    Ok(delivery_result(result, &id))
}

async fn cancel(
    state: DeliveryState,
    headers: HeaderMap,
    uri: Uri,
    id: RequestId,
    message_id: String,
    delivery_id: Option<String>,
    scope: SessionScope,
) -> Result<Response, ErrorResponse> {
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.flow.cancel_message_deliveries(CancelMessageDeliveryCommand {
        caller, session_id: scope.session_id, message_id, delivery_id,
    }).await;
    Ok(delivery_result(result, &id))
}

async fn cancel_one(
    State(state): State<DeliveryState>,
    path: Result<Path<(String, String)>, PathRejection>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<SessionScope>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path((message_id, delivery_id)) = extract(path, &id)?;
    let Json(scope) = extract(body, &id)?;
    cancel(state, headers, uri, id, message_id, Some(delivery_id), scope).await
}

async fn cancel_message(
    State(state): State<DeliveryState>,
    path: Result<Path<String>, PathRejection>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<SessionScope>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path(message_id) = extract(path, &id)?;
    let Json(scope) = extract(body, &id)?;
    cancel(state, headers, uri, id, message_id, None, scope).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResolveBody {
    session_id: String,
    expected_state_version: u64,
    resolution: bcs_service_api::DeliveryResolution,
    reason: String,
}

async fn resolve_one(
    State(state): State<DeliveryState>,
    path: Result<Path<(String, String)>, PathRejection>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<ResolveBody>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path((message_id, delivery_id)) = extract(path, &id)?;
    let Json(body) = extract(body, &id)?;
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.flow.resolve_message_delivery(bcs_service_api::ResolveMessageDeliveryCommand {
        caller, session_id: body.session_id, message_id, delivery_id,
        expected_state_version: body.expected_state_version, resolution: body.resolution, reason: body.reason,
    }).await;
    Ok(delivery_result(result, &id))
}

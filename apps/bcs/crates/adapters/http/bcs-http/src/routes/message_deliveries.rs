//! Queue status/cancellation transport. Session/message authorization belongs
//! to the application and is repeated for every requested message.
use crate::{
    routes::group_messages::{group_chat_caller_context, resolve_group_chat_caller},
    state::HttpAppState,
};
use axum::{
    Json,
    extract::{Path, Query, State, rejection::{JsonRejection, PathRejection, QueryRejection}},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use bcs_api_http::v1::common::{ErrorResponse, RequestId, application_error_response, invalid_request};
use bcs_service_api::{CallerContext, ServiceError, ServiceResult};
use bcs_service_api::application::v1::ApplicationError;
use bcs_service_api::application::message_delivery::{
    CancelMessageDeliveryCommand, DeliveryStatusQuery,
};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SessionScope {
    session_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BatchQuery {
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
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
    id: &RequestId,
) -> Result<CallerContext, ErrorResponse> {
    resolve_group_chat_caller(state, headers, uri).await
        .map(|caller| group_chat_caller_context(&caller))
        .map_err(|error| {
            let public = match error.status() {
                StatusCode::BAD_REQUEST => ApplicationError::invalid("invalid_request", "Invalid caller credentials"),
                StatusCode::UNAUTHORIZED => ApplicationError::Unauthenticated,
                StatusCode::FORBIDDEN => ApplicationError::forbidden("Forbidden"),
                _ => ApplicationError::unavailable("service_unavailable", "Caller verification unavailable"),
            };
            application_error_response(id, public)
        })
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

pub async fn get(
    State(state): State<HttpAppState>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<SessionScope>, QueryRejection>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path(message_id) = extract(path, &id)?;
    let Query(scope) = extract(query, &id)?;
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.services.message_flow.query_message_deliveries(DeliveryStatusQuery {
        caller, session_id: scope.session_id, message_ids: vec![message_id], client_msg_id: None,
    }).await;
    Ok(delivery_result(result, &id))
}

pub async fn query(
    State(state): State<HttpAppState>,
    path: Result<Path<String>, PathRejection>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<BatchQuery>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path(session_id) = extract(path, &id)?;
    let Json(query) = extract(body, &id)?;
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.services.message_flow.query_message_deliveries(DeliveryStatusQuery {
        caller, session_id, message_ids: query.message_ids, client_msg_id: query.client_msg_id,
    }).await;
    Ok(delivery_result(result, &id))
}

async fn cancel(
    state: HttpAppState,
    headers: HeaderMap,
    uri: Uri,
    id: RequestId,
    message_id: String,
    delivery_id: Option<String>,
    scope: SessionScope,
) -> Result<Response, ErrorResponse> {
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.services.message_flow.cancel_message_deliveries(CancelMessageDeliveryCommand {
        caller, session_id: scope.session_id, message_id, delivery_id,
    }).await;
    Ok(delivery_result(result, &id))
}

pub async fn cancel_one(
    State(state): State<HttpAppState>,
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

pub async fn cancel_message(
    State(state): State<HttpAppState>,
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
pub struct ResolveBody {
    session_id: String,
    expected_state_version: u64,
    resolution: bcs_service_api::DeliveryResolution,
    reason: String,
}

pub async fn resolve_one(
    State(state): State<HttpAppState>,
    path: Result<Path<(String, String)>, PathRejection>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<ResolveBody>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let id = RequestId::from_headers(&headers);
    let Path((message_id, delivery_id)) = extract(path, &id)?;
    let Json(body) = extract(body, &id)?;
    let caller = caller(&state, &headers, &uri, &id).await?;
    let result = state.services.message_flow.resolve_message_delivery(bcs_service_api::ResolveMessageDeliveryCommand {
        caller, session_id: body.session_id, message_id, delivery_id,
        expected_state_version: body.expected_state_version, resolution: body.resolution, reason: body.reason,
    }).await;
    Ok(delivery_result(result, &id))
}

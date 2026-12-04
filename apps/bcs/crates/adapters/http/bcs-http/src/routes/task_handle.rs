//! Manager task handles. V1 intentionally has no caller/session filter.
//! Deploy on the internal master-routed endpoint, not as an authorization token.
use axum::{Json, extract::State, http::StatusCode, response::{IntoResponse, Response}};
use serde::Deserialize;
use crate::state::HttpAppState;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StatusRequest { #[serde(rename = "intent_ids", alias = "task_refs")] task_refs: Vec<String> }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CancelRequest { #[serde(rename = "intent_id", alias = "task_ref")] task_ref: String, reason: String }
fn error(error: bcs_service_api::ServiceError) -> Response {
    let status = if matches!(error, bcs_service_api::ServiceError::InvalidOperation { .. }) {
        StatusCode::BAD_REQUEST
    } else { StatusCode::SERVICE_UNAVAILABLE };
    (status, Json(serde_json::json!({"error": "task_handle_request_failed"}))).into_response()
}
pub async fn status(State(state): State<HttpAppState>, Json(input): Json<StatusRequest>) -> Response {
    match state.services.message_flow.task_status(input.task_refs).await {
        Ok(tasks) => Json(serde_json::json!({"tasks": tasks})).into_response(),
        Err(err) => error(err),
    }
}
pub async fn cancel(State(state): State<HttpAppState>, Json(input): Json<CancelRequest>) -> Response {
    match state.services.message_flow.cancel_task(input.task_ref, input.reason).await {
        Ok(task) => Json(task).into_response(),
        Err(err) => error(err),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DispatchRequest {
    session_id: String,
    target_bot: String,
    message: String,
    response_mode: Option<String>,
    timeout_s: Option<u64>,
}

fn dispatch_error(error: bcs_service_api::ServiceError) -> Response {
    use bcs_service_api::{ServiceError as E, CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER as CALLER};
    let (status, code) = match &error {
        E::SessionNotFound(_) => (StatusCode::NOT_FOUND, "session_not_found"),
        E::GroupNotFound(_) => (StatusCode::NOT_FOUND, "group_not_found"),
        E::BotNotFound(_) => (StatusCode::NOT_FOUND, "bot_not_found"),
        E::Forbidden(msg) if msg.starts_with(CALLER) => (StatusCode::FORBIDDEN, CALLER),
        E::Forbidden(_) => (StatusCode::FORBIDDEN, "forbidden"),
        E::Unauthorized(_) => (StatusCode::FORBIDDEN, "unauthorized"),
        E::MessageLimitReached(_) => (StatusCode::TOO_MANY_REQUESTS, "capacity_exceeded"),
        E::InvalidOperation { message, .. } if message.starts_with("invalid_request:") => (StatusCode::BAD_REQUEST, "invalid_request"),
        E::InvalidOperation { message, .. } if message == "session_not_running" => (StatusCode::BAD_REQUEST, "session_not_running"),
        E::InvalidOperation { .. } => (StatusCode::BAD_REQUEST, "invalid_operation"),
        _ => (StatusCode::SERVICE_UNAVAILABLE, "task_dispatch_unavailable"),
    };
    let message = if status.is_server_error() { "Task dispatch outcome is uncertain".into() } else { error.to_string() };
    (status, Json(serde_json::json!({"error":code, "message":message}))).into_response()
}

pub async fn dispatch(State(state): State<HttpAppState>, input: Result<Json<DispatchRequest>, axum::extract::rejection::JsonRejection>) -> Response {
    let Ok(Json(input)) = input else {
        return (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error":"invalid_request","message":"Invalid dispatch request body"}))).into_response();
    };
    match state.services.message_flow.dispatch_session_task(bcs_service_api::DirectTaskDispatchCommand {
        session_id: input.session_id, target_bot: input.target_bot, message: input.message,
        timeout_s: input.timeout_s, response_mode: input.response_mode, caller_actor_id: None,
    }).await {
        Ok(outcome) => Json(outcome).into_response(),
        Err(error) => dispatch_error(error),
    }
}

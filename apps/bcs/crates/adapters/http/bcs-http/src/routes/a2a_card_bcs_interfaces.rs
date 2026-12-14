//! Human-only manual reconcile of stored A2A Cards with the BCS interface policy.
use crate::state::HttpAppState;
use axum::{Json, extract::{State, rejection::JsonRejection}, http::{HeaderMap, StatusCode, Uri}, response::{IntoResponse, Response}};
use bcs_service_api::ServiceError;
use serde::Deserialize;
use serde_json::json;

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub struct ReconcileRequest {
    #[serde(default)]
    after: Option<String>,
    #[serde(default)]
    limit: Option<u32>,
}

fn error(error: ServiceError) -> Response {
    let (status, message) = match error {
        ServiceError::Unauthorized(_) => (StatusCode::UNAUTHORIZED, "unauthorized"),
        ServiceError::Forbidden(_) => (StatusCode::FORBIDDEN, "forbidden"),
        _ => (StatusCode::SERVICE_UNAVAILABLE, "A2A Card reconcile unavailable"),
    };
    (status, Json(json!({"error": message}))).into_response()
}

/// `POST /admin/a2a/card-bcs-interfaces:reconcile`, body `{"after": null, "limit": 100}`.
pub async fn reconcile(State(state): State<HttpAppState>, headers: HeaderMap, uri: Uri,
    body: Result<Json<ReconcileRequest>, JsonRejection>) -> Response {
    let caller = match super::delivery_policy::caller(&state, &headers, &uri).await {
        Ok(caller) => caller,
        Err(status) => {
            tracing::warn!(target: "bcs_observation", event = "agent_card.bcs_interfaces_reconcile_denied", status = status.as_u16());
            return status.into_response();
        }
    };
    let request = match body {
        Ok(Json(request)) => request,
        Err(JsonRejection::MissingJsonContentType(_)) if !headers.contains_key("content-type") => ReconcileRequest::default(),
        Err(rejection) => return rejection.into_response(),
    };
    let Some(service) = &state.services.a2a_bot_management else {
        return (StatusCode::SERVICE_UNAVAILABLE, Json(json!({"error": "A2A Card management is not configured"}))).into_response();
    };
    match service.reconcile_card_bcs_interfaces(caller, request.after, request.limit.unwrap_or(100)).await {
        Ok(page) => Json(page).into_response(),
        Err(e) => error(e),
    }
}

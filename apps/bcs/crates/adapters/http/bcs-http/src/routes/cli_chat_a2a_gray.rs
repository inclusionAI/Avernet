//! Human-only management endpoints for `bcs-cli chat` A2A gray `bot_uuid` list.
//!
//! Global rollout `mode` (`disable` / `gray` / `all`) is read-only from static
//! configuration files. Only the gray `bot_uuid` allowlist is hot-updatable
//! via the configured shared cache backend.

use axum::{
    Json,
    extract::State,
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use bcs_service_api::{CallerContext, HumanActor, ServiceError};
use serde::Deserialize;

use crate::state::HttpAppState;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReplaceGrayBotsRequest {
    pub bot_uuids: Vec<String>,
}

async fn authenticate_human(
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
) -> Result<HumanActor, StatusCode> {
    for name in ["X-BCS-Service-Key", "X-Service-Credential"] {
        if let Some(key) = headers.get(name) {
            return Err(
                if key
                    .to_str()
                    .ok()
                    .and_then(|key| state.service_api_keys.resolve(key))
                    .is_some()
                {
                    StatusCode::FORBIDDEN
                } else {
                    StatusCode::UNAUTHORIZED
                },
            );
        }
    }
    if state.bot_uuid_from_headers(headers).await?.is_some() {
        return Err(StatusCode::FORBIDDEN);
    }
    if headers.contains_key("X-BCS-Bot-Token") {
        return Err(StatusCode::UNAUTHORIZED);
    }
    if let Some(token) = crate::headers::extract_bearer_token(headers) {
        if state
            .bot_runtime_token_resolver
            .try_provider_admin(&token)
            .await
            .is_some()
        {
            return Err(StatusCode::FORBIDDEN);
        }
    }
    let user_id = if let Some(chain) = &state.auth_chain {
        let principal = chain
            .authenticate(headers)
            .await
            .map_err(|_| StatusCode::UNAUTHORIZED)?
            .principal
            .ok_or(StatusCode::UNAUTHORIZED)?;
        if principal.bot_uuid.is_some()
            || matches!(
                principal.source_name.as_deref(),
                Some("AgentPass" | "SessionToken")
            )
        {
            return Err(StatusCode::FORBIDDEN);
        }
        if headers.contains_key("Authorization")
            && principal.source_name.as_deref() == Some("Local")
        {
            return Err(StatusCode::UNAUTHORIZED);
        }
        principal.user_id
    } else {
        if headers.contains_key("Authorization") {
            return Err(StatusCode::UNAUTHORIZED);
        }
        state
            .user_identity
            .extract(headers, uri)
            .await
            .and_then(|identity| identity.staff_no)
    };
    let staff_no = user_id
        .filter(|id| !id.trim().is_empty())
        .ok_or(StatusCode::UNAUTHORIZED)?;
    let caller = CallerContext::Human(HumanActor {
        actor_id: format!("human_{staff_no}"),
        staff_no,
    });
    match caller {
        CallerContext::Human(human) => Ok(human),
        _ => Err(StatusCode::FORBIDDEN),
    }
}

fn map_error(error: ServiceError) -> Response {
    let (status, message) = match error {
        ServiceError::Unauthorized(_) => (StatusCode::UNAUTHORIZED, "unauthorized".to_string()),
        ServiceError::Forbidden(_) => (StatusCode::FORBIDDEN, "forbidden".to_string()),
        ServiceError::InvalidOperation { message, .. } => (StatusCode::BAD_REQUEST, message),
        _ => (
            StatusCode::SERVICE_UNAVAILABLE,
            "cli_chat_a2a_gray policy unavailable".to_string(),
        ),
    };
    (status, Json(serde_json::json!({ "error": message }))).into_response()
}

pub async fn get_policy(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let human = match authenticate_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(status) => return status.into_response(),
    };
    let Some(admin) = &state.cli_chat_a2a_gray_admin else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "error": "cli_chat_a2a_gray policy is not configured" })),
        )
            .into_response();
    };
    match admin.get_policy(CallerContext::Human(human)).await {
        Ok(view) => Json(view).into_response(),
        Err(error) => map_error(error),
    }
}

pub async fn put_bots(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<ReplaceGrayBotsRequest>, axum::extract::rejection::JsonRejection>,
) -> Response {
    let human = match authenticate_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(status) => {
            tracing::warn!(
                actor_id = "non_human_or_unauthenticated",
                outcome = "authentication_denied",
                status = status.as_u16(),
                "cli_chat_a2a_gray bots update audited"
            );
            return status.into_response();
        }
    };
    let Json(req) = match body {
        Ok(body) => body,
        Err(error) => {
            tracing::warn!(
                actor_id = %human.actor_id,
                outcome = "invalid_payload",
                "cli_chat_a2a_gray bots update audited"
            );
            return error.into_response();
        }
    };
    let Some(admin) = &state.cli_chat_a2a_gray_admin else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "error": "cli_chat_a2a_gray policy is not configured" })),
        )
            .into_response();
    };
    let actor_id = human.actor_id.clone();
    match admin
        .replace_gray_bots(CallerContext::Human(human), req.bot_uuids)
        .await
    {
        Ok(view) => {
            tracing::info!(
                actor_id = %actor_id,
                mode = view.mode.as_str(),
                bot_count = view.bot_uuids.len(),
                outcome = "updated",
                "cli_chat_a2a_gray bots update audited"
            );
            Json(view).into_response()
        }
        Err(error) => map_error(error),
    }
}

pub async fn delete_bots(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let human = match authenticate_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(status) => {
            tracing::warn!(
                actor_id = "non_human_or_unauthenticated",
                outcome = "authentication_denied",
                status = status.as_u16(),
                "cli_chat_a2a_gray bots override delete audited"
            );
            return status.into_response();
        }
    };
    let Some(admin) = &state.cli_chat_a2a_gray_admin else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "error": "cli_chat_a2a_gray policy is not configured" })),
        )
            .into_response();
    };
    let actor_id = human.actor_id.clone();
    match admin
        .clear_gray_bots_override(CallerContext::Human(human))
        .await
    {
        Ok(view) => {
            tracing::info!(
                actor_id = %actor_id,
                mode = view.mode.as_str(),
                bot_count = view.bot_uuids.len(),
                outcome = "cleared",
                "cli_chat_a2a_gray bots override delete audited"
            );
            Json(view).into_response()
        }
        Err(error) => map_error(error),
    }
}

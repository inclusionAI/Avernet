//! Human-only management endpoints for direct and group A2A rollout lists.
//!
//! Per-scene rollout `mode` (`disable` / `gray` / `all`) is read-only from static
//! configuration files. Only the gray `bot_uuid` allowlist is hot-updatable
//! via the configured shared cache backend.

use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use bcs_service_api::{A2aGrayScene, CallerContext, HumanActor, ServiceError};
use serde::Deserialize;

use crate::state::HttpAppState;

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct PolicyPath {
    scene: A2aGrayScene,
}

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
    let user_id = if let Some(chain) = &state.auth_chain {
        chain.authenticate_human(headers, &state.auth_config.local)
            .await
            .map_err(|_| StatusCode::UNAUTHORIZED)?
            .and_then(|principal| principal.user_id)
    } else {
        state.user_identity.extract(headers, uri).await.and_then(|identity| identity.staff_no)
    };
    let staff_no = user_id
        .filter(|id| !id.trim().is_empty())
        .ok_or(StatusCode::UNAUTHORIZED)?;
    Ok(HumanActor {
        actor_id: format!("human_{staff_no}"),
        staff_no,
    })
}

fn map_error(error: ServiceError) -> Response {
    let (status, message) = match error {
        ServiceError::Unauthorized(_) => (StatusCode::UNAUTHORIZED, "unauthorized".to_string()),
        ServiceError::Forbidden(_) => (StatusCode::FORBIDDEN, "forbidden".to_string()),
        ServiceError::InvalidOperation { message, .. } => (StatusCode::BAD_REQUEST, message),
        _ => (
            StatusCode::SERVICE_UNAVAILABLE,
            "chat_a2a_gray policy unavailable".to_string(),
        ),
    };
    (status, Json(serde_json::json!({ "error": message }))).into_response()
}

pub async fn get_policy(
    State(state): State<HttpAppState>,
    Path(PolicyPath { scene }): Path<PolicyPath>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let human = match authenticate_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(status) => return status.into_response(),
    };
    let Some(admin) = &state.chat_a2a_gray_admin else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "error": "chat_a2a_gray policy is not configured" })),
        )
            .into_response();
    };
    match admin.get_policy(CallerContext::Human(human), scene).await {
        Ok(view) => Json(view).into_response(),
        Err(error) => map_error(error),
    }
}

pub async fn put_bots(
    State(state): State<HttpAppState>,
    Path(PolicyPath { scene }): Path<PolicyPath>,
    headers: HeaderMap,
    uri: Uri,
    body: Result<Json<ReplaceGrayBotsRequest>, axum::extract::rejection::JsonRejection>,
) -> Response {
    let human = match authenticate_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(status) => {
            tracing::warn!(
                scene = scene.as_str(),
                actor_id = "non_human_or_unauthenticated",
                outcome = "authentication_denied",
                status = status.as_u16(),
                "chat_a2a_gray bots update audited"
            );
            return status.into_response();
        }
    };
    let Json(req) = match body {
        Ok(body) => body,
        Err(error) => {
            tracing::warn!(
                scene = scene.as_str(),
                actor_id = %human.actor_id,
                outcome = "invalid_payload",
                "chat_a2a_gray bots update audited"
            );
            return error.into_response();
        }
    };
    let Some(admin) = &state.chat_a2a_gray_admin else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "error": "chat_a2a_gray policy is not configured" })),
        )
            .into_response();
    };
    let actor_id = human.actor_id.clone();
    match admin
        .replace_gray_bots(CallerContext::Human(human), scene, req.bot_uuids)
        .await
    {
        Ok(view) => {
            tracing::info!(
                scene = scene.as_str(),
                actor_id = %actor_id,
                mode = view.mode.as_str(),
                bot_count = view.bot_uuids.len(),
                outcome = "updated",
                "chat_a2a_gray bots update audited"
            );
            Json(view).into_response()
        }
        Err(error) => map_error(error),
    }
}

pub async fn delete_bots(
    State(state): State<HttpAppState>,
    Path(PolicyPath { scene }): Path<PolicyPath>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let human = match authenticate_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(status) => {
            tracing::warn!(
                scene = scene.as_str(),
                actor_id = "non_human_or_unauthenticated",
                outcome = "authentication_denied",
                status = status.as_u16(),
                "chat_a2a_gray bots override delete audited"
            );
            return status.into_response();
        }
    };
    let Some(admin) = &state.chat_a2a_gray_admin else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "error": "chat_a2a_gray policy is not configured" })),
        )
            .into_response();
    };
    let actor_id = human.actor_id.clone();
    match admin
        .clear_gray_bots_override(CallerContext::Human(human), scene)
        .await
    {
        Ok(view) => {
            tracing::info!(
                scene = scene.as_str(),
                actor_id = %actor_id,
                mode = view.mode.as_str(),
                bot_count = view.bot_uuids.len(),
                outcome = "cleared",
                "chat_a2a_gray bots override delete audited"
            );
            Json(view).into_response()
        }
        Err(error) => map_error(error),
    }
}

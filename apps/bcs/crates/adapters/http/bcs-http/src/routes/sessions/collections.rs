use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde::Deserialize;

use crate::routes::group_messages::{GroupChatCaller, resolve_group_chat_caller};
use crate::state::HttpAppState;

use super::{human_controls_bot_response, session_error_to_response};

// ---------------------------------------------------------------
// POST /sessions/{sid}/collect
// DELETE /sessions/{sid}/collect
//
// Mark / unmark a session as collected by a bot. Caller resolves via
// resolve_group_chat_caller (bot token -> that bot; human cookie -> must
// supply their own actor or a controlled bot via the `participant` field).
// ---------------------------------------------------------------

#[derive(Debug, Deserialize, Default)]
pub struct CollectSessionRequest {
    /// Target bot that performs the collect. Required for human callers;
    /// ignored (defaults to the calling bot) when a bot token is used.
    #[serde(default)]
    pub participant: Option<String>,
}

pub(super) async fn resolve_collector_bot(
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
    participant: Option<&str>,
) -> Result<String, Response> {
    let caller = match resolve_group_chat_caller(state, headers, uri).await {
        Ok(c) => c,
        Err(_) => {
            return Err((
                StatusCode::UNAUTHORIZED,
                Json(serde_json::json!({"error": "unauthorized"})),
            )
                .into_response());
        }
    };
    match caller {
        GroupChatCaller::Bot { bot_uuid } => Ok(bot_uuid),
        GroupChatCaller::Human(_) => {
            let bot_uuid = participant.ok_or_else(|| {
                (
                    StatusCode::BAD_REQUEST,
                    Json(serde_json::json!({
                        "error": "invalid_params",
                        "message": "human caller must supply participant"
                    })),
                )
                    .into_response()
            })?;
            if !can_act_as_participant(state, &caller, bot_uuid).await? {
                return Err((
                    StatusCode::FORBIDDEN,
                    Json(serde_json::json!({
                        "error": "forbidden",
                        "message": format!("caller does not own bot {}", bot_uuid)
                    })),
                )
                    .into_response());
            }
            Ok(bot_uuid.to_string())
        }
    }
}

/// Both lists and collections use the authenticated actor. Only a Human
/// can select a different actor, and only through a live Bot control edge.
pub(super) async fn can_act_as_participant(
    state: &HttpAppState,
    caller: &GroupChatCaller,
    participant: &str,
) -> Result<bool, Response> {
    match caller {
        GroupChatCaller::Bot { bot_uuid } => Ok(bot_uuid == participant),
        GroupChatCaller::Human(h) if participant.starts_with("human_") => {
            Ok(h.actor_id == participant)
        }
        GroupChatCaller::Human(h) => {
            human_controls_bot_response(state, &h.staff_no, participant).await
        }
    }
}

pub async fn collect_session(
    State(state): State<HttpAppState>,
    Path(sid): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<CollectSessionRequest>,
) -> impl IntoResponse {
    let collector =
        match resolve_collector_bot(&state, &headers, &uri, body.participant.as_deref()).await {
            Ok(b) => b,
            Err(resp) => return resp,
        };
    match state
        .services
        .session_management
        .collect(&sid, &collector)
        .await
    {
        Ok(()) => Json(serde_json::json!({"collected": true, "session_id": sid})).into_response(),
        Err(e) => session_error_to_response(&e),
    }
}

pub async fn uncollect_session(
    State(state): State<HttpAppState>,
    Path(sid): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    Query(body): Query<CollectSessionRequest>,
) -> impl IntoResponse {
    let collector =
        match resolve_collector_bot(&state, &headers, &uri, body.participant.as_deref()).await {
            Ok(b) => b,
            Err(resp) => return resp,
        };
    match state
        .services
        .session_management
        .uncollect(&sid, &collector)
        .await
    {
        Ok(()) => Json(serde_json::json!({"collected": false, "session_id": sid})).into_response(),
        Err(e) => session_error_to_response(&e),
    }
}

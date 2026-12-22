use std::collections::HashSet;

use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::Value;

use bcs_domain::ActorKind;
use bcs_service_api::Session;
use bcs_service_api::types::bot_authority::BotRoleQuery;

use crate::routes::group_messages::{GroupChatCaller, resolve_group_chat_caller};
use crate::state::HttpAppState;

use super::collections::can_act_as_participant;
use super::{resolve_collector_bot, session_error_to_response, session_to_json};

// ---------------------------------------------------------------
// GET /groups/{id}/sessions
// ---------------------------------------------------------------

#[derive(Debug, Deserialize)]
pub struct ListSessionsQuery {
    #[serde(default)]
    pub status: Option<bcs_service_api::SessionStatus>,
    /// Optional search query: filters by session_title substring (case-insensitive).
    #[serde(default)]
    pub q: Option<String>,
    /// Filter sessions by participant (bot_uuid or human actor_id).
    #[serde(default)]
    pub participant: Option<String>,
    /// When true, return only sessions collected by `participant` (requires participant).
    #[serde(default)]
    pub collected: Option<bool>,
    #[serde(default)]
    pub offset: u64,
    #[serde(default = "default_limit")]
    pub limit: u64,
}

fn default_limit() -> u64 {
    20
}

pub async fn list_sessions_for_group(
    State(state): State<HttpAppState>,
    Path(group_id): Path<String>,
    Query(params): Query<ListSessionsQuery>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    // collected filter: requires participant, returns only sessions the bot
    // has collected in this group.
    if params.collected == Some(true) {
        let bot_uuid = match params.participant.as_deref() {
            Some(p) => p,
            None => {
                return (
                    StatusCode::BAD_REQUEST,
                    Json(serde_json::json!({
                        "error": "invalid_params",
                        "message": "collected filter requires participant"
                    })),
                )
                    .into_response();
            }
        };
        // Authorization: the caller must be authorized to act as (and therefore
        // view the collections of) the requested `participant` bot. A bot token
        // resolves to itself; a human caller must own the named bot. Without
        // this check any caller could enumerate any bot's collected sessions
        // in any group (BOLA).
        match resolve_collector_bot(&state, &headers, &uri, Some(bot_uuid)).await {
            Ok(authorized_bot) => {
                if authorized_bot != bot_uuid {
                    return (
                        StatusCode::FORBIDDEN,
                        Json(serde_json::json!({
                            "error": "forbidden",
                            "message": format!(
                                "caller is not authorized to view collections for bot {}",
                                bot_uuid
                            )
                        })),
                    )
                        .into_response();
                }
            }
            Err(resp) => return resp,
        }
        let collected_sessions = match state
            .services
            .session_management
            .list_collected_by_group(
                &group_id,
                bot_uuid,
                params.status,
                params.q.as_deref(),
                params.offset,
                params.limit,
            )
            .await
        {
            Ok(v) => v,
            Err(e) => return session_error_to_response(&e),
        };
        let items: Vec<Value> = collected_sessions
            .iter()
            .map(|s| {
                let mut v = session_to_json(s);
                if let Some(obj) = v.as_object_mut() {
                    // This branch only returns collected sessions, so every item
                    // is collected=true. collected_at was populated by the store.
                    obj.insert("collected".into(), Value::Bool(true));
                }
                v
            })
            .collect();
        return Json(serde_json::json!({
            "items": items,
            "group_id": group_id,
        }))
        .into_response();
    }

    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(caller) => caller,
        Err(error) => return error.into_response(),
    };
    let visible = match list_visible_sessions(&state, &group_id, &params, &caller).await {
        Ok(sessions) => sessions,
        Err(response) => return response,
    };

    let items: Vec<Value> = visible.iter().map(session_to_json).collect();

    // When the request explicitly specifies a participant, surface that
    // participant's per-session collected state on each item: collected (bool)
    // for every item, and collected_at (epoch ms) for the collected ones. When
    // no participant is given, neither field is added.
    let items: Vec<Value> = if let Some(p) = params.participant.as_deref() {
        let ids: Vec<&str> = items
            .iter()
            .filter_map(|v| v.get("id").and_then(|i| i.as_str()))
            .collect();
        let collected_map: std::collections::HashMap<String, u64> = state
            .services
            .session_management
            .collected_at_map(&ids, p)
            .await
            .unwrap_or_default()
            .into_iter()
            .collect();
        items
            .into_iter()
            .map(|mut v| {
                if let Some(obj) = v.as_object_mut() {
                    // Query the map by &str directly (String: Borrow<str>),
                    // avoiding a per-item String allocation.
                    if let Some(sid) = obj.get("id").and_then(|i| i.as_str()) {
                        if let Some(ts) = collected_map.get(sid) {
                            obj.insert("collected".into(), Value::Bool(true));
                            obj.insert("collected_at".into(), Value::from(*ts));
                        } else {
                            obj.insert("collected".into(), Value::Bool(false));
                        }
                    }
                }
                v
            })
            .collect()
    } else {
        items
    };

    Json(serde_json::json!({
        "items": items,
        "group_id": group_id,
    }))
    .into_response()
}

async fn list_visible_sessions(
    state: &HttpAppState,
    group_id: &str,
    params: &ListSessionsQuery,
    caller: &GroupChatCaller,
) -> Result<Vec<Session>, Response> {
    // A cached group detail can outlive a membership change.
    let group = state
        .services
        .group
        .read_authorization_snapshot(group_id)
        .await
        .map_err(|_| authorization_unavailable())?
        .filter(|g| g.live);
    let members = group.as_ref().map(|g| g.participants.as_slice()).unwrap_or_default();

    let actor_id = match caller {
        GroupChatCaller::Bot { bot_uuid } => bot_uuid,
        GroupChatCaller::Human(h) => &h.actor_id,
    };
    let group_bots: HashSet<_> = members
        .iter()
        .filter(|p| p.actor_kind == ActorKind::Bot)
        .map(|p| p.actor_id.as_str())
        .collect();
    let is_formal_member = members.iter().any(|p| p.actor_id == *actor_id)
        || !controlled_bots(state, caller, &group_bots).await?.is_empty();

    // For non-members the group Bot checks above already ruled out control.
    // Check any other requested actor with the same policy as collections.
    if !is_formal_member
        && let Some(id) = params.participant.as_deref()
        && (group_bots.contains(id) || !can_act_as_participant(state, caller, id).await?)
    {
        return Err((
            StatusCode::FORBIDDEN,
            Json(serde_json::json!({"error": "forbidden"})),
        )
            .into_response());
    }
    if group.is_none() {
        return Ok(Vec::new());
    }

    let sessions = state
        .services
        .session_management
        .list_by_group(
            group_id,
            params.status,
            params.offset,
            params.limit,
            params.q.as_deref(),
            params.participant.as_deref(),
        )
        .await
        .map_err(|e| session_error_to_response(&e))?;

    if is_formal_member {
        return Ok(sessions);
    }

    // Recheck the session roster even when the store applied a participant filter.
    let visible_ids = match (params.participant.as_ref(), caller) {
        (Some(id), _) => HashSet::from([id.clone()]),
        (None, GroupChatCaller::Bot { .. }) => HashSet::from([actor_id.clone()]),
        (None, GroupChatCaller::Human(_)) => {
            let session_bots = sessions
                .iter()
                .flat_map(|s| &s.participants)
                .filter(|p| p.is_bot() && !group_bots.contains(p.bot_uuid.as_str()))
                .map(|p| p.bot_uuid.as_str())
                .collect();
            let mut ids = controlled_bots(state, caller, &session_bots).await?;
            ids.insert(actor_id.clone());
            ids
        }
    };
    Ok(sessions
        .into_iter()
        .filter(|s| s.participants.iter().any(|p| visible_ids.contains(&p.bot_uuid)))
        .collect())
}

async fn controlled_bots(
    state: &HttpAppState,
    caller: &GroupChatCaller,
    bots: &HashSet<&str>,
) -> Result<HashSet<String>, Response> {
    let GroupChatCaller::Human(human) = caller else {
        return Ok(HashSet::new());
    };
    if bots.is_empty() {
        return Ok(HashSet::new());
    }
    let queries: Vec<_> = bots
        .iter()
        .map(|&id| BotRoleQuery {
            user_id: human.staff_no.clone(),
            bot_id: id.to_string(),
        })
        .collect();
    let roles = state
        .services
        .bot_authority_hook
        .roles_for(&queries)
        .await
        .map_err(|_| authorization_unavailable())?;
    if roles.len() != queries.len() {
        return Err(authorization_unavailable());
    }
    Ok(queries
        .into_iter()
        .zip(roles)
        .filter_map(|(query, role)| role.map(|_| query.bot_id))
        .collect())
}

fn authorization_unavailable() -> Response {
    (
        StatusCode::INTERNAL_SERVER_ERROR,
        Json(serde_json::json!({"error": "session authorization unavailable"})),
    )
        .into_response()
}

// ---------------------------------------------------------------
// GET /sessions/{sid}
// ---------------------------------------------------------------

pub async fn get_session_by_id(
    State(state): State<HttpAppState>,
    Path(sid): Path<String>,
) -> impl IntoResponse {
    match state.services.session_management.get(&sid).await {
        Ok(Some(mut s)) => {
            bcs_service_api::backfill_participant_names(
                state.services.registry.as_ref(),
                &mut s.participants,
            )
            .await;
            Json(session_to_json(&s)).into_response()
        }
        Ok(None) => (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({"error": "session not found"})),
        )
            .into_response(),
        Err(e) => session_error_to_response(&e),
    }
}

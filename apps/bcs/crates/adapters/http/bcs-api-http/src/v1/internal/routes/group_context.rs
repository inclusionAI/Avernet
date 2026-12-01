use axum::extract::{Extension, Query, State, rejection::QueryRejection};
use axum::http::header::CACHE_CONTROL;
use axum::response::{IntoResponse, Response};
use axum::{Json, Router, routing::get};
use bcs_service_api::application::v1::{
    ActorKind, ApplicationError, AuthenticatedCaller, GetGroupContext, GetSession,
    GroupContextRequestContext, ParticipantMode, ScopeLevel,
};
use serde::Deserialize;
use serde_json::json;

use super::collaboration_run::authenticated_human;
use crate::v1::common::{
    ApiState, Envelope, ErrorResponse, RequestId, application_error_response, invalid_request,
};

pub fn router() -> Router<ApiState> {
    Router::new()
        .route("/groupcontext/me", get(current_actor))
        .route("/groupcontext/session-entry", get(session_entry))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SessionEntryQuery {
    session_id: String,
    name: String,
}

async fn current_actor(
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
) -> Result<Response, ErrorResponse> {
    let human = authenticated_human(&caller)
        .ok_or_else(|| application_error_response(&request_id, ApplicationError::Unauthenticated))?;
    Ok((
        [(CACHE_CONTROL, "no-store")],
        Json(Envelope::success(
            20_000, "OK", json!({"actor_id": human.actor_id}), request_id.0,
        )),
    ).into_response())
}

async fn session_entry(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    query: Result<Query<SessionEntryQuery>, QueryRejection>,
) -> Result<Response, ErrorResponse> {
    let human = authenticated_human(&caller)
        .ok_or_else(|| application_error_response(&request_id, ApplicationError::Unauthenticated))?;
    let Query(query) = query.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    if query.session_id.trim().is_empty() || query.name.trim().is_empty() || query.name.chars().count() > 255 {
        return Err(invalid_request(&request_id, "A session ID and valid entry name are required"));
    }
    let service = state.group_context_service.ok_or_else(|| {
        application_error_response(&request_id, ApplicationError::internal("Group Context is not configured"))
    })?;
    let session = state.session_service.get(GetSession {
        caller,
        session_id: query.session_id.clone(),
    }).await.map_err(|error| application_error_response(&request_id, error))?;
    if !session.participants.iter().any(|participant| {
        participant.actor_id == human.actor_id
            && participant.actor_kind == ActorKind::Human
            && participant.mode == ParticipantMode::Present
    }) {
        return Err(application_error_response(
            &request_id,
            ApplicationError::forbidden("A Present Human participant is required"),
        ));
    }
    let response = service
        .get(GetGroupContext {
            actor_id: human.actor_id.clone(),
            request_context: GroupContextRequestContext {
                group_id: None,
                session_id: Some(query.session_id),
                round_id: None,
            },
            name: query.name,
            scope_levels: Some(vec![ScopeLevel::Session]),
            limit: Some(1),
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    let entry = response.items.into_iter().next().ok_or_else(|| {
        application_error_response(&request_id, ApplicationError::not_found("not_found", "Session context entry not found"))
    })?;
    Ok((
        [(CACHE_CONTROL, "no-store")],
        Json(Envelope::success(
            20_000, "OK", json!({"actor_id": human.actor_id, "content": entry.content}), request_id.0,
        )),
    ).into_response())
}

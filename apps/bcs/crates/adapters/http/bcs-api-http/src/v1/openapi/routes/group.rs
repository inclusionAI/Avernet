use axum::Router;
use axum::extract::rejection::{JsonRejection, PathRejection, QueryRejection};
use axum::extract::{Extension, Json, Path, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post};
use bcs_service_api::application::v1::{
    AddGroupParticipant, AuthenticatedCaller, CreateGroup, DeleteGroup, DeleteGroupParticipant,
    EventSubscription, GetGroup, GroupDetail, GroupPatch, ListGroups, ListPublicGroups,
    DisableGroupA2a, UpdateGroup, UpdateGroupParticipant,
};
use serde::Serialize;

use crate::v1::common::{
    ApiState, Envelope, ErrorResponse, RequestId, application_error_response, invalid_request,
};
use crate::v1::openapi::dto::group::{
    AddParticipantRequest, CreateGroupRequest, DeleteGroupQuery, ListGroupsQuery,
    ListPublicGroupsQuery, UpdateGroupRequest, UpdateParticipantRequest,
};

pub fn router() -> Router<ApiState> {
    Router::new()
        .route("/groups", get(list_groups).post(create_group))
        .route("/public-groups", get(list_public_groups))
        .route(
            "/groups/{group_id}",
            get(get_group).patch(update_group).delete(delete_group),
        )
        .route(
            "/groups/{group_id}/participants",
            post(add_group_participant),
        )
        .route(
            "/groups/{group_id}/participants/{actor_id}",
            delete(remove_group_participant).patch(update_group_participant),
        )
}

async fn list_groups(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    query: Result<Query<ListGroupsQuery>, QueryRejection>,
) -> Result<Response, ErrorResponse> {
    let Query(query) = query.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let membership = query.membership_filter();
    let kind = query.kind_filter();
    let sort = query.sort_filter();
    let result = state
        .group_service
        .list_groups(ListGroups {
            caller,
            view_bot_id: query.view_bot_id,
            offset: query.offset,
            limit: query.limit,
            q: query.q,
            visibility: query.visibility,
            membership,
            kind,
            strategy: query.strategy,
            sort,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

async fn list_public_groups(
    State(state): State<ApiState>,
    Extension(_caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    query: Result<Query<ListPublicGroupsQuery>, QueryRejection>,
) -> Result<Response, ErrorResponse> {
    let Query(query) = query.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let result = state
        .group_service
        .list_public_groups(ListPublicGroups {
            offset: query.offset,
            limit: query.limit,
            q: query.q,
            strategy: query.strategy,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

pub(crate) async fn create_group(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    body: Result<Json<CreateGroupRequest>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let Json(body) = body.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let (group, event_subscriptions) = body
        .into_parts()
        .map_err(|error| application_error_response(&request_id, error))?;
    let result = state
        .group_service
        .create_with_event_subscriptions(CreateGroup { caller, group }, event_subscriptions)
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    let (status, code, message) = if result.created {
        (StatusCode::CREATED, 20_100, "Created")
    } else {
        (StatusCode::OK, 20_000, "OK")
    };
    Ok((
        status,
        Json(Envelope::success(
            code,
            message,
            CreateGroupResponse {
                group: result.group,
                initial_session_id: result.initial_session_id,
                initial_run: result.initial_run,
                event_subscriptions: result.event_subscriptions,
            },
            request_id.0,
        )),
    )
        .into_response())
}

#[derive(Serialize)]
struct CreateGroupResponse {
    #[serde(flatten)]
    group: GroupDetail,
    #[serde(skip_serializing_if = "Option::is_none")]
    initial_session_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    initial_run: Option<bcs_service_api::InitialGroupRun>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    event_subscriptions: Vec<EventSubscription>,
}

async fn get_group(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Response, ErrorResponse> {
    let Path(group_id) = path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let result = state
        .group_service
        .get(GetGroup { caller, group_id })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

async fn update_group(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<String>, PathRejection>,
    body: Result<Json<UpdateGroupRequest>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let Path(group_id) = path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let Json(body) = body.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let patch: GroupPatch = body.into();
    if patch.is_a2a_withdrawal_only() {
        // Standalone A2A withdrawal (spec §3 switch constraint 2): after the
        // ordinary parse/auth gates this request disables the switch
        // without a StateMachine definition/Runner and returns the
        // withdrawal receipt inside the management envelope.
        let receipt = state
            .group_service
            .disable_a2a(DisableGroupA2a { caller, group_id })
            .await
            .map_err(|error| application_error_response(&request_id, error))?;
        return Ok((
            StatusCode::OK,
            Json(Envelope::success(20_000, "OK", receipt, request_id.0)),
        )
            .into_response());
    }
    let result = state
        .group_service
        .update(UpdateGroup {
            caller,
            group_id,
            patch,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

async fn delete_group(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<DeleteGroupQuery>, QueryRejection>,
) -> Result<Response, ErrorResponse> {
    let Path(group_id) = path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let Query(query) = query.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let result = state
        .group_service
        .delete(DeleteGroup {
            caller,
            group_id,
            acting_bot_id: query.acting_bot_id,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

async fn add_group_participant(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<String>, PathRejection>,
    body: Result<Json<AddParticipantRequest>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let Path(group_id) = path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let Json(body) = body.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let result = state
        .group_service
        .add_participant(AddGroupParticipant {
            caller,
            group_id,
            actor_id: body.actor_id,
            message_view_scope: body.message_view_scope,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

async fn update_group_participant(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<(String, String)>, PathRejection>,
    body: Result<Json<UpdateParticipantRequest>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let Path((group_id, actor_id)) =
        path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let Json(body) = body.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    if body.mode.is_none() && body.message_view_scope.is_none() {
        return Err(invalid_request(
            &request_id,
            "At least one of mode or message_view_scope must be provided",
        ));
    }
    let result = state
        .group_service
        .update_participant(UpdateGroupParticipant {
            caller,
            group_id,
            actor_id,
            mode: body.mode,
            message_view_scope: body.message_view_scope,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

async fn remove_group_participant(
    State(state): State<ApiState>,
    Extension(caller): Extension<AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<(String, String)>, PathRejection>,
) -> Result<Response, ErrorResponse> {
    let Path((group_id, actor_id)) =
        path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let result = state
        .group_service
        .delete_participant(DeleteGroupParticipant {
            caller,
            group_id,
            actor_id,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        Json(Envelope::success(20_000, "OK", result, request_id.0)),
    )
        .into_response())
}

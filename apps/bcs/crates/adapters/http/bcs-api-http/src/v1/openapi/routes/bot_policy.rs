//! Dedicated Owner-only public-group policy routes.
//!
//! `/bots/{bot_id}/policy` is mounted only on the protected Collaboration
//! surface: no anonymous, internal, or native-browser alias is registered.
//! Both operations return the dedicated view (`bot_id` plus the saved
//! boolean) and never expose the underlying profile.

use std::sync::Arc;

use axum::Router;
use axum::extract::rejection::{JsonRejection, PathRejection};
use axum::extract::{Extension, Json, Path, State};
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use bcs_service_api::application::v1::ApplicationError;
use bcs_service_api::application::v1::bot_policy::{
    BotPolicyService, GetBotPolicy, PatchBotPolicy,
};

use crate::v1::common::{
    ApiState, Envelope, ErrorResponse, RequestId, application_error_response, invalid_request,
};
use crate::v1::openapi::dto::bot_policy::PatchBotPolicyRequest;

pub fn router() -> Router<ApiState> {
    Router::new().route(
        "/bots/{bot_id}/policy",
        get(get_policy)
            .patch(patch_policy)
            // Explicit override of Axum's HEAD -> GET fallback: a HEAD here
            // must never read (or initialize) the policy.
            .head(|| async { StatusCode::METHOD_NOT_ALLOWED }),
    )
}

fn service(
    state: &ApiState,
    request_id: &RequestId,
) -> Result<Arc<dyn BotPolicyService>, ErrorResponse> {
    state.bot_policy_service.clone().ok_or_else(|| {
        application_error_response(
            request_id,
            ApplicationError::internal("Bot policy V1 service is not configured"),
        )
    })
}

async fn get_policy(
    State(state): State<ApiState>,
    Extension(caller): Extension<bcs_service_api::application::v1::AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<String>, PathRejection>,
) -> Result<Response, ErrorResponse> {
    let Path(bot_id) = path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let view = service(&state, &request_id)?
        .get_policy(GetBotPolicy { caller, bot_id })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        [(header::CACHE_CONTROL, "no-store")],
        Json(Envelope::success(20_000, "OK", view, request_id.0)),
    )
        .into_response())
}

async fn patch_policy(
    State(state): State<ApiState>,
    Extension(caller): Extension<bcs_service_api::application::v1::AuthenticatedCaller>,
    Extension(request_id): Extension<RequestId>,
    path: Result<Path<String>, PathRejection>,
    body: Result<Json<PatchBotPolicyRequest>, JsonRejection>,
) -> Result<Response, ErrorResponse> {
    let Path(bot_id) = path.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    // A rejected body never reaches the application service.
    let Json(body) = body.map_err(|error| invalid_request(&request_id, error.body_text()))?;
    let PatchBotPolicyRequest::Set {
        allow_public_workflow_usage,
    } = body;
    let view = service(&state, &request_id)?
        .patch_policy(PatchBotPolicy {
            caller,
            bot_id,
            allow_public_workflow_usage,
        })
        .await
        .map_err(|error| application_error_response(&request_id, error))?;
    Ok((
        StatusCode::OK,
        [(header::CACHE_CONTROL, "no-store")],
        Json(Envelope::success(20_000, "OK", view, request_id.0)),
    )
        .into_response())
}

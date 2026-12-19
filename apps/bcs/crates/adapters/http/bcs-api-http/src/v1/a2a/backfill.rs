//! Collection action: regenerate documents from saved Bot profiles, not URLs.
use super::{service, transport::{self, bearer, body, reply}};
use crate::v1::common::{ApiState, RequestId};
use axum::{Router, extract::{DefaultBodyLimit, Extension, Path, Request, State}, http::StatusCode, middleware, response::Response, routing::post};
use bcs_service_api::application::{a2a_bot::BackfillAgentCardsCommand, v1::ApplicationError};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    bot_ids: Vec<String>,
}

/// Provider Bot profile operation, mounted separately from explicit Card management.
pub(super) fn router() -> Router<ApiState> {
    Router::new()
        .route("/providers/{provider_id}/bots:backfill", post(handle))
        .layer(DefaultBodyLimit::max(2 * 1024 * 1024))
        .layer(middleware::from_fn(transport::boundary))
}

async fn handle(State(state): State<ApiState>, Path(provider_id): Path<String>, Extension(id): Extension<RequestId>, request: Request) -> Response {
    reply(&id, StatusCode::OK, execute(&state, provider_id, request).await)
}

async fn execute(state: &ApiState, provider_id: String, request: Request) -> Result<serde_json::Value, ApplicationError> {
    let (parts, request_body) = request.into_parts();
    let provider_admin_token = bearer(&parts.headers)?;
    let service = service(state)?;
    let bytes = axum::body::to_bytes(request_body, 2 * 1024 * 1024).await
        .map_err(|_| ApplicationError::payload_too_large("request_too_large", "AgentCard management request exceeds 2 MiB"))?;
    let input: Input = body(&parts.headers, &bytes)?;
    let result = service.backfill(BackfillAgentCardsCommand { provider_id, provider_admin_token, bot_ids: input.bot_ids }).await?;
    serde_json::to_value(result).map_err(|_| ApplicationError::internal("Unable to encode AgentCard backfill result"))
}

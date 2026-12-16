//! Collection action: regenerate documents from saved Bot profiles, not URLs.
use super::{service, transport::{bearer, body, protocol_error, reply}};
use crate::v1::common::{ApiState, RequestId};
use axum::{extract::{Extension, Request, State}, http::{Method, StatusCode}, response::Response};
use bcs_service_api::application::{a2a_bot::BackfillAgentCardsCommand, v1::ApplicationError};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    bot_ids: Vec<String>,
}

pub(super) async fn handle(State(state): State<ApiState>, Extension(id): Extension<RequestId>, request: Request) -> Response {
    if request.method() != Method::POST {
        return protocol_error(&id, StatusCode::METHOD_NOT_ALLOWED, "method_not_allowed");
    }
    reply(&id, StatusCode::OK, execute(&state, request).await)
}

async fn execute(state: &ApiState, request: Request) -> Result<serde_json::Value, ApplicationError> {
    let (parts, request_body) = request.into_parts();
    let provider_admin_token = bearer(&parts.headers)?;
    let service = service(state)?;
    let bytes = axum::body::to_bytes(request_body, 2 * 1024 * 1024).await
        .map_err(|_| ApplicationError::payload_too_large("request_too_large", "AgentCard management request exceeds 2 MiB"))?;
    let input: Input = body(&parts.headers, &bytes)?;
    let result = service.backfill(BackfillAgentCardsCommand { provider_admin_token, bot_ids: input.bot_ids }).await?;
    serde_json::to_value(result).map_err(|_| ApplicationError::internal("Unable to encode AgentCard backfill result"))
}

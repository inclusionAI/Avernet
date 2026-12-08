//! Compatibility identity boundary for the v1 delivery routes. Keep Bot-token
//! precedence and Human extraction identical to the Session chat endpoints.
use axum::http::{HeaderMap, StatusCode, Uri};
use bcs_api_http::MessageDeliveryCallerResolver;
use bcs_service_api::{CallerContext, application::v1::ApplicationError};

use super::group_messages::{group_chat_caller_context, resolve_group_chat_caller};
use crate::state::HttpAppState;

#[async_trait::async_trait]
impl MessageDeliveryCallerResolver for HttpAppState {
    async fn resolve(&self, headers: &HeaderMap, uri: &Uri) -> Result<CallerContext, ApplicationError> {
        resolve_group_chat_caller(self, headers, uri).await
            .map(|caller| group_chat_caller_context(&caller))
            .map_err(|error| match error.status() {
                StatusCode::BAD_REQUEST => ApplicationError::invalid("invalid_request", "Invalid caller credentials"),
                StatusCode::UNAUTHORIZED => ApplicationError::Unauthenticated,
                StatusCode::FORBIDDEN => ApplicationError::forbidden("Forbidden"),
                _ => ApplicationError::unavailable("service_unavailable", "Caller verification unavailable"),
            })
    }
}

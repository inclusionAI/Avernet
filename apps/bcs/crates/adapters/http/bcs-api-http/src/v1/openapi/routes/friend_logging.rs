//! Runs inside principal verification; never interprets raw identity headers or
//! the requested/managed Bot as the authenticated caller.
use axum::{extract::Request, middleware::Next, response::Response};
use bcs_service_api::application::v1::AuthenticatedCaller;
use bcs_service_api::types::edge_log::{EdgeLogContext, EdgeLogSubject, with_edge_log_context};
use crate::v1::common::RequestId;
use bcs_network_tracing::HttpServerTraceId;

pub(super) async fn with_friend_logging(request: Request, next: Next) -> Response {
    let subject = request.extensions().get::<AuthenticatedCaller>().and_then(|caller| {
        if let Some(bot) = &caller.bot {
            Some(EdgeLogSubject::Bot(bot.bot_uuid.clone()))
        } else {
            caller.user.as_ref().map(|user| EdgeLogSubject::User(user.id.clone()))
        }
    });
    let context = EdgeLogContext {
        request_id: request.extensions().get::<RequestId>().map(|id| id.0.clone()),
        trace_id: request.extensions().get::<HttpServerTraceId>()
            .map(|id| id.0.clone()).filter(|id| !id.is_empty()),
        subject,
    };
    with_edge_log_context(context, next.run(request)).await
}

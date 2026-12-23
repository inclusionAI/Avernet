use axum::extract::Request;
use axum::middleware::Next;
use axum::response::Response;
use bcs_network_tracing::HttpServerTraceId;
use serde::Serialize;

tokio::task_local! {
    static RESPONSE_TRACE_ID: Option<HttpServerTraceId>;
}

/// Scope V1 response envelopes to the trace selected at HTTP ingress.
pub async fn with_response_trace_id(request: Request, next: Next) -> Response {
    let trace_id = request.extensions().get::<HttpServerTraceId>().cloned();
    RESPONSE_TRACE_ID.scope(trace_id, next.run(request)).await
}

#[derive(Debug, Serialize)]
pub struct Envelope<T> {
    pub code: u32,
    pub message: String,
    pub data: T,
    pub request_id: String,
    #[serde(rename = "traceId", skip_serializing_if = "Option::is_none")]
    pub trace_id: Option<String>,
}

impl<T> Envelope<T> {
    pub fn success(
        code: u32,
        message: impl Into<String>,
        data: T,
        request_id: impl Into<String>,
    ) -> Self {
        Self::new(code, message, data, request_id)
    }

    pub(super) fn new(
        code: u32,
        message: impl Into<String>,
        data: T,
        request_id: impl Into<String>,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            data,
            request_id: request_id.into(),
            trace_id: RESPONSE_TRACE_ID
                .try_with(|id| id.as_ref().map(|id| id.0.clone()))
                .ok()
                .flatten(),
        }
    }
}

/// Optional structured error details.
///
/// Only protocols that explicitly promise the detail (the V1 Group
/// update/member-add paths) populate it. The field is omitted entirely when
/// absent so existing consumers keep the original envelope shape.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct BlockingBotDetails {
    pub blocking_bot_ids: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct ErrorData {
    pub error_code: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub details: Option<BlockingBotDetails>,
}

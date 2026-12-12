//! A2A binding contracts. The application supplies frozen routing and call credentials.
use crate::{Client, Events};
use async_trait::async_trait;
use bcs_app_identity_api::OutboundAppIdentity;
use bcs_service_api::{RedactedToken, ServiceResult, types::a2a_bot::A2aInterface};
use std::{sync::Arc, time::Duration};

pub const DEDUP_EXTENSION: &str =
    "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/message-dedup/v1.md";
pub const NOT_CONNECTED: &str = "A2A connection not established";
pub const ADDRESS_REJECTED: &str = "A2A address rejected";
pub const REQUEST_INVALID: &str = "A2A request cannot be encoded";

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct A2aCallContext {
    pub bot_id: String,
    pub provider_id: String,
    pub run_id: String,
}

/// Immutable provider-scoped input to a single SDK operation; credentials are redacted.
#[derive(Clone)]
pub struct HttpCallTarget {
    pub chat_gateway: bool,
    pub interface: A2aInterface,
    pub context: A2aCallContext,
    pub deadline_ms: u64,
    pub bearer: Option<RedactedToken>,
    pub extensions: String,
    pub test_user: Option<(String, RedactedToken)>,
    pub identity: Option<Arc<dyn OutboundAppIdentity>>,
}

/// Configured standard gRPC routes; mesh selection and channel creation stay in the adapter.
pub trait GrpcRoutes: Send + Sync {
    fn supports(&self, url: &str) -> bool;
    fn service_name(&self, _url: &str) -> Option<&str> { None }
    fn fingerprint(&self, url: &str) -> ServiceResult<String>;
    fn client(
        &self,
        interface: &A2aInterface,
        bearer: Option<&str>,
        extensions: &str,
        timeout: Duration,
    ) -> ServiceResult<Arc<dyn Client>>;
}

/// Evidence that this operation failed before it could reach the peer.
pub fn not_sent() -> a2a::A2AError {
    a2a::A2AError::internal(NOT_CONNECTED)
}

#[async_trait]
pub trait HttpDeliveryPeer: Send + Sync {
    /// Check that the frozen call inputs can form wire headers before reserving the Run.
    /// This must perform no network I/O or application-identity lookup.
    fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()>;
    async fn send_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<a2a::SendMessageResponse, a2a::A2AError>;
    async fn send_streaming_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<Events, a2a::A2AError>;
    async fn get_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::GetTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError>;
    async fn cancel_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::CancelTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError>;
    async fn subscribe_to_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<Events, a2a::A2AError>;
}

pub const DESTINATION_REJECTED: &str = "A2A application identity destination rejected";
pub const CREDENTIAL_UNAVAILABLE: &str = "A2A application credential unavailable";
pub const INVALID_CREDENTIAL: &str = "A2A application credential header invalid";

pub fn identity_failure(error: &a2a::A2AError) -> Option<&'static str> {
    // Only the local HTTP adapter emits these messages. Remote decoders
    // replace peer messages with fixed diagnostics.
    match error.message.as_str() {
        DESTINATION_REJECTED => Some(DESTINATION_REJECTED),
        CREDENTIAL_UNAVAILABLE => Some(CREDENTIAL_UNAVAILABLE),
        INVALID_CREDENTIAL => Some(INVALID_CREDENTIAL),
        _ => None,
    }
}

pub fn submission_failure(error: &a2a::A2AError) -> &'static str {
    if identity_failure(error).is_some() {
        return "identity_not_sent";
    }
    match error.message.as_str() {
        NOT_CONNECTED => "connection_not_established",
        "A2A subscription connection failed" => "request_interrupted",
        "A2A subscription header timeout" => "response_header_timeout",
        "A2A error response incomplete"
        | "RPC error response incomplete"
        | "A2A subscription interrupted" => "body_read_error",
        "A2A error response timed out" | "RPC error response timed out" => "body_read_timeout",
        "submission ended before first Task" => "missing_first_event",
        "A2A subscription ended mid-event" => "incomplete_sse_event",
        "A2A JSON-RPC failure" => "jsonrpc_error",
        _ if error.code == a2a::error_code::INVALID_AGENT_RESPONSE => "invalid_agent_response",
        _ if error.code == a2a::error_code::PARSE_ERROR => "invalid_sse_event",
        _ => "a2a_error",
    }
}

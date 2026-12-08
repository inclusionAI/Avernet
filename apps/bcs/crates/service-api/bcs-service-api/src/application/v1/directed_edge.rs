use async_trait::async_trait;
pub use crate::types::directed_edge::{DirectedEdgeAction, DirectedEdgeResult, DirectedEdgeState, DirectedEdgeOutcome};
use super::ApplicationError;

/// Credential-bearing ingress request: intentionally not Debug/Serialize.
pub struct DirectedEdgeRequest {
    pub provider_admin_token: String,
    pub from_bot_id: String,
    pub to_bot_id: String,
    pub request_id: String,
    pub trace_id: String,
}

#[async_trait]
pub trait DirectedEdgeService: Send + Sync {
    async fn execute(&self, request: DirectedEdgeRequest, action: DirectedEdgeAction) -> Result<DirectedEdgeResult, ApplicationError>;
}

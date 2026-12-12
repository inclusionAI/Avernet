use async_trait::async_trait;
use crate::types::directed_edge::{DirectedEdgeAction, DirectedEdgeCommand, DirectedEdgeResult};
use crate::ServiceResult;

/// One environment-scoped consistency boundary for default-profile and edge writes.
#[async_trait]
pub trait DirectedEdgeRepoPort: Send + Sync {
    async fn execute(&self, command: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<DirectedEdgeResult>;
}

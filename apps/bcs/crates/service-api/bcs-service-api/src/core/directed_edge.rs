use async_trait::async_trait;
use crate::types::directed_edge::{DirectedEdgeAction, DirectedEdgeCommand, DirectedEdgeResult};
use crate::ServiceResult;

#[async_trait]
pub trait DirectedEdgeCoreService: Send + Sync {
    async fn execute(&self, command: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<DirectedEdgeResult>;
}

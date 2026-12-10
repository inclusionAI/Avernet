//! Transport-independent directed relationship validation and repository delegation.
use std::sync::Arc;
use async_trait::async_trait;
use bcs_service_api::{ServiceError, ServiceResult};
use bcs_service_api::core::directed_edge::DirectedEdgeCoreService;
use bcs_service_api::port::repo::directed_edge::DirectedEdgeRepoPort;
use bcs_service_api::types::directed_edge::*;

pub struct DirectedEdgeCore { repo: Arc<dyn DirectedEdgeRepoPort> }
impl DirectedEdgeCore {
    pub fn new(repo: Arc<dyn DirectedEdgeRepoPort>) -> Self { Self { repo } }
}
#[async_trait]
impl DirectedEdgeCoreService for DirectedEdgeCore {
    async fn execute(&self, command: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<DirectedEdgeResult> {
        let invalid_id = |id: &str| id.is_empty() || id.len() > 256 || id.trim() != id
            || id.starts_with("human_") || id.chars().any(char::is_control);
        if invalid_id(&command.from_bot_id) || invalid_id(&command.to_bot_id) || command.from_bot_id == command.to_bot_id {
            return Err(ServiceError::InvalidOperation { message: "Two distinct Bot IDs are required".into(), request_id: None });
        }
        self.repo.execute(command, action).await
    }
}

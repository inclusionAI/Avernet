//! Provider-admin directed management: application authentication, core validation,
//! and the injected atomic repository. No transport or DB plugin dependency.
use std::{sync::Arc, time::Instant};
use async_trait::async_trait;
use bcs_service_api::{ProviderCoreService, ServiceError, ServiceResult};
use bcs_service_api::application::v1::{ApplicationError, directed_edge::{DirectedEdgeRequest, DirectedEdgeService}};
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

pub struct DirectedEdgeManagement {
    providers: Arc<dyn ProviderCoreService>,
    core: Arc<dyn DirectedEdgeCoreService>,
    env: String,
}
impl DirectedEdgeManagement {
    pub fn new(providers: Arc<dyn ProviderCoreService>, core: Arc<dyn DirectedEdgeCoreService>, env: String) -> Self {
        Self { providers, core, env }
    }
}
#[async_trait]
impl DirectedEdgeService for DirectedEdgeManagement {
    async fn execute(&self, request: DirectedEdgeRequest, action: DirectedEdgeAction) -> Result<DirectedEdgeResult, ApplicationError> {
        let start = Instant::now();
        let mut provider_id = None;
        let result = async {
            let provider = self.providers.authenticate_provider_admin(&request.provider_admin_token).await.map_err(map_error)?;
            if provider.disabled { return Err(ApplicationError::Unauthenticated); }
            provider_id = Some(provider.provider_id.clone());
            self.core.execute(&DirectedEdgeCommand {
                from_bot_id: request.from_bot_id.clone(), to_bot_id: request.to_bot_id.clone(),
                provider_id: provider.provider_id, request_id: request.request_id.clone(), trace_id: request.trace_id.clone(),
            }, action).await.map_err(map_error)
        }.await;
        // No token, request Debug or raw dependency error is ever logged.
        let (status, change, error_kind) = match &result {
            Ok(value) => ("success", value.outcome.map(|o| o.as_str()).unwrap_or("none"), "none"),
            Err(ApplicationError::Unauthenticated) => ("failed", "none", "unauthenticated"),
            Err(ApplicationError::Forbidden(_)) => ("failed", "none", "forbidden"),
            Err(ApplicationError::InvalidInput {..}) => ("failed", "none", "invalid_request"),
            Err(_) => ("failed", "unknown", "internal"),
        };
        tracing::info!(target: "bcs_directed_edges", operation = action.as_str(),
            from_id = ?request.from_bot_id, to_id = ?request.to_bot_id, env = %self.env,
            providerId = provider_id.as_deref().unwrap_or("missing"),
            actor_id = provider_id.as_deref().unwrap_or("missing"),
            caller_type = if provider_id.is_some() { "provider" } else { "missing" }, request_id = %request.request_id,
            traceId = %request.trace_id, result = status, change, error_kind,
            elapsed_ms = start.elapsed().as_millis() as u64, "directed relationship request completed");
        result
    }
}
fn map_error(error: ServiceError) -> ApplicationError {
    match error {
        ServiceError::Unauthorized(_) => ApplicationError::Unauthenticated,
        ServiceError::Forbidden(message) => ApplicationError::Forbidden(message),
        ServiceError::InvalidOperation { message, .. } => ApplicationError::invalid("invalid_request", message),
        _ => ApplicationError::internal("Directed relationship operation failed"),
    }
}

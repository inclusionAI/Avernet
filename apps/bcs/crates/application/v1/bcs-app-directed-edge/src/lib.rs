//! Provider-admin application boundary; Core and storage are injected contracts.
use std::{sync::Arc, time::Instant};
use async_trait::async_trait;
use bcs_edge_log_context::{current_edge_log_context, with_edge_log_context, EdgeLogSubject};
use bcs_service_api::{ProviderCoreService, ServiceError};
use bcs_service_api::application::v1::{ApplicationError, directed_edge::{DirectedEdgeRequest, DirectedEdgeService}};
use bcs_service_api::core::directed_edge::DirectedEdgeCoreService;
use bcs_service_api::types::directed_edge::*;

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
        let mut context = current_edge_log_context();
        // Ambient attribution is never evidence of Provider authentication.
        context.subject = None;
        let result = async {
            let provider = self.providers.authenticate_provider_admin(&request.provider_admin_token).await.map_err(map_error)?;
            if provider.disabled { return Err(ApplicationError::Unauthenticated); }
            context.subject = Some(EdgeLogSubject::Provider(provider.provider_id.clone()));
            with_edge_log_context(context.clone(), self.core.execute(&DirectedEdgeCommand {
                from_bot_id: request.from_bot_id.clone(), to_bot_id: request.to_bot_id.clone(),
                provider_id: provider.provider_id,
            }, action)).await.map_err(map_error)
        }.await;
        // Only confirmed relationship transitions belong in the audit output.
        if let Err(error) = &result {
            tracing::warn!(target: "bcs_business_warning", operation = action.as_str(),
                from_id = ?request.from_bot_id, to_id = ?request.to_bot_id, env = %self.env,
                providerId = context.provider_id(), actor_id = %context.actor_id(),
                caller_type = context.caller_type(), request_id = context.request_id(),
                traceId = context.trace_id.as_deref().unwrap_or("missing"), result = "failed",
                error_kind = application_error_kind(error), elapsed_ms = start.elapsed().as_millis() as u64,
                "directed relationship request failed");
            return result;
        }
        let change = match &result {
            Ok(value) => match value.outcome {
                Some(DirectedEdgeOutcome::Created | DirectedEdgeOutcome::Reactivated | DirectedEdgeOutcome::Revoked) => value.outcome.map(|o| o.as_str()),
                _ => None,
            },
            Err(_) => None,
        };
        let Some(change) = change else { return result; };
        tracing::info!(target: "bcs_directed_edges", operation = action.as_str(),
            from_id = ?request.from_bot_id, to_id = ?request.to_bot_id, env = %self.env,
            providerId = context.provider_id(),
            actor_id = %context.actor_id(),
            caller_type = context.caller_type(), request_id = context.request_id(),
            traceId = context.trace_id.as_deref().unwrap_or("missing"), result = "success", change,
            elapsed_ms = start.elapsed().as_millis() as u64, "directed relationship request completed");
        result
    }
}
fn application_error_kind(error: &ApplicationError) -> &'static str {
    match error {
        ApplicationError::Unauthenticated => "unauthenticated",
        ApplicationError::Forbidden(_) => "forbidden",
        ApplicationError::InvalidInput { .. } => "invalid_request",
        _ => "internal",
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

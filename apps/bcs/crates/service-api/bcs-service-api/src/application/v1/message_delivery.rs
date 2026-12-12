//! V1 delivery operations over the existing authorized message flow.
use std::sync::Arc;

use super::ApplicationError;
use crate::application::MessageFlowService;
use crate::application::message_delivery::{
    CancelMessageDeliveryCommand, CancelMessageDeliveryResult, DeliveryStatusQuery,
    DeliveryStatusView, ResolveMessageDeliveryCommand,
};
use crate::types::ServiceError;

#[derive(Clone)]
pub struct MessageDeliveryOperations(Arc<dyn MessageFlowService>);

impl MessageDeliveryOperations {
    pub fn new(flow: Arc<dyn MessageFlowService>) -> Self {
        Self(flow)
    }

    pub async fn query(
        &self,
        query: DeliveryStatusQuery,
    ) -> Result<Vec<DeliveryStatusView>, MessageDeliveryError> {
        self.0
            .query_message_deliveries(query)
            .await
            .map_err(delivery_error)
    }

    pub async fn cancel(
        &self,
        command: CancelMessageDeliveryCommand,
    ) -> Result<Vec<CancelMessageDeliveryResult>, MessageDeliveryError> {
        self.0
            .cancel_message_deliveries(command)
            .await
            .map_err(delivery_error)
    }

    pub async fn resolve(
        &self,
        command: ResolveMessageDeliveryCommand,
    ) -> Result<DeliveryStatusView, MessageDeliveryError> {
        self.0
            .resolve_message_delivery(command)
            .await
            .map_err(delivery_error)
    }
}

#[derive(Debug)]
pub struct MessageDeliveryError {
    pub public: ApplicationError,
    /// For server-side diagnostics correlated with the request ID, never for serialization.
    pub diagnostic: String,
}

fn delivery_error(error: ServiceError) -> MessageDeliveryError {
    let public = match &error {
        ServiceError::Unauthorized(_) => ApplicationError::Unauthenticated,
        ServiceError::Forbidden(_) => ApplicationError::forbidden("Forbidden"),
        ServiceError::SessionNotFound(_) => {
            ApplicationError::not_found("session_not_found", "Session not found")
        }
        ServiceError::GroupNotFound(_) => {
            ApplicationError::not_found("group_not_found", "Group not found")
        }
        ServiceError::InvalidOperation { .. } => {
            ApplicationError::invalid("invalid_request", "Invalid delivery request")
        }
        ServiceError::Conflict(_) => {
            ApplicationError::conflict("conflict", "Delivery state conflict")
        }
        _ => ApplicationError::unavailable("service_unavailable", "Message delivery unavailable"),
    };
    MessageDeliveryError {
        public,
        diagnostic: format!("{error:?}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deny_reason_is_available_for_logs_but_not_for_the_public_error() {
        let error = delivery_error(ServiceError::Forbidden(
            "session membership required".into(),
        ));
        assert!(error.diagnostic.contains("session membership required"));
        assert!(
            matches!(error.public, ApplicationError::Forbidden(ref message) if message == "Forbidden")
        );
    }
}

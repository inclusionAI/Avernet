//! Attach deployment credentials at the A2A HTTP send boundary.

use std::sync::Arc;

use a2a::A2AError;
use bcs_app_identity_api::OutboundAppIdentity;
use bcs_a2a_client_support::apply_identity;
use bcs_network_tracing::{ClientWithDefaults, RequestWithDefaults};

pub(super) struct HttpClient {
    pub(super) transport: ClientWithDefaults<reqwest::Client>,
    identity: Option<(Arc<dyn OutboundAppIdentity>, String)>,
}

impl HttpClient {
    pub(super) fn new(transport: ClientWithDefaults<reqwest::Client>) -> Self {
        Self { transport, identity: None }
    }

    #[cfg(any(test, feature = "e2e-http"))]
    pub(super) fn with_identity(
        mut self,
        policy: Arc<dyn OutboundAppIdentity>,
        provider_id: String,
    ) -> Self {
        self.identity = Some((policy, provider_id));
        self
    }

    pub(super) async fn send_observed(
        &self,
        request: RequestWithDefaults<reqwest::RequestBuilder>,
        connection_error: &'static str,
        guard: &mut crate::digest::DigestGuard,
    ) -> Result<reqwest::Response, A2AError> {
        let result = self.send_inner(request, connection_error, guard).await;
        guard.observe_err(result)
    }

    async fn send_inner(
        &self,
        request: RequestWithDefaults<reqwest::RequestBuilder>,
        connection_error: &'static str,
        guard: &mut crate::digest::DigestGuard,
    ) -> Result<reqwest::Response, A2AError> {
        let mut request = request.build().map_err(|_| A2AError::internal(connection_error))?;
        guard.set_req_bytes(request.body().and_then(|body| body.as_bytes()).map_or(0, |b| b.len()));
        let origin = request.url().origin().ascii_serialization();
        apply_identity(request.headers_mut(), self.identity.as_ref().map(|(p, id)| (p.as_ref(), id.as_str())), &origin)?;
        // Keeps whether a connection was established at all (see `transport_error`):
        // a connect failure becomes `NOT_CONNECTED` (certainly not sent), any
        // other failure the generic `connection_error` (outcome unknown).
        let (result, correlation) = self.transport.execute_traced_with_correlation(request).await;
        if let Some(correlation) = correlation { guard.set_log_correlation(&correlation); }
        let response = result.map_err(|error| {
            let (rc, ec) = crate::digest::classify_reqwest_error(&error);
            guard.finish_err(rc, ec);
            crate::transport_error::send_failure(&error, connection_error)
        })?;
        Ok(response)
    }
}

#[cfg(test)]
mod tests;

//! Shared request tracing and transport errors for the A2A HTTP bindings.

use a2a::A2AError;
use bcs_network_tracing::{ClientWithDefaults, RequestWithDefaults};

pub(super) struct HttpClient {
    pub(super) transport: ClientWithDefaults<reqwest::Client>,
}

impl HttpClient {
    pub(super) fn new(transport: ClientWithDefaults<reqwest::Client>) -> Self {
        Self { transport }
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
        let request = request.build().map_err(|_| A2AError::internal(connection_error))?;
        guard.set_req_bytes(request.body().and_then(|body| body.as_bytes()).map_or(0, |b| b.len()));
        // Keeps whether a connection was established at all (see `transport_error`):
        // a connect failure becomes `NOT_CONNECTED` (certainly not sent), any
        // other failure the generic `connection_error` (outcome unknown).
        let (result, correlation) = self.transport.execute_traced_with_correlation(request).await;
        if let Some(correlation) = correlation { guard.set_log_correlation(&correlation); }
        result.map_err(|error| {
            let (rc, ec) = crate::digest::classify_reqwest_error(&error);
            guard.finish_err(rc, ec);
            crate::transport_error::send_failure(&error, connection_error)
        })
    }
}

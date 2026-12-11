//! Shared request tracing and transport errors for the A2A HTTP bindings.

use crate::digest::DigestGuard;
use a2a::A2AError;
use bcs_network_tracing::{ClientWithDefaults, RequestWithDefaults};
use bcs_tracing_api::LogCorrelation;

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
        guard: &mut DigestGuard,
    ) -> Result<reqwest::Response, A2AError> {
        let request = guard.observe_err(request.build().map_err(|_| A2AError::internal(connection_error)))?;
        guard.record_request(&request);
        let (response, correlation) = self.transport.execute_traced_with_correlation(request).await;
        observe_response(guard, response, correlation, connection_error)
    }
}

/// Both the built-in bindings and a host SDK record headers on arrival. The
/// protocol decoder finishes the digest after reading the response body.
pub(super) fn observe_response(
    guard: &mut DigestGuard,
    response: reqwest::Result<reqwest::Response>,
    correlation: Option<LogCorrelation>,
    connection_error: &'static str,
) -> Result<reqwest::Response, A2AError> {
    if let Some(correlation) = correlation { guard.set_log_correlation(&correlation); }
    match response {
        Ok(response) => {
            guard.record_headers(response.status().as_u16());
            Ok(response)
        }
        Err(error) => {
            let (rc, ec) = crate::digest::classify_reqwest_error(&error);
            guard.finish_err(rc, ec);
            Err(crate::transport_error::send_failure(&error, connection_error))
        }
    }
}

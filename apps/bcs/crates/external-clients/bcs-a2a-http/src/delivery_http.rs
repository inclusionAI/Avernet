//! Standard HTTP operations supplied by the host of the A2A task driver.
use crate::digest::{DigestGuard, DigestStart, InvokeType, Protocol};
pub use crate::test_response::Diagnostic;
use async_trait::async_trait;
use bcs_a2a_binding_api::Events;
use bcs_app_identity_api::OutboundAppIdentity;
use bcs_service_api::types::a2a_bot::A2aInterface;
use reqwest::header::HeaderMap;
use std::sync::Arc;

/// Immutable run-scoped inputs. Resolve application identity separately for each wire request.
/// Intentionally has no Debug implementation because it carries sensitive header defaults.
#[derive(Clone)]
pub struct HttpCallTarget {
    pub interface: A2aInterface,
    pub context: crate::digest::A2aCallContext,
    pub deadline_ms: u64,
    pub(crate) headers: HeaderMap,
    pub(crate) identity: Option<Arc<dyn OutboundAppIdentity>>,
    pub(crate) require_identity: bool,
}

impl HttpCallTarget {
    /// A bounded, redacted response preview only for an explicitly scoped test submission.
    pub fn response_diagnostic(
        &self,
        headers: &HeaderMap,
        status: u16,
        mime: Option<&str>,
        length: Option<u64>,
    ) -> Option<Diagnostic> {
        self.require_identity.then(|| {
            let content_type = match mime.and_then(|m| m.split(';').next()).map(str::trim) {
                None => "missing",
                Some(m) => [
                    "application/json",
                    "text/event-stream",
                    "text/plain",
                    "text/html",
                    "application/problem+json",
                ]
                .into_iter()
                .find(|ty| m.eq_ignore_ascii_case(ty))
                .unwrap_or("other"),
            };
            Diagnostic::new(
                crate::test_response::SensitiveRequestValues::from_headers(headers),
                status,
                content_type,
                length,
            )
        })
    }

    pub fn start_digest(
        &self,
        method: &'static str,
        rest_suffix: &str,
        streaming: bool,
    ) -> DigestGuard {
        let rest = self.interface.binding == bcs_service_api::types::a2a_bot::A2aBinding::HttpJson;
        DigestGuard::start(DigestStart {
            protocol: if rest {
                Protocol::HttpJson
            } else {
                Protocol::JsonRpc
            },
            invoke_type: if streaming {
                InvokeType::Stream
            } else {
                InvokeType::Sync
            },
            method,
            url: &self.interface.url,
            context: &self.context,
            tenant: self.interface.tenant.as_deref(),
            canonical_path: rest
                .then(|| crate::digest::rest_canonical_path(&self.interface.url, rest_suffix)),
        })
    }

    /// Resolve identity for the actual, policy-approved wire URL of this operation.
    pub fn request_headers(&self, wire_url: &reqwest::Url) -> Result<HeaderMap, a2a::A2AError> {
        let url = reqwest::Url::parse(&self.interface.url).map_err(|_| not_sent())?;
        if url.origin() != wire_url.origin() {
            return Err(not_sent());
        }
        let mut headers = self.headers.clone();
        crate::http_client::apply_identity(
            &mut headers,
            self.identity
                .as_deref()
                .map(|p| (p, self.context.provider_id.as_str())),
            &wire_url.origin().ascii_serialization(),
            self.require_identity,
        )?;
        Ok(headers)
    }
}

/// Evidence that this operation failed before it could reach the peer.
pub fn not_sent() -> a2a::A2AError {
    a2a::A2AError::internal(crate::transport_error::NOT_CONNECTED)
}

#[async_trait]
pub trait HttpDeliveryPeer: Send + Sync {
    async fn send_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<a2a::SendMessageResponse, a2a::A2AError>;
    async fn send_streaming_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<Events, a2a::A2AError>;
    async fn get_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::GetTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError>;
    async fn cancel_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::CancelTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError>;
    async fn subscribe_to_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<Events, a2a::A2AError>;
}

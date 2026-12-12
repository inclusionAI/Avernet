//! Credential and observation helpers shared by wire adapters. This crate opens no connections.
pub mod digest;
pub mod card;
mod yaml_registry;
pub use yaml_registry::YamlAgentResolver;
use bcs_a2a_binding_api::{structured_exec, tools};
pub mod test_response;

use a2a::A2AError;
use bcs_a2a_binding_api::delivery::{
    CREDENTIAL_UNAVAILABLE, DESTINATION_REJECTED, HttpCallTarget, INVALID_CREDENTIAL, not_sent,
};
use bcs_app_identity_api::{CredentialError, OutboundAppIdentity, OutboundTarget, SensitiveHeader};
use digest::{DigestGuard, DigestStart, InvokeType, Protocol};
use http::header::{HeaderMap, HeaderName, HeaderValue};
use test_response::Diagnostic;

pub trait HttpCallHeaders {
    fn validate_headers(&self) -> bcs_service_api::ServiceResult<()> {
        self.base_headers().map(|_| ()).map_err(|_| {
            bcs_service_api::ServiceError::InvalidOperation {
                message: "A2A: credential header invalid".into(),
                request_id: None,
            }
        })
    }
    fn base_headers(&self) -> Result<HeaderMap, A2AError>;
    fn request_headers(&self, wire_url: &url::Url) -> Result<HeaderMap, A2AError>;
    fn response_diagnostic(
        &self,
        headers: &HeaderMap,
        status: u16,
        mime: Option<&str>,
        length: Option<u64>,
    ) -> Option<Diagnostic>;
    fn start_digest(&self, method: &'static str, rest_suffix: &str, streaming: bool)
    -> DigestGuard;
}

impl HttpCallHeaders for HttpCallTarget {
    fn base_headers(&self) -> Result<HeaderMap, A2AError> {
        let mut headers = HeaderMap::new();
        if let Some(bearer) = &self.bearer {
            let mut value = HeaderValue::from_str(&format!("Bearer {}", bearer.expose_secret()))
                .map_err(|_| not_sent())?;
            value.set_sensitive(true);
            headers.insert(http::header::AUTHORIZATION, value);
        }
        if !self.extensions.is_empty() {
            headers.insert(
                "a2a-extensions",
                HeaderValue::from_str(&self.extensions).map_err(|_| not_sent())?,
            );
        }
        if let Some((name, value)) = &self.test_user {
            let name = HeaderName::from_bytes(name.as_bytes()).map_err(|_| not_sent())?;
            let mut value = HeaderValue::from_str(value.expose_secret()).map_err(|_| not_sent())?;
            value.set_sensitive(true);
            headers.insert(name, value);
        }
        Ok(headers)
    }
    /// A bounded, redacted response preview only for an explicitly scoped test submission.
    fn response_diagnostic(
        &self,
        headers: &HeaderMap,
        status: u16,
        mime: Option<&str>,
        length: Option<u64>,
    ) -> Option<Diagnostic> {
        self.test_user.is_some().then(|| {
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
                test_response::SensitiveRequestValues::from_headers(headers),
                status,
                content_type,
                length,
            )
        })
    }

    fn start_digest(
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
                .then(|| digest::rest_canonical_path(&self.interface.url, rest_suffix)),
        })
    }

    /// Resolve identity for the actual, policy-approved wire URL of this operation.
    fn request_headers(&self, wire_url: &url::Url) -> Result<HeaderMap, A2AError> {
        let url = url::Url::parse(&self.interface.url).map_err(|_| not_sent())?;
        if url.origin() != wire_url.origin() {
            return Err(not_sent());
        }
        let mut headers = self.base_headers()?;
        apply_identity(
            &mut headers,
            self.identity
                .as_deref()
                .map(|p| (p, self.context.provider_id.as_str())),
            &wire_url.origin().ascii_serialization(),
            self.test_user.is_some(),
        )?;
        Ok(headers)
    }
}

pub fn apply_identity(
    headers: &mut HeaderMap,
    identity: Option<(&dyn OutboundAppIdentity, &str)>,
    origin: &str,
    required: bool,
) -> Result<(), A2AError> {
    let credential = identity
        .map(|(policy, provider_id)| {
            policy.credential_for(&OutboundTarget {
                provider_id,
                origin,
            })
        })
        .transpose()
        .map_err(|e| {
            A2AError::internal(match e {
                CredentialError::DestinationRejected => DESTINATION_REJECTED,
                _ => CREDENTIAL_UNAVAILABLE,
            })
        })?
        .flatten();
    match credential {
        Some(credential) => apply_header(headers, credential),
        None if required => Err(A2AError::internal(CREDENTIAL_UNAVAILABLE)),
        None => Ok(()),
    }
}

fn apply_header(headers: &mut HeaderMap, credential: SensitiveHeader) -> Result<(), A2AError> {
    let invalid = || A2AError::internal(INVALID_CREDENTIAL);
    let name = HeaderName::try_from(credential.name).map_err(|_| invalid())?;
    let header = name.as_str();
    if headers.contains_key(&name)
        || header.starts_with("a2a-")
        || header.starts_with("x-b3-")
        || matches!(
            header,
            "authorization"
                | "proxy-authorization"
                | "host"
                | "cookie"
                | "accept"
                | "content-type"
                | "content-length"
                | "transfer-encoding"
                | "connection"
                | "upgrade"
                | "te"
                | "trailer"
                | "expect"
                | "traceparent"
                | "tracestate"
                | "baggage"
                | "b3"
                | "x-trace-id"
                | "x-request-id"
        )
    {
        return Err(invalid());
    }
    let value = credential.value.expose_secret();
    if value.trim().is_empty() {
        return Err(invalid());
    }
    let mut value = HeaderValue::from_str(value).map_err(|_| invalid())?;
    value.set_sensitive(true);
    headers.insert(name, value);
    Ok(())
}

//! BCSFuse HTTP client wrapper.
//!
//! This crate is intentionally transport-only. Business implementations of BCS
//! service traits live in `services/bcs-fusion`.

pub mod client;
pub mod cards;
mod card_observation;
pub mod types;

pub use bcs_config_api::{BcsFuseApiVersion, BcsFuseConfig};
pub use cards::*;
pub use client::FuseClient;
pub use types::*;

/// Errors from the bcsfuse client.
#[derive(Debug, thiserror::Error)]
pub enum FuseClientError {
    /// HTTP request failed.
    #[error("HTTP request failed: {0}")]
    HttpRequest(#[from] reqwest::Error),

    /// HTTP error with details.
    #[error("HTTP error: {0}")]
    HttpError(String),

    /// HTTP client build error.
    #[error("HTTP client build error: {0}")]
    HttpClient(reqwest::Error),

    /// Configured bcsfuse Bearer credential cannot be encoded as an HTTP header.
    #[error("invalid bcsfuse authentication token")]
    InvalidAuthToken,

    /// Integration configuration is invalid in the enabled runtime path.
    #[error("invalid bcsfuse configuration: {0}")]
    InvalidConfig(String),

    /// Worker not found.
    #[error("Worker not found: {0}")]
    WorkerNotFound(String),

    /// Request timeout.
    #[error("Request timeout")]
    Timeout,

    /// bcsfuse service unavailable.
    #[error("bcsfuse service unavailable")]
    ServiceUnavailable,

    /// Invalid response.
    #[error("Invalid response: {0}")]
    InvalidResponse(String),
}

impl FuseClientError {
    /// Whether an identical retry of the same request cannot succeed.
    ///
    /// Only a status-bearing 4xx verdict (except 408/429, which are retryable
    /// by design) is deterministic; 5xx statuses, timeouts, connect and decode
    /// failures stay retryable. Variants without a structured status —
    /// notably `HttpError`, which carries 5xx text from worker operations —
    /// are deliberately kept retryable.
    ///
    /// Operation-aware callers combine this with [`Self::is_auth_class_rejection`]:
    /// a rejected delete whose failure would leave uncorrected remote residue
    /// keeps a bounded retry window for auth-class verdicts.
    pub fn is_permanent_rejection(&self) -> bool {
        match self {
            Self::HttpRequest(error) => match error.status() {
                Some(status) => {
                    status.is_client_error() && status.as_u16() != 408 && status.as_u16() != 429
                }
                None => false,
            },
            _ => false,
        }
    }

    /// Whether the verdict is an auth-class rejection (HTTP 401/403).
    ///
    /// Content-class 4xx rejections are deterministic, but 401/403 can be
    /// transient on the server side, for example while Fuse switches its
    /// authentication configuration.
    pub fn is_auth_class_rejection(&self) -> bool {
        match self {
            Self::HttpRequest(error) => matches!(
                error.status().map(|status| status.as_u16()),
                Some(401 | 403)
            ),
            _ => false,
        }
    }

    /// Whether the verdict is a content-class rejection (HTTP 400): the
    /// server rejected the Card payload itself, not its identity, route or
    /// authorization. Such a write self-heals on the next change once the
    /// payload is corrected, and the Fuse observation layer already records
    /// the failed write at warn, so the worker surfaces it at warn rather
    /// than reopening online-error patrols for a non-service fault.
    ///
    /// Auth-class (401/403) and routing (404) verdicts stay distinguishable:
    /// they are not content rejections and keep error-level visibility.
    ///
    /// This is a conservative approximation: the client does not read the
    /// 400 response body, so the verdict is classified without parsing it.
    /// The write is not retried in place, and an identical snapshot
    /// reproduces the verdict; a later change that rebuilds a corrected
    /// payload retries on the next publish.
    pub fn is_content_rejection(&self) -> bool {
        match self {
            Self::HttpRequest(error) => matches!(
                error.status().map(|status| status.as_u16()),
                Some(400)
            ),
            _ => false,
        }
    }
}

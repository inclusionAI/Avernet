//! Distributed Gateway bindings shared by all Cells in one deployment.

use super::repo::distributed::common::StoreError;
use async_trait::async_trait;
use bcs_dist_model::{SessionTarget, Sid, TaskScope, TimestampMillis};
use serde::{Deserialize, Serialize};

/// A reservation can exist before the SessionSpec or first admission.
/// The winner fixes the SID and lifetime for all retries and continuations.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ExternalSession {
    pub scope: TaskScope,
    pub target: SessionTarget,
    pub external_context_id: String,
    pub sid: Sid,
    pub created_at: TimestampMillis,
    /// Absolute Unix milliseconds. Zero denotes a permanent binding.
    pub expires_at_ms: TimestampMillis,
}

/// A target and external context have at most one live binding. The caller
/// scope authorizes access to that binding. A different tenant or principal
/// receives `Invalid` with code `external_session_scope_conflict` at this
/// storage boundary, without learning the winner's SID. Application routers
/// may map that error to `NotFound` to preserve the same non-disclosure rule.
#[async_trait]
pub trait ExternalSessionDirectoryPort: Send + Sync {
    /// Only a confirmed absence or expiry returns `None`. On error the caller
    /// must stop routing the request.
    async fn lookup(
        &self,
        scope: &TaskScope,
        target: &SessionTarget,
        external_context_id: &str,
    ) -> Result<Option<ExternalSession>, StoreError>;

    /// Create only if absent. Return the authoritative binding even if another
    /// Gateway won with a different SID or lifetime. Never overwrite or extend
    /// an existing binding. Resolve uncertain writes by reading the binding.
    async fn claim(&self, proposal: &ExternalSession) -> Result<ExternalSession, StoreError>;
}

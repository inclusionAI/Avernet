//! `PermissionProfileRepoPort` — persistence port for `permission_profiles`.
use std::collections::HashSet;

use async_trait::async_trait;
use bcs_domain::edge_permission::PermissionProfile;

use crate::core::error::{ServiceError, ServiceResult};

#[async_trait]
pub trait PermissionProfileRepoPort: Send + Sync {
    /// Idempotent: seed bot's default profile (wildcard-allow) if absent.
    /// Never overwrites or bumps revision of an existing default (D12 rule 2).
    async fn ensure_default_profile(&self, bot_id: &str, env: &str) -> ServiceResult<u64>;

    async fn get_active_default(&self, bot_id: &str, env: &str) -> Option<PermissionProfile>;

    /// Bump `rules_template` / `revision` / `digest` (profile_id unchanged, D12 rule 2).
    async fn upsert_revision(&self, profile: PermissionProfile) -> ServiceResult<()>;

    /// Return the subset of `ids` that identify a reserved `bot_policy`
    /// profile. Classification always uses the stored row's name, never a
    /// caller-supplied name. Implementations that cannot classify must return
    /// an error so callers can fail closed instead of treating the reference
    /// as an ordinary runtime template.
    async fn policy_profile_ids(&self, _ids: &[u64]) -> ServiceResult<HashSet<u64>> {
        Err(ServiceError::InternalError(
            "permission profile policy classification is unavailable".into(),
        ))
    }
}

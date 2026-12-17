//! Live edge-grant wiring for in-memory Bot discovery.

use super::*;
use std::sync::Weak;

pub(super) fn empty_edge_grants() -> Arc<dyn EdgeGrantRepoPort> {
    let profiles = Arc::new(
        bcs_edge_permission_store::memory::MemoryPermissionProfileStore::new(),
    );
    Arc::new(bcs_edge_permission_store::memory::MemoryEdgeGrantStore::new(profiles))
}

/// Profile-port view used by the shared edge store without creating an
/// Arc<MemoryBotRepo> ↔ MemoryEdgeGrantStore ownership cycle.
pub struct WeakMemoryPermissionProfileRepo {
    repo: Weak<MemoryBotRepo>,
}

impl WeakMemoryPermissionProfileRepo {
    pub fn new(repo: &Arc<MemoryBotRepo>) -> Self {
        Self { repo: Arc::downgrade(repo) }
    }

    fn upgrade(&self) -> ServiceResult<Arc<MemoryBotRepo>> {
        self.repo.upgrade().ok_or_else(|| {
            ServiceError::InternalError("memory Bot profile owner is no longer available".into())
        })
    }
}

#[async_trait]
impl PermissionProfileRepoPort for WeakMemoryPermissionProfileRepo {
    async fn ensure_default_profile(&self, bot_id: &str, env: &str) -> ServiceResult<u64> {
        self.upgrade()?.ensure_default_profile(bot_id, env).await
    }

    async fn get_active_default(
        &self,
        bot_id: &str,
        env: &str,
    ) -> Option<bcs_domain::edge_permission::PermissionProfile> {
        self.repo.upgrade()?.get_active_default(bot_id, env).await
    }

    async fn upsert_revision(
        &self,
        profile: bcs_domain::edge_permission::PermissionProfile,
    ) -> ServiceResult<()> {
        self.upgrade()?.upsert_revision(profile).await
    }

    /// A dropped owner must surface as an error, never as "no policy
    /// profiles" — callers fail closed.
    async fn policy_profile_ids(
        &self,
        ids: &[u64],
    ) -> ServiceResult<HashSet<u64>> {
        self.upgrade()?.policy_profile_ids(ids).await
    }
}

//! Bot public-group policy core contract.
//!
//! The core service is bound to one environment at construction; callers
//! never pass `env` from the frontend. `facts` is the pure read used by Group
//! admission checks, while `ensure` and `save` must only be called by
//! authenticated operations.
use crate::types::bot_policy::{BotPolicyFact, PolicyChange, PolicyWrite};
use crate::types::ServiceResult;

#[async_trait::async_trait]
pub trait BotPolicyCoreService: Send + Sync {
    /// Reads the policy facts for existing Bots; missing policies add no fact.
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>>;

    /// Returns the subset of `ids` that does not grant public-group usage.
    async fn blocking(&self, ids: &[String]) -> ServiceResult<Vec<String>>;

    /// Snapshot before `require_owner`, then pass this same epoch to the
    /// authenticated operation. It must not be refreshed on a write retry.
    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64>;
    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite>;
    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite>;

    /// Direct operations with no intervening authorization step.
    async fn ensure(&self, id: &str) -> ServiceResult<PolicyWrite> {
        self.ensure_at(id, self.registration_epoch(id).await?).await
    }

    async fn save(&self, change: &PolicyChange) -> ServiceResult<PolicyWrite> {
        self.save_at(change, self.registration_epoch(&change.id).await?).await
    }
}

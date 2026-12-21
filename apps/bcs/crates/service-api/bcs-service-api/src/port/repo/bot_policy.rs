//! `BotPolicyRepoPort` — persistence port for the `bot_policy` profile.
//!
//! Each instance is bound to one environment at construction; callers never
//! pass `env`. `facts` is the pure read used by Group admission checks.
//! `ensure` and `save` must only be called by authenticated operations; the
//! repository does not decide Owner authority.
use crate::types::bot_policy::{BotPolicyFact, PolicyChange, PolicyWrite};
use crate::types::ServiceResult;

#[async_trait::async_trait]
pub trait BotPolicyRepoPort: Send + Sync {
    /// Reads policy facts for existing Bots; missing policies add no fact.
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>>;

    /// Capture the registration before authorization. This is not an owner
    /// version: transfer, ordinary updates and reconnects preserve the epoch.
    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64>;

    /// Check the captured epoch under the same lock as each read/write.
    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite>;
    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite>;

    /// For direct store operations without a preceding authorization step.
    async fn ensure(&self, id: &str) -> ServiceResult<PolicyWrite> {
        self.ensure_at(id, self.registration_epoch(id).await?).await
    }

    async fn save(&self, change: &PolicyChange) -> ServiceResult<PolicyWrite> {
        self.save_at(change, self.registration_epoch(&change.id).await?).await
    }
}

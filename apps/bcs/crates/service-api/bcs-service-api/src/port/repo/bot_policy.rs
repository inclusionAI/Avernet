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

    /// Authenticated GET: seeds the policy once and returns its current value.
    async fn ensure(&self, id: &str) -> ServiceResult<PolicyWrite>;

    /// Authenticated PATCH: writes the value and records `change.actor` in the
    /// audit trail.
    async fn save(&self, change: &PolicyChange) -> ServiceResult<PolicyWrite>;
}

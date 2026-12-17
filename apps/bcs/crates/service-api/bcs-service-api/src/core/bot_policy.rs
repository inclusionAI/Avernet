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

    /// Authenticated GET: seeds the policy once and returns its current value.
    async fn ensure(&self, id: &str) -> ServiceResult<PolicyWrite>;

    /// Authenticated PATCH: writes the value and records `actor` for audit.
    async fn save(&self, change: &PolicyChange) -> ServiceResult<PolicyWrite>;
}

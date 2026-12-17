//! `BotPolicyService` — the dedicated Owner-only public-group policy
//! use cases.
//!
//! A Bot's current Owner independently controls whether the Bot may join
//! public Groups. This surface is deliberately separate from the ordinary
//! Bot projection/DTO and from `mine`: no query initializes a policy, and a
//! policy read is never folded into a Bot list or a Bot PATCH.
//!
//! Transport-independent: delivery adapters translate requests into these
//! commands and never construct actors, HTTP types, or request-supplied
//! environments. The implementation resolves the authenticated Human, checks
//! Owner authority exactly once per request, and projects only the target's
//! full Bot ID and the saved boolean.

use super::{ApplicationError, AuthenticatedCaller};

/// Authenticated GET of one Bot's public-group policy.
#[derive(Debug, Clone)]
pub struct GetBotPolicy {
    pub caller: AuthenticatedCaller,
    pub bot_id: String,
}

/// Authenticated PATCH of one Bot's public-group policy.
#[derive(Debug, Clone)]
pub struct PatchBotPolicy {
    pub caller: AuthenticatedCaller,
    pub bot_id: String,
    pub allow_public_workflow_usage: bool,
}

/// The dedicated policy projection: the full Bot ID and the saved boolean.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct BotPolicyView {
    pub bot_id: String,
    pub allow_public_workflow_usage: bool,
}

#[async_trait::async_trait]
pub trait BotPolicyService: Send + Sync {
    async fn get_policy(&self, query: GetBotPolicy) -> Result<BotPolicyView, ApplicationError>;
    async fn patch_policy(&self, command: PatchBotPolicy) -> Result<BotPolicyView, ApplicationError>;
}

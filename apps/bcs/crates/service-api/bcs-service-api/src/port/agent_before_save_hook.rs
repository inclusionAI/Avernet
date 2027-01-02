//! Optional admission of validated Agent writes. No persistence or transport dependencies.
use crate::types::a2a_bot::A2aBotRecord;
use async_trait::async_trait;
use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AgentSaveTrigger {
    Register,
    Update,
}

impl AgentSaveTrigger {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Register => "REGISTER",
            Self::Update => "UPDATE",
        }
    }
}

/// A read-only view of the exact normalized record to be committed. Its revision
/// is the proposed revision, its agent_id is the resolved AgentCode. Provider
/// credentials and generated runtime tokens never enter this scope.
pub struct AgentSaveContext<'a> {
    pub env: &'a str,
    /// Stable over local CAS retries, fresh for each independent submission.
    pub request_id: &'a str,
    pub trigger_type: AgentSaveTrigger,
    /// Zero for registration.
    pub base_revision: u64,
    pub candidate: &'a A2aBotRecord,
}

#[derive(Debug, PartialEq, Eq)]
pub enum HookDecision {
    Allow,
    /// Only public, allowlisted diagnostics may be returned to the caller.
    Reject {
        public_code: String,
        request_id: String,
    },
}

pub const AGENT_REGISTRATION_RISK: &str = "AGENT_REGISTRATION_RISK";

#[async_trait]
pub trait AgentBeforeSavePort: Send + Sync {
    /// A local, non-blocking read. Applies to one attempt, including all checks.
    fn timeout(&self) -> Duration {
        Duration::from_millis(200)
    }

    /// Called outside the write transaction. Implementations must yield during
    /// I/O, tolerate cancellation and allow the write on internal failures.
    async fn before_save(&self, ctx: &AgentSaveContext<'_>) -> HookDecision;
}

/// The host-facing hook name for this admission port.
pub use AgentBeforeSavePort as AgentBeforeSaveHook;

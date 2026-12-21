use crate::ids::*;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum SessionTarget {
    DirectAgent { agent: AgentId },
    Group { group: GroupId },
}

impl SessionTarget {
    pub fn id(&self) -> &str {
        match self {
            Self::DirectAgent { agent } => &agent.0,
            Self::Group { group } => &group.0,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CollaborationMode {
    DirectA2a,
    StateMachine,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ModeConfigEnvelope {
    pub mode: CollaborationMode,
    pub mode_version: u32,
    pub revision: String,
    pub digest: Digest,
    pub payload: Payload,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuthorizedAgent {
    pub agent: AgentId,
}

/// Capabilities are explicit; a transport method's presence is not a guarantee.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DownstreamCapabilities {
    pub idempotent_start: bool,
    pub idempotent_input: bool,
    pub query_by_request: bool,
    pub query_by_task: bool,
    pub subscribe: bool,
    pub resume_events: bool,
    pub cancel: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionLimits {
    pub max_queued_tasks: u32,
    pub task_timeout_millis: u64,
    pub max_inline_bytes: u32,
}

pub const SESSION_SCHEMA_VERSION: u32 = 1;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ContextMode {
    DownstreamAssigned,
    CallerProvided,
}

/// An opaque context must fit in the same JSON identity slot as a dispatch.
pub fn valid_context_id(id: &str) -> bool {
    let limit = crate::PHASE_ONE_OUTPUT_LIMITS.max_identity_bytes as usize;
    id.len() <= limit && !id.trim().is_empty() && !id.chars().any(char::is_control)
        && serde_json::to_vec(id).is_ok_and(|encoded| encoded.len() <= limit)
}

#[test]
fn context_ids_are_opaque_and_fit_the_dispatch_budget() {
    assert!(valid_context_id("customer:s1/你好"));
    assert!(valid_context_id(&"x".repeat(254)));
    assert!(!valid_context_id(&"x".repeat(255)));
    assert!(!valid_context_id(&"\\".repeat(128)));
    assert!(!valid_context_id("  "));
    assert!(!valid_context_id("x\ny"));
}

/// Frozen at admission. Identifiers do not confer authority.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionSpec {
    pub schema_version: u32,
    pub expires_at_ms: TimestampMillis,
    pub sid: Sid,
    pub context_mode: ContextMode,
    pub external_context_id: Option<String>,
    pub shard: ShardId,
    pub scope: TaskScope,
    pub target: SessionTarget,
    pub mode_envelope: ModeConfigEnvelope,
    pub authorized_agents: Vec<AuthorizedAgent>,
    pub limits: SessionLimits,
    pub digest: Digest,
    pub created_at: TimestampMillis,
}

impl SessionSpec {
    /// Concurrent first admissions may freeze different configuration revisions.
    /// They must agree on the session identity and any reserved lifetime.
    pub fn same_binding(&self, other: &Self) -> bool {
        self.sid == other.sid && self.scope == other.scope && self.target == other.target
            && self.context_mode == other.context_mode
            && self.external_context_id == other.external_context_id
            && (self.context_mode != ContextMode::CallerProvided
                || (self.created_at == other.created_at && self.expires_at_ms == other.expires_at_ms))
    }

    pub fn valid_binding(&self) -> bool {
        match self.context_mode {
            ContextMode::DownstreamAssigned => self.external_context_id.is_none(),
            ContextMode::CallerProvided => self.external_context_id.as_deref().is_some_and(valid_context_id)
                && matches!(self.target, SessionTarget::DirectAgent { .. })
                && self.mode_envelope.mode == CollaborationMode::DirectA2a,
        }
    }

    pub fn public_context_id(&self) -> &str {
        self.external_context_id.as_deref().unwrap_or(&self.sid.0)
    }
}

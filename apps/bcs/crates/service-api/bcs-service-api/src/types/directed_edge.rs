//! Same-provider directed runtime relationships. No transport credentials here.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DirectedEdgeAction { Get, Grant, Revoke }
impl DirectedEdgeAction {
    pub fn as_str(self) -> &'static str {
        match self { Self::Get => "get", Self::Grant => "grant", Self::Revoke => "revoke" }
    }
}

#[derive(Debug, Clone)]
pub struct DirectedEdgeCommand {
    pub from_bot_id: String,
    pub to_bot_id: String,
    /// Authenticated Provider, never a caller-supplied assertion.
    pub provider_id: String,
    pub request_id: String,
    /// Ingress trace; non-HTTP callers use "missing", never a new DAL trace.
    pub trace_id: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DirectedEdgeState { Approved, Revoked, Absent }
impl DirectedEdgeState {
    pub fn as_str(self) -> &'static str {
        match self { Self::Approved => "approved", Self::Revoked => "revoked", Self::Absent => "absent" }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DirectedEdgeOutcome { Created, Reactivated, Revoked, Unchanged, Absent }
impl DirectedEdgeOutcome {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Created => "created", Self::Reactivated => "reactivated", Self::Revoked => "revoked",
            Self::Unchanged => "unchanged", Self::Absent => "absent",
        }
    }
}

#[derive(Debug, Clone)]
pub struct DirectedEdgeResult {
    pub env: String,
    pub state: DirectedEdgeState,
    /// GET has no mutation outcome.
    pub outcome: Option<DirectedEdgeOutcome>,
}

//! Stable identities shared by the Connector and its Inbox validator.
use super::digest_fields;
use bcs_dist_model::{AgentEventKind, Did, Digest, InputId, InputSeq, RequestId};

/// The key events of one call.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum KeyEvent {
    ContextBound,
    Final,
    Error,
    /// The n-th question round of the call (1-based).
    InputRequired(u64),
    AuthRequired(u64),
}

impl KeyEvent {
    fn name(self) -> &'static str {
        match self {
            Self::ContextBound => "context_bound",
            Self::Final => "final",
            Self::Error => "error",
            Self::InputRequired(_) => "input_required",
            Self::AuthRequired(_) => "auth_required",
        }
    }
    /// Question round, or `None` for a binding or terminal event.
    pub fn round(self) -> Option<u64> {
        match self {
            Self::InputRequired(n) | Self::AuthRequired(n) => Some(n),
            Self::ContextBound | Self::Final | Self::Error => None,
        }
    }
}

fn key_hex(did: &Did, key: KeyEvent) -> String {
    let digest = match key.round() {
        Some(n) => digest_fields(&[did.0.as_bytes(), key.name().as_bytes(), &n.to_be_bytes()]),
        None => digest_fields(&[did.0.as_bytes(), key.name().as_bytes()]),
    };
    digest.0.trim_start_matches("sha256:").to_owned()
}

/// Request id (the agent's message id) of the call's start.
pub fn start_request_id(did: &Did) -> RequestId {
    RequestId(format!("{}:start", did.0))
}

/// Request id of the call's continue-input `seq`.
pub fn input_request_id(did: &Did, seq: InputSeq) -> RequestId {
    RequestId(format!("{}:in:{}", did.0, seq.0))
}

/// Input id of a key event: `ae:<hash>`.
pub fn key_input_id(did: &Did, key: KeyEvent) -> InputId {
    InputId(format!("ae:{}", key_hex(did, key)))
}

/// Business digest covers identity plus the bound context for ContextBound,
/// or the state word for other reports. Response payload bytes can vary by holder.
pub fn key_digest(did: &Did, key: KeyEvent, state: &str) -> Digest {
    let round = key.round().unwrap_or(0).to_be_bytes();
    digest_fields(&[
        b"agent_key",
        did.0.as_bytes(),
        key.name().as_bytes(),
        &round,
        state.as_bytes(),
    ])
}

/// The wait is immutable within one round, independent of snapshot artifacts,
/// transport timestamps and whether the body is externalized.
pub fn wait_digest(payload: &bcs_dist_model::Payload) -> Option<Digest> {
    let bcs_dist_model::Payload::Inline(value) = payload else { return None };
    status_message(value).map(message_digest)
}

/// Routing IDs are transport fields, optional on messages read back by GetTask.
pub fn message_digest(message: &serde_json::Value) -> Digest {
    let mut body = message.clone();
    if let Some(fields) = body.as_object_mut() {
        fields.remove("taskId");
        fields.remove("contextId");
    }
    super::digest_json(&body)
}

/// A poll and a streamed status carry the same protocol message in different frames.
pub fn status_message(frame: &serde_json::Value) -> Option<&serde_json::Value> {
    frame.get("task").or_else(|| frame.get("statusUpdate"))?.get("status")?.get("message")
}

/// Verify control evidence before admission and again after resolving a Blob.
/// Only the public protocol frame carries a wire status. Supervisor evidence
/// and local send failures retain their own outcome and diagnostic codes.
pub fn matches_frame(kind: &AgentEventKind, frame: &serde_json::Value) -> bool {
    if let Some(body) = frame.get("task").or_else(|| frame.get("statusUpdate")) {
        let state = body["status"]["state"].as_str();
        return match kind {
            AgentEventKind::Stream => matches!(state, None | Some("TASK_STATE_SUBMITTED" | "TASK_STATE_WORKING" | "TASK_STATE_UNSPECIFIED")),
            AgentEventKind::Waiting { .. } | AgentEventKind::Terminal { .. } => {
                let expected = kind.state_word();
                !expected.is_empty() && state.and_then(|s| s.strip_prefix("TASK_STATE_"))
                    .is_some_and(|s| s.eq_ignore_ascii_case(expected))
            }
            _ => false,
        };
    }
    if frame.get("artifactUpdate").is_some() { return *kind == AgentEventKind::ArtifactDelta; }
    if frame["message"].is_object() { return kind.state_word() == "completed"; }
    if let Some(state) = frame.get("state").or_else(|| frame.get("outcome")) {
        return !kind.state_word().is_empty() && state == kind.state_word();
    }
    matches!(kind, AgentEventKind::ContextBound { .. }) && frame.is_null()
}

pub fn report_digest(did: &Did, key: KeyEvent, state: &str, message: Option<&Digest>) -> Digest {
    let base = key_digest(did, key, state);
    match message {
        None => base,
        Some(digest) => digest_fields(&[base.0.as_bytes(), digest.0.as_bytes()]),
    }
}

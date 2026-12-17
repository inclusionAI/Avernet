//! Terminal StateMachine Run result notice. The payload is deliberately
//! metadata-only: it never contains node artifacts, player input or raw
//! error text.
use serde::{Deserialize, Serialize};

/// Bounds the first acceptance of a terminal Run result into the Bot Send
/// transport. Recovery never extends this deadline.
pub const STATE_MACHINE_RUN_RESULT_DEADLINE_MS: u64 = 90_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StateMachineRunResultReason {
    NodeFailed,
    HumanTimeout,
    StartupFailed,
    PublicationFailed,
    UserAborted,
}

impl StateMachineRunResultReason {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::NodeFailed => "node_failed",
            Self::HumanTimeout => "human_timeout",
            Self::StartupFailed => "startup_failed",
            Self::PublicationFailed => "publication_failed",
            Self::UserAborted => "user_aborted",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StateMachineRunResultStatus {
    Failed,
    Aborted,
}

impl StateMachineRunResultStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Failed => "failed",
            Self::Aborted => "aborted",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StateMachineRunResultPayload {
    pub run_id: String,
    pub group_id: String,
    pub session_id: String,
    pub recipient_bot_id: String,
    pub workflow_name: String,
    pub status: StateMachineRunResultStatus,
    pub reason: StateMachineRunResultReason,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub failed_node_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub failed_attempt: Option<i32>,
    #[serde(default)]
    pub completed_node_ids: Vec<String>,
    pub created_at_ms: u64,
    pub deadline_ms: u64,
}

fn short_field(value: &str) -> String {
    let cleaned = value.replace(['\r', '\n'], " ");
    let trimmed = cleaned.trim();
    if trimmed.is_empty() {
        "-".to_string()
    } else {
        trimmed.chars().take(256).collect()
    }
}

impl StateMachineRunResultPayload {
    /// Fixed text header plus short metadata fields. No artifact, raw error,
    /// player word or other free-form Run output is ever included.
    pub fn render_bot_message(&self) -> String {
        let failed_node = self.failed_node_id.as_deref().map(short_field).unwrap_or_else(|| "-".to_string());
        let failed_attempt = self.failed_attempt.map(|attempt| attempt.to_string()).unwrap_or_else(|| "-".to_string());
        let completed = if self.completed_node_ids.is_empty() {
            "-".to_string()
        } else {
            self.completed_node_ids.iter().map(|id| short_field(id)).collect::<Vec<_>>().join(",")
        };
        format!(
            "[State Machine Run Result]\nrun_id={}\nworkflow={}\nstatus={}\nreason={}\nfailed_node={}\nfailed_attempt={}\ncompleted_nodes={}",
            short_field(&self.run_id),
            short_field(&self.workflow_name),
            self.status.as_str(),
            self.reason.as_str(),
            failed_node,
            failed_attempt,
            completed,
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StateMachineRunResultCheckpointStatus {
    Pending,
    Delivered,
    Skipped,
    Failed,
}

impl StateMachineRunResultCheckpointStatus {
    pub fn is_terminal(self) -> bool {
        !matches!(self, Self::Pending)
    }
}

#[derive(Debug, Clone)]
pub struct StateMachineRunResultCheckpoint {
    pub payload: StateMachineRunResultPayload,
    pub status: StateMachineRunResultCheckpointStatus,
    pub lease_owner: Option<String>,
    pub lease_token: i64,
    pub lease_until_ms: Option<u64>,
    pub error: Option<String>,
    pub delivered_at_ms: Option<u64>,
}

#[derive(Debug, Clone)]
pub struct StateMachineRunResultClaim {
    pub payload: StateMachineRunResultPayload,
    pub owner: String,
    pub token: i64,
    pub lease_until_ms: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StateMachineRunResultOutcome {
    Delivered,
    Skipped,
    Failed { error: String },
}

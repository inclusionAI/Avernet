use crate::ids::*;
use crate::{TaskStatus, TerminalStatus};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum AgentEventKind {
    Stream,
    ArtifactDelta,
    Waiting { status: TaskStatus },
    Terminal { status: TerminalStatus },
    ContextBound { context_id: String },
}

impl AgentEventKind {
    /// A stream frame and a poll of the same task require identical admission.
    pub fn from_status(status: TaskStatus) -> Self {
        match status {
            TaskStatus::Submitted | TaskStatus::Working => Self::Stream,
            TaskStatus::InputRequired | TaskStatus::AuthRequired => Self::Waiting { status },
            TaskStatus::Completed => Self::Terminal { status: TerminalStatus::Completed },
            TaskStatus::Canceled => Self::Terminal { status: TerminalStatus::Canceled },
            TaskStatus::Rejected => Self::Terminal { status: TerminalStatus::Rejected },
            TaskStatus::Failed => Self::Terminal { status: TerminalStatus::Failed },
        }
    }

    pub fn reliable(&self) -> bool {
        matches!(self, Self::Waiting { .. } | Self::Terminal { .. } | Self::ContextBound { .. })
    }

    /// Stable identity evidence even when the protocol frame is stored by reference.
    pub fn state_word(&self) -> &'static str {
        match self {
            Self::Waiting { status: TaskStatus::InputRequired } => "input_required",
            Self::Waiting { status: TaskStatus::AuthRequired } => "auth_required",
            Self::Terminal { status: TerminalStatus::Completed } => "completed",
            Self::Terminal { status: TerminalStatus::Canceled } => "canceled",
            Self::Terminal { status: TerminalStatus::Rejected } => "rejected",
            Self::Terminal { status: TerminalStatus::Failed } => "failed",
            _ => "",
        }
    }
}

/// Version independent of SessionSpec, DispatchSpec, and task snapshots.
pub const INBOX_SCHEMA_VERSION: u32 = 2;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AgentEvent {
    pub did: Did,
    pub holder_epoch: HolderEpoch,
    pub seq: InputSeq,
    pub kind: AgentEventKind,
    /// Only a proven refusal can reopen an identical interaction batch.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub retry_refused: bool,
    /// Stable upstream identity for semantic replay; absent for raw deltas.
    pub remote_event_id: Option<String>,
    pub payload: Payload,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum InputBody {
    User {
        payload: Payload,
    },
    HumanReply {
        waiting_input_id: InputId,
        responder: PrincipalId,
        payload: Payload,
    },
    Cancel {
        reason: Option<String>,
    },
    Agent {
        event: AgentEvent,
    },
}

/// Retry identity and digest exclude holder epoch, delivery count and receive time.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InputEnvelope {
    pub hop: crate::HopMetadata,
    pub schema_version: u32,
    pub sid: Sid,
    pub tid: Tid,
    pub input_id: InputId,
    pub business_digest: Digest,
    pub body: InputBody,
}

/// No broker offset is required to acknowledge a logically durable input.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AdmissionReceipt {
    pub sid: Sid,
    pub tid: Tid,
    pub input_id: InputId,
    pub business_digest: Digest,
}

/// Resolved input contents use their own fixed phase-one capacity. Output display
/// quotas can be smaller without retroactively changing admitted input capacity.
pub const PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES: usize = 8 * 1024 * 1024;

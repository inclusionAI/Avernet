use crate::ids::*;
use crate::{ArtifactCompletion, ArtifactUpdate, OutputLimits, OutputUsage};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskStatus {
    Submitted,
    Working,
    InputRequired,
    AuthRequired,
    Completed,
    Failed,
    Canceled,
    Rejected,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TerminalStatus {
    Completed,
    Failed,
    Canceled,
    Rejected,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InteractionKind {
    HumanInput,
    Authorization,
}

/// Maximum serialized interaction list shared by the status event and snapshot.
/// Both copies must fit alongside dispatch effects in an ordinary Worker commit.
pub const MAX_INTERACTION_METADATA_BYTES: usize = 40 * 1024;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum InteractionOrigin {
    Dispatch { did: Did },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Interaction {
    pub id: InteractionId,
    pub origin: InteractionOrigin,
    pub prompt: Option<String>,
    pub kind: InteractionKind,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskContent {
    #[serde(skip_serializing_if = "StatusDetail::is_empty", default)]
    pub detail: StatusDetail,
    pub status: TaskStatus,
    pub interactions: Vec<Interaction>,
    /// Full display state (or immutable reference); excludes ephemeral thinking.
    pub snapshot: Payload,
    pub result_ref: Option<BlobRef>,
}

pub const TASK_CONTENT_SCHEMA_VERSION: u32 = 2;

/// State, content and event coverage are published as one atomic projection.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskSnapshot {
    pub schema_version: u32,
    pub scope: TaskScope,
    pub sid: Sid,
    pub tid: Tid,
    pub content: TaskContent,
    pub output_limits: OutputLimits,
    /// Usage at this published cut; readers fold later events without charging
    /// this again. The checkpoint remains authoritative for admission of output.
    pub output_usage: OutputUsage,
    pub snapshot_event_id: Option<EventId>,
    pub source_commit: CommitSeq,
    /// First receipt of the canonical Start. Never refreshed on publication or retry.
    pub created_at: TimestampMillis,
    /// Frozen at admission. Absent in legacy snapshots.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub deadline: Option<TimestampMillis>,
    pub updated_at: TimestampMillis,
}

/// A reconstructed cut; not a claim that the stored snapshot itself is current.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskView {
    pub scope: TaskScope,
    pub sid: Sid,
    pub tid: Tid,
    pub content: TaskContent,
    pub covered_through: Option<EventId>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OutputClass {
    Output,
    Tool,
    Thinking,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum OutputBody {
    /// Durable status and ephemeral observations are deliberately separate.
    Update { status: TaskStatus, detail: StatusDetail },
    Observation { content: Payload },
    Status {
        status: TaskStatus,
        interactions: Vec<Interaction>,
    },
    Artifact {
        source: CorrelationKey,
        artifact_id: ArtifactId,
        class: OutputClass,
        completion: ArtifactCompletion,
        update: ArtifactUpdate,
    },
    Terminal {
        #[serde(skip_serializing_if = "StatusDetail::is_empty", default)]
        detail: StatusDetail,
        status: TerminalStatus,
        result_ref: BlobRef,
    },
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OutputEvent {
    pub hop: crate::HopMetadata,
    pub id: EventId,
    pub tid: Tid,
    pub body: OutputBody,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FinalTaskRecord {
    #[serde(skip_serializing_if = "StatusDetail::is_empty", default)]
    pub detail: StatusDetail,
    pub schema_version: u32,
    pub scope: TaskScope,
    pub sid: Sid,
    pub tid: Tid,
    pub status: TerminalStatus,
    pub snapshot: Payload,
    pub result: Payload,
    pub source_commit: CommitSeq,
    pub finalized_at: TimestampMillis,
}

pub const THINKING_V1: &str = "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/thinking/v1.md";
pub const TOOLS_V2: &str = "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/tools/v2.md";
pub const HITL_V1: &str = "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/hitl/v1.md";

/// The status payload contains message, timestamp and event metadata. The task
/// metadata has a different lifetime. Both can be immutable blob references.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct StatusDetail {
    pub update: Option<Payload>,
    pub task_metadata: Option<Payload>,
    pub waiting: Option<WaitingState>,
    /// Identity of the reply consumed by the Worker, never exposed on the wire.
    pub reply: Option<InputId>,
}
impl StatusDetail {
    pub fn is_empty(&self) -> bool { self == &Self::default() }
    pub fn inherit(&mut self, previous: &Self) {
        if self.task_metadata.is_none() { self.task_metadata.clone_from(&previous.task_metadata); }
        if self.reply.is_none() { self.reply.clone_from(&previous.reply); }
    }
    pub fn payloads_mut(&mut self) -> impl Iterator<Item = &mut Payload> {
        self.update.iter_mut().chain(self.task_metadata.iter_mut())
    }
}

/// Identifies the committed wait, independently of any protocol interaction IDs.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WaitingState {
    pub input_id: InputId,
    pub mode: WaitingMode,
    pub expires_at_ms: Option<i64>,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WaitingMode { PlainText, StructuredHitl, Authorization }

/// Match only the identifiers and kinds of this committed batch. The protocol
/// server validates the questions, allowed decisions and answers.
pub fn hitl_batch(message: &serde_json::Value, phase: &str) -> Option<std::collections::BTreeMap<String, String>> {
    let mut batch = std::collections::BTreeMap::new();
    if !message["extensions"].as_array()?.iter().any(|v| v == HITL_V1) { return None; }
    let mut bytes = 0;
    for part in message["parts"].as_array()? {
        if part["text"].is_string() { continue; }
        let data = part.get("data")?;
        let size = serde_json::to_vec(data).ok()?.len();
        bytes += size;
        let id = data["interactionId"].as_str()?;
        let kind = data["kind"].as_str()?;
        if size > 65536 || bytes > 262144 || id.trim().is_empty() || data["phase"] != phase
            || !matches!(kind, "ask_user" | "exec" | "mode_switch") || batch.insert(id.to_owned(), kind.to_owned()).is_some() {
            return None;
        }
    }
    (1..=16).contains(&batch.len()).then_some(batch)
}

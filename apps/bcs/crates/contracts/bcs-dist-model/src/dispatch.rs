use crate::ids::*;
use serde::{Deserialize, Serialize};

pub const DISPATCH_SCHEMA_VERSION: u32 = 1;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DispatchSpec {
    pub hop: crate::HopMetadata,
    pub schema_version: u32,
    pub sid: Sid,
    pub tid: Tid,
    pub did: Did,
    pub source: CorrelationKey,
    pub attempt: u32,
    pub agent: AgentId,
    pub pool: PoolId,
    pub downstream_context: Option<String>,
    pub request: Payload,
    pub deadline: TimestampMillis,
}

/// What a Runner asks for: a call to one Agent. It carries no execution route;
/// the Worker picks the pool and commits the full [`DispatchSpec`].
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DispatchRequest {
    pub schema_version: u32,
    pub sid: Sid,
    pub tid: Tid,
    pub did: Did,
    pub source: CorrelationKey,
    pub attempt: u32,
    pub agent: AgentId,
    pub downstream_context: Option<String>,
    pub request: Payload,
    pub deadline: TimestampMillis,
}

impl DispatchRequest {
    /// Fix the execution route. Only the Worker calls this, before the
    /// `CreateDispatch` effect is committed; the pool is immutable afterwards.
    pub fn route(self, pool: PoolId, hop: crate::HopMetadata) -> DispatchSpec {
        DispatchSpec {
            hop,
            schema_version: self.schema_version,
            sid: self.sid,
            tid: self.tid,
            did: self.did,
            source: self.source,
            attempt: self.attempt,
            agent: self.agent,
            pool,
            downstream_context: self.downstream_context,
            request: self.request,
            deadline: self.deadline,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Holder {
    pub instance: Instance,
    pub epoch: HolderEpoch,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RemoteTaskRef {
    /// Frozen interactive policy for continuation, polling and recovery RPCs.
    #[serde(default)]
    pub hitl: bool,
    pub task_id: String,
    pub context_id: Option<String>,
}

/// A definitive reply with no Task to query on takeover.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirectMessage {
    pub context_id: Option<String>,
    /// Replace the result atomically. JSON Merge Patch would delete nested nulls.
    #[serde(with = "atomic_payload")]
    pub result: Payload,
}

mod atomic_payload {
    use super::*;

    pub fn serialize<S: serde::Serializer>(value: &Payload, serializer: S) -> Result<S::Ok, S::Error> {
        [value].serialize(serializer)
    }

    pub fn deserialize<'de, D: serde::Deserializer<'de>>(deserializer: D) -> Result<Payload, D::Error> {
        let [value] = <[Payload; 1]>::deserialize(deserializer)?;
        Ok(value)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchPhase {
    Created,
    Claimed,
    Sending,
    Accepted,
    Ended,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchOutcome {
    Completed,
    Failed,
    Canceled,
    Unknown,
}

/// Definitive remote termination; uncertainty cannot be supplied as completion.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FinalDispatchOutcome {
    Completed,
    Failed,
    Canceled,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PendingInput {
    pub seq: InputSeq,
    pub input_id: InputId,
    pub business_digest: Digest,
    pub payload: Payload,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CancelIntent {
    pub request_id: RequestId,
    pub reason: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum CancelObservation {
    NotSent,
    Sending,
    RequestAccepted,
    ConfirmedCanceled,
    AlreadyFinished { outcome: FinalDispatchOutcome },
    Rejected { code: String },
    OutcomeUnknown,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DispatchControlState {
    pub cancel: Option<CancelIntent>,
    pub pending_input: Vec<PendingInput>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DispatchExecution {
    pub holder: Option<Holder>,
    pub phase: DispatchPhase,
    pub remote: Option<RemoteTaskRef>,
    /// When present, replay this result before any attempt to contact the agent.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub direct_message: Option<DirectMessage>,
    /// Survives removing pending_input; no acknowledgement may skip an unknown input.
    pub confirmed_input_through: Option<InputSeq>,
    /// A definitive refusal retires an attempt without claiming acceptance.
    /// Retain its waiting message digest to re-open only that exact batch.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rejected_input: Option<(InputSeq, Digest)>,
    pub cancellation: CancelObservation,
    pub outcome: Option<DispatchOutcome>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DispatchView {
    pub spec: DispatchSpec,
    pub control: DispatchControlState,
    pub execution: DispatchExecution,
}

impl DispatchExecution {
    pub fn settled_input_through(&self) -> Option<InputSeq> {
        self.confirmed_input_through.max(self.rejected_input.as_ref().map(|(seq, _)| *seq))
    }
}

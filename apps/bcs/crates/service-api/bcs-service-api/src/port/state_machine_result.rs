use async_trait::async_trait;

use crate::{ServiceError, ServiceResult};

#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StateMachineResultPublishCommand {
    pub run_id: String,
    pub group_id: String,
    pub session_id: String,
    pub sender_bot_id: String,
    pub content: String,
    pub created_at_ms: u64,
}

/// Publishes a completed one-shot state-machine result back into its chat
/// session without coupling the collaboration runtime to routing or delivery.
/// Success acknowledges durable Group queue acceptance for managed recipients
/// and synchronous delivery acceptance for legacy recipients, not Bot completion.
/// An error may follow a partial publication. Conflicting history, empty queue
/// admissions and rejected recipients must not be acknowledged as success.
/// Stable message identity deduplicates history, but does not promise idempotent
/// Bot routing: callers must not blindly replay an ambiguous invocation.
/// Bot-only structured terminal Run result. The runtime owns the fixed
/// metadata text; the transport only needs stable message identity and the
/// single manager recipient.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StateMachineRunResultPublishCommand {
    pub run_id: String,
    pub group_id: String,
    pub session_id: String,
    pub recipient_bot_id: String,
    pub content: String,
    pub created_at_ms: u64,
}

/// The Chat/session/group boundary did not accept the notice (for example the
/// Session already ended, the Group closed, or the recipient left). It is a
/// terminal skip, not a retryable failure.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StateMachineRunResultPublishOutcome {
    Accepted,
    Skipped,
}

#[async_trait]
pub trait StateMachineResultPublisherPort: Send + Sync {
    async fn publish_state_machine_result(
        &self,
        cmd: StateMachineResultPublishCommand,
    ) -> ServiceResult<()>;

    /// Deliver one bot-only terminal Run result through the existing Send
    /// queue. Idempotent per `run-result:{run_id}`; repeated calls for the same
    /// Run must not create a second logical message or delivery.
    async fn publish_state_machine_run_result(
        &self,
        _cmd: StateMachineRunResultPublishCommand,
    ) -> ServiceResult<StateMachineRunResultPublishOutcome> {
        Err(ServiceError::InvalidOperation {
            message: "state-machine run result publication is not configured".to_string(),
            request_id: None,
        })
    }
}

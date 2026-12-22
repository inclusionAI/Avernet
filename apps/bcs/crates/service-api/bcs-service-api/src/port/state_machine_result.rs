use async_trait::async_trait;

use crate::ServiceResult;

/// Server-owned v1 failure/cancellation notice. The collaboration transaction
/// freezes these facts from the original Run. No ingress accepts this command.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RunResultCommand {
    pub run_id: String,
    pub group_id: String,
    pub session_id: String,
    pub creator_bot_id: String,
    pub content: String,
    pub created_at_ms: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunResultPath {
    Managed,
    Direct,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RunResultOutcome {
    /// The queue owns further recovery. This includes an already completed Send.
    Queued { delivery_id: String },
    /// Direct transport accepted the Send.
    Delivered,
    /// The Chat, Group or original creator is no longer eligible.
    Ineligible,
    /// Capacity or an explicit not-sent result permits a later attempt.
    Deferred,
    /// Stored or downstream terminal failure. Never create a second Send.
    Rejected,
    /// The stable identity exists with different facts or without its unique Send.
    Conflict,
    /// A transport attempt may have escaped. Never replay automatically.
    Unknown,
    /// A read-only reconciliation found no admission.
    Missing,
}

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
#[async_trait]
pub trait StateMachineResultPublisherPort: Send + Sync {
    /// Select once and durably record the path before calling publish_run_result.
    async fn run_result_path(&self, _cmd: &RunResultCommand) -> ServiceResult<RunResultPath> {
        Err(crate::ServiceError::InternalError("run result routing unavailable".into()))
    }

    /// Managed attempts reconcile the original message and Send first.
    /// Set lookup_only to perform that check without starting new work.
    /// Direct calls require a durable sending marker. Only pre-send errors
    /// may return Err on that path. Interrupted calls are uncertain.
    async fn publish_run_result(
        &self, _cmd: RunResultCommand, _path: RunResultPath, _lookup_only: bool,
    ) -> ServiceResult<RunResultOutcome> {
        Err(crate::ServiceError::InternalError("run result delivery unavailable".into()))
    }

    async fn publish_chat_result_with_receipt(
        &self, cmd: StateMachineResultPublishCommand,
    ) -> crate::StateMachineChatResultOutcome {
        // Legacy implementations may have sent to the creator before another
        // target failed. Only an explicit not-sent error proves otherwise.
        use crate::StateMachineChatResultOutcome as Receipt;
        match self.publish_state_machine_result(cmd).await {
            Ok(()) => Receipt::Published,
            Err(error @ crate::ServiceError::DeliveryNotSent { .. }) => Receipt::Failed { error: error.to_string() },
            Err(error) => Receipt::DeliveryUnknown { error: error.to_string() },
        }
    }

    async fn publish_state_machine_result(
        &self,
        cmd: StateMachineResultPublishCommand,
    ) -> ServiceResult<()>;
}

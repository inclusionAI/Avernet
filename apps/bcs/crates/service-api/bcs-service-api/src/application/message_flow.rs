//! Message-flow use-case contracts.

use async_trait::async_trait;
use bcs_domain::{Attachment, ChannelType};
use serde_json::Value;

use crate::{
    core::{DeliveryType, GroupMessageType, MessageRole, ServiceError, ServiceResult},
    port::{BotDeliveryResult, FrontendDeliveryResult},
};

use super::principal::CallerContext;

/// Opt-in external Channel identity for one Human-authored inbound message.
///
/// The Channel application service is the only production caller that should
/// populate this value. Message flow treats its presence as authorization to
/// expose the external user id and display name to the target Bot.
#[derive(Debug, Clone)]
pub struct ChannelSenderIdentity {
    pub channel_type: ChannelType,
    pub user_id: String,
    pub actor_id: String,
    pub display_name: String,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ChatEventState {
    Delta,
    Final,
    Aborted,
    Error,
    ToolCallStart,
    ToolCallEnd,
}

#[derive(Debug, Clone)]
pub struct WebSendCommand {
    /// Request-only credential; only the bound direct provider may consume it.
    pub caller_execution: Option<super::caller_execution::CallerExecution>,
    pub caller: CallerContext,
    pub group_id: String,
    pub session_id: Option<String>,
    pub from_actor_id: String,
    pub from_name: Option<String>,
    pub message: String,
    pub mentions: Vec<String>,
    pub attachments: Option<Vec<Attachment>>,
    pub thinking: Option<String>,
    pub idempotency_key: Option<String>,
    /// Original IM message id when this command came from a channel ingress.
    pub source_im_message_id: Option<String>,
    /// External sender attribution explicitly enabled by the resolved Bot binding.
    pub channel_sender_identity: Option<ChannelSenderIdentity>,
    pub sender_conn_id: Option<u64>,
    pub provider_bypass_headers: Vec<(String, String)>,
}

#[derive(Debug)]
pub struct WebSendOutcome {
    pub queue_admission: Option<super::message_delivery::DeliveryAdmissionView>,
    /// The application-assigned business-operation identity the
    /// output permits and operation-tagged frames belong to
    /// (bot-authority spec §8.2). `active_run_ids` remains response
    /// metadata only; Run bindings derive from THIS identity.
    pub operation_id: String,
    pub primary_run_id: String,
    pub status: String,
    pub active_run_ids: Vec<String>,
    pub bot_deliveries: Vec<BotDeliveryResult>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
    pub mentions: Vec<String>,
    pub hidden_mentions: Vec<bcs_domain::HiddenMentionInfo>,
    pub delivered_count: usize,
    pub failed_count: usize,
    pub delivery_results: Vec<MessageDeliveryResult>,
}

#[derive(Debug, Clone)]
pub struct GroupChatCommand {
    pub caller: CallerContext,
    pub group_id: String,
    pub requested_sender_id: Option<String>,
    pub message: String,
    pub session_id: Option<String>,
    pub provider_bypass_headers: Vec<(String, String)>,
}

#[derive(Debug)]
pub struct GroupChatOutcome {
    pub queue_admission: Option<super::message_delivery::DeliveryAdmissionView>,
    pub group_id: String,
    pub driver_bot_id: String,
    pub delivered_count: usize,
    pub failed_count: usize,
    pub delivery_results: Vec<MessageDeliveryResult>,
    pub mentions: Vec<String>,
    pub hidden_mentions: Vec<bcs_domain::HiddenMentionInfo>,
}

#[derive(Debug, Clone)]
pub struct PersistentGroupSendCommand {
    pub caller: CallerContext,
    pub group_id: String,
    pub sender: String,
    pub content: String,
    pub message_type: GroupMessageType,
    pub role: MessageRole,
    pub max_group_messages: u64,
    pub store_messages: bool,
}

#[derive(Debug)]
pub struct PersistentGroupSendOutcome {
    pub queue_admission: Option<super::message_delivery::DeliveryAdmissionView>,
    pub message_id: String,
    pub routed_to: Vec<String>,
    pub mentions: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct MessageDeliveryResult {
    pub bot_uuid: String,
    pub delivery_type: DeliveryType,
    pub success: bool,
    pub error: Option<String>,
}

#[derive(Debug, Clone)]
pub struct BotEventCommand {
    pub bot_id: String,
    pub run_id: String,
    pub group_id: String,
    pub event_type: String,
    pub event_payload: Value,
    pub state: ChatEventState,
    /// Session layer id (`{group_id}:{8_hex}`) when the bot responded
    /// in the context of a specific session (not just the group).
    pub bcs_session_id: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProviderEventSource {
    Sse,
    Callback,
}

#[derive(Debug, Clone)]
pub struct ProviderEventIngestCommand {
    pub source: ProviderEventSource,
    pub event: BotEventCommand,
}

#[derive(Debug)]
pub struct BotEventOutcome {
    pub bot_deliveries: Vec<BotDeliveryResult>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
    pub unregistered_run_ids: Vec<String>,
    pub mentions: Vec<String>,
    pub delivered_count: usize,
    pub failed_count: usize,
    pub delivery_results: Vec<MessageDeliveryResult>,
}

#[derive(Debug, Clone)]
pub struct GroupCallbackCommand {
    pub group_id: String,
    pub message: String,
    pub mentions: Vec<String>,
    pub metadata: Option<Value>,
    pub store_message: bool,
}

#[derive(Debug)]
pub struct GroupCallbackOutcome {
    pub bot_deliveries: Vec<BotDeliveryResult>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
    pub mentions: Vec<String>,
    pub delivered_count: usize,
    pub failed_count: usize,
    pub delivery_results: Vec<MessageDeliveryResult>,
}

#[derive(Debug, Clone)]
pub struct ChatAbortCommand {
    pub caller: CallerContext,
    pub group_id: String,
    pub session_id: String,
    pub bot_id: String,
    pub run_id: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChatAbortScope {
    pub group_id: String,
    pub session_id: String,
    pub bot_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChatAbortFailure {
    pub run_id: String,
    pub code: String,
    pub message: String,
}

#[derive(Debug)]
pub struct ChatAbortOutcome {
    pub aborted: bool,
    pub aborted_run_ids: Vec<String>,
    pub bot_deliveries: Vec<BotDeliveryResult>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
    pub failures: Vec<ChatAbortFailure>,
}

/// Cancel the newest message from this Human that still has unsent queued
/// deliveries in the canonical Session. Running work is deliberately outside
/// this command; callers use `chat.abort` for that distinct operation.
#[derive(Debug, Clone)]
pub struct CancelLatestQueuedMessageCommand {
    pub caller: CallerContext,
    pub group_id: String,
    pub session_id: String,
}

#[derive(Debug, Clone, serde::Serialize)]
pub struct CancelLatestQueuedMessageOutcome {
    pub message_id: Option<String>,
    pub cancelled: Vec<super::message_delivery::DeliveryStatusView>,
}

#[derive(Debug, Clone)]
pub struct TaskDispatchCommand {
    pub driver_bot_id: String,
    pub group_id: String,
    pub target_bot_id: String,
    pub target_bot_name: Option<String>,
    pub payload: Value,
}

#[derive(Debug)]
pub struct TaskDispatchOutcome {
    pub task_id: String,
    /// `queued` means canonical message and target delivery are durable, not
    /// that the Worker has received it. Legacy direct dispatch uses `dispatched`.
    pub status: String,
    pub bot_deliveries: Vec<BotDeliveryResult>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TaskRunAliasRegistration {
    Registered,
    NotTask,
    Rejected,
}

#[derive(Debug, Clone)]
pub struct TaskMessageCommand {
    pub worker_bot_id: String,
    pub group_id: String,
    pub payload: Value,
}

#[derive(Debug)]
pub struct TaskMessageOutcome {
    /// `queued` is durable acceptance; an empty bot_deliveries is expected then.
    pub status: String,
    pub bot_deliveries: Vec<BotDeliveryResult>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
}

#[derive(Debug, Clone)]
pub struct TaskCompleteCommand {
    pub task_id: String,
    pub bot_id: String,
    pub via_echo: bool,
    pub payload: Value,
}

#[derive(Debug, Clone)]
pub struct TaskCompleteOutcome {
    pub status: String,
    pub blocked: bool,
    pub pending: Vec<String>,
    pub callback_requested: bool,
    pub completed_session: Option<crate::Session>,
    pub frontend_deliveries: Vec<FrontendDeliveryResult>,
}

/// Request to fuse contexts from multiple bots.
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize)]
pub struct FusionRequest {
    pub question: String,
    pub participants: Vec<String>,
    #[serde(default)]
    pub focus: Option<String>,
    #[serde(default)]
    pub session_id: Option<String>,
    #[serde(default)]
    pub fusion_mode: Option<String>,
}

/// Response from context fusion.
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize)]
pub struct FusionResponse {
    pub perspectives: Vec<ParticipantPerspective>,
    #[serde(default)]
    pub conflicts: Vec<Conflict>,
    #[serde(default)]
    pub alignment_points: Vec<String>,
    #[serde(default)]
    pub recommendation: Option<String>,
    #[serde(default)]
    pub key_insights: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub extra: Option<Value>,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct ParticipantPerspective {
    pub bot_uuid: String,
    pub name: String,
    pub emoji: String,
    pub summary: String,
    #[serde(default)]
    pub key_points: Vec<String>,
    #[serde(default)]
    pub concerns: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub confidence: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub participant_type: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub evidence: Option<Vec<String>>,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct Conflict {
    pub parties: Vec<String>,
    pub issue: String,
    pub positions: Vec<ConflictPosition>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub severity: Option<String>,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct ConflictPosition {
    pub bot_uuid: String,
    pub view: String,
}

#[async_trait]
pub trait MessageFlowService: Send + Sync {
    async fn get_delivery_policy(&self, _caller: CallerContext) -> ServiceResult<bcs_config_api::message_delivery::DeliveryPolicyRecord> {
        Err(service_not_configured("delivery policy management"))
    }
    async fn replace_delivery_policy(&self, _caller: CallerContext, _expected_version: u64, _policy: bcs_config_api::message_delivery::DeliveryPolicy) -> ServiceResult<bcs_config_api::message_delivery::DeliveryPolicyRecord> {
        Err(service_not_configured("delivery policy management"))
    }
    /// Internal callback recovery after Provider authentication; checks the
    /// persisted owner against the authenticated Bot's current binding.
    async fn resolve_managed_provider_run(&self, _run_id: &str, _provider_id: &str, _bot_id: &str) -> ServiceResult<Option<crate::BotRunContext>> { Ok(None) }
    async fn query_message_deliveries(&self, _query: super::message_delivery::DeliveryStatusQuery) -> ServiceResult<Vec<super::message_delivery::DeliveryStatusView>> {
        Err(service_not_configured("message delivery status"))
    }
    async fn cancel_message_deliveries(&self, _command: super::message_delivery::CancelMessageDeliveryCommand) -> ServiceResult<Vec<super::message_delivery::CancelMessageDeliveryResult>> {
        Err(service_not_configured("message delivery cancellation"))
    }
    async fn resolve_message_delivery(&self, _command: super::message_delivery::ResolveMessageDeliveryCommand) -> ServiceResult<super::message_delivery::DeliveryStatusView> {
        Err(service_not_configured("message delivery resolution"))
    }
    async fn shutdown_managed_delivery(&self) -> ServiceResult<()> { Ok(()) }
    async fn record_delivery_acceptance(
        &self,
        _request_id: &str,
        _bot_id: &str,
        _downstream_run_id: Option<&str>,
    ) -> ServiceResult<()> { Ok(()) }

    /// Internal server-only handoff. See StateMachineResultPublisherPort.
    async fn run_result_path(&self, _cmd: &crate::RunResultCommand) -> ServiceResult<crate::RunResultPath> {
        Err(service_not_configured("run result routing"))
    }

    async fn publish_run_result(
        &self, _cmd: crate::RunResultCommand, _path: crate::RunResultPath, _lookup_only: bool,
    ) -> ServiceResult<crate::RunResultOutcome> {
        Err(service_not_configured("run result delivery"))
    }

    /// Publish a one-shot Run's immutable chat result. Managed targets are
    /// accepted durably; legacy targets must acknowledge synchronous delivery.
    /// History identity is stable; ambiguous legacy calls must not be replayed.
    async fn publish_chat_result_with_receipt(
        &self, cmd: crate::StateMachineResultPublishCommand,
    ) -> crate::StateMachineChatResultOutcome {
        // Legacy implementations may have sent to the creator before another
        // target failed. Only an explicit not-sent error proves otherwise.
        use crate::StateMachineChatResultOutcome as Receipt;
        match self.publish_state_machine_result(cmd).await {
            Ok(()) => Receipt::Published,
            Err(error @ ServiceError::DeliveryNotSent { .. }) => Receipt::Failed { error: error.to_string() },
            Err(error) => Receipt::DeliveryUnknown { error: error.to_string() },
        }
    }

    async fn publish_state_machine_result(
        &self,
        _cmd: crate::StateMachineResultPublishCommand,
    ) -> ServiceResult<()> {
        Err(service_not_configured("state-machine result publication"))
    }

    async fn handle_web_send(&self, cmd: WebSendCommand) -> ServiceResult<WebSendOutcome>;

    async fn handle_group_chat(&self, _cmd: GroupChatCommand) -> ServiceResult<GroupChatOutcome> {
        Err(service_not_configured("message flow service"))
    }

    async fn handle_persistent_group_send(
        &self,
        _cmd: PersistentGroupSendCommand,
    ) -> ServiceResult<PersistentGroupSendOutcome> {
        Err(service_not_configured("message flow service"))
    }

    async fn handle_bot_event(&self, cmd: BotEventCommand) -> ServiceResult<BotEventOutcome>;
    async fn ingest_provider_event(
        &self,
        cmd: ProviderEventIngestCommand,
    ) -> ServiceResult<BotEventOutcome> {
        self.handle_bot_event(cmd.event).await
    }
    async fn handle_group_callback(
        &self,
        cmd: GroupCallbackCommand,
    ) -> ServiceResult<GroupCallbackOutcome>;
    async fn handle_chat_abort(&self, cmd: ChatAbortCommand) -> ServiceResult<ChatAbortOutcome>;
    async fn cancel_latest_queued_message(
        &self,
        _cmd: CancelLatestQueuedMessageCommand,
    ) -> ServiceResult<CancelLatestQueuedMessageOutcome> {
        Err(service_not_configured("latest queued message cancellation"))
    }
    async fn resolve_chat_abort_scope(
        &self,
        _group_id: &str,
        _run_id: &str,
    ) -> ServiceResult<Option<ChatAbortScope>> {
        Ok(None)
    }
    /// Legacy Runs move the IM source to the accepted identity. Admitted output
    /// Runs retain it on the canonical identity used by event normalization.
    async fn rebind_channel_source_message(
        &self,
        _source_run_id: &str,
        _accepted_run_id: &str,
    ) -> ServiceResult<bool> {
        Ok(false)
    }
    /// Register an authenticated Bot acceptance alias. In addition to Task
    /// correlation, an admitted output Run (including NotTask) retains its
    /// canonical operation, producer scope and terminal identity. Conflicting
    /// aliases and wrong-Bot acceptances must be rejected before publication.
    async fn register_task_run_alias(
        &self,
        task_id: &str,
        run_id: &str,
        bot_id: &str,
    ) -> ServiceResult<TaskRunAliasRegistration>;
    async fn handle_task_dispatch(
        &self,
        cmd: TaskDispatchCommand,
    ) -> ServiceResult<TaskDispatchOutcome>;
    async fn handle_task_message(
        &self,
        _cmd: TaskMessageCommand,
    ) -> ServiceResult<TaskMessageOutcome> {
        Err(service_not_configured("task message service"))
    }
    async fn handle_task_complete(
        &self,
        cmd: TaskCompleteCommand,
    ) -> ServiceResult<TaskCompleteOutcome>;
}

#[derive(Debug, Clone)]
pub struct GroupFusionCommand {
    pub group_id: String,
    pub request: FusionRequest,
}

#[async_trait]
pub trait GroupFusionService: Send + Sync {
    async fn fuse_for_group(&self, cmd: GroupFusionCommand) -> ServiceResult<FusionResponse>;
}

fn service_not_configured(name: &str) -> ServiceError {
    ServiceError::InvalidOperation {
        message: format!("{name} is not configured"),
        request_id: None,
    }
}

//! Channel use-case service。
//!
//! HTTP 回调 adapter 调 `handle_inbound`;message-flow 出站 hook 调 `try_outbound`;
//! HTTP/CLI 管理 binding。实现在 `services/bcs-channel`。

use async_trait::async_trait;

use bcs_domain::{
    Attachment, BindingTarget, GroupChatScope, ChannelBinding, ChannelConfig, ChannelType,
    ConversationSessionMap, ParticipantRole, Visibility,
};

use crate::core::ServiceError;
use crate::port::channel_delivery::{
    ChannelOutboundEventKind, ChannelOutboundPurpose, ChannelRenderHint,
};

/// Channel use-case 错误。
#[derive(Debug, thiserror::Error)]
pub enum ChannelUseCaseError {
    #[error("channel binding not found: {0}")]
    NotFound(String),
    #[error("invalid channel params: {0}")]
    InvalidParams(String),
    #[error("channel binding conflict: {0}")]
    Conflict(String),
    /// The existing target is internal. Resolve it through the caller's
    /// authorized detail service before disclosing even its ID.
    #[error("channel binding conflict: {message}")]
    BindingConflict { message: String, target: BindingTarget },
    #[error(transparent)]
    Internal(ServiceError),
}

impl From<ServiceError> for ChannelUseCaseError {
    fn from(e: ServiceError) -> Self {
        ChannelUseCaseError::Internal(e)
    }
}

/// Failure category for normalized channel inbound processing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ChannelInboundFailureKind {
    CallerExecutionUnavailable,
    InvalidInbound,
    UnsupportedAttachment,
    AttachmentProcessingFailed,
    BindingNotFound,
    BindingLookupFailed,
    ActorResolutionFailed,
    ContextResolutionFailed,
    SessionResolutionFailed,
    DispatchFailed,
    Internal,
}

/// Typed failure returned while processing normalized channel inbound messages.
#[derive(thiserror::Error)]
#[error("channel inbound {kind:?} (retryable={retryable})")]
pub struct ChannelInboundError {
    pub kind: ChannelInboundFailureKind,
    pub retryable: bool,
    diagnostic: String,
}

impl std::fmt::Debug for ChannelInboundError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ChannelInboundError")
            .field("kind", &self.kind)
            .field("retryable", &self.retryable)
            .finish()
    }
}

impl ChannelInboundError {
    #[doc(hidden)]
    #[deprecated(note = "Use ChannelInboundError::new with InvalidInbound instead")]
    #[allow(non_snake_case)]
    pub fn InvalidMessage(diagnostic: String) -> Self {
        Self::new(ChannelInboundFailureKind::InvalidInbound, false, diagnostic)
    }

    #[doc(hidden)]
    #[deprecated(note = "Use ChannelInboundError::new with a typed failure kind instead")]
    #[allow(non_snake_case)]
    pub fn Service(diagnostic: String) -> Self {
        Self::new(ChannelInboundFailureKind::Internal, true, diagnostic)
    }

    pub fn new(
        kind: ChannelInboundFailureKind,
        retryable: bool,
        diagnostic: impl Into<String>,
    ) -> Self {
        Self {
            kind,
            retryable,
            diagnostic: diagnostic.into(),
        }
    }

    /// Returns diagnostic context intended only for structured logs and telemetry.
    pub fn diagnostic_for_logging(&self) -> &str {
        &self.diagnostic
    }
}

/// 一条入站 IM 消息(已由 adapter 从 IM 原生 body 解析为中性结构)。
#[derive(Debug, Clone)]
pub struct InboundMessage {
    /// Runtime-only sender identity attested by a trusted channel adapter.
    /// Raw protocol parsers and unverified ingress must leave this unset.
    pub caller_ingress: Option<super::caller_identity::AuthenticatedHumanCallerIngress>,
    /// Trusted callback credential; absent for unauthenticated ingress. Never persisted.
    pub execution_token: Option<super::caller_execution::ExecutionToken>,
    pub channel_type: ChannelType,
    pub account_ref: String,
    pub im_conversation_id: String,
    /// 钉钉 conversationType:1=单聊,2=群。
    pub conversation_type: String,
    pub im_user_id: String,
    pub im_user_nick: Option<String>,
    pub text: String,
    /// Channel-normalized temporary attachments. Capability URLs must not be persisted.
    pub attachments: Option<Vec<Attachment>>,
    /// 该消息是否 @ 了本机器人(isInAtList / atUsers 命中)。
    pub is_at_bot: bool,
    /// 去重用。
    pub msg_id: String,
}

/// 创建 binding 入参。
#[derive(Debug, Clone)]
pub struct CreateBindingCommand {
    pub channel_type: ChannelType,
    pub account_ref: String,
    pub target: BindingTarget,
    /// Provider-specific group chat scope; applies to bot and group targets.
    pub group_chat_scope: Option<GroupChatScope>,
    pub outbound_visibility: Visibility,
    pub env: String,
    pub created_by: Option<String>,
    pub config: ChannelConfig,
}

/// 出站 hook 的单条事件(由 message-flow 在 bot_event/human send 路径构造)。
#[derive(Debug, Clone)]
pub struct OutboundMessage {
    pub group_id: String,
    pub bcs_session_id: String,
    pub run_id: String,
    pub sender_actor_id: String,
    pub sender_role: ParticipantRole,
    /// 发送者显示名(用于 "[name]" 前缀)。
    pub sender_label: String,
    pub kind: ChannelOutboundEventKind,
    pub purpose: ChannelOutboundPurpose,
    pub text: Option<String>,
    pub raw_payload: serde_json::Value,
    pub render_hint: ChannelRenderHint,
    /// Original IM message id when this run was started by a channel message.
    pub source_im_message_id: Option<String>,
    /// Trusted BCS dispatch mode; never inferred from a Bot event payload.
    pub caller_dispatch: bool,
    /// 该消息是否来自 IM(防回环:来自 IM 的不再转发回去)。
    pub source_is_channel: bool,
}

#[async_trait]
pub trait ChannelService: Send + Sync {
    /// 入站:解析 binding → 确保 Human actor → 按 group strategy 分流:
    /// Chat 型 session 调 MessageFlowService,StateMachine 触发 runtime task。
    /// Errors are classified for the delivery adapter to provide actionable feedback.
    async fn handle_inbound(&self, msg: InboundMessage) -> Result<(), ChannelInboundError>;

    /// Resolve the sole Human speaker of a server-owned, single-Bot channel
    /// Session. Implementations must verify the live binding and conversation
    /// mapping. The Group carries the projected Session participants; an
    /// unproven or shared Session returns `None`.
    async fn exclusive_session_speaker(
        &self,
        _session: &bcs_domain::Session,
        _group: &bcs_domain::Group,
    ) -> Result<Option<String>, ChannelUseCaseError> {
        Ok(None)
    }

    /// 出站 hook:若 session 绑定了 channel 会话且可见性允许,则投递到 IM。
    /// 无绑定 / 不可见 / 来自 IM(防回环)→ no-op。
    async fn try_outbound(&self, msg: OutboundMessage) -> Result<(), ChannelUseCaseError>;

    async fn create_binding(
        &self,
        cmd: CreateBindingCommand,
    ) -> Result<ChannelBinding, ChannelUseCaseError>;
    async fn list_bindings(&self) -> Result<Vec<ChannelBinding>, ChannelUseCaseError>;
    async fn list_bindings_by_target(
        &self,
        target: BindingTarget,
        channel_type: Option<ChannelType>,
    ) -> Result<Vec<ChannelBinding>, ChannelUseCaseError>;
    /// Query the channel conversation mappings associated with a BCS session.
    /// When no stored mappings remain, return the historical `meta.channel` route,
    /// filtering by its `source` instead of requiring the binding to still exist.
    /// Missing source/binding/conversation IDs yield no result. Historical routes
    /// use the session update time as `last_active_at` and never restore live mappings.
    async fn list_conversations_by_session(
        &self,
        bcs_session_id: &str,
        channel_type: Option<ChannelType>,
    ) -> Result<Vec<ConversationSessionMap>, ChannelUseCaseError>;
    async fn set_binding_status(&self, id: &str, active: bool)
        -> Result<(), ChannelUseCaseError>;
    async fn update_binding_config(
        &self,
        id: &str,
        config: serde_json::Value,
    ) -> Result<(), ChannelUseCaseError>;
    async fn delete_binding(&self, id: &str) -> Result<(), ChannelUseCaseError>;
}

#[cfg(test)]
mod tests {
    use super::{ChannelInboundError, ChannelInboundFailureKind};

    #[test]
    fn inbound_error_exposes_diagnostic_only_for_logging() {
        let error = ChannelInboundError::new(
            ChannelInboundFailureKind::ActorResolutionFailed,
            true,
            "actor write failed",
        );

        assert_eq!(error.kind, ChannelInboundFailureKind::ActorResolutionFailed);
        assert!(error.retryable);
        assert_eq!(error.diagnostic_for_logging(), "actor write failed");
        assert_eq!(
            error.to_string(),
            "channel inbound ActorResolutionFailed (retryable=true)"
        );
        assert_eq!(
            format!("{error:?}"),
            "ChannelInboundError { kind: ActorResolutionFailed, retryable: true }"
        );
    }
}

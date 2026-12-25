//! Channel 持久化 port。
//!
//! 仿 `friend.rs`:repo 拥有存储与行/域映射;业务规则在 `ChannelService`。

use async_trait::async_trait;

use bcs_domain::{
    BindingTarget, ChannelBinding, ChannelType, ConversationSessionMap, ImParticipantMap,
    HumanInputRequest, SessionScope,
};

use crate::types::ServiceResult;

/// ChannelBinding 持久化。
///
/// Repository 实例由 composition root 绑定到单一运行环境；所有读写都只能作用于该环境。
#[async_trait]
pub trait ChannelBindingRepoPort: Send + Sync {
    async fn create(&self, binding: ChannelBinding) -> ServiceResult<()>;
    async fn get(&self, id: &str) -> ServiceResult<Option<ChannelBinding>>;
    /// 入站主查询:按 (channel_type, account_ref) 找一个 Active binding。
    async fn find_active_by_account(
        &self,
        channel_type: ChannelType,
        account_ref: &str,
    ) -> ServiceResult<Option<ChannelBinding>>;
    async fn list(&self) -> ServiceResult<Vec<ChannelBinding>>;
    /// 管理查询：按 Bot/Group target 隔离，可选进一步限定 channel type。
    async fn list_by_target(
        &self,
        target: &BindingTarget,
        channel_type: Option<&str>,
    ) -> ServiceResult<Vec<ChannelBinding>>;
    /// Delete every binding for the exact Bot/Group target in this repository's environment.
    async fn delete_by_target(&self, target: &BindingTarget) -> ServiceResult<u64>;
    async fn set_status(&self, id: &str, active: bool) -> ServiceResult<()>;
    async fn set_config(&self, id: &str, config: serde_json::Value) -> ServiceResult<()>;
    async fn delete(&self, id: &str) -> ServiceResult<()>;
}

/// 会话 → session 映射持久化。
/// 键 (binding_id, im_conversation_id, session_scope, im_user_id)。
/// 调用方负责按 scope 传入会话级 `None` 或 per-sender 的 normalized IM 用户 ID。
#[async_trait]
pub trait ConversationSessionRepoPort: Send + Sync {
    /// Explicit group routes borrow a Session without transferring lifecycle ownership.
    /// Lookup uses only the four conversation key fields of the supplied map.
    async fn route(&self, _key: &ConversationSessionMap) -> ServiceResult<Option<ConversationSessionMap>> {
        Ok(None)
    }
    async fn route_for_session(&self, _id: &str) -> ServiceResult<Option<ConversationSessionMap>> {
        Ok(None)
    }
    /// CAS by current Session (None means absent). None target restores the default.
    /// At most one conversation may borrow a given Session. Unsupported stores reject writes.
    async fn switch_route(&self, _key: &ConversationSessionMap, _expected: Option<&str>, _target: Option<&str>) -> ServiceResult<bool> {
        Ok(false)
    }

    async fn get(
        &self,
        binding_id: &str,
        im_conversation_id: &str,
        session_scope: SessionScope,
        im_user_id: Option<&str>,
    ) -> ServiceResult<Option<ConversationSessionMap>>;
    /// 反查:按 bcs_session_id 找对应会话(出站定位 im_conversation_id 用)。
    async fn find_by_session(
        &self,
        binding_id: &str,
        bcs_session_id: &str,
    ) -> ServiceResult<Option<ConversationSessionMap>>;
    /// 出站主查询:按 BCS session 反查所有 channel conversation mapping。
    async fn list_by_bcs_session(
        &self,
        bcs_session_id: &str,
    ) -> ServiceResult<Vec<ConversationSessionMap>>;
    /// Binding 删除清理：列出该 binding 仍引用的全部 session 映射。
    async fn list_by_binding(
        &self,
        binding_id: &str,
    ) -> ServiceResult<Vec<ConversationSessionMap>>;
    async fn upsert(&self, map: ConversationSessionMap) -> ServiceResult<()>;
    /// Binding 删除清理：删除该 binding 的全部 session 映射。
    async fn delete_by_binding(&self, binding_id: &str) -> ServiceResult<u64>;
    /// Delete the mapping only when it still points at `expected_bcs_session_id`.
    /// This CAS cleanup prevents a failed start from deleting a newer mapping.
    async fn delete_if_session(
        &self,
        binding_id: &str,
        im_conversation_id: &str,
        session_scope: SessionScope,
        im_user_id: Option<&str>,
        expected_bcs_session_id: &str,
    ) -> ServiceResult<bool>;
}

/// IM 用户 → Human actor 映射持久化。键 (channel_type, account_ref, im_user_id)。
#[async_trait]
pub trait ImParticipantRepoPort: Send + Sync {
    async fn get(
        &self,
        channel_type: ChannelType,
        account_ref: &str,
        im_user_id: &str,
    ) -> ServiceResult<Option<ImParticipantMap>>;
    async fn upsert(&self, map: ImParticipantMap) -> ServiceResult<()>;
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HumanInputEnqueueDisposition {
    Notifying,
    Queued,
}

#[async_trait]
pub trait HumanInputRequestRepoPort: Send + Sync {
    /// Persist a request and atomically occupy its active slot when available.
    async fn enqueue(
        &self,
        request: HumanInputRequest,
    ) -> ServiceResult<HumanInputEnqueueDisposition>;
    async fn get(&self, request_id: &str) -> ServiceResult<Option<HumanInputRequest>>;
    async fn list_by_run(&self, run_id: &str) -> ServiceResult<Vec<HumanInputRequest>>;
    async fn find_active_by_scope(
        &self,
        reply_scope_key: &str,
    ) -> ServiceResult<Option<HumanInputRequest>>;
    /// Current queue head, including unsent/unknown notifications. Reply lookup
    /// remains restricted to Active; this read is for stale-slot recovery only.
    async fn find_occupying_by_scope(&self, scope: &str) -> ServiceResult<Option<HumanInputRequest>> {
        let _ = scope;
        Err(crate::ServiceError::InternalError("HumanInput slot recovery is not implemented".into()))
    }
    /// Atomically change notification_pending to notifying before external IO.
    /// Only the winner may send. Preserve the original deadline and payload;
    /// legacy notifying rows are ambiguous and cannot acquire another send.
    async fn begin_notification(&self, request_id: &str, now_ms: u64) -> ServiceResult<bool> {
        let _ = (request_id, now_ms);
        Err(crate::ServiceError::InternalError("HumanInput send barrier is not implemented".into()))
    }
    async fn mark_active(
        &self,
        request_id: &str,
        provider_message_ref: Option<&str>,
        activated_at: u64,
    ) -> ServiceResult<bool>;
    async fn mark_delivery_failed(
        &self,
        request_id: &str,
        error: &str,
    ) -> ServiceResult<bool>;
    async fn mark_responded(&self, request_id: &str, responded_at: u64)
        -> ServiceResult<bool>;
    /// Promote the next non-expired queued request for the exact reply scope.
    async fn promote_next(
        &self,
        reply_scope_key: &str,
        now_ms: u64,
    ) -> ServiceResult<Option<HumanInputRequest>>;
    async fn count_queued(&self, reply_scope_key: &str) -> ServiceResult<usize>;
    async fn close_for_run_node(
        &self,
        run_id: &str,
        node_id: &str,
        status: bcs_domain::HumanInputRequestStatus,
    ) -> ServiceResult<u64>;
}

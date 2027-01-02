use async_trait::async_trait;

use crate::principal::RequestAuthHeaders;
use crate::ServiceResult;

/// Notification kind emitted from the friend-connect workflow.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FriendConnectNotificationKind {
    /// A friend request is pending and needs review.
    ApprovalRequested,
    /// A request was automatically approved.
    AutoApproved,
    /// A request was reviewed manually.
    Reviewed,
    /// The managed Bot's Owner removed a friend; emitted only from
    /// `ConnectService::revoke_friend_as_owner` after a non-empty revoke
    /// and best-effort (failure never rolls back the removal).
    RemovedByOwner,
}

/// Outbound command for friend-connect notifications.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FriendConnectNotificationCommand {
    pub kind: FriendConnectNotificationKind,
    pub env: String,
    pub request_ids: Vec<String>,
    pub applicant_actor_id: String,
    pub target_bot_id: String,
    pub recipient_user_ids: Vec<String>,
    pub message: Option<String>,
    pub request_auth: Option<RequestAuthHeaders>,
    /// Resolved display name of the applicant (a human nick name or a bot
    /// name). When `None`, the adapter falls back to `applicant_actor_id`.
    pub applicant_name: Option<String>,
    /// Resolved display name of the target bot. When `None`, the adapter
    /// falls back to `target_bot_id`.
    pub target_bot_name: Option<String>,
    /// Resolved display name of the target bot's current Owner. The approval
    /// card shows it so the approver can identify who owns the requested Bot.
    /// `None` when the authority/directory lookup is unavailable; the adapter
    /// then only exposes the raw owner user id when one was resolved.
    pub target_bot_owner_name: Option<String>,
    /// User id portion of the target bot's current Owner (never the raw
    /// `human_` actor id). Used as the display fallback when the nickname
    /// cannot be resolved.
    pub target_bot_owner_user_id: Option<String>,
    /// Resolved `applicant_user_id` to send to the backend work-order
    /// API. Only meaningful for a HUMAN applicant: the adapter maps the
    /// command value first, then strips `human_` to a staff_no.
    ///
    /// For Bot applicants the Backend derives the user from the forwarded
    /// Human principal, or from the notification-only Owner principal for
    /// an authenticated Legacy Bot request. Neither path uses this field;
    /// the Bot applicant always travels separately in
    /// `applicant_actor_id` / `biz_data.applicant_actor_id`.
    pub applicant_user_id: Option<String>,
}

#[async_trait]
pub trait FriendConnectNotificationPort: Send + Sync {
    async fn notify(&self, command: FriendConnectNotificationCommand) -> ServiceResult<()>;

    /// A newly persisted approval request from a Bot authenticated as itself
    /// by Legacy ingress. This is trusted service context, not a wire flag.
    /// A configured work-order adapter may resolve the applicant Bot's
    /// Owner for this delivery only; other providers keep normal behavior.
    async fn notify_legacy_bot_request(
        &self,
        command: FriendConnectNotificationCommand,
    ) -> ServiceResult<()> {
        self.notify(command).await
    }
}

/// No-op notification port for local tests and bootstrap wiring until a real
/// backend adapter is plugged in.
pub struct NoopFriendConnectNotificationPort;

#[async_trait]
impl FriendConnectNotificationPort for NoopFriendConnectNotificationPort {
    async fn notify(&self, _command: FriendConnectNotificationCommand) -> ServiceResult<()> {
        Ok(())
    }
}

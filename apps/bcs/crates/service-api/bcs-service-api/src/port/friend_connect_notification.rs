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

/// A Human identity resolved for a friend-connect notification.
///
/// `user_id` is the staff id the product shows next to a display name
/// (for example "199671"); `name` is the resolved nick name when the user
/// directory answered. The card must stay readable even when the directory
/// is unavailable, so callers fall back to the bare `user_id`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FriendConnectParty {
    pub user_id: String,
    pub name: Option<String>,
}

/// Extra Human identities attached to a friend-connect command.
///
/// The applicant Bot's Owner is what lets an approver tell a Bot/assignment
/// relay from its operator. The target Bot's Owner is the approval authority
/// and must be visible on the card before an approve/reject decision.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct FriendConnectIdentity {
    /// Owner of the applicant Bot. `None` for a Human applicant.
    pub applicant_owner: Option<FriendConnectParty>,
    /// Owner of the target Bot.
    pub target_bot_owner: Option<FriendConnectParty>,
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
    /// Human identities resolved by the caller (applicant Bot Owner and
    /// target Bot Owner). `None` keeps the historical payload shape and the
    /// adapter then renders ids/names it already has.
    pub identity: Option<FriendConnectIdentity>,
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

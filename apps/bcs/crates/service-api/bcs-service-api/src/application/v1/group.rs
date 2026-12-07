use async_trait::async_trait;
use serde::{Deserialize, Serialize};

use super::{
    ApplicationError, AuthenticatedCaller, CreateEventSubscriptionRequest, EventSinkInput,
    EventSubscription,
};
use crate::types::{
    EventActor, EventPayload, EventSubscriptionScope, EventSubscriptionScopeType, Group, Session,
};
use crate::InitialGroupRun;

pub use bcs_domain::{
    ActorKind, HumanMentionNotifyMode, MessageViewScope, OpeningMessage, ParticipantMode,
    ParticipantRole,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GroupStatus {
    Active,
    Completed,
    Error,
    Closed,
    Inactive,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GroupVisibility {
    Private,
    Public,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GroupStrategy {
    Chat,
    ManagerWorker,
    StateMachine,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Membership {
    Direct,
    SessionOnly,
    None,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MembershipFilter {
    All,
    Direct,
    SessionOnly,
}

impl Default for MembershipFilter {
    fn default() -> Self {
        Self::All
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupKindFilter {
    Normal,
    Dm,
    All,
}

impl Default for GroupKindFilter {
    fn default() -> Self {
        Self::Normal
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BotFinalDelivery {
    SendToDriver,
    InjectObservers,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GroupDeliveryPolicy {
    pub bot_final_delivery: BotFinalDelivery,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Actor {
    pub actor_id: String,
    pub actor_kind: ActorKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    /// Bot display avatar URL, or null when unavailable. Human actors always
    /// resolve null (bot-avatar plan design §5.1).
    #[serde(default)]
    pub avatar_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Participant {
    pub actor_id: String,
    pub actor_kind: ActorKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    /// Bot display avatar URL, or null when the participant has none. Human
    /// participants resolve null and retained members of soft-deleted Bots
    /// keep their stored face (design §5.2/§5.3).
    #[serde(default)]
    pub avatar_url: Option<String>,
    pub role: ParticipantRole,
    pub mode: ParticipantMode,
    pub message_view_scope: MessageViewScope,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tags: Vec<String>,
}

/// Lightweight participant row for the V1 list summaries (bot-avatar plan
/// design §5.2): identity plus the two nullable display fields. `name` is the
/// Group-membership snapshot verbatim (may be null) and is never backfilled
/// from the registry; the detail-only control fields (role, mode,
/// message_view_scope, tags) are intentionally absent.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParticipantSummary {
    pub actor_id: String,
    pub actor_kind: ActorKind,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub avatar_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum GroupSummary {
    Normal(NormalGroupSummary),
    #[serde(rename = "dm")]
    DirectMessage(DirectMessageGroupSummary),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NormalGroupSummary {
    pub group_id: String,
    pub version: i32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub context: Option<String>,
    pub status: GroupStatus,
    pub visibility: GroupVisibility,
    pub membership: Membership,
    pub originator_actor_id: String,
    pub participant_count: usize,
    pub driver_bot_uuid: String,
    /// Display name from the driver participant, or null when unavailable.
    #[serde(default)]
    pub driver_bot_name: Option<String>,
    pub strategy: GroupStrategy,
    /// Lightweight summaries of every stored member in stored order, with the
    /// membership name snapshot and the current Bot avatar (design §5.2).
    #[serde(default)]
    pub participants: Vec<ParticipantSummary>,
    pub human_mention_notify_mode: HumanMentionNotifyMode,
    pub created_at: u64,
    pub updated_at: u64,
    /// D1 activity key for this group, epoch ms: the max of the persisted
    /// message `created_at` and the `created_at` of every currently persisted
    /// session of the group; a group with neither reports its own `created_at`.
    /// Absent on the wire means `None` (older payloads stay readable) and the
    /// caller falls back to `created_at`. Endpoints that do not populate it —
    /// the public discovery catalog (D4) — omit it entirely.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_activity_at: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirectMessageGroupSummary {
    pub group_id: String,
    pub version: i32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub context: Option<String>,
    pub status: GroupStatus,
    pub visibility: GroupVisibility,
    pub membership: Membership,
    pub originator_actor_id: String,
    pub participant_count: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub peer_actor: Option<Actor>,
    /// Lightweight summaries of every stored member in stored order, with the
    /// membership name snapshot and the current Bot avatar (design §5.2).
    #[serde(default)]
    pub participants: Vec<ParticipantSummary>,
    pub human_mention_notify_mode: HumanMentionNotifyMode,
    pub created_at: u64,
    pub updated_at: u64,
    /// D1 activity key for this group, epoch ms: the max of the persisted
    /// message `created_at` and the `created_at` of every currently persisted
    /// session of the group; a group with neither reports its own `created_at`.
    /// Absent on the wire means `None` (older payloads stay readable) and the
    /// caller falls back to `created_at`. Endpoints that do not populate it —
    /// the public discovery catalog (D4) — omit it entirely.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_activity_at: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StateMachineDefinitionReference {
    pub definition_id: String,
    pub version: i32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StateMachineDefinitionContent {
    pub content_yaml: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum StateMachineDefinition {
    Reference(StateMachineDefinitionReference),
    Content(StateMachineDefinitionContent),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StateMachineParticipantBinding {
    pub binding: String,
    pub actor_ids: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "strategy", rename_all = "snake_case")]
pub enum CollaborationConfiguration {
    Chat(ChatConfiguration),
    ManagerWorker(ManagerWorkerConfiguration),
    StateMachine(StateMachineConfiguration),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChatConfiguration {
    pub delivery_policy: GroupDeliveryPolicy,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ManagerWorkerConfiguration {}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StateMachineConfiguration {
    pub definition: StateMachineDefinition,
    pub participant_bindings: Vec<StateMachineParticipantBinding>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum GroupDetail {
    #[serde(rename = "normal")]
    Collaboration(CollaborationGroupDetail),
    #[serde(rename = "dm")]
    DirectMessage(DirectMessageGroupDetail),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CollaborationGroupDetail {
    #[serde(default)]
    pub catalog_labels: crate::types::catalog_labels::CatalogLabels,
    pub group_id: String,
    pub version: i32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    pub status: GroupStatus,
    pub visibility: GroupVisibility,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub context: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub opening_message: Option<OpeningMessage>,
    pub originator_actor_id: String,
    pub participants: Vec<Participant>,
    pub driver_bot_uuid: String,
    /// Human actor ID of the driver owner, matching the legacy Group detail.
    #[serde(default)]
    pub driver_bot_owner: Option<String>,
    /// Owner display name, or null when the Human registration has no name.
    #[serde(default)]
    pub driver_bot_owner_name: Option<String>,
    pub collaboration: CollaborationConfiguration,
    /// Whether this normal collaboration Group is configured as an A2A
    /// Agent (group A2A publication spec §3). The wire key is exactly
    /// `supportA2A` on both HTTP management entries; every collaboration
    /// detail reports the actual persisted value.
    #[serde(rename = "supportA2A", default)]
    pub support_a2a: bool,
    pub human_mention_notify_mode: HumanMentionNotifyMode,
    pub created_at: u64,
    pub updated_at: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirectMessageGroupDetail {
    #[serde(default)]
    pub catalog_labels: crate::types::catalog_labels::CatalogLabels,
    pub group_id: String,
    pub version: i32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    pub status: GroupStatus,
    pub visibility: GroupVisibility,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub context: Option<String>,
    pub originator_actor_id: String,
    pub participants: Vec<Participant>,
    pub human_mention_notify_mode: HumanMentionNotifyMode,
    pub created_at: u64,
    pub updated_at: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Page<T> {
    pub items: Vec<T>,
    pub total: u64,
    pub offset: u64,
    pub limit: u64,
}

impl<T> Page<T> {
    pub fn empty(offset: u64, limit: u64) -> Self {
        Self {
            items: Vec::new(),
            total: 0,
            offset,
            limit,
        }
    }
}

/// Ordering for the V1 group list (design D1/D3).
///
/// `CreatedAt` is the historical `created_at DESC, group_id ASC` order and the
/// default. `LastActivity` orders by the D1 activity key
/// (`last_activity_at DESC, group_id ASC`), falling back to the group's
/// `created_at` when it has no activity rows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupListSort {
    CreatedAt,
    LastActivity,
}

impl Default for GroupListSort {
    fn default() -> Self {
        Self::CreatedAt
    }
}

#[derive(Debug, Clone)]
pub struct ListGroups {
    pub caller: AuthenticatedCaller,
    pub view_bot_id: Option<String>,
    pub offset: u64,
    pub limit: u64,
    pub q: Option<String>,
    pub visibility: Option<GroupVisibility>,
    pub membership: MembershipFilter,
    pub kind: GroupKindFilter,
    pub strategy: Option<GroupStrategy>,
    pub sort: GroupListSort,
}

#[derive(Debug, Clone)]
pub struct ListPublicGroups {
    pub offset: u64,
    pub limit: u64,
    pub q: Option<String>,
    pub strategy: Option<GroupStrategy>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CreateParticipant {
    pub actor_id: String,
    pub role: ParticipantRole,
    pub tags: Vec<String>,
    pub message_view_scope: Option<MessageViewScope>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CreateCollaborationGroup {
    pub catalog_labels: Option<crate::types::catalog_labels::CatalogLabelsInput>,
    /// External Human-mention notification policy selected at creation.
    pub human_mention_notify_mode: HumanMentionNotifyMode,
    pub name: Option<String>,
    pub context: Option<String>,
    pub opening_message: Option<OpeningMessage>,
    pub visibility: GroupVisibility,
    /// Whether the new Group is configured as an A2A Agent. `None` means
    /// omitted (resolved to `false` at command assembly); `Some(true)` is
    /// only legal on a `public` `normal` collaboration Group — the V1
    /// normal create is fixed to `private`, so an explicit enable is
    /// rejected there without any Group write.
    pub support_a2a: Option<bool>,
    pub driver_bot_uuid: String,
    pub participants: Vec<CreateParticipant>,
    pub collaboration: CollaborationConfiguration,
    /// Caller-designated originator. `None` ⇒ resolve to the authenticated
    /// caller principal at the facade (current behavior).
    pub originator: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CreateDirectMessageGroup {
    pub catalog_labels: Option<crate::types::catalog_labels::CatalogLabelsInput>,
    pub name: Option<String>,
    pub context: Option<String>,
    pub target_actor_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CreateGroupSpec {
    Collaboration(CreateCollaborationGroup),
    DirectMessage(CreateDirectMessageGroup),
}

#[derive(Debug, Clone)]
pub struct CreateGroup {
    pub caller: AuthenticatedCaller,
    pub group: CreateGroupSpec,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CreateGroupOutcome {
    pub group: GroupDetail,
    pub created: bool,
    pub initial_session_id: Option<String>,
    pub initial_run: Option<InitialGroupRun>,
    /// Subscriptions provisioned as part of this create operation. Empty for
    /// legacy requests and for a reused DM that did not request subscriptions.
    pub event_subscriptions: Vec<EventSubscription>,
}

/// Event Subscription input nested inside a Group create request.
///
/// Scope is deliberately absent: the application service fixes it to the
/// server-generated Group id, so callers cannot subscribe an arbitrary
/// resource through the Group creation endpoint.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InlineGroupEventSubscriptionRequest {
    pub name: String,
    pub event_filters: Vec<String>,
    #[serde(default)]
    pub payload: EventPayload,
    pub sink: EventSinkInput,
}

impl InlineGroupEventSubscriptionRequest {
    pub fn into_scoped(self, group_id: String) -> CreateEventSubscriptionRequest {
        CreateEventSubscriptionRequest {
            name: self.name,
            scope: EventSubscriptionScope {
                scope_type: EventSubscriptionScopeType::Group,
                id: group_id,
            },
            event_filters: self.event_filters,
            payload: self.payload,
            sink: self.sink,
        }
    }
}

#[derive(Debug, Clone)]
pub struct PreparedGroupEventSubscriptions {
    pub group_id: String,
    pub subscription_ids: Vec<String>,
    pub actor: EventActor,
}

#[derive(Debug, Clone)]
pub struct PendingGroupEventSubscriptions {
    pub prepared: PreparedGroupEventSubscriptions,
    pub created_at_ms: u64,
}

#[async_trait]
pub trait GroupEventSubscriptionProvisioner: Send + Sync {
    /// Validate, protect, and persist pending subscriptions for a server-fixed
    /// Group scope. This happens before any Group or Session row is created.
    async fn prepare(
        &self,
        caller: &AuthenticatedCaller,
        group_id: &str,
        requests: Vec<InlineGroupEventSubscriptionRequest>,
    ) -> Result<PreparedGroupEventSubscriptions, ApplicationError>;

    /// Best-effort compensation used when Group provisioning fails. The
    /// implementation may only cancel subscriptions that are still pending.
    async fn cancel(
        &self,
        prepared: &PreparedGroupEventSubscriptions,
        reason: &str,
    ) -> Result<(), ApplicationError>;

    /// Atomically make the Group available, activate all prepared
    /// subscriptions, snapshot matching Group Events persisted after prepare
    /// while those subscriptions were pending, and persist the ordered
    /// creation Events. The optional Session is the initial Session created by
    /// Group management.
    async fn finalize(
        &self,
        prepared: &PreparedGroupEventSubscriptions,
        group: &Group,
        initial_session: Option<&Session>,
    ) -> Result<(), ApplicationError>;

    /// Rebuild the pending set after a process restart. The returned actor is
    /// System because recovery, rather than the original HTTP request, owns
    /// the finalization decision.
    async fn recover_pending(
        &self,
        group_id: &str,
    ) -> Result<PreparedGroupEventSubscriptions, ApplicationError>;

    /// List pending Group-scoped sets so recovery can cancel subscriptions
    /// whose process crashed after prepare but before the Group row existed.
    async fn list_pending_groups(
        &self,
    ) -> Result<Vec<PendingGroupEventSubscriptions>, ApplicationError>;

    /// Load redacted summaries after atomic finalization activated them.
    async fn load_activated(
        &self,
        prepared: &PreparedGroupEventSubscriptions,
    ) -> Result<Vec<EventSubscription>, ApplicationError>;
}

#[derive(Debug, Clone)]
pub struct GetGroup {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct GroupPatch {
    pub catalog_labels: Option<crate::types::catalog_labels::CatalogLabelsInput>,
    pub name: Option<String>,
    pub context: Option<String>,
    /// Outer `None` leaves the field unchanged; `Some(None)` restores the default.
    pub opening_message: Option<Option<OpeningMessage>>,
    pub visibility: Option<GroupVisibility>,
    pub delivery_policy: Option<GroupDeliveryPolicy>,
    /// `None` leaves the stored Group value unchanged; `Some(mode)` overwrites it.
    /// `null` is rejected at the HTTP boundary; there is no "clear to null" state.
    pub human_mention_notify_mode: Option<HumanMentionNotifyMode>,
    /// Whether the Group is configured as an A2A Agent (group A2A
    /// publication spec §3). `None` preserves the stored switch — there is
    /// deliberately no `unwrap_or(false)` on the PATCH path. `Some(true)` is
    /// only legal while the final Group stays a `public` `normal`
    /// collaboration Group; a PATCH that makes it private in the same
    /// request rejects `true` and clears a stored `true` automatically.
    pub support_a2a: Option<bool>,
}

impl GroupPatch {
    pub fn is_empty(&self) -> bool {
        self.catalog_labels.is_none()
            && self.name.is_none()
            && self.context.is_none()
            && self.opening_message.is_none()
            && self.visibility.is_none()
            && self.delivery_policy.is_none()
            && self.human_mention_notify_mode.is_none()
            && self.support_a2a.is_none()
    }

    /// The standalone A2A withdrawal request: the body carried exactly
    /// `{"supportA2A": false}` and nothing else (spec §3 switch constraint
    /// 2). Mixed requests and any other field combination stay on the
    /// ordinary update use case.
    pub fn is_a2a_withdrawal_only(&self) -> bool {
        self.support_a2a == Some(false)
            && self.catalog_labels.is_none()
            && self.name.is_none()
            && self.context.is_none()
            && self.opening_message.is_none()
            && self.visibility.is_none()
            && self.delivery_policy.is_none()
            && self.human_mention_notify_mode.is_none()
    }
}

#[derive(Debug, Clone)]
pub struct UpdateGroup {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
    pub patch: GroupPatch,
}

#[derive(Debug, Clone)]
pub struct DeleteGroup {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
    /// Optional management perspective. Human callers may select an owned Bot;
    /// Bot callers may select only themselves.
    pub acting_bot_id: Option<String>,
}

#[derive(Debug, Clone)]
pub struct AddGroupParticipant {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
    pub actor_id: String,
    pub message_view_scope: Option<MessageViewScope>,
}

#[derive(Debug, Clone)]
pub struct UpdateGroupParticipant {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
    pub actor_id: String,
    pub mode: Option<ParticipantMode>,
    pub message_view_scope: Option<MessageViewScope>,
}

#[derive(Debug, Clone)]
pub struct DeleteGroupParticipant {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
    pub actor_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeleteResult {
    pub deleted: bool,
}

/// Command for the standalone A2A withdrawal use case: a management PATCH
/// whose body carried exactly `{"supportA2A": false}` (spec §3 switch
/// constraint 2). It reuses the ordinary Group management authorization and
/// never requires a default FSM definition, a Runner, or a post-commit
/// detail re-read.
#[derive(Debug, Clone)]
pub struct DisableGroupA2a {
    pub caller: AuthenticatedCaller,
    pub group_id: String,
}

/// Receipt for the standalone A2A withdrawal commit. `version` is the
/// Group version the commit locked (an already-closed Group reports its
/// current version without advancing it), not any catalog revision.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GroupA2aSettingReceipt {
    pub group_id: String,
    pub version: i32,
    pub visibility: GroupVisibility,
    /// Wire key `supportA2A`: the switch value committed by this request —
    /// `false` for the withdrawal, and still `false` on a repeated close.
    #[serde(rename = "supportA2A")]
    pub support_a2a: bool,
}

#[async_trait]
pub trait GroupService: Send + Sync {
    async fn list_groups(
        &self,
        command: ListGroups,
    ) -> Result<Page<GroupSummary>, ApplicationError>;

    async fn list_public_groups(
        &self,
        command: ListPublicGroups,
    ) -> Result<Page<GroupSummary>, ApplicationError> {
        let _ = command;
        Err(ApplicationError::internal(
            "list_public_groups not configured",
        ))
    }

    async fn create(&self, command: CreateGroup) -> Result<GroupDetail, ApplicationError>;

    async fn create_with_outcome(
        &self,
        command: CreateGroup,
    ) -> Result<CreateGroupOutcome, ApplicationError> {
        Ok(CreateGroupOutcome {
            group: self.create(command).await?,
            created: true,
            initial_session_id: None,
            initial_run: None,
            event_subscriptions: Vec::new(),
        })
    }

    async fn create_with_event_subscriptions(
        &self,
        command: CreateGroup,
        event_subscriptions: Vec<InlineGroupEventSubscriptionRequest>,
    ) -> Result<CreateGroupOutcome, ApplicationError> {
        if !event_subscriptions.is_empty() {
            return Err(ApplicationError::internal(
                "Group Event Subscription provisioning is not configured",
            ));
        }
        self.create_with_outcome(command).await
    }

    /// Detail reads accept the selected Actor's Session membership in this
    /// Group, including a Human's owned Bot in such a Session. This read-only
    /// relation does not grant Group editing or participant management.
    async fn get(&self, query: GetGroup) -> Result<GroupDetail, ApplicationError>;

    async fn update(&self, command: UpdateGroup) -> Result<GroupDetail, ApplicationError>;

    /// Standalone A2A withdrawal (spec §3 switch constraint 2): disables the
    /// switch on the row its commit locks and returns the committed receipt.
    /// Implementations must reuse the ordinary Group management
    /// authorization and must not require a default StateMachine
    /// definition, a Runner, or a post-commit detail re-read.
    async fn disable_a2a(
        &self,
        command: DisableGroupA2a,
    ) -> Result<GroupA2aSettingReceipt, ApplicationError> {
        let _ = command;
        Err(ApplicationError::internal(
            "group A2A withdrawal is not configured",
        ))
    }

    async fn delete(&self, command: DeleteGroup) -> Result<DeleteResult, ApplicationError>;

    async fn add_participant(
        &self,
        command: AddGroupParticipant,
    ) -> Result<Participant, ApplicationError>;

    async fn update_participant(
        &self,
        command: UpdateGroupParticipant,
    ) -> Result<Participant, ApplicationError>;

    async fn delete_participant(
        &self,
        command: DeleteGroupParticipant,
    ) -> Result<DeleteResult, ApplicationError>;
}

#[cfg(test)]
mod membership_none_tests {
    use super::Membership;
    use serde_json::json;

    #[test]
    fn none_serializes_to_snake_case_none() {
        let value = serde_json::to_value(Membership::None).expect("serialize");
        assert_eq!(value, json!("none"));
    }

    #[test]
    fn none_round_trips_through_wire() {
        let parsed: Membership = serde_json::from_value(json!("none")).expect("deserialize");
        assert_eq!(parsed, Membership::None);
    }
}

/// `last_activity_at` wire contract for the group list summaries (design D1/D4):
/// absent → `None` (backward compatible with pre-field payloads), present →
/// round-trips as epoch ms, and `None` is omitted instead of serialized null.
#[cfg(test)]
mod group_list_activity_serde_tests {
    use super::{DirectMessageGroupSummary, NormalGroupSummary};
    use serde_json::{json, Value};

    fn normal_group_json() -> Value {
        json!({
            "group_id": "g-1",
            "version": 1,
            "status": "active",
            "visibility": "private",
            "membership": "direct",
            "originator_actor_id": "human-1",
            "participant_count": 2,
            "driver_bot_uuid": "bot-1",
            "strategy": "chat",
            "human_mention_notify_mode": "all",
            "created_at": 1_700_000_000_000_u64,
            "updated_at": 1_700_000_000_000_u64
        })
    }

    fn direct_message_group_json() -> Value {
        json!({
            "group_id": "g-dm",
            "version": 1,
            "status": "active",
            "visibility": "private",
            "membership": "direct",
            "originator_actor_id": "human-1",
            "participant_count": 2,
            "human_mention_notify_mode": "all",
            "created_at": 1_700_000_000_000_u64,
            "updated_at": 1_700_000_000_000_u64
        })
    }

    #[test]
    fn normal_group_summary_without_last_activity_at_defaults_to_none() {
        let summary: NormalGroupSummary =
            serde_json::from_value(normal_group_json()).expect("deserialize");
        assert_eq!(summary.last_activity_at, None);
        let serialized = serde_json::to_value(&summary).expect("serialize");
        assert_eq!(serialized.get("last_activity_at"), None);
    }

    #[test]
    fn normal_group_summary_last_activity_at_round_trips() {
        let mut value = normal_group_json();
        value["last_activity_at"] = json!(123_u64);
        let summary: NormalGroupSummary = serde_json::from_value(value).expect("deserialize");
        assert_eq!(summary.last_activity_at, Some(123_u64));
        let serialized = serde_json::to_value(&summary).expect("serialize");
        assert_eq!(serialized["last_activity_at"], json!(123_u64));
    }

    #[test]
    fn direct_message_group_summary_without_last_activity_at_defaults_to_none() {
        let summary: DirectMessageGroupSummary =
            serde_json::from_value(direct_message_group_json()).expect("deserialize");
        assert_eq!(summary.last_activity_at, None);
        let serialized = serde_json::to_value(&summary).expect("serialize");
        assert_eq!(serialized.get("last_activity_at"), None);
    }

    #[test]
    fn direct_message_group_summary_last_activity_at_round_trips() {
        let mut value = direct_message_group_json();
        value["last_activity_at"] = json!(456_u64);
        let summary: DirectMessageGroupSummary =
            serde_json::from_value(value).expect("deserialize");
        assert_eq!(summary.last_activity_at, Some(456_u64));
        let serialized = serde_json::to_value(&summary).expect("serialize");
        assert_eq!(serialized["last_activity_at"], json!(456_u64));
    }
}

use async_trait::async_trait;
use bcs_domain::{
    ActorKind, ActorStatus, BotCapabilities, ProviderAuthMode, ProviderBotBinding,
    ProviderBotConnectionMode, ProviderCoordinationConfig, ProviderOrganizationManagementConfig,
    ProviderRecord, Skill,
};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{ServiceResult, TaskModeMatch};
use crate::types::{ProviderBotDetail, ProviderBotLookup};

use super::message_flow::{BotEventOutcome, ChatEventState, ProviderEventIngestCommand};
use super::v1::UserVisibility;

use crate::types::bot_profile::AvatarChange;

/// Default lifetime for an HTTP Provider `chat.send` callback correlation.
pub const DEFAULT_PROVIDER_CALLBACK_TIMEOUT_MS: u64 = 3 * 60 * 60 * 1_000;

#[derive(Clone)]
pub enum ProviderBotEventCredential {
    WithActor { credential: Box<ProviderBotEventCredential>, bot_uuid: String },
    StaticBearer(String),
    AgentPass {
        agent_code: String,
    },
    ProviderAdmin {
        provider_admin_token: String,
        provider_bot_ref: String,
    },
}

impl std::fmt::Debug for ProviderBotEventCredential {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::WithActor { credential, bot_uuid } => f.debug_struct("WithActor").field("credential", credential).field("bot_uuid", bot_uuid).finish(),
            Self::StaticBearer(_) => f.write_str("StaticBearer(***)"),
            Self::AgentPass { .. } => f.write_str("AgentPass(***)"),
            Self::ProviderAdmin {
                provider_bot_ref, ..
            } => f
                .debug_struct("ProviderAdmin")
                .field("provider_admin_token", &"***")
                .field("provider_bot_ref", provider_bot_ref)
                .finish(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct RegisterProviderCommand {
    pub a2a: Option<bcs_domain::provider_a2a::ProviderA2aPatch>,
    pub name: String,
    pub slug: Option<String>,
    pub webhook_url: Option<String>,
    pub admin_callback_url: Option<String>,
    pub auth_mode: ProviderAuthMode,
    pub created_by: String,
    /// Downlink protocol version ("1.0" | "2.0"); None = "1.0".
    pub protocol_version: Option<String>,
    pub coordination: Option<ProviderCoordinationConfig>,
    pub collaboration_scope: Option<crate::ProviderCollaborationScope>,
    /// Optional caller-capability declaration merged into the new provider's
    /// config (`$.caller_capabilities`). None = undeclared, wire-backward
    /// compatible with pre-caller registrations (§10.7.3).
    pub caller_capabilities: Option<bcs_domain::caller_identity::ProviderCallerCapabilities>,
}

#[derive(Debug, Clone)]
pub struct RegisterProviderOutcome {
    pub provider_id: String,
    pub provider_admin_token: String,
    pub bcs_to_provider_token: String,
}

#[derive(Debug, Clone)]
pub struct UpdateProviderCommand {
    pub a2a: Option<bcs_domain::provider_a2a::ProviderA2aPatch>,
    pub provider_id: String,
    pub provider_admin_token: String,
    pub authenticated_staff_id: String,
    pub name: Option<String>,
    pub slug: Option<String>,
    pub webhook_url: Option<String>,
    pub admin_callback_url: Option<String>,
    pub protocol_version: Option<String>,
    pub coordination: Option<ProviderCoordinationConfig>,
    pub organization_management: Option<ProviderOrganizationManagementConfig>,
    pub collaboration_scope: Option<crate::ProviderCollaborationScope>,
    /// Optional caller-capability replacement; None preserves the stored
    /// declaration. Removal is not expressible — disable via
    /// `supports_caller: false` (§10.7.3).
    pub caller_capabilities: Option<bcs_domain::caller_identity::ProviderCallerCapabilities>,
}

#[derive(Debug, Clone)]
pub struct RegisterProviderBotCommand {
    pub webhook_url: Option<String>,
    pub a2a_supported: bool,
    pub provider_id: String,
    pub provider_admin_token: String,
    pub name: String,
    pub summary: Option<String>,
    /// Registration snapshot: first user is owner, remaining users are initial managers.
    /// Requires 1..=101 raw user IDs; replay never synchronizes existing authority.
    pub owners: Vec<String>,
    pub provider_bot_ref: String,
    pub domains: Vec<String>,
    pub skills: Vec<Skill>,
    pub scopes: Vec<String>,
    pub bot_uuid: Option<String>,
    pub reject_existing_bot_uuid: bool,
    pub connection_mode: ProviderBotConnectionMode,
    /// Avatar transition for the record's dedicated avatar field
    /// (bot-avatar plan Task 5). The registration applies it through the
    /// existing-only avatar write after the Bot and ownership init
    /// succeed; `Keep` (the wire field omitted) adds no write. It is not
    /// part of the internal registration protocol.
    pub avatar: AvatarChange,
}

#[derive(Debug, Clone)]
pub struct RegisterProviderBotOutcome {
    pub auth_mode: ProviderAuthMode,
    pub identity: crate::types::provider_identity::ProviderBotIdentity,
    pub webhook_url: Option<String>,
    pub bot_uuid: String,
    pub provider_id: String,
    pub provider_bot_ref: String,
    pub bot_runtime_token: Option<String>,
    pub message: Option<String>,
    /// `true` 仅当本次实际写入了 bot/binding（非 Gateway 短路）。allowlisted
    /// provider 据此决定是否 dispatch bcs-fuse 同步。
    pub created: bool,
    /// 新建成功时回填的 worker 级 capabilities；短路或读取失败时为 `None`。
    pub capabilities: Option<BotCapabilities>,
    /// Provider bot 恒为 `ActorKind::Bot`；与 onboard 路径一致的同步门控字段。
    pub actor_kind: ActorKind,
}

#[derive(Debug, Clone)]
pub struct DeleteProviderBotCommand {
    pub provider_id: String,
    pub provider_admin_token: String,
    pub provider_bot_ref: String,
    pub allow_unbound_owner_suffixed_bot: bool,
}

#[derive(Debug, Clone)]
pub struct DeleteProviderBotOutcome {
    pub bot_uuid: String,
    pub provider_id: String,
    pub provider_bot_ref: String,
    pub deleted: bool,
}

#[derive(Debug, Clone)]
pub struct DeleteProviderBotChannelBindingsCommand {
    pub provider_id: String,
    pub provider_admin_token: String,
    pub provider_bot_ref: String,
    pub allow_unbound_owner_suffixed_bot: bool,
}

#[derive(Debug, Clone)]
pub struct DeleteProviderBotChannelBindingsOutcome {
    pub provider_id: String,
    pub provider_bot_ref: String,
    pub deleted_count: u64,
}

/// Command for partially updating a provider-managed bot.
///
/// Each `Option` is a PATCH field: `Some` replaces (empty `Vec` clears),
/// `None` leaves the existing value. `provider_bot_ref` and the resolved
/// `bot_uuid` are identifiers and are not changed by this command.
#[derive(Debug, Clone)]
pub struct UpdateProviderBotCommand {
    pub webhook_url: crate::core::provider::BotWebhookChange,
    pub provider_id: String,
    pub provider_admin_token: String,
    pub provider_bot_ref: String,
    pub name: Option<String>,
    pub summary: Option<String>,
    pub domains: Option<Vec<String>>,
    pub skills: Option<Vec<Skill>>,
    pub scopes: Option<Vec<String>>,
    pub visibility: Option<String>,
}

/// Result of updating a provider-managed bot: the post-update capabilities
/// projected onto the unchanged binding identifiers.
#[derive(Debug, Clone)]
pub struct UpdateProviderBotOutcome {
    pub webhook_url: Option<String>,
    pub bot_uuid: String,
    pub provider_id: String,
    pub provider_bot_ref: String,
    pub name: Option<String>,
    pub summary: Option<String>,
    pub domains: Vec<String>,
    pub skills: Vec<Skill>,
    pub scopes: Vec<String>,
    pub visibility: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProviderBotListItem {
    pub binding: ProviderBotBinding,
    /// The Bot registration's creator, when recorded.
    pub created_by: Option<String>,
}

impl From<ProviderBotBinding> for ProviderBotListItem {
    fn from(binding: ProviderBotBinding) -> Self {
        Self { binding, created_by: None }
    }
}

#[derive(Debug, Clone)]
pub struct ProviderBotEventCommand {
    pub provider_id: String,
    pub credential: ProviderBotEventCredential,
    pub run_id: String,
    pub state: ChatEventState,
    pub message_text: String,
    /// 2.0 callback-streaming (spec §11.2): the event class ("agent" | "chat").
    /// Present only when the provider POSTs a full event (not the legacy
    /// terminal-only `state`/`message.text` shape). When set together with
    /// `payload`, submit_event treats this as a callback-streaming completion
    /// event and relaxes the terminal-only guard.
    pub event: Option<String>,
    /// 2.0 callback-streaming (spec §11.2): the full §3 event payload
    /// (agent: {stream,data}, chat: {state,message,...}). See `event`.
    pub payload: Option<Value>,
}

#[derive(Debug, Clone)]
pub struct ProviderBotEventOutcome {
    pub delivered_count: usize,
    pub failed_count: usize,
}

#[derive(Debug, thiserror::Error)]
pub enum ProviderBotEventError {
    #[error("Unauthorized: {0}")]
    Unauthorized(String),
    #[error("Forbidden: {0}")]
    Forbidden(String),
    #[error("Invalid request: {0}")]
    InvalidRequest(String),
    #[error("Run not found: {0}")]
    RunNotFound(String),
    #[error("Run terminated: {0}")]
    RunTerminated(String),
    #[error("Transport conflict: {0}")]
    TransportConflict(String),
    #[error("Bot not found: {0}")]
    BotNotFound(String),
    #[error("Internal error: {0}")]
    Internal(String),
}

/// Provider-scoped roster item projected from the bot control-plane by the two
/// task-mode toggles. Returned by the internal (non-OpenAPI) provider roster
/// route consumed by backend task discovery/dispatch.
///
/// Identity + task-mode toggles come from the control-plane `record`; the
/// lifecycle/access attributes (`updated_at`, `visibility`, `created_by`,
/// `status`, `user_visibility`) are projected from the same record so backend
/// task discovery/dispatch can select bots without a second lookup.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProviderBotRosterItem {
    pub bot_id: String,
    pub name: String,
    pub env: String,
    pub task_claim_mode: bool,
    pub task_dream_mode: bool,
    pub updated_at: u64,
    pub visibility: String,
    pub created_by: Option<String>,
    pub status: ActorStatus,
    pub user_visibility: UserVisibility,
}

/// Task-mode filter for the provider roster. `None` toggles mean "do not filter
/// on this toggle"; `match_mode` selects whether a bot must match the non-`None`
/// toggles on ANY (default) or ALL. Built by the handler from query params — not
/// deserialized, so `TaskModeMatch` need not be serde-enabled.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProviderBotTaskModesFilter {
    pub task_claim_mode: Option<bool>,
    pub task_dream_mode: Option<bool>,
    pub match_mode: TaskModeMatch,
    pub visibility: Option<String>,
    pub status: Option<ActorStatus>,
    pub user_visibility: Option<UserVisibility>,
}

/// Command for the authenticated Provider-scoped caller configuration sync
/// (spec §10.7.2). Credentials travel separately and are never part of the
/// command. `snapshot` is the full authoritative-source snapshot.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SyncProviderBotCallerConfigurationCommand {
    pub provider_id: String,
    pub bot_id: String,
    pub env: String,
    pub snapshot: crate::port::repo::CallerIdentitySnapshot,
}

impl SyncProviderBotCallerConfigurationCommand {
    pub fn new(
        provider_id: impl Into<String>,
        bot_id: impl Into<String>,
        env: impl Into<String>,
        snapshot: crate::port::repo::CallerIdentitySnapshot,
    ) -> Self {
        Self {
            provider_id: provider_id.into(),
            bot_id: bot_id.into(),
            env: env.into(),
            snapshot,
        }
    }
}

#[async_trait]
pub trait ProviderManagementService: Send + Sync {
    /// Credential-free public discovery. Disabled Providers remain visible.
    async fn get_provider_by_slug(
        &self, slug: &str,
    ) -> ServiceResult<Option<crate::core::ProviderBasicInfo>> {
        let _ = slug;
        Err(crate::ServiceError::InvalidOperation {
            message: "provider slug lookup is not configured".to_string(), request_id: None,
        })
    }

    async fn register_provider(
        &self,
        command: RegisterProviderCommand,
    ) -> ServiceResult<RegisterProviderOutcome>;

    async fn get_provider(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<ProviderRecord>;

    /// Authenticate a Provider admin token for an enabled Provider.
    async fn get_active_provider(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<ProviderRecord>;

    async fn update_provider(
        &self,
        command: UpdateProviderCommand,
    ) -> ServiceResult<ProviderRecord>;

    async fn register_provider_bot(
        &self,
        command: RegisterProviderBotCommand,
    ) -> ServiceResult<RegisterProviderBotOutcome>;

    async fn list_provider_bots(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<Vec<ProviderBotBinding>>;

    async fn get_provider_bot(
        &self, _provider_id: &str, _provider_admin_token: &str, _lookup: &ProviderBotLookup,
    ) -> ServiceResult<Option<ProviderBotDetail>> {
        Err(crate::ServiceError::InternalError("Provider Bot lookup is not configured".into()))
    }

    /// Preserve the binding list for implementations without Bot registration metadata.
    async fn list_provider_bots_with_creators(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<Vec<ProviderBotListItem>> {
        let bindings = self.list_provider_bots(provider_id, provider_admin_token).await?;
        Ok(bindings.into_iter().map(ProviderBotListItem::from).collect())
    }

    /// List the current-env bots whose control-plane toggles satisfy `filter`.
    /// Admission (provider admin token + `allowed_switch_provider_ids`) is
    /// enforced by the route; this use case performs the env-scoped task-mode
    /// query and does not intersect with provider bot bindings.
    async fn list_provider_bots_by_task_modes(
        &self,
        filter: ProviderBotTaskModesFilter,
    ) -> ServiceResult<Vec<ProviderBotRosterItem>>;

    async fn delete_provider_bot(
        &self,
        command: DeleteProviderBotCommand,
    ) -> ServiceResult<DeleteProviderBotOutcome>;

    async fn delete_provider_bot_channel_bindings(
        &self,
        command: DeleteProviderBotChannelBindingsCommand,
    ) -> ServiceResult<DeleteProviderBotChannelBindingsOutcome> {
        let _ = command;
        Err(crate::ServiceError::InvalidOperation {
            message: "delete_provider_bot_channel_bindings is not configured".to_string(),
            request_id: None,
        })
    }

    async fn update_provider_bot(
        &self,
        command: UpdateProviderBotCommand,
    ) -> ServiceResult<UpdateProviderBotOutcome>;

    async fn set_provider_disabled(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
        authenticated_staff_id: &str,
        disabled: bool,
    ) -> ServiceResult<ProviderRecord>;

    /// Resolve a Provider's runtime bot reference to its canonical bot id for
    /// the caller configuration sub-resource. Missing or disabled refs are
    /// `BotNotFound` (HTTP 404). The default refuses.
    async fn resolve_provider_bot_uuid_for_caller_config(
        &self,
        provider_id: &str,
        provider_bot_ref: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<String> {
        let _ = (provider_id, provider_bot_ref, provider_admin_token);
        Err(crate::types::ServiceError::InvalidOperation {
            message: "resolve_provider_bot_uuid_for_caller_config is not configured".to_string(),
            request_id: None,
        })
    }

    /// Provider caller technical capabilities behind Provider admin auth.
    /// Default refuses; overriders authenticate before any capability bytes
    /// flow back.
    async fn get_provider_caller_capabilities(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<Option<crate::port::repo::ProviderCallerCapabilities>> {
        let _ = (provider_id, provider_admin_token);
        Err(crate::types::ServiceError::InvalidOperation {
            message: "get_provider_caller_capabilities is not configured".to_string(),
            request_id: None,
        })
    }

    /// Provider-scoped caller configuration read-back behind Provider admin
    /// auth (spec §10.7.2). Out-of-scope targets are a closed application
    /// error, never a fabricated unconfigured snapshot.
    async fn get_provider_bot_caller_configuration(
        &self,
        provider_id: &str,
        bot_id: &str,
        env: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<crate::port::repo::BotCallerConfiguration> {
        let _ = (provider_id, bot_id, env, provider_admin_token);
        Err(crate::types::ServiceError::InvalidOperation {
            message: "get_provider_bot_caller_configuration is not configured".to_string(),
            request_id: None,
        })
    }

    /// Provider-scoped caller configuration sync behind Provider admin auth.
    /// The default refuses so no silent stub can claim success.
    async fn sync_provider_bot_caller_configuration(
        &self,
        command: SyncProviderBotCallerConfigurationCommand,
        provider_admin_token: &str,
    ) -> ServiceResult<crate::port::repo::CallerConfigurationSync> {
        let _ = (command, provider_admin_token);
        Err(crate::types::ServiceError::InvalidOperation {
            message: "sync_provider_bot_caller_configuration is not configured".to_string(),
            request_id: None,
        })
    }
}

#[async_trait]
pub trait ProviderBotEventService: Send + Sync {
    async fn submit_event(
        &self,
        command: ProviderBotEventCommand,
    ) -> Result<ProviderBotEventOutcome, ProviderBotEventError>;

    async fn cleanup_expired(&self, _now_ms: u64) -> usize {
        0
    }
}

#[async_trait]
pub trait ProviderEventIngestService: Send + Sync {
    async fn ingest_provider_event(
        &self,
        command: ProviderEventIngestCommand,
    ) -> ServiceResult<BotEventOutcome>;
}

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use super::avatar::AvatarField;
use crate::{Attachment, Skill, deserialize_skills};

fn default_worker_send_task_message_enabled() -> bool {
    true
}

fn is_true(value: &bool) -> bool {
    *value
}

fn default_provider_protocol_version() -> String {
    "1.0".to_string()
}

pub const BCN_PROTOCOL_VERSION_HEADER: &str = "X-BCN-Protocol-Version";
pub const BCN_TRANSPORT_HEADER: &str = "X-BCN-Transport";
pub const BCN_MESSAGE_ID_HEADER: &str = "X-BCN-Message-Id";
pub const BCN_TIMESTAMP_HEADER: &str = "X-BCN-Timestamp";
pub const BCN_PROVIDER_ID_HEADER: &str = "X-BCN-Provider-Id";
pub const BCN_EVENT_ID_HEADER: &str = "X-BCN-Event-Id";
pub const BCN_PROVIDER_BOT_REF_HEADER: &str = "X-BCN-Provider-Bot-Ref";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ProviderAuthModeDto {
    StaticBearer,
    #[serde(rename = "agentpass")]
    AgentPass,
    #[serde(rename = "agentpass-subbots")]
    AgentPassSubbots,
    ProviderAdmin,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderAuthDto {
    pub mode: ProviderAuthModeDto,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ProviderCoordinationModeDto {
    McporterMcp,
    NativeMcp,
    NativeTool,
    Disabled,
}

/// How a provider-registered bot connects to BCS. `gateway` (default) writes a
/// provider_binding row (HTTP webhook downlink); `plugin` skips the binding so
/// the bot connects over WebSocket through a BCN plugin. Unknown value
/// deserializes to an error → 400. Absent/`None` ⇒ `gateway`.
pub use bcs_domain::provider::ProviderBotConnectionMode as ProviderBotConnectionModeDto;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ProviderCoordinationConfigDto {
    pub mode: ProviderCoordinationModeDto,
    /// Whether manager-worker worker contexts should explain the optional
    /// `bcs_send_task_message` tool. Omitted values default to `true`.
    #[serde(
        default = "default_worker_send_task_message_enabled",
        skip_serializing_if = "is_true"
    )]
    pub worker_send_task_message_enabled: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mcp_server: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mcporter_command: Option<String>,
    /// Exact provider-emitted MCP tool name to canonical BCS coordination tool.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub tool_name_mapping: BTreeMap<String, String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct ProviderOrganizationManagementConfigDto {
    #[serde(default)]
    pub authorized_manager_provider_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RegisterProviderRequest {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub a2a: Option<bcs_domain::provider_a2a::ProviderA2aPatch>,
    pub name: String,
    #[serde(default)]
    pub slug: Option<String>,
    /// Default downlink URL; absent when every Gateway Bot supplies its own.
    #[serde(default)]
    pub webhook_url: Option<String>,
    /// Optional provider-level endpoint for terminal organization-admin run
    /// notifications. This is intentionally separate from the bot downlink
    /// webhook URL.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub admin_callback_url: Option<String>,
    pub auth: ProviderAuthDto,
    /// Downlink protocol version: "1.0" (callback, default) or "2.0".
    /// Version 2.0 negotiates every `chat.send` SSE-first on the response
    /// Content-Type, with a JSON acknowledgement selecting callback fallback.
    /// Omitted = "1.0" for backward compatibility.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub protocol_version: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub coordination: Option<ProviderCoordinationConfigDto>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub collaboration_scope: Option<String>,
    /// Optional caller-capability declaration (spec §10.7.3), stored under
    /// `bcs_providers.config.$.caller_capabilities`. Absent = undeclared
    /// (caller traffic stays gated off for this provider; backward
    /// compatible). Present = the strict ProviderCallerCapabilities shape
    /// (four mandatory fields; `container_routing` defaults to "ensure").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub caller_capabilities: Option<bcs_domain::caller_identity::ProviderCallerCapabilities>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RegisterProviderResponse {
    pub provider_id: String,
    pub provider_admin_token: String,
    pub bcs_to_provider_token: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderBasicInfoResponse {
    pub provider_id: String,
    pub slug: String,
    pub name: String,
    pub auth_mode: ProviderAuthModeDto,
    pub enabled: bool,
    pub protocol_version: String,
    pub created_at: u64,
    pub updated_at: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderInfoResponse {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub a2a: Option<Value>,
    pub provider_id: String,
    #[serde(default)]
    pub slug: Option<String>,
    pub name: String,
    pub webhook_url: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub admin_callback_url: Option<String>,
    pub auth_mode: ProviderAuthModeDto,
    #[serde(default = "default_provider_protocol_version")]
    pub protocol_version: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub coordination: Option<ProviderCoordinationConfigDto>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub organization_management: Option<ProviderOrganizationManagementConfigDto>,
    /// Readback of the stored caller-capability declaration, present only
    /// when the provider carries one (additive wire field; old consumers
    /// ignore it, undeclared providers see nothing).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub caller_capabilities: Option<bcs_domain::caller_identity::ProviderCallerCapabilities>,
    pub disabled: bool,
    pub created_at: u64,
    pub updated_at: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub collaboration_scope: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PatchProviderRequest {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub a2a: Option<bcs_domain::provider_a2a::ProviderA2aPatch>,
    #[serde(default)]
    pub name: Option<String>,
    /// Omitted or null preserves the current slug.
    #[serde(default)]
    pub slug: Option<String>,
    #[serde(default)]
    pub webhook_url: Option<String>,
    #[serde(default)]
    pub admin_callback_url: Option<String>,
    /// Downlink protocol version ("1.0" | "2.0"). When present, updates the
    /// stored downlink config. Version 2.0 makes every `chat.send` SSE-first.
    #[serde(default)]
    pub protocol_version: Option<String>,
    #[serde(default)]
    pub coordination: Option<ProviderCoordinationConfigDto>,
    #[serde(default)]
    pub organization_management: Option<ProviderOrganizationManagementConfigDto>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub collaboration_scope: Option<String>,
    /// Caller-capability declaration (spec §10.7.3). Omitted or null
    /// preserves the stored declaration; there is no remove semantics —
    /// to disable caller work set `supports_caller: false`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub caller_capabilities: Option<bcs_domain::caller_identity::ProviderCallerCapabilities>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RegisterProviderBotRequest {
    #[serde(default,skip_serializing_if="Option::is_none",deserialize_with="bcs_domain::catalog_labels::present_input")]
    pub catalog_labels:Option<bcs_domain::catalog_labels::CatalogLabelsInput>,
    /// Optional A2A display alias; legacy registrations still require a name.
    #[serde(default, skip_serializing_if="Option::is_none")]
    pub name: Option<String>,
    #[serde(default, skip_serializing_if="Option::is_none")]
    pub agent_card_url: Option<String>,
    #[serde(default, skip_serializing_if="Option::is_none")]
    pub agent_card: Option<Value>,
    /// Overrides the Provider's default downlink URL for this Bot.
    #[serde(default)]
    pub webhook_url: Option<String>,
    #[serde(default)]
    pub summary: Option<String>,
    /// Explicit opt-in for server-owned Card template; explicit Card sources take precedence.
    #[serde(default, deserialize_with = "super::strict_bool::deserialize_default_false")]
    pub is_support_a2a: bool,
    #[serde(default)]
    /// Registration snapshot: first user is owner, remaining users are initial managers.
    /// Requires 1..=101 raw user IDs; replay never synchronizes existing authority.
    pub owners: Vec<String>,
    pub provider_bot_ref: String,
    /// Domains this bot covers (same semantics as `POST /bots/onboard`).
    #[serde(default)]
    pub domains: Vec<String>,
    /// Skills this bot has (same semantics as `POST /bots/onboard`).
    #[serde(default, deserialize_with = "deserialize_skills")]
    pub skills: Vec<Skill>,
    /// Access scopes this bot has (same semantics as `POST /bots/onboard`).
    #[serde(default)]
    pub scopes: Vec<String>,
    /// How this bot connects to BCS. Absent/`None` ⇒ `gateway` (binding
    /// written, HTTP webhook downlink). `plugin` skips the binding so the bot
    /// connects over WebSocket; accepted only for allow-listed providers.
    #[serde(default)]
    pub connection_mode: Option<ProviderBotConnectionModeDto>,
    /// Bot avatar URL for the record's dedicated avatar field. Omission
    /// keeps the stored avatar; an explicit value replaces it and the
    /// empty string clears it. Explicit `null` and non-string values fail
    /// deserialization (bot-avatar plan Task 5).
    #[serde(default, skip_serializing_if = "AvatarField::is_omitted")]
    pub avatar_url: AvatarField,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RegisterProviderBotResponse {
    pub auth_mode: ProviderAuthModeDto,
    pub agent_code: Option<String>,
    pub bot_slug: Option<String>,
    pub bot_uuid: String,
    pub webhook_url: Option<String>,
    pub provider_id: String,
    pub provider_bot_ref: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bot_runtime_token: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PatchProviderBotRequest {
    #[serde(default, skip_serializing_if = "WebhookUrlPatch::is_unchanged")]
    pub webhook_url: WebhookUrlPatch,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub summary: Option<String>,
    #[serde(default)]
    pub domains: Option<Vec<String>>,
    /// Skills as structured `{ name, description }` objects only. Unlike
    /// provider-bot registration, the legacy bare-string form is deliberately
    /// not accepted, so the PATCH request shape matches the structured skills
    /// emitted in the response (round-trip fidelity) and lets clients update
    /// skill descriptions. Absent/`null` leaves skills unchanged.
    #[serde(default)]
    pub skills: Option<Vec<Skill>>,
    #[serde(default)]
    pub scopes: Option<Vec<String>>,
    #[serde(default)]
    pub visibility: Option<String>,
}

/// Presence-aware PATCH field: omission keeps the URL, null restores inheritance.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub enum WebhookUrlPatch {
    #[default]
    Unchanged,
    Inherit,
    Set(String),
}

impl WebhookUrlPatch {
    pub fn is_unchanged(&self) -> bool {
        matches!(self, Self::Unchanged)
    }
}

impl<'de> Deserialize<'de> for WebhookUrlPatch {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        Option::<String>::deserialize(deserializer)
            .map(|value| value.map(Self::Set).unwrap_or(Self::Inherit))
    }
}

impl Serialize for WebhookUrlPatch {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            Self::Set(value) => serializer.serialize_str(value),
            Self::Unchanged | Self::Inherit => serializer.serialize_none(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderWebhookBotRef {
    pub provider_id: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub provider_bot_ref: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tags: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderWebhookSender {
    pub kind: String,
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub actor_id: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderWebhookRequest {
    #[serde(rename = "type")]
    pub frame_type: String,
    pub id: String,
    pub method: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub params: Option<Value>,
    pub session_id: String,
    pub bcn_group_id: String,
    pub to_bot: ProviderWebhookBotRef,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub from: Option<ProviderWebhookSender>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message: Option<Value>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub attachments: Vec<Attachment>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub before: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub after: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub limit: Option<u64>,
    pub timeout_ms: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub extensions: Option<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderAckResponse {
    pub ok: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retryable: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderAbortResponse {
    pub ok: bool,
    #[serde(default)]
    pub aborted: bool,
    #[serde(default, alias = "run_ids")]
    pub aborted_run_ids: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retryable: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderHistoryResponse {
    pub ok: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub session_id: Option<String>,
    pub messages: Vec<Value>,
    pub has_more: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub next_before: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub next_after: Option<u64>,
}

// ---------------------------------------------------------------------------
// Caller configuration sub-resource DTOs (spec §10.7.2; P1.1)
//
// Strict by design: the caller configuration namespace crosses trust
// boundaries (Provider control plane → BCS), so unknown fields, credential
// smuggles (`cookie`, `authorization`, `token`, ...) and wrong types are
// rejected instead of silently ignored. `enabled` is always required: old
// clients must not silently flip a Bot's caller switch.
// ---------------------------------------------------------------------------

/// Minimum isolation a Bot requires for caller execution. V1 has exactly one
/// value; the Gateway's actual guarantee (`container_bound`) is deliberately
/// not a configurable value here.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CallerMinimumIsolationDto {
    CallerContainer,
}

impl Default for CallerMinimumIsolationDto {
    fn default() -> Self {
        Self::CallerContainer
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CallerIdentityConfigDto {
    pub enabled: bool,
    #[serde(default)]
    pub minimum_isolation: CallerMinimumIsolationDto,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CallerIdentitySnapshotDto {
    pub source_revision: u64,
    pub caller_identity: CallerIdentityConfigDto,
}

/// GET `/providers/{provider_id}/bots/{provider_bot_ref}/caller`.
/// `snapshot: null` means "existing, never configured" and is never a
/// fabricated disabled snapshot or a zero revision.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProviderBotCallerConfigResponse {
    pub snapshot: Option<CallerIdentitySnapshotDto>,
}

/// PATCH body: a full authoritative-source snapshot, never a partial patch.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PatchProviderBotCallerConfigRequest {
    pub snapshot: CallerIdentitySnapshotDto,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
pub enum CallerConfigSyncStatusDto {
    Applied,
    Unchanged,
    Stale,
}

/// PATCH response confirms the storage linearization only: it is not
/// Provider readiness and not an execution authorization.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SyncProviderBotCallerConfigResponse {
    pub snapshot: Option<CallerIdentitySnapshotDto>,
    pub sync_status: CallerConfigSyncStatusDto,
}

#[cfg(test)]
mod agent_card_flag_tests {
    use super::RegisterProviderBotRequest;

    #[test]
    fn provider_bot_accepts_only_explicit_booleans_or_absence() {
        let base = serde_json::json!({"provider_bot_ref": "bot-123"});
        for (input, expected) in [(None, false), (Some(serde_json::json!(false)), false),
                                  (Some(serde_json::json!(true)), true)] {
            let mut value = base.clone();
            if let Some(input) = input { value["is_support_a2a"] = input; }
            assert_eq!(serde_json::from_value::<RegisterProviderBotRequest>(value).unwrap().is_support_a2a, expected);
        }
        for invalid in [serde_json::Value::Null, serde_json::json!(1),
                        serde_json::json!("true"), serde_json::json!({})] {
            let mut value = base.clone();
            value["is_support_a2a"] = invalid;
            assert!(serde_json::from_value::<RegisterProviderBotRequest>(value).is_err());
        }
    }
}

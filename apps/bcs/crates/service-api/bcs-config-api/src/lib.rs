//! BCS configuration contract types.
//!
//! Leaf / primitive config structs that are pure data — no dependencies on
//! BCS implementation crates. Previously lived in `crates/bcs/src/config.rs`.
//!
//! The top-level `BcsConfig` and config-loader entrypoints intentionally
//! stay in the `bcs` crate for now because they are still tied to bootstrap
//! wiring and runtime integration details. Those will migrate in a later step.

use std::collections::BTreeMap;

use secrecy::{ExposeSecret, Secret};
use serde::{Deserialize, Serialize};

pub mod a2a_test_user;
pub mod bcsfuse;
pub mod cli_chat_a2a_gray;
pub mod fixed_loop;
pub use cli_chat_a2a_gray::{
    A2aGrayScene, CliChatA2aGrayBotsSnapshot, CliChatA2aGrayBotsSource, CliChatA2aGrayConfig,
    CliChatA2aGrayMode, CliChatA2aGrayPolicyView, CliChatA2aGraySceneConfig, normalize_gray_bot_uuids,
};
pub mod message_delivery;
pub mod queued_provider_headers;
pub mod mysql;
pub mod redis;
pub mod redis_route_type;
pub mod uplink;
pub use uplink::{UplinkConfig, UplinkProfile};

pub use bcsfuse::{BcsFuseApiVersion, BcsFuseConfig};
pub use fixed_loop::FixedLoopLimits;
pub use mysql::{DataSourceConfig, MysqlDbConfig, StatementProtocol};
pub use redis::{
    CacheConfig, RedisAuthCredentials, RedisAuthMode, RedisCacheConfig, RedisConnectionConfig,
    RedisPluginConfig, RedisRoutingConfig,
};
pub use redis_route_type::RedisRouteType;

mod eventing;
mod logging;
pub use eventing::{EventingConfig, EventingRetryConfig, EventingWebhookConfig, EventingLimitsConfig, PrivateEndpointAllowlistEntryConfig, OutboundUrlSecurityConfig};
pub use logging::{LoggingConfig, LogOutputConfig, LogOutputFormat};
use logging::default_true;

pub mod auth;
pub use auth::{AuthChainConfig, AuthSdkConfig, AuthSdkEnvView, OAuthSettings, ProviderSettings};

pub mod api_auth;
pub use api_auth::{
    ApiAuthConfig, ApiConfig, RESERVED_API_AUTH_FIELD_NAMES, is_valid_api_source_name,
    validate_idle_timeout_minutes,
};

// ---------------------------------------------------------------------------
// Manifest
// ---------------------------------------------------------------------------

/// Public frontend/runtime bundle manifest configuration.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ManifestConfig {
    /// Response schema version.
    #[serde(default = "default_manifest_schema_version")]
    pub schema_version: u32,

    /// Frontend/runtime bundles exposed by `GET /manifest`.
    #[serde(default)]
    pub bundles: Vec<ManifestBundleConfig>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ManifestBundleConfig {
    pub name: String,
    #[serde(default, rename = "type", skip_serializing_if = "Option::is_none")]
    pub source_type: Option<ManifestBundleSourceType>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
    #[serde(default, alias = "path", skip_serializing_if = "Option::is_none")]
    pub file: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ManifestBundleSourceType {
    Url,
    File,
}

fn default_manifest_schema_version() -> u32 {
    1
}

impl Default for ManifestConfig {
    fn default() -> Self {
        Self {
            schema_version: default_manifest_schema_version(),
            bundles: Vec::new(),
        }
    }
}

// ---------------------------------------------------------------------------
// Security
// ---------------------------------------------------------------------------

/// Security-related runtime policy configuration.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SecurityConfig {
    /// User-controlled outbound HTTP callback URL policy.
    #[serde(default)]
    pub outbound_url: OutboundUrlSecurityConfig,
}

impl Default for SecurityConfig {
    fn default() -> Self {
        Self {
            outbound_url: OutboundUrlSecurityConfig::default(),
        }
    }
}

// ---------------------------------------------------------------------------
// Leader election
// ---------------------------------------------------------------------------

/// Provider-specific leader-election options.
pub type LeaderElectionProviderConfig = BTreeMap<String, serde_json::Value>;

/// Leader election configuration.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LeaderElectionConfig {
    /// Enable leader election (default: false for standalone mode).
    #[serde(default)]
    pub enabled: bool,

    /// Distributed election provider to load when enabled.
    #[serde(default)]
    pub provider: Option<String>,

    /// Lease timing used by lease-based election providers.
    #[serde(default)]
    pub lease: LeaderElectionLeaseConfig,

    /// Provider-specific options keyed by provider name.
    #[serde(default)]
    pub providers: BTreeMap<String, LeaderElectionProviderConfig>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LeaderElectionLeaseConfig {
    /// Lock TTL in seconds (default: 30).
    #[serde(default = "default_lease_ttl")]
    pub ttl_secs: u64,

    /// Renewal interval in seconds (default: 10).
    #[serde(default = "default_lease_renewal_interval")]
    pub renewal_interval_secs: u64,
}

fn default_lease_ttl() -> u64 {
    30
}

fn default_lease_renewal_interval() -> u64 {
    10
}

impl Default for LeaderElectionLeaseConfig {
    fn default() -> Self {
        Self {
            ttl_secs: default_lease_ttl(),
            renewal_interval_secs: default_lease_renewal_interval(),
        }
    }
}

impl Default for LeaderElectionConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            provider: None,
            lease: LeaderElectionLeaseConfig::default(),
            providers: BTreeMap::new(),
        }
    }
}

// ---------------------------------------------------------------------------
// Database storage
// ---------------------------------------------------------------------------

/// Unified database backend selector for DB-backed BCS stores.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DatabaseConfig {
    /// Database backend type.
    #[serde(rename = "type", default = "default_database_type")]
    pub database_type: DatabaseType,

    /// SQLite file-backed database configuration.
    #[serde(default)]
    pub sqlite: SqliteConfig,

    /// MySQL/OceanBase database configuration.
    #[serde(default = "default_database_mysql")]
    pub mysql: MysqlDbConfig,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DatabaseType {
    /// Local SQLite-backed storage for public development.
    Sqlite,
    /// Persistent MySQL/OceanBase-backed storage.
    Mysql,
    /// A linked extension-provided database plugin.
    Other(String),
}

impl DatabaseType {
    pub fn as_str(&self) -> &str {
        match self {
            Self::Sqlite => "sqlite",
            Self::Mysql => "mysql",
            Self::Other(value) => value.as_str(),
        }
    }
}

impl Serialize for DatabaseType {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        serializer.serialize_str(self.as_str())
    }
}

impl<'de> Deserialize<'de> for DatabaseType {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        let value = String::deserialize(deserializer)?;
        Ok(match value.trim().to_ascii_lowercase().as_str() {
            "sqlite" => Self::Sqlite,
            "mysql" => Self::Mysql,
            _ => Self::Other(value),
        })
    }
}

fn default_database_type() -> DatabaseType {
    DatabaseType::Sqlite
}

fn default_database_mysql() -> MysqlDbConfig {
    MysqlDbConfig::default()
}

impl Default for DatabaseConfig {
    fn default() -> Self {
        Self {
            database_type: default_database_type(),
            sqlite: SqliteConfig::default(),
            mysql: default_database_mysql(),
        }
    }
}

// ---------------------------------------------------------------------------
// Channel(IM bridge)
// ---------------------------------------------------------------------------

/// Channel(IM bridge) configuration.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChannelConfigSection {
    /// Enable channel bridge wiring.
    #[serde(default)]
    pub enabled: bool,

    /// Provider-specific channel configuration keyed by provider name.
    #[serde(default)]
    pub providers: BTreeMap<String, ChannelProviderConfig>,

    /// Backward-compatible flat switch for DingTalk.
    #[serde(default)]
    pub dingtalk_enabled: bool,

    /// Nested DingTalk switch matching `[channels.dingtalk]`.
    #[serde(default)]
    pub dingtalk: ChannelDingTalkConfig,
}

impl ChannelConfigSection {
    pub fn dingtalk_enabled(&self) -> bool {
        self.enabled
            && (self.dingtalk_enabled || self.dingtalk.enabled || self.provider_enabled("dingtalk"))
    }

    pub fn provider_enabled(&self, name: &str) -> bool {
        self.enabled
            && self
                .providers
                .get(name)
                .is_some_and(|provider| provider.enabled)
    }

    pub fn enabled_provider_configs(&self) -> BTreeMap<String, ChannelProviderConfig> {
        if !self.enabled {
            return BTreeMap::new();
        }
        let mut providers = self
            .providers
            .iter()
            .filter(|(_, provider)| provider.enabled)
            .map(|(name, provider)| (name.clone(), provider.clone()))
            .collect::<BTreeMap<_, _>>();
        if (self.dingtalk_enabled || self.dingtalk.enabled) && !providers.contains_key("dingtalk") {
            providers.insert(
                "dingtalk".to_string(),
                ChannelProviderConfig {
                    enabled: true,
                    options: BTreeMap::new(),
                },
            );
        }
        providers
    }
}

/// Generic channel provider configuration.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChannelProviderConfig {
    #[serde(default)]
    pub enabled: bool,

    /// Provider-owned options. The public host only carries these through to
    /// the provider factory.
    #[serde(default, flatten)]
    pub options: BTreeMap<String, serde_json::Value>,
}

/// DingTalk channel configuration.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChannelDingTalkConfig {
    #[serde(default)]
    pub enabled: bool,
}

// ---------------------------------------------------------------------------
// Human mention notification
// ---------------------------------------------------------------------------

/// Human mention notification configuration (`[human_notify]`).
///
/// Provider entries are an ordered array (`[[human_notify.providers]]`);
/// every enabled entry receives each notification (fan-out). The legacy
/// single-select shape (`provider` + `[human_notify.providers.<name>]`)
/// was removed in 2026-09: deployments must rewrite their overlays.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct HumanNotifyConfig {
    /// Ordered provider entries; the order decides fan-out log order.
    #[serde(default)]
    pub providers: Vec<HumanNotifyProviderConfig>,
}

/// Generic human-mention notification backend configuration.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HumanNotifyProviderConfig {
    /// Backend name, matching the registered factory name.
    pub name: String,

    #[serde(default = "default_true")]
    pub enabled: bool,

    /// Backend-owned options. The public host only carries these through to
    /// the backend factory.
    #[serde(default, flatten)]
    pub options: BTreeMap<String, serde_json::Value>,
}

impl Default for HumanNotifyProviderConfig {
    fn default() -> Self {
        Self {
            name: String::new(),
            enabled: true,
            options: BTreeMap::new(),
        }
    }
}

// ---------------------------------------------------------------------------
// Secret backend
// ---------------------------------------------------------------------------

/// Provider-specific secret-backend options.
pub type SecretProviderConfig = BTreeMap<String, serde_json::Value>;

/// Secret backend selector.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SecretConfig {
    /// Secret provider to load. Public/local builds support `noop` and `env`;
    /// linked extension crates can register additional providers.
    #[serde(default = "default_secret_provider")]
    pub provider: String,

    /// Provider-specific options keyed by provider name.
    #[serde(default)]
    pub providers: BTreeMap<String, SecretProviderConfig>,
}

impl Default for SecretConfig {
    fn default() -> Self {
        Self {
            provider: default_secret_provider(),
            providers: BTreeMap::new(),
        }
    }
}

fn default_secret_provider() -> String {
    "noop".to_string()
}

// ---------------------------------------------------------------------------
// User directory
// ---------------------------------------------------------------------------

/// Provider-specific user-directory options.
pub type UserDirectoryProviderConfig = BTreeMap<String, serde_json::Value>;

/// Optional external user directory used to resolve stable user ids to display
/// metadata. This does not authenticate requests or store users.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UserDirectoryConfig {
    /// Enable user-directory lookups. Default is off for public/local builds.
    #[serde(default)]
    pub enabled: bool,

    /// User-directory provider to load when enabled.
    #[serde(default)]
    pub provider: Option<String>,

    /// Provider-specific options keyed by provider name.
    #[serde(default)]
    pub providers: BTreeMap<String, UserDirectoryProviderConfig>,
}

// ---------------------------------------------------------------------------
// DingTalk account
// ---------------------------------------------------------------------------

/// DingTalk account configuration.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DingTalkAccountConfig {
    pub account_id: String,
    #[serde(default)]
    pub client_id: Option<String>,
    #[serde(
        default,
        serialize_with = "serialize_optional_secret",
        deserialize_with = "deserialize_optional_secret"
    )]
    pub client_secret: Option<Secret<String>>,
    #[serde(default)]
    pub client_secret_secret: Option<String>,
    pub robot_code: Option<String>,
    pub card_template_id: Option<String>,
    #[serde(default = "default_card_key")]
    pub card_template_key: String,
    #[serde(default)]
    pub enable_streaming_cards: bool,
    #[serde(default)]
    pub enable_scene_group: bool,
    #[serde(default)]
    pub dm_policy: DmPolicy,
    #[serde(default)]
    pub allowlist: Vec<String>,
    #[serde(default)]
    pub default_bot_id: Option<String>,
    #[serde(default)]
    pub is_default_reply_bot: bool,
    #[serde(default)]
    pub gateway_mode: bool,
    pub gateway_host: Option<String>,
    #[serde(default)]
    pub gateway_port: u16,
    pub app_code: Option<String>,
    #[serde(
        default,
        serialize_with = "serialize_optional_secret",
        deserialize_with = "deserialize_optional_secret"
    )]
    pub gateway_client_secret: Option<Secret<String>>,
    #[serde(default)]
    pub gateway_use_tls: bool,
    #[serde(default)]
    pub gateway_cookie: Option<String>,
    #[serde(default)]
    pub gateway_ws_url: Option<String>,
    pub device_id: Option<String>,
}

/// DM (Direct Message) access policy.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum DmPolicy {
    /// Only allowlisted users can DM (default).
    #[default]
    Allowlist,
    /// All users can DM.
    Open,
    /// DM is disabled.
    Disabled,
}

fn default_card_key() -> String {
    "content".to_string()
}

/// Serializer helper for `Option<Secret<String>>` used across multiple
/// config structs. Public so downstream crates (e.g. `bcs`) can reuse it
/// on fields they still own (e.g. `auth_token` on the top-level
/// `BcsConfig`).
pub fn serialize_optional_secret<S: serde::Serializer>(
    secret: &Option<Secret<String>>,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    match secret {
        Some(s) => serializer.serialize_str(s.expose_secret()),
        None => serializer.serialize_none(),
    }
}

/// Deserializer counterpart of [`serialize_optional_secret`].
pub fn deserialize_optional_secret<'de, D>(
    deserializer: D,
) -> Result<Option<Secret<String>>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let opt: Option<String> = Option::deserialize(deserializer)?;
    Ok(opt.map(Secret::new))
}

impl Default for DingTalkAccountConfig {
    fn default() -> Self {
        Self {
            account_id: String::new(),
            client_id: None,
            client_secret: None,
            client_secret_secret: None,
            robot_code: None,
            card_template_id: None,
            card_template_key: default_card_key(),
            enable_streaming_cards: false,
            enable_scene_group: false,
            dm_policy: DmPolicy::default(),
            allowlist: Vec::new(),
            default_bot_id: None,
            is_default_reply_bot: false,
            gateway_mode: false,
            gateway_host: None,
            gateway_port: 0,
            app_code: None,
            gateway_client_secret: None,
            gateway_use_tls: false,
            gateway_cookie: None,
            gateway_ws_url: None,
            device_id: None,
        }
    }
}

// ---------------------------------------------------------------------------
// Fusion provider
// ---------------------------------------------------------------------------

/// Fusion LLM provider configuration.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FusionProviderConfig {
    /// Provider type (e.g., "openai", "anthropic", "openrouter").
    pub provider: String,
    /// Model to use for fusion.
    pub model: String,
    /// API key (optional, may come from environment).
    pub api_key: Option<String>,
    /// Base URL (optional, for custom endpoints).
    pub base_url: Option<String>,
}

// ---------------------------------------------------------------------------
// LLM provider
// ---------------------------------------------------------------------------

fn default_llm_provider_type() -> LlmProviderType {
    LlmProviderType::None
}

fn default_llm_base_url() -> String {
    "https://api.openai.com/v1".to_string()
}

fn default_llm_model() -> String {
    "gpt-4.1-mini".to_string()
}

fn default_llm_api_key_env() -> Option<String> {
    Some("OPENAI_API_KEY".to_string())
}

fn default_llm_timeout_ms() -> u64 {
    120_000
}

fn default_llm_temperature() -> f32 {
    0.0
}

fn default_llm_max_tokens() -> u32 {
    4_096
}

fn default_structured_output_mode() -> StructuredOutputMode {
    StructuredOutputMode::JsonSchema
}

/// Supported LLM provider protocols.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LlmProviderType {
    /// No LLM provider is configured.
    None,
    /// OpenAI Chat Completions compatible HTTP API.
    OpenAiCompatible,
    /// Anthropic Messages HTTP API.
    Anthropic,
    /// A linked extension-provided LLM provider.
    Other(String),
}

impl LlmProviderType {
    pub fn as_str(&self) -> &str {
        match self {
            Self::None => "none",
            Self::OpenAiCompatible => "openai_compatible",
            Self::Anthropic => "anthropic",
            Self::Other(value) => value.as_str(),
        }
    }
}

impl Serialize for LlmProviderType {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        serializer.serialize_str(self.as_str())
    }
}

impl<'de> Deserialize<'de> for LlmProviderType {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        let value = String::deserialize(deserializer)?;
        Ok(match value.trim().to_ascii_lowercase().as_str() {
            "none" => Self::None,
            "openai_compatible" => Self::OpenAiCompatible,
            "anthropic" => Self::Anthropic,
            _ => Self::Other(value),
        })
    }
}

impl Default for LlmProviderType {
    fn default() -> Self {
        default_llm_provider_type()
    }
}

/// Structured output transport strategy for LLM judge calls.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StructuredOutputMode {
    /// Use the provider's native JSON Schema constrained-output mechanism.
    JsonSchema,
    /// Use JSON-object mode and rely on local schema validation when supported.
    JsonObject,
    /// Convert the schema to a provider-native forced tool call.
    ToolCall,
}

impl Default for StructuredOutputMode {
    fn default() -> Self {
        default_structured_output_mode()
    }
}

/// LLM provider configuration for structured judge calls.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LlmConfig {
    #[serde(rename = "type", default = "default_llm_provider_type")]
    pub provider_type: LlmProviderType,
    #[serde(default = "default_llm_base_url")]
    pub base_url: String,
    #[serde(default = "default_llm_api_key_env")]
    pub api_key_env: Option<String>,
    #[serde(
        default,
        serialize_with = "serialize_optional_secret",
        deserialize_with = "deserialize_optional_secret"
    )]
    pub api_key: Option<Secret<String>>,
    #[serde(default)]
    pub api_key_secret: Option<String>,
    #[serde(default = "default_llm_model")]
    pub model: String,
    #[serde(default = "default_llm_timeout_ms")]
    pub timeout_ms: u64,
    #[serde(default = "default_llm_temperature")]
    pub temperature: f32,
    #[serde(default = "default_llm_max_tokens")]
    pub max_tokens: u32,
    #[serde(default = "default_structured_output_mode")]
    pub structured_output: StructuredOutputMode,
}

impl Default for LlmConfig {
    fn default() -> Self {
        Self {
            provider_type: default_llm_provider_type(),
            base_url: default_llm_base_url(),
            api_key_env: default_llm_api_key_env(),
            api_key: None,
            api_key_secret: None,
            model: default_llm_model(),
            timeout_ms: default_llm_timeout_ms(),
            temperature: default_llm_temperature(),
            max_tokens: default_llm_max_tokens(),
            structured_output: default_structured_output_mode(),
        }
    }
}

impl LlmConfig {
    pub fn is_enabled(&self) -> bool {
        !matches!(self.provider_type, LlmProviderType::None)
    }
}

// ---------------------------------------------------------------------------
// SQLite local mode
// ---------------------------------------------------------------------------

/// SQLite file-backed database configuration for local mode.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SqliteConfig {
    /// Path to the SQLite database file.
    #[serde(default = "default_sqlite_path")]
    pub path: String,
}

fn default_sqlite_path() -> String {
    "bcs.db".to_string()
}

impl Default for SqliteConfig {
    fn default() -> Self {
        Self {
            path: default_sqlite_path(),
        }
    }
}


#[cfg(test)]
mod tests;

pub mod state_machine_history;
pub use state_machine_history::StateMachineHistoryConfig;

mod caller_identity;
pub use caller_identity::*;

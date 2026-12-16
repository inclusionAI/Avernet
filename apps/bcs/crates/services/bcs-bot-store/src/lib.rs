//! Plugin-backed bot repository implementation.
//!
//! This module provides a bot repository backed by:
//! - **Database plugin**: Persistent storage for bot capabilities and tokens
//! - **Process Memory**: streaming connection state and heartbeat tracking
//!
//! # Architecture
//!
//! ```text
//! Layer 1 (Memory):    ws_connection, last_heartbeat, token_to_bot mapping
//! Layer 2 (Database):  bot_info JSON, session_token, name
//! ```

use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tracing::debug;
use bcs_db_api::{DbSqlFlavor, DbValue as Value};
use bcs_service_api::{
    BindingChannels, BotCapabilities, RegisteredBot, ServiceError, ServiceResult, Skill,
};

#[cfg(test)]
use bcs_service_api::BotDynamicStatus;

fn log_bot_cache_source(source: &'static str) {
    bcs_observability::count("bot.memory", source);
    debug!(target: "bcs_observation", request_id = %bcs_observability::current_request_id(), source, "bot.load.source");
}

pub mod memory;
pub mod persistent_repo;
pub mod provider;
pub mod a2a;
mod a2a_search;
pub mod provider_cache;
mod caller_config_cache;
mod control_plane_visibility;

/// Trusted-registration ownership composition (bot-authority
/// plan Task 4): shared transaction pieces plus the memory
/// projection's registration/profile composites' re-exports
/// live behind the crate facade.
pub(crate) mod ownership;
mod ownership_managers;
/// Atomic retirement composition (bot-authority
/// spec §7.1): shared SQL pieces for the ordinary and
/// Provider retire commands, plus (in the memory
/// module) the memory projection's mirror.
pub(crate) mod retirement;

pub use bcs_service_api::port::repo::BotRepoPort;
pub use memory::{MemoryA2aCatalogRepo, MemoryBotRepo, WeakMemoryPermissionProfileRepo};
/// The memory projection's shared atomic authority state
/// boundary (spec §7) plus its Task-1/Task-2 facets — a
/// public facade so contract fixtures drive the same
/// fields production uses; the accessor is not an
/// application API.
pub use memory::authority::{
    MemoryAuthorityAuditRow, MemoryAuthorityEdgeKind,
    MemoryAuthorityEdgeStatus, MemoryAuthorityState,
    MemoryTransferRow,
};
/// Direct module alias used by the contract fixture.
pub mod memory_authority {
    #[doc(inline)]
    pub use crate::memory::authority::{
        MemoryAuthorityAuditRow, MemoryAuthorityEdgeKind,
        MemoryAuthorityEdgeStatus, MemoryAuthorityState,
        MemoryTransferRow,
    };
}
pub use persistent_repo::PersistentBotRepo;
pub use provider::{DbProviderStore, MemoryProviderStore};

/// [hits, negative_hits, misses, errors, invalidations, loads] of the
/// caller-config read cache (§15.96), for diagnostics/metrics taps.
pub fn caller_config_cache_statistics() -> [u64; 6] {
    caller_config_cache::statistics()
}

/// Maximum time before a bot registration expires (5 minutes).
const BOT_EXPIRY: Duration = Duration::from_secs(300);

/// Normalize object text and legacy JSON-string-wrapped object text before JSON_SET.
/// All CASE branches remain text: OceanBase otherwise coerces an object-valued
/// TEXT column into a JSON string before JSON_SET can update any paths.
fn bot_info_object_sql(flavor: DbSqlFlavor) -> String {
    let decoded = match flavor {
        DbSqlFlavor::Mysql => "JSON_UNQUOTE(bot_info)",
        DbSqlFlavor::Sqlite => "json_extract(bot_info, '$')",
    };
    format!(
        "JSON_EXTRACT(CASE WHEN JSON_VALID(bot_info) THEN \
           CASE WHEN JSON_VALID({decoded}) THEN \
             CASE WHEN LOWER(JSON_TYPE({decoded})) = 'object' \
               THEN {decoded} ELSE '{{}}' END \
             ELSE '{{}}' END \
           ELSE '{{}}' END, '$')"
    )
}

/// Dialect-aware builder for the AgentCard write paths only. It parses
/// `bot_info` after a text-only CASE (see `bot_info_object_sql`), so a Card
/// write keeps `bot_info` an object and preserves sibling keys.
pub(crate) fn card_bot_info_json_set(
    flavor: DbSqlFlavor,
    updates: Vec<(&'static str, serde_json::Value)>,
) -> ServiceResult<(String, Vec<Value>)> {
    build_bot_info_json_set(updates, Some(flavor))
}

/// Legacy MySQL-dialect builder still used by the registry, profile and
/// control-plane write paths. On OceanBase its mixed-type CASE can coerce
/// `bot_info` into a JSON string and drop sibling keys; migrating those
/// paths is deliberately out of scope for this change.
pub(crate) fn bot_info_json_set(
    updates: Vec<(&'static str, serde_json::Value)>,
) -> ServiceResult<(String, Vec<Value>)> {
    build_bot_info_json_set(updates, None)
}

fn build_bot_info_json_set(
    updates: Vec<(&'static str, serde_json::Value)>,
    object_sql: Option<DbSqlFlavor>,
) -> ServiceResult<(String, Vec<Value>)> {
    let mut expressions = Vec::with_capacity(updates.len());
    let mut params = Vec::with_capacity(updates.len());
    for (path, value) in updates {
        expressions.push(format!("'{path}', json_extract(?, '$')"));
        params.push(Value::from(serde_json::to_string(&value).map_err(|error| {
            ServiceError::InternalError(error.to_string())
        })?));
    }
    Ok((
        match object_sql {
            // Card paths: parse after the dialect-correct text-only CASE.
            Some(flavor) => format!(
                "bot_info = JSON_SET({}, {})",
                bot_info_object_sql(flavor),
                expressions.join(", ")
            ),
            // Legacy paths: keep the historical MySQL-dialect guarded CASE.
            None => format!(
                "bot_info = JSON_SET(CASE WHEN JSON_VALID(bot_info) AND LOWER(JSON_TYPE(bot_info)) = 'object' \
                 THEN bot_info ELSE JSON_OBJECT() END, {})",
                expressions.join(", ")
            ),
        },
        params,
    ))
}

#[cfg(test)]
mod bot_info_json_set_tests {
    use super::*;

    /// Strip all whitespace so the assertions survive reformatting of the
    /// format! template (line continuations, indentation) while still
    /// pinning the token sequence itself.
    fn normalize(sql: &str) -> String {
        sql.chars().filter(|c| !c.is_whitespace()).collect()
    }

    /// Assert `outer(inner,'$')` appears with a *matching* closing paren —
    /// a plain `contains("JSON_EXTRACT(CASE...")` cannot tell a balanced,
    /// complete expression from a coincidental prefix.
    fn assert_wraps(whole: &str, outer: &str, inner: &str) {
        let whole = normalize(whole);
        let inner = normalize(inner);
        // JSON_EXTRACT always takes the root path as its second argument.
        let needle = format!("{outer}({inner},'$')");
        assert!(
            whole.contains(&needle),
            "expected `{outer}({inner},'$')` to appear balanced in:\n{whole}"
        );
    }

    #[test]
    fn mysql_parses_bot_info_only_after_text_case_and_sqlite_uses_its_json_dialect() {
        let (mysql, _) = card_bot_info_json_set(DbSqlFlavor::Mysql,
            vec![("$.name", serde_json::json!("Agent"))]).unwrap();
        assert!(mysql.contains("JSON_SET(JSON_EXTRACT(CASE WHEN JSON_VALID(bot_info)"));
        assert!(mysql.contains("JSON_UNQUOTE(bot_info)"));
        assert!(!mysql.contains("ELSE JSON_OBJECT()"));
        let (sqlite, _) = card_bot_info_json_set(DbSqlFlavor::Sqlite,
            vec![("$.name", serde_json::json!("Agent"))]).unwrap();
        assert!(sqlite.contains("json_extract(bot_info, '$')"));
        assert!(!sqlite.contains("JSON_UNQUOTE"));
    }

    #[test]
    fn mysql_normalization_is_a_single_json_extract_over_a_text_only_case() {
        let (sql, _) = card_bot_info_json_set(DbSqlFlavor::Mysql, vec![]).unwrap();
        // The whole normalization expression is parsed by exactly one JSON_EXTRACT
        // wrapping the CASE; the flavor-specific decode is JSON_UNQUOTE(bot_info),
        // and every branch of the CASE stays text (object text, decoded text or '{}').
        assert_wraps(&sql, "JSON_EXTRACT", "CASE WHEN JSON_VALID(bot_info) THEN \
            CASE WHEN JSON_VALID(JSON_UNQUOTE(bot_info)) THEN \
            CASE WHEN LOWER(JSON_TYPE(JSON_UNQUOTE(bot_info))) = 'object' THEN JSON_UNQUOTE(bot_info) \
            ELSE '{}' END ELSE '{}' END ELSE '{}' END");
        // Regression lock for the OceanBase coercion fixed here: no branch of the
        // CASE may produce a JSON value before JSON_EXTRACT runs.
        let body = normalize(&sql);
        assert!(!body.contains("JSON_OBJECT()"), "JSON_OBJECT() reintroduces the mixed-type CASE that OceanBase coerces");
        let case_start = body.find("JSON_EXTRACT(CASE").expect("guarded CASE must exist");
        let case_close = body[case_start..]
            .find("END,'$')")
            .map(|offset| case_start + offset)
            .expect("CASE must close with the '$' extraction before the path list");
        assert!(!body[case_start..case_close].contains("JSON_SET"), "JSON_SET must not appear inside the guarded CASE");
    }

    #[test]
    fn sqlite_uses_json_extract_decode_and_mysql_dialect_is_absent() {
        let (sql, _) = card_bot_info_json_set(DbSqlFlavor::Sqlite, vec![]).unwrap();
        assert_wraps(&sql, "JSON_EXTRACT",
            "CASE WHEN JSON_VALID(bot_info) THEN \
            CASE WHEN JSON_VALID(json_extract(bot_info, '$')) THEN \
            CASE WHEN LOWER(JSON_TYPE(json_extract(bot_info, '$'))) = 'object' THEN json_extract(bot_info, '$') \
            ELSE '{}' END ELSE '{}' END ELSE '{}' END");
        let body = normalize(&sql);
        assert!(!body.contains("JSON_UNQUOTE"), "SQLite has no JSON_UNQUOTE; MySQL decode must not leak into its SQL");
        assert!(!body.contains("JSON_OBJECT()"));
    }

    #[test]
    fn legacy_builder_keeps_the_historical_mysql_dialect_sql() {
        // The registry/profile/control-plane paths are intentionally NOT migrated
        // in this change; pin their SQL so any accidental migration shows up here.
        let (sql, params) = bot_info_json_set(vec![("$.name", serde_json::json!("Agent"))]).unwrap();
        let body = normalize(&sql);
        assert!(body.contains("JSON_SET(CASEWHENJSON_VALID(bot_info)ANDLOWER(JSON_TYPE(bot_info))='object'THENbot_infoELSEJSON_OBJECT()END,'$.name',json_extract(?,'$')"));
        assert!(!body.contains("JSON_EXTRACT(CASE"), "card-only fix must not silently spread to legacy paths");
        assert!(matches!(&params[0], Value::String(s) if s == "\"Agent\""));
    }

    #[test]
    fn path_list_is_parameterized_and_order_preserved() {
        let updates = vec![
            ("$.name", serde_json::json!("Agent")),
            ("$.domains", serde_json::json!(["ops"])),
        ];
        let (sql, params) = card_bot_info_json_set(DbSqlFlavor::Mysql, updates).unwrap();
        let body = normalize(&sql);
        // Each requested path appears exactly once, in order, as a '?'-bearing
        // path/value pair using the parameter styles of the production writer.
        let paths: Vec<_> = body.match_indices(",'$.").map(|(i, _)| i).collect();
        assert_eq!(paths.len(), 2, "every update must contribute one path: {body}");
        let name_idx = body.find("'$.name',json_extract(?,'$')").unwrap();
        let domains_idx = body.find("'$.domains',json_extract(?,'$')").unwrap();
        assert!(name_idx < domains_idx, "paths must keep caller order: {body}");
        assert!(params.len() == 2);
        assert!(matches!(&params[0], Value::String(s) if s == "\"Agent\""), "params must be JSON-encoded strings: {:?}", params);
        assert!(matches!(&params[1], Value::String(s) if s == "[\"ops\"]"), "params must be JSON-encoded strings: {:?}", params);
    }
}

fn serialized_string_value<T: Serialize>(value: &T) -> ServiceResult<String> {
    serde_json::to_value(value)
        .map_err(|error| ServiceError::InternalError(error.to_string()))?
        .as_str()
        .map(str::to_owned)
        .ok_or_else(|| ServiceError::InternalError("expected a serialized string value".to_string()))
}

fn is_legacy_namespace(bot_uuid: &str, staff_no: &str) -> bool {
    let suffix = format!(":{}", staff_no);
    if !bot_uuid.ends_with(&suffix) {
        return false;
    }
    let namespace = &bot_uuid[..bot_uuid.len() - suffix.len()];
    if namespace == "default" {
        return true;
    }
    let bytes = namespace.as_bytes();
    if bytes.len() != 17 {
        return false;
    }
    if bytes[8] != b'_' {
        return false;
    }
    bytes[..8].iter().all(|b| b.is_ascii_digit())
        && bytes[9..]
            .iter()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
}

/// Bot info stored in the `bcs_bots.bot_info` field.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct BotInfo {
    pub summary: Option<String>,
    #[serde(default)]
    pub domains: Vec<String>,
    #[serde(default, deserialize_with = "bcs_service_api::deserialize_skills")]
    pub skills: Vec<Skill>,
    #[serde(default)]
    pub scopes: Vec<String>,
    /// Channel bindings for message routing.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub binding_channels: Option<BindingChannels>,
    #[serde(default)]
    pub hidden: bool,
    /// AI安全网关agent_code
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent_code: Option<String>,
    /// AI安全网关授权token
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent_token: Option<String>,
}

/// A bot streaming connection marker (process-local, not serializable).
#[derive(Debug, Clone)]
pub struct BotConnection {
    /// Session token for authentication.
    pub session_token: String,
    /// When the connection was established.
    pub connected_at: Instant,
}

/// Internal representation of a registered bot.
#[derive(Debug)]
struct RegisteredBotInner {
    /// Bot unique identifier (UUID).
    bot_uuid: String,
    /// Last heartbeat timestamp (process-local).
    last_heartbeat: Instant,
    /// Bot capabilities (loaded from database).
    capabilities: BotCapabilities,
    /// Active streaming connection (if connected).
    ws_connection: Option<BotConnection>,
    /// Protocol version negotiated for the active streaming connection.
    ///
    /// This is process-local connection state and is intentionally not
    /// persisted with the bot registration.
    protocol_version: u32,
    /// Session token (persisted in database).
    session_token: Option<String>,
    /// Server environment (prod, gray, pre, dev).
    env: Option<String>,
    /// DEPRECATED: Hidden mechanism removed in Rev-4 / Human Actor V1.
    /// Retained for struct compatibility; ignored by routing/visibility.
    hidden: bool,
    /// Actor-level lifecycle status (`Online` / `Hidden`) — Task P.2 / Requirement 3.16.
    status: bcs_service_api::ActorStatus,
    /// Actor kind (Bot / Human) — Human Actor V1 / Requirement 3.1.
    /// Sourced from `bcs_bots.actor_kind`. Defaults to `Bot` for legacy rows.
    actor_kind: bcs_service_api::ActorKind,
    /// Creator's staff_no (set during onboard, immutable).
    created_by: Option<String>,
}

impl RegisteredBotInner {
    /// Check if this bot registration has expired.
    fn is_expired(&self) -> bool {
        self.last_heartbeat.elapsed() > BOT_EXPIRY
    }

    /// Check if this bot has a specific skill (case-insensitive partial match).
    fn has_skill(&self, skill: &str) -> bool {
        self.capabilities
            .skills
            .iter()
            .any(|s| s.name.to_lowercase().contains(&skill.to_lowercase()))
    }

    /// Check if this bot has a specific domain (case-insensitive partial match).
    fn has_domain(&self, domain: &str) -> bool {
        self.capabilities
            .domains
            .iter()
            .any(|d| d.to_lowercase().contains(&domain.to_lowercase()))
    }

    /// Check if this bot has a specific scope (case-insensitive partial match).
    fn has_scope(&self, scope: &str) -> bool {
        self.capabilities
            .scopes
            .iter()
            .any(|s| s.to_lowercase().contains(&scope.to_lowercase()))
    }

    /// Convert to public RegisteredBot type.
    ///
    /// Human Actor V1 / Code-Review fix #1: propagate the persisted
    /// `actor_kind` and `status` instead of returning defaults, otherwise
    /// downstream callers (`O.5` human_ guard, `P.3` mode validation,
    /// `F.3` Human↔Human rejection) will misclassify every actor.
    fn to_registered_bot(&self) -> RegisteredBot {
        // 清除敏感字段，防止通过常规接口泄露
        let mut capabilities = self.capabilities.clone();
        capabilities.agent_token = None;

        RegisteredBot {
            bot_uuid: self.bot_uuid.clone(),
            capabilities,
            env: self.env.clone(),
            created_by: self.created_by.clone(),
            actor_kind: self.actor_kind,
            status: self.status,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_bot_inner_expiry() {
        let bot = RegisteredBotInner {
            bot_uuid: "test".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities::default(),
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        assert!(!bot.is_expired());

        // Simulate time passing (we can't actually wait, so just test the logic)
        // In real usage, last_heartbeat.elapsed() would be compared
    }

    #[test]
    fn test_bot_inner_skill_matching() {
        let bot = RegisteredBotInner {
            bot_uuid: "test".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities {
                skills: vec![Skill::new("SQL Analysis"), Skill::new("Deadlock Debugging")],
                ..Default::default()
            },
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        assert!(bot.has_skill("sql"));
        assert!(bot.has_skill("deadlock"));
        assert!(bot.has_skill("SQL")); // Case insensitive
        assert!(!bot.has_skill("python"));
    }

    #[test]
    fn test_bot_inner_domain_matching() {
        let bot = RegisteredBotInner {
            bot_uuid: "test".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities {
                domains: vec!["Database".to_string(), "MySQL".to_string()],
                ..Default::default()
            },
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        assert!(bot.has_domain("database"));
        assert!(bot.has_domain("mysql"));
        assert!(!bot.has_domain("security"));
    }

    #[test]
    fn test_bot_inner_scope_matching() {
        let bot = RegisteredBotInner {
            bot_uuid: "test".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities {
                scopes: vec!["database:read".to_string(), "database:write".to_string()],
                ..Default::default()
            },
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        assert!(bot.has_scope("database:read"));
        assert!(bot.has_scope("write"));
        assert!(!bot.has_scope("admin"));
    }

    #[test]
    fn test_to_registered_bot() {
        let bot = RegisteredBotInner {
            bot_uuid: "test-uuid".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities {
                name: Some("Test Bot".to_string()),
                ..Default::default()
            },
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: Some("prod".to_string()),
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        let registered = bot.to_registered_bot();
        assert_eq!(registered.bot_uuid, "test-uuid");
        assert_eq!(registered.capabilities.name, Some("Test Bot".to_string()));
        assert_eq!(registered.env, Some("prod".to_string()));
    }

    #[test]
    fn test_bot_info_default() {
        let bot_info = BotInfo::default();
        assert!(bot_info.summary.is_none());
        assert!(bot_info.domains.is_empty());
        assert!(bot_info.skills.is_empty());
        assert!(bot_info.scopes.is_empty());
    }

    #[test]
    fn test_bot_info_with_all_fields() {
        let bot_info = BotInfo {
            summary: Some("A comprehensive bot".to_string()),
            domains: vec!["database".to_string(), "security".to_string()],
            skills: vec![
                Skill::new("sql_analysis"),
                Skill::new("penetration_testing"),
            ],
            scopes: vec!["admin:read".to_string(), "admin:write".to_string()],
            binding_channels: None,
            hidden: false,
            agent_code: None,
            agent_token: None,
            ..Default::default()
        };

        let json = serde_json::to_string(&bot_info).unwrap();
        let parsed: BotInfo = serde_json::from_str(&json).unwrap();

        assert_eq!(parsed.summary, Some("A comprehensive bot".to_string()));
        assert_eq!(parsed.domains.len(), 2);
        assert_eq!(parsed.skills.len(), 2);
        assert_eq!(parsed.scopes.len(), 2);
    }

    #[test]
    fn test_bot_info_empty_arrays() {
        let json = r#"{"summary":null,"domains":[],"skills":[],"scopes":[]}"#;
        let bot_info: BotInfo = serde_json::from_str(json).unwrap();
        assert!(bot_info.summary.is_none());
        assert!(bot_info.domains.is_empty());
    }

    #[test]
    fn test_bot_inner_has_skill_partial_match() {
        let bot = RegisteredBotInner {
            bot_uuid: "test".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities {
                skills: vec![Skill::new("SQL_Analysis_Expert")],
                ..Default::default()
            },
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        // Partial match should work
        assert!(bot.has_skill("sql"));
        assert!(bot.has_skill("analysis"));
        assert!(bot.has_skill("expert"));
        // Case insensitive
        assert!(bot.has_skill("SQL"));
        assert!(bot.has_skill("ANALYSIS"));
    }

    #[test]
    fn test_bot_inner_has_domain_partial_match() {
        let bot = RegisteredBotInner {
            bot_uuid: "test".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities {
                domains: vec!["Database-Administration".to_string()],
                ..Default::default()
            },
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        assert!(bot.has_domain("database"));
        assert!(bot.has_domain("administration"));
        assert!(!bot.has_domain("security"));
    }

    #[test]
    fn test_bot_inner_empty_capabilities() {
        let bot = RegisteredBotInner {
            bot_uuid: "empty".to_string(),
            last_heartbeat: Instant::now(),
            capabilities: BotCapabilities::default(),
            ws_connection: None,
            protocol_version: 1,
            session_token: None,
            env: None,
            hidden: false,
            status: bcs_service_api::ActorStatus::Online,
            actor_kind: bcs_service_api::ActorKind::Bot,
            created_by: None,
        };

        assert!(!bot.has_skill("anything"));
        assert!(!bot.has_domain("anything"));
        assert!(!bot.has_scope("anything"));
    }

    #[test]
    fn test_dynamic_status_default() {
        let status = BotDynamicStatus::default();
        assert!(status.status.is_empty());
        assert!(status.dynamic_summary.is_none());
        assert!(status.load.is_none());
        assert!(status.updated_at.is_none());
    }

    #[test]
    fn test_bot_capabilities_default() {
        let caps = BotCapabilities::default();
        assert!(caps.name.is_none());
        assert!(caps.summary.is_none());
        assert!(caps.domains.is_empty());
        assert!(caps.skills.is_empty());
        assert!(caps.scopes.is_empty());
    }

    #[test]
    fn test_bot_info_json_roundtrip_complex() {
        let bot_info = BotInfo {
            summary: Some("Summary with \"quotes\" and \\backslashes\\rating".to_string()),
            domains: vec![
                "domain:with:colons".to_string(),
                "domain-with-dashes".to_string(),
            ],
            skills: vec![Skill::new("skill with spaces")],
            scopes: vec!["scope/with/slashes".to_string()],
            binding_channels: None,
            hidden: false,
            agent_code: None,
            agent_token: None,
            ..Default::default()
        };

        let json = serde_json::to_string(&bot_info).unwrap();
        let parsed: BotInfo = serde_json::from_str(&json).unwrap();

        assert_eq!(parsed.summary, bot_info.summary);
        assert_eq!(parsed.domains, bot_info.domains);
        assert_eq!(parsed.skills, bot_info.skills);
        assert_eq!(parsed.scopes, bot_info.scopes);
    }
}

//! Configuration and runtime policy DTOs for `bcs-cli chat` A2A gray release.
//!
//! Global mode (`disable` / `gray` / `all`) is owned strictly by static
//! configuration files. When `mode = "gray"`, the target `bot_uuid` allowlist
//! may be hot-updated at runtime and stored in the configured shared cache
//! backend (e.g. Redis-compatible cache in production, in-memory in local/dev).

use std::collections::BTreeSet;

use serde::{Deserialize, Serialize};

/// Global rollout switch for routing `bcs-cli chat` requests through A2A.
///
/// Controlled exclusively via configuration files (not mutable over HTTP).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CliChatA2aGrayMode {
    /// Disabled: all `bcs-cli chat` requests use the legacy WebSocket / HTTP Provider flow.
    #[default]
    Disable,
    /// Gray release: only target `bot_uuid` values in the active allowlist use A2A.
    Gray,
    /// Full rollout: all `bcs-cli chat` requests attempt A2A (falling back on missing eligible Card).
    All,
}

impl CliChatA2aGrayMode {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Disable => "disable",
            Self::Gray => "gray",
            Self::All => "all",
        }
    }
}

/// Static configuration section `[cli_chat_a2a_gray]` in `bcs-config*.toml`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CliChatA2aGrayConfig {
    /// Global rollout switch (`disable` | `gray` | `all`). Defaults to `disable`.
    #[serde(default)]
    pub mode: CliChatA2aGrayMode,

    /// Default target `bot_uuid` allowlist used when `mode = "gray"` and no
    /// runtime cache override is present.
    #[serde(default)]
    pub bot_uuids: Vec<String>,

    /// Authenticated staff numbers allowed to replace or clear the gray bot list.
    /// An empty set makes the policy read-only over HTTP.
    #[serde(default)]
    pub operator_staff_nos: BTreeSet<String>,
}

/// Where the active gray `bot_uuid` allowlist came from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CliChatA2aGrayBotsSource {
    /// Loaded from the shared runtime cache (e.g. Redis-compatible cache).
    Cache,
    /// Fallback to static TOML configuration (`[cli_chat_a2a_gray].bot_uuids`).
    Config,
}

/// Persisted payload written to the shared cache for hot-updated gray `bot_uuid` lists.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CliChatA2aGrayBotsSnapshot {
    pub bot_uuids: Vec<String>,
    pub updated_by: String,
    pub updated_at_ms: i64,
}

/// Operator-facing view returned by the admin HTTP endpoint.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CliChatA2aGrayPolicyView {
    /// Global switch from config file (read-only over HTTP).
    pub mode: CliChatA2aGrayMode,
    /// Active gray `bot_uuid` allowlist (deduplicated, sorted).
    pub bot_uuids: Vec<String>,
    /// Source of `bot_uuids` (`cache` or `config`).
    pub source: CliChatA2aGrayBotsSource,
    /// Actor that last updated the cache override, if `source == Cache`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub updated_by: Option<String>,
    /// Timestamp (ms since epoch) of the last cache update, if `source == Cache`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub updated_at_ms: Option<i64>,
}

/// Normalize a list of `bot_uuid` entries: trim whitespace, drop empties, deduplicate, and sort.
pub fn normalize_gray_bot_uuids(bot_uuids: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut normalized: Vec<String> = bot_uuids
        .into_iter()
        .map(|id| id.trim().to_string())
        .filter(|id| !id.is_empty())
        .collect();
    normalized.sort();
    normalized.dedup();
    normalized
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_config_is_disabled_and_empty() {
        let cfg = CliChatA2aGrayConfig::default();
        assert_eq!(cfg.mode, CliChatA2aGrayMode::Disable);
        assert!(cfg.bot_uuids.is_empty());
    }

    #[test]
    fn deserializes_all_three_modes() {
        let disable: CliChatA2aGrayConfig = toml::from_str(r#"mode = "disable""#).unwrap();
        assert_eq!(disable.mode, CliChatA2aGrayMode::Disable);
        let gray: CliChatA2aGrayConfig =
            toml::from_str("mode = \"gray\"\nbot_uuids = [\"bot-a\", \"bot-b\"]").unwrap();
        assert_eq!(gray.mode, CliChatA2aGrayMode::Gray);
        assert_eq!(gray.bot_uuids, vec!["bot-a", "bot-b"]);
        assert!(gray.operator_staff_nos.is_empty());
        let all: CliChatA2aGrayConfig = toml::from_str(r#"mode = "all""#).unwrap();
        assert_eq!(all.mode, CliChatA2aGrayMode::All);
    }

    #[test]
    fn operator_staff_numbers_preserve_leading_zeros() {
        let cfg: CliChatA2aGrayConfig =
            toml::from_str(r#"operator_staff_nos = ["00123"]"#).unwrap();
        assert!(cfg.operator_staff_nos.contains("00123"));
        assert!(!cfg.operator_staff_nos.contains("123"));
    }

    #[test]
    fn normalize_trims_dedups_and_sorts() {
        let out = normalize_gray_bot_uuids(vec![
            " bot-b ".into(),
            "".into(),
            "   ".into(),
            "bot-a".into(),
            "bot-b".into(),
        ]);
        assert_eq!(out, vec!["bot-a", "bot-b"]);
    }
}

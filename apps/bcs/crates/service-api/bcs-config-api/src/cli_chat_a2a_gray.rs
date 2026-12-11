//! Configuration and runtime policy DTOs for direct and group A2A rollout.
//!
//! Each scene’s mode (`disable` / `gray` / `all`) is owned strictly by static
//! configuration files. When `mode = "gray"`, the target `bot_uuid` allowlist
//! may be hot-updated at runtime and stored in the configured shared cache
//! backend (e.g. Redis-compatible cache in production, in-memory in local/dev).

use std::collections::BTreeSet;

use serde::{Deserialize, Serialize};

/// Rollout switch for sending messages through A2A in one scene.
///
/// Controlled exclusively via configuration files (not mutable over HTTP).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CliChatA2aGrayMode {
    /// Use the existing delivery path.
    #[default]
    Disable,
    /// Gray release: only target `bot_uuid` values in the active allowlist use A2A.
    Gray,
    /// Attempt A2A for all targets with an eligible Card.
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

/// Independent rollout scopes. Omitted scene selectors address the existing direct policy.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum A2aGrayScene {
    #[default]
    DirectA2a,
    Group,
}

impl A2aGrayScene {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::DirectA2a => "direct_a2a",
            Self::Group => "group",
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct CliChatA2aGraySceneConfig {
    pub mode: CliChatA2aGrayMode,
    pub bot_uuids: Vec<String>,
}

/// Static configuration section `[cli_chat_a2a_gray]` in `bcs-config*.toml`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CliChatA2aGrayConfig {
    /// Legacy direct rollout switch when `direct_a2a` is omitted.
    #[serde(default)]
    pub mode: CliChatA2aGrayMode,

    /// Default target `bot_uuid` allowlist used when `mode = "gray"` and no
    /// runtime cache override is present.
    #[serde(default)]
    pub bot_uuids: Vec<String>,

    /// The complete direct policy, superseding the legacy flat settings when present.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub direct_a2a: Option<CliChatA2aGraySceneConfig>,

    /// Group recipient rollout. Omission leaves group delivery disabled.
    #[serde(default)]
    pub group: CliChatA2aGraySceneConfig,

    /// Authenticated staff numbers allowed to replace or clear the gray bot list.
    /// An empty set makes the policy read-only over HTTP.
    #[serde(default)]
    pub operator_staff_nos: BTreeSet<String>,
}

impl CliChatA2aGrayConfig {
    pub fn settings(&self, scene: A2aGrayScene) -> (CliChatA2aGrayMode, &[String]) {
        let config = match scene {
            A2aGrayScene::DirectA2a => self.direct_a2a.as_ref(),
            A2aGrayScene::Group => Some(&self.group),
        };
        match config {
            Some(config) => (config.mode, &config.bot_uuids),
            None => (self.mode, &self.bot_uuids),
        }
    }
}

/// Where the active gray `bot_uuid` allowlist came from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CliChatA2aGrayBotsSource {
    /// Loaded from the shared runtime cache (e.g. Redis-compatible cache).
    Cache,
    /// Fallback to the selected scene’s static TOML configuration.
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
    /// Selected scene’s switch from config (read-only over HTTP).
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
    fn nested_scene_tables_accept_independent_rollout_settings() {
        let cfg = toml::from_str::<CliChatA2aGrayConfig>(r#"
            mode = "disable"
            bot_uuids = ["legacy"]
            operator_staff_nos = ["00123"]
            [direct_a2a]
            mode = "all"
            [group]
            mode = "gray"
            bot_uuids = ["group-only"]
        "#).unwrap();
        assert!(cfg.operator_staff_nos.contains("00123"));
        let (direct_mode, direct_bots) = cfg.settings(A2aGrayScene::DirectA2a);
        assert_eq!(direct_mode, CliChatA2aGrayMode::All);
        assert!(direct_bots.is_empty());
        let (group_mode, group_bots) = cfg.settings(A2aGrayScene::Group);
        assert_eq!(group_mode, CliChatA2aGrayMode::Gray);
        assert_eq!(group_bots, ["group-only"]);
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

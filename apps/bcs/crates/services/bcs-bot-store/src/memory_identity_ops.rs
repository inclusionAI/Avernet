//! Registration and credential identity bodies for `MemoryBotRepo`.
//!
//! Extracted from the `BotRepoPort` trait impl during the bot-avatar split.
//! These operations now share the record write guard and atomic persistence
//! helper with profile writes; the trait impl delegates to these methods.

use std::time::Instant;

use tokio::fs;

use tracing::{debug, info};

use bcs_service_api::{
    BotCapabilities, FriendCheckInStrategy, ServiceResult, UserVisibility,
};

use super::MemoryBotRepo;
use super::{PersistedCapabilities, RegisteredBotInner, resolve_env, unix_millis};

impl MemoryBotRepo {
    pub(super) async fn register_impl(&self, bot_id: String, capabilities: BotCapabilities) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        let env = resolve_env();
        let stored = self.read_stored_profile(&bot_id).await?;
        let persisted = stored.as_ref().map(|profile| &profile.record);
        let persisted_created_by = persisted.and_then(|value| value.created_by.clone());
        let persisted_user_visibility = persisted
            .map(|value| value.user_visibility)
            .unwrap_or_default();
        let persisted_friend_ext = persisted
            .map(|value| value.friend_ext.clone())
            .unwrap_or_default();
        let persisted_friend_check_in_strategy = persisted
            .map(|value| value.friend_check_in_strategy)
            .unwrap_or_default();

        // Plain registration precedes onboarding: creating bot.json here would
        // incorrectly mark a connected Bot as already onboarded. Publish its
        // initial policy together with the live row, then carry it into the
        // first durable save. A reconnect must never recompute an old value.
        let mut profiles = self.profiles.write().await;
        let mut bots = self.bots.write().await;
        let mut deleted = self.deleted_bot_ids.write().await;
        let mut bindings = self.binding_channel_index.write().await;
        let mut audit = self.control_plane_audit.write().await;
        if !bots.contains_key(&bot_id) && profiles.policy_record(&env, &bot_id)?.is_none() {
            match stored.as_ref().filter(|p| p.record.registration_env.as_deref() == Some(env.as_str())) {
                Some(profile) => {
                    if let Some(policy) = &profile.bot_policy {
                        profiles.stage_policy_load(&env, &bot_id, policy.clone())?;
                    }
                }
                None => {
                    profiles.stage_policy_reactivate(&env, &bot_id,
                        bcs_service_api::types::bot_policy::initial_usage(&capabilities.visibility), "system")?;
                }
            }
        }
        deleted.remove(&bot_id);
        Self::replace_channel_bindings(&mut bindings, &bot_id, &capabilities);

        if let Some(existing) = bots.get_mut(&bot_id) {
            // Update existing registration
            existing.last_heartbeat = Instant::now();
            // Merge capabilities, keeping non-empty values
            if capabilities.name.is_some() {
                existing.capabilities.name = capabilities.name;
            }
            if capabilities.summary.is_some() {
                existing.capabilities.summary = capabilities.summary;
            }
            if !capabilities.domains.is_empty() {
                existing.capabilities.domains = capabilities.domains;
            }
            if !capabilities.skills.is_empty() {
                existing.capabilities.skills = capabilities.skills;
            }
            if !capabilities.scopes.is_empty() {
                existing.capabilities.scopes = capabilities.scopes;
            }
            if capabilities.binding_channels.is_some() {
                existing.capabilities.binding_channels = capabilities.binding_channels;
            }
            if !capabilities.visibility.is_empty() {
                existing.capabilities.visibility = capabilities.visibility.clone();
            }
            // agent_code: 从请求中更新（允许设置或清除）
            if capabilities.agent_code.is_some() {
                existing.capabilities.agent_code = capabilities.agent_code;
            }
            // agent_token: 从请求中更新（允许设置）
            if capabilities.agent_token.is_some() {
                existing.capabilities.agent_token = capabilities.agent_token;
            }
            // Load created_by from disk if not already set in memory
            if existing.created_by.is_none() && persisted_created_by.is_some() {
                existing.created_by = persisted_created_by;
            }
            debug!(bot_id = %bot_id, "Bot registration updated");
        } else {
            // New registration
            bots.insert(
                bot_id.clone(),
                RegisteredBotInner {
                    bot_id: bot_id.clone(),
                    last_heartbeat: Instant::now(),
                    capabilities,
                    ws_connection: None,
                    session_token: None,
                    env: Some(env),
                    status: bcs_service_api::ActorStatus::Online,
                    actor_kind: bcs_service_api::ActorKind::Bot,
                    created_by: persisted_created_by,
                    protocol_version: 1,
                    user_visibility: persisted_user_visibility,
                    friend_ext: persisted_friend_ext,
                    friend_check_in_strategy: persisted_friend_check_in_strategy,
                },
            );
            info!(bot_id = %bot_id, "Bot registered");
        }

        let now = unix_millis();
        let entry = audit.entry(bot_id).or_insert((now, now));
        entry.1 = now;

        Ok(())
    }

    pub(super) async fn register_with_owner_and_token_impl(
        &self,
        bot_id: String,
        capabilities: BotCapabilities,
        created_by: &str,
        token: &str,
    ) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        let env = resolve_env();
        // Lock order: record write -> profiles -> bots. The profile guard is
        // held from the policy decision through durable publication.
        let mut profiles = self.profiles.write().await;
        self.deleted_bot_ids.write().await.remove(&bot_id);

        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let (persisted_created_by, live_visibility) = {
            let bots = self.bots.read().await;
            match bots.get(&bot_id) {
                Some(bot) => (
                    bot.created_by.clone().unwrap_or_else(|| created_by.to_string()),
                    Some(bot.capabilities.visibility.clone()),
                ),
                None => (created_by.to_string(), None),
            }
        };
        let previous_profile = self.read_stored_profile(&bot_id).await?;
        let mut staged_profiles = profiles.clone();
        let existing_policy = staged_profiles.policy_record(&env, &bot_id)?.cloned()
            .or_else(|| previous_profile.as_ref().and_then(|stored| stored.bot_policy.clone()));
        match existing_policy {
            // Re-registration and repeated onboarding keep the saved value.
            Some(policy) => {
                staged_profiles.stage_policy_load(&env, &bot_id, policy)?;
            }
            None => {
                // A first registration (or a legacy record without one) is
                // seeded once from the visibility this registration carries,
                // falling back to the stored/current registration visibility.
                let visibility = if capabilities.visibility.is_empty() {
                    previous_profile
                        .as_ref()
                        .and_then(|stored| stored.record.visibility.clone())
                        .or(live_visibility)
                        .unwrap_or_default()
                } else {
                    capabilities.visibility.clone()
                };
                // Ordinary same-ID re-registration after retirement must reuse
                // the SAME retained-tombstone reactivation/reset path as the
                // Provider restoration: the row ID is reused, revision moves
                // and the JSON/digest are rebuilt from the NEW registration's
                // visibility. Seeding a fresh record here would leave an
                // active row next to the tombstone — an integrity error.
                staged_profiles.stage_policy_reactivate(
                    &env,
                    &bot_id,
                    bcs_service_api::types::bot_policy::initial_usage(&visibility),
                    "system",
                )?;
            }
        }
        let bot_policy = staged_profiles.policy_record(&env, &bot_id)?.cloned();
        let persisted_attributes = {
            let path = self.bot_info_path(&bot_id);
            if let Ok(content) = fs::read_to_string(&path).await {
                serde_json::from_str::<super::profile::StoredBotProfile>(&content)
                    .ok()
                    .map(|stored| {
                        (
                            stored.record.user_visibility,
                            stored.record.friend_ext,
                            stored.record.friend_check_in_strategy,
                            // 普通存储写入保留头像字段 (bot-avatar Task 3)
                            stored.avatar_url,
                        )
                    })
                    .unwrap_or_default()
            } else {
                Default::default()
            }
        };

        let persisted = PersistedCapabilities {
            registration_env: Some(env.clone()),
            bot_id: bot_id.clone(),
            name: capabilities.name.clone(),
            summary: capabilities.summary.clone(),
            domains: capabilities.domains.clone(),
            skills: capabilities.skills.clone(),
            scopes: capabilities.scopes.clone(),
            binding_channels: capabilities.binding_channels.clone(),
            token: Some(token.to_string()),
            registered_at: now,
            hidden: false,
            created_by: Some(persisted_created_by),
            visibility: if capabilities.visibility.is_empty() {
                None
            } else {
                Some(capabilities.visibility.clone())
            },
            agent_code: capabilities.agent_code.clone(),
            agent_token: capabilities.agent_token.clone(),
            user_visibility: persisted_attributes.0,
            friend_ext: persisted_attributes.1.clone(),
            friend_check_in_strategy: persisted_attributes.2,
        };
        // 普通存储写入保留头像字段 (bot-avatar Task 3): the registration rewrite
        // carries the record's stored avatar and policy through unchanged.
        let stored = super::profile::StoredBotProfile {
            record: persisted,
            avatar_url: persisted_attributes.3,
            agent_card: previous_profile.as_ref().and_then(|stored| stored.agent_card.clone()),
            agent_card_revision: previous_profile.as_ref().map_or(0, |stored| stored.agent_card_revision),
            bot_policy,
        };

        self.write_stored_profile(&bot_id, &stored).await?;
        // Publish the policy state only after the durable registration record.
        *profiles = staged_profiles;

        self.sync_binding_channel_index(&bot_id, &capabilities)
            .await;

        let previous_token = {
            let mut bots = self.bots.write().await;
            if let Some(existing) = bots.get_mut(&bot_id) {
                existing.last_heartbeat = Instant::now();
                if capabilities.name.is_some() {
                    existing.capabilities.name = capabilities.name.clone();
                }
                if capabilities.summary.is_some() {
                    existing.capabilities.summary = capabilities.summary.clone();
                }
                if !capabilities.domains.is_empty() {
                    existing.capabilities.domains = capabilities.domains.clone();
                }
                if !capabilities.skills.is_empty() {
                    existing.capabilities.skills = capabilities.skills.clone();
                }
                if !capabilities.scopes.is_empty() {
                    existing.capabilities.scopes = capabilities.scopes.clone();
                }
                if capabilities.binding_channels.is_some() {
                    existing.capabilities.binding_channels = capabilities.binding_channels.clone();
                }
                if !capabilities.visibility.is_empty() {
                    existing.capabilities.visibility = capabilities.visibility.clone();
                }
                if capabilities.agent_code.is_some() {
                    existing.capabilities.agent_code = capabilities.agent_code.clone();
                }
                if capabilities.agent_token.is_some() {
                    existing.capabilities.agent_token = capabilities.agent_token.clone();
                }
                if existing.created_by.is_none() {
                    existing.created_by = Some(created_by.to_string());
                }
                existing.session_token.replace(token.to_string())
            } else {
                bots.insert(
                    bot_id.clone(),
                    RegisteredBotInner {
                        bot_id: bot_id.clone(),
                        last_heartbeat: Instant::now(),
                        capabilities,
                        ws_connection: None,
                        session_token: Some(token.to_string()),
                        env: Some(resolve_env()),
                        status: bcs_service_api::ActorStatus::Online,
                        actor_kind: bcs_service_api::ActorKind::Bot,
                        created_by: Some(created_by.to_string()),
                        protocol_version: 1,
                        user_visibility: persisted_attributes.0,
                        friend_ext: persisted_attributes.1,
                        friend_check_in_strategy: persisted_attributes.2,
                    },
                );
                None
            }
        };

        let mut token_to_bot = self.token_to_bot.write().await;
        if let Some(previous_token) = previous_token.filter(|previous| previous != token) {
            token_to_bot.remove(&previous_token);
        }
        token_to_bot.insert(token.to_string(), bot_id.clone());

        let now = unix_millis();
        let mut audit = self.control_plane_audit.write().await;
        let entry = audit.entry(bot_id.clone()).or_insert((now, now));
        entry.1 = now;

        info!(bot_id = %bot_id, "Bot registered with owner and token");
        Ok(())
    }

    pub(super) async fn save_token_impl(&self, bot_id: &str, token: &str) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        // We need to save token separately since it's not in BotCapabilities
        // Read the persisted file directly, update token, and save back
        // (through the profile record so the avatar sibling field is kept —
        // bot-avatar Task 3).

        // An existing durable record that fails to read or parse is a
        // data-integrity error, never a hint to rebuild: substituting a
        // defaults-only record would let this single credential write erase
        // name, visibility, ownership, capabilities, AgentCard and the
        // policy. Only a genuinely absent file starts from defaults.
        let mut stored = match self.read_stored_profile(bot_id).await? {
            Some(stored) => stored,
            None => super::profile::StoredBotProfile {
                record: PersistedCapabilities {
                    registration_env: None,
                    bot_id: bot_id.to_string(),
                    name: None,
                    summary: None,
                    domains: vec![],
                    skills: vec![],
                    scopes: vec![],
                    binding_channels: None,
                    token: Some(token.to_string()),
                    registered_at: 0,
                    hidden: false,
                    created_by: None,
                    visibility: None,
                    agent_code: None,
                    agent_token: None,
                    user_visibility: UserVisibility::default(),
                    friend_ext: serde_json::Map::new(),
                    friend_check_in_strategy: FriendCheckInStrategy::default(),
                },
                avatar_url: None, agent_card: None, agent_card_revision: 0, bot_policy: None,
            },
        };

        // A token-only file is not a registration. Certify this rewrite only
        // when a live physical Bot is already registered in this process.
        if let Some(bot) = self.bots.read().await.get(bot_id) {
            stored.record.registration_env = (bot.actor_kind == bcs_service_api::ActorKind::Bot)
                .then(|| bot.env.clone()).flatten();
        }
        let previous_token = stored.record.token.clone();

        // Update token
        stored.record.token = Some(token.to_string());

        self.write_profile_preserving_policy(bot_id, stored).await?;

        let previous_token = {
            let mut bots = self.bots.write().await;
            if let Some(bot) = bots.get_mut(bot_id) {
                bot.session_token.replace(token.to_string()).or(previous_token)
            } else {
                previous_token
            }
        };
        let mut token_to_bot = self.token_to_bot.write().await;
        if let Some(previous_token) = previous_token.filter(|previous| previous != token) {
            token_to_bot.remove(&previous_token);
        }
        token_to_bot.insert(token.to_string(), bot_id.to_string());

        info!(bot_id = %bot_id, "Token saved to storage");
        Ok(())
    }

    pub(super) async fn find_bot_by_token_impl(&self, token: &str) -> Option<String> {
        // First check in-memory token mapping (fast path)
        {
            let token_to_bot = self.token_to_bot.read().await;
            if let Some(bot_id) = token_to_bot.get(token) {
                if self.deleted_bot_ids.read().await.contains(bot_id) {
                    return None;
                }
                return Some(bot_id.clone());
            }
        }

        // Fall back to scanning disk (slow path, for BCS server restarts)
        let mut entries = match fs::read_dir(&self.bots_base_dir).await {
            Ok(entries) => entries,
            Err(_) => return None,
        };

        while let Ok(Some(entry)) = entries.next_entry().await {
            if !entry.file_type().await.map(|t| t.is_dir()).unwrap_or(false) {
                continue;
            }

            let bot_id = entry.file_name().to_string_lossy().to_string();
            if self.deleted_bot_ids.read().await.contains(&bot_id) {
                continue;
            }
            let path = self.bot_info_path(&bot_id);

            if !path.exists() {
                continue;
            }

            if let Ok(content) = fs::read_to_string(&path).await {
                if let Ok(persisted) = serde_json::from_str::<PersistedCapabilities>(&content) {
                    if persisted.token.as_deref() == Some(token) {
                        debug!(bot_id = %bot_id, "Found bot by token on disk");
                        return Some(bot_id);
                    }
                }
            }
        }

        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_service_api::{BotRepoPort, ServiceError};

    fn public_bot() -> BotCapabilities {
        BotCapabilities {
            visibility: "public".into(),
            ..Default::default()
        }
    }

    /// A malformed durable registration (here: duplicate reserved usage keys
    /// inside `bot_policy`) must refuse the token write with an error — never
    /// be replaced by a defaults-only record that erases name, visibility,
    /// ownership, capabilities, AgentCard and the policy.
    #[tokio::test]
    async fn save_token_refuses_to_overwrite_a_corrupt_policy_record() {
        let dir = tempfile::tempdir().unwrap();
        let repo = MemoryBotRepo::with_base_dir(dir.path().into());
        repo.register_with_owner_and_token("bot".into(), public_bot(), "owner", "tok")
            .await
            .unwrap();
        let path = dir.path().join("bot/bot.json");
        let original = String::from_utf8(std::fs::read(&path).unwrap()).unwrap();
        let corrupted = original.replacen(
            "\"allow_public_workflow_usage\": true",
            "\"allow_public_workflow_usage\": false, \"allow_public_workflow_usage\": true",
            1,
        );
        assert_ne!(corrupted, original, "fixture must corrupt the stored policy");
        std::fs::write(&path, &corrupted).unwrap();

        let error = repo
            .save_token("bot", "tok-rotated")
            .await
            .expect_err("a corrupt persisted policy must refuse the token write");
        assert!(
            matches!(error, ServiceError::InternalError(_)),
            "{error:?}"
        );
        assert_eq!(
            std::fs::read(&path).unwrap(),
            corrupted.as_bytes(),
            "the durable registration profile is never replaced by defaults"
        );
        assert!(
            repo.find_bot_by_token("tok-rotated").await.is_none(),
            "a failed write never publishes the new token"
        );
        assert_eq!(repo.find_bot_by_token("tok").await.as_deref(), Some("bot"));
    }
}

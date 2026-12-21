//! `BotRepoPort` implementation for `MemoryBotRepo`.
//!
//! Moved verbatim from `memory.rs` during the crate split.

use std::collections::HashSet;
use std::time::Instant;

use async_trait::async_trait;
use tokio::fs;
use tracing::{debug, info, warn};

use bcs_config::resolve_env_str as resolve_env;
use bcs_service_api::port::repo::BotRepoPort;
use bcs_service_api::{
    BotCapabilities, ConnectStreamError, FriendCheckInStrategy, RegisteredBot, ServiceError,
    ServiceResult, UserVisibility,
};

use super::MemoryBotRepo;
use crate::memory_authority::{MemoryAuthorityEdgeKind, MemoryAuthorityEdgeStatus};
use super::{PersistedCapabilities, RegisteredBotInner, is_legacy_namespace, unix_millis};

#[async_trait]
impl BotRepoPort for MemoryBotRepo {
    async fn persist_provider_affiliation(
        &self,
        record: &bcs_service_api::bot_provider::BotProviderRecord,
    ) -> ServiceResult<()> {
        self.save_affiliation_marker(record).await
    }

    async fn local_provider_affiliation(&self, id: &str) -> ServiceResult<bool> {
        match fs::metadata(self.bot_info_path(id).with_file_name("provider-identity.json")).await {
            Ok(_) => Ok(true),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
            Err(error) => Err(error.into()),
        }
    }
    async fn try_load_token(&self, bot_id: &str) -> ServiceResult<Option<String>> {
        self.load_registration_token(bot_id).await
    }

    async fn create_registration_if_absent(
        &self, bot_id: String, capabilities: BotCapabilities, created_by: &str, token: &str,
    ) -> ServiceResult<bool> {
        self.create_registration_once(bot_id, capabilities, created_by, token, None).await
    }

    async fn create_registration_if_absent_with_ownership(
        &self,
        bot_id: String,
        capabilities: BotCapabilities,
        created_by: &str,
        token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<bool> {
        self.create_registration_with_ownership(
            bot_id, capabilities, created_by, token, &initialization,
        )
        .await
    }

    async fn initialize_ownership(
        &self,
        bot_id: &str,
        owner_user_id: &str,
        mutation: bcs_service_api::types::bot_authority::AuthorityMutation,
    ) -> ServiceResult<bcs_service_api::types::bot_authority::BotOwnershipView> {
        self.initialize_owned_bot_memory(bot_id, owner_user_id, &mutation, &[])
            .await
    }

    async fn initialize_provider_authority(
        &self, bot_id: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<bcs_service_api::types::bot_authority::BotOwnershipView> {
        crate::ownership_managers::validate_provider_initialization(&initialization)?;
        self.initialize_owned_bot_memory(bot_id, &initialization.owner_user_id,
            &initialization.mutation, &initialization.initial_manager_user_ids).await
    }


    async fn ownership_governance_state(
        &self,
        bot_id: &str,
    ) -> ServiceResult<
        Option<bcs_service_api::types::bot_authority::BotOwnershipGovernance>,
    > {
        self.read_ownership_governance_memory(bot_id).await
    }

    async fn retire_with_authority(
        &self,
        bot_id: &str,
        mutation: bcs_service_api::types::bot_authority::AuthorityMutation,
    ) -> ServiceResult<bool> {
        self.retire_core_state(bot_id, &mutation)
            .await
    }

    async fn register(&self, bot_id: String, capabilities: BotCapabilities) -> ServiceResult<()> {
        self.register_impl(bot_id, capabilities).await
    }

    async fn update_capabilities(
        &self,
        bot_id: &str,
        capabilities: BotCapabilities,
    ) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        self.deleted_bot_ids.write().await.remove(bot_id);
        self.sync_binding_channel_index(bot_id, &capabilities)
            .await;
        // Persist to disk verbatim (no empty-array skip), matching the
        // wholesale replacement semantics of the core update path.
        self.save_capabilities_to_disk(bot_id, &capabilities).await?;
        let mut bots = self.bots.write().await;
        if let Some(existing) = bots.get_mut(bot_id) {
            existing.last_heartbeat = Instant::now();
            existing.capabilities = capabilities;
            let mut audit = self.control_plane_audit.write().await;
            let now = unix_millis();
            let entry = audit.entry(bot_id.to_string()).or_insert((now, now));
            entry.1 = now;
            Ok(())
        } else {
            Err(ServiceError::BotNotFound(bot_id.to_string()))
        }
    }

    async fn register_with_owner_and_token(
        &self,
        bot_id: String,
        capabilities: BotCapabilities,
        created_by: &str,
        token: &str,
    ) -> ServiceResult<()> {
        self.register_with_owner_and_token_impl(bot_id, capabilities, created_by, token).await
    }

    async fn update_status(&self, bot_id: &str) -> bool {
        let mut bots = self.bots.write().await;

        if let Some(bot) = bots.get_mut(bot_id) {
            bot.last_heartbeat = Instant::now();
            debug!(bot_id = %bot_id, "Bot heartbeat renewed");
            true
        } else {
            debug!(bot_id = %bot_id, "Bot not found for status update");
            false
        }
    }

    async fn try_get_for_delivery(&self, id: &str) -> ServiceResult<Option<RegisteredBot>> {
        self.registered_bot_for_routing(id).await
    }

    async fn registered_bot_ids(&self, ids: &[String]) -> ServiceResult<HashSet<String>> {
        self.registered_ids_for_routing(ids).await
    }

    async fn get(&self, bot_id: &str) -> Option<RegisteredBot> {
        let bots = self.bots.read().await;
        bots.get(bot_id)
            .filter(|b| !b.is_expired())
            .map(|b| b.to_registered_bot())
    }

    /// The tombstone-resolution surface of the retirement
    /// retry (spec §7.1: the retained tombstone re-derives
    /// the identity). The memory tombstone keeps only the
    /// ID, so the resolvable record is the placeholder
    /// identity — callers only test existence, never read
    /// capabilities from it.
    async fn get_including_deleted(&self, bot_id: &str) -> Option<RegisteredBot> {
        if self.deleted_bot_ids.read().await.contains(bot_id) {
            return Some(RegisteredBot {
                bot_uuid: bot_id.to_string(),
                capabilities: BotCapabilities::default(),
                env: None,
                created_by: None,
                actor_kind: bcs_service_api::ActorKind::Bot,
                status: bcs_service_api::ActorStatus::Online,
            });
        }
        let bots = self.bots.read().await;
        bots.get(bot_id)
            .filter(|b| !b.is_expired())
            .map(|b| b.to_registered_bot())
    }

    async fn get_agent_credentials(
        &self,
        bot_id: &str,
    ) -> Option<bcs_service_api::AgentCredentials> {
        let bots = self.bots.read().await;
        bots.get(bot_id)
            .filter(|b| !b.is_expired())
            .map(|b| bcs_service_api::AgentCredentials {
                agent_code: b.capabilities.agent_code.clone(),
                agent_token: b.capabilities.agent_token.clone(),
            })
    }

    async fn add_bot_info(&self, bot_id: &str, key: &str, value: String) {
        let bots = self.bots.read().await;
        if !bots.contains_key(bot_id) {
            return;
        }
        drop(bots);

        if key == "agent_token" {
            let mut bots = self.bots.write().await;
            if let Some(bot) = bots.get_mut(bot_id) {
                bot.capabilities.agent_token = Some(value);
            }
            return;
        }

        if key == "client_kind" {
            self.bot_info_overrides
                .write()
                .await
                .insert((bot_id.to_string(), key.to_string()), value);
        }
    }

    async fn get_bot_info(&self, bot_id: &str, key: &str) -> Option<String> {
        if key == "agent_token" {
            let bots = self.bots.read().await;
            return bots
                .get(bot_id)
                .and_then(|bot| bot.capabilities.agent_token.clone());
        }

        self.bot_info_overrides
            .read()
            .await
            .get(&(bot_id.to_string(), key.to_string()))
            .cloned()
    }

    async fn set_bot_info(&self, bot_id: &str, key: &str, value: Option<String>) {
        if let Some(value) = value {
            self.add_bot_info(bot_id, key, value).await;
            return;
        }
        if key == "client_kind" {
            self.bot_info_overrides
                .write()
                .await
                .remove(&(bot_id.to_string(), key.to_string()));
        }
    }

    async fn list_active(&self) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        bots.values()
            .filter(|b| !b.is_expired())
            .map(|b| b.to_registered_bot())
            .collect()
    }

    async fn list_all_bots(&self) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        bots.values().map(|b| b.to_registered_bot()).collect()
    }

    async fn list_bots_by_name_and_cooperatable_with(
        &self,
        name: &str,
        bot_uuid: &str,
        cooperatable_only: bool,
        offset: usize,
        limit: usize,
    ) -> ServiceResult<(Vec<(RegisteredBot, bool)>, usize)> {
        let name_lower = name.to_lowercase();
        let candidates: Vec<RegisteredBot> = self
            .bots
            .read()
            .await
            .values()
            .map(|b| b.to_registered_bot())
            .filter(|b| b.bot_uuid != bot_uuid)
            .filter(|b| b.actor_kind != bcs_service_api::ActorKind::Human)
            .filter(|b| {
                name.is_empty()
                    || b.capabilities
                        .name
                        .as_ref()
                        .is_some_and(|n| n.to_lowercase().contains(&name_lower))
            })
            .collect();
        let candidate_ids: Vec<String> = candidates
            .iter()
            .map(|bot| bot.bot_uuid.clone())
            .collect();
        let friend_uuids = self
            .edge_grants()
            .find_friend_peers(bot_uuid, &resolve_env(), &candidate_ids)
            .await?;

        let filtered: Vec<(RegisteredBot, bool)> = candidates
            .into_iter()
            .filter_map(|bot| {
                let is_friend = friend_uuids.contains(&bot.bot_uuid);
                let visibility = bot.capabilities.visibility.as_str();
                if cooperatable_only {
                    (visibility == "public" || is_friend).then_some((bot, is_friend))
                } else {
                    matches!(visibility, "public" | "protected").then_some((bot, is_friend))
                }
            })
            .collect();
        let total = filtered.len();
        let page = filtered.into_iter().skip(offset).take(limit).collect();
        Ok((page, total))
    }

    async fn list_bots_by_creator(&self, created_by: &str) -> Vec<RegisteredBot> {
        let current_env = resolve_env();
        let bots = self.bots.read().await;
        bots.values()
            .filter(|b| !b.is_expired())
            .filter(|b| {
                b.created_by.as_deref() == Some(created_by)
                    && b.env.as_deref() == Some(current_env.as_str())
            })
            .map(|b| b.to_registered_bot())
            .collect()
    }

    // The mine sweep's store-side prefilter: the plain
    // creator listing's live/env/byte-exact contract plus
    // physical-Bot and `ownership_version = 0` (the authority
    // facet owns the version map; absent means 0). Sorted and
    // capped so repeated sweeps progress deterministically.
    async fn list_uninitialized_bots_by_creator(
        &self,
        created_by: &str,
        limit: usize,
    ) -> ServiceResult<Vec<RegisteredBot>> {
        let current_env = resolve_env();
        let owner_actor = format!("human_{created_by}");
        // Match registration/retirement: authority before bots. Never wait for
        // authority while pinning bots against an initializer's write lock.
        let authority = self.authority.read().await;
        let bots = self.bots.read().await;
        let mut candidates: Vec<RegisteredBot> = bots
            .values()
            .filter(|b| !b.is_expired())
            .filter(|b| {
                b.created_by.as_deref() == Some(created_by)
                    && b.env.as_deref() == Some(current_env.as_str())
                    && b.actor_kind == bcs_service_api::ActorKind::Bot
            })
            .filter(|b| {
                authority
                    .ownership_versions
                    .get(&(current_env.clone(), b.bot_id.clone()))
                    .copied()
                    .unwrap_or(0)
                    == 0
            })
            .filter(|b| {
                // classify() conflict prefilter: a DISAGREEING
                // approved owner edge would block the bounded window
                // forever — the single agreeing edge still passes.
                !authority.edges.iter().any(|(key, (status, _))| {
                    key.0 == current_env
                        && key.1 == b.bot_id
                        && key.3 == MemoryAuthorityEdgeKind::Owner
                        && *status == MemoryAuthorityEdgeStatus::Approved
                        && key.2 != owner_actor
                })
            })
            .map(|b| b.to_registered_bot())
            .collect();
        candidates.sort_by(|left, right| left.bot_uuid.cmp(&right.bot_uuid));
        candidates.truncate(limit);
        Ok(candidates)
    }

    async fn get_by_ids(&self, bot_ids: &[String]) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        let mut seen = HashSet::new();
        bot_ids
            .iter()
            .filter(|id| seen.insert(id.as_str()))
            .filter_map(|id| bots.get(id.as_str()))
            .filter(|b| !b.is_expired())
            .map(|b| b.to_registered_bot())
            .collect()
    }

    async fn discover(&self, query: &str) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        let query_lower = query.to_lowercase();

        bots.values()
            .filter(|b| !b.is_expired())
            .filter(|b| {
                // Check name
                b.capabilities.name.as_ref()
                    .map(|n| n.to_lowercase().contains(&query_lower))
                    .unwrap_or(false)
                // Check summary
                || b.capabilities.summary.as_ref()
                    .map(|s| s.to_lowercase().contains(&query_lower))
                    .unwrap_or(false)
                // Check domains
                || b.capabilities.domains.iter()
                    .any(|d| d.to_lowercase().contains(&query_lower))
                // Check skills
                || b.capabilities.skills.iter()
                    .any(|s| s.name.to_lowercase().contains(&query_lower))
                // Check scopes
                || b.capabilities.scopes.iter()
                    .any(|s| s.to_lowercase().contains(&query_lower))
                // Check bot_id
                || b.bot_id.to_lowercase().contains(&query_lower)
            })
            .map(|b| b.to_registered_bot())
            .collect()
    }

    async fn find_by_skills(&self, skills: &[&str]) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        bots.values()
            .filter(|b| !b.is_expired())
            .filter(|b| skills.iter().all(|s| b.has_skill(s)))
            .map(|b| b.to_registered_bot())
            .collect()
    }

    async fn find_by_domains(&self, domains: &[&str]) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        bots.values()
            .filter(|b| !b.is_expired())
            .filter(|b| domains.iter().all(|d| b.has_domain(d)))
            .map(|b| b.to_registered_bot())
            .collect()
    }

    async fn find_by_scopes(&self, scopes: &[&str]) -> Vec<RegisteredBot> {
        let bots = self.bots.read().await;
        bots.values()
            .filter(|b| !b.is_expired())
            .filter(|b| scopes.iter().all(|s| b.has_scope(s)))
            .map(|b| b.to_registered_bot())
            .collect()
    }

    async fn unregister(&self, bot_id: &str) -> bool {
        self.soft_delete(bot_id).await
    }

    async fn soft_delete(&self, bot_id: &str) -> bool {
        let _write_guard = self.record_write_lock.lock().await;
        // Lock order (T5): record gate -> profiles -> bots -> deleted.
        let mut profiles = self.profiles.write().await;
        let mut bots = self.bots.write().await;
        let mut tokens = self.token_to_bot.write().await;
        let mut deleted = self.deleted_bot_ids.write().await;
        let mut bindings = self.binding_channel_index.write().await;
        // Stage the inert policy marker (same row ID, status deleted, empty
        // object) and publish it only after the durable revocation succeeds.
        let mut staged_profiles = profiles.clone();
        if let Err(error) = staged_profiles.stage_policy_retire(&resolve_env(), bot_id) {
            warn!(bot_id, %error, "Bot retirement could not invalidate the in-memory policy");
            return false;
        }
        if let Err(error) = self.revoke_disk_registration(bot_id).await {
            warn!(bot_id, %error, "Bot retirement could not revoke persisted registration");
            return false;
        }
        // No await after durable revocation: publish all local indexes together.
        *profiles = staged_profiles;
        deleted.insert(bot_id.to_string());
        let memory_removed = bots.remove(bot_id).is_some();
        tokens.retain(|_, value| value != bot_id);
        bindings.retain(|_, value| value != bot_id);
        memory_removed || self.bot_info_path(bot_id).exists()
    }

    async fn cleanup_expired(&self) {
        let mut bots = self.bots.write().await;
        let before = bots.len();
        bots.retain(|_, b| !b.is_expired());
        let removed = before - bots.len();
        if removed > 0 {
            warn!(request_id = %bcs_observability::CurrentRequestId, removed, "Removed expired bot registrations");
        }
    }

    async fn load_from_storage(&self, bot_id: &str) -> Option<BotCapabilities> {
        if self.deleted_bot_ids.read().await.contains(bot_id) {
            return None;
        }
        self.load_capabilities_from_disk(bot_id).await
    }

    async fn save_to_storage(&self, bot_id: &str, caps: &BotCapabilities) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        // Update binding channel index
        self.sync_binding_channel_index(bot_id, caps).await;

        // Persist to disk
        self.save_capabilities_to_disk(bot_id, caps).await?;
        // Update in-memory cache so that subsequent get() calls reflect the final
        // merged capabilities produced by the application layer.
        {
            let mut bots = self.bots.write().await;
            if let Some(existing) = bots.get_mut(bot_id) {
                existing.capabilities.name = caps.name.clone();
                existing.capabilities.summary = caps.summary.clone();
                existing.capabilities.domains = caps.domains.clone();
                existing.capabilities.skills = caps.skills.clone();
                existing.capabilities.scopes = caps.scopes.clone();
                existing.capabilities.binding_channels = caps.binding_channels.clone();
                if !caps.visibility.is_empty() {
                    existing.capabilities.visibility = caps.visibility.clone();
                }
                // agent_code: 从请求中更新（允许设置或清除）
                if caps.agent_code.is_some() {
                    existing.capabilities.agent_code = caps.agent_code.clone();
                }
                // agent_token: 从请求中更新（允许设置）
                if caps.agent_token.is_some() {
                    existing.capabilities.agent_token = caps.agent_token.clone();
                }
            }
        }
        Ok(())
    }

    async fn update_profile_existing(
        &self,
        bot_id: &str,
        update: bcs_service_api::types::bot_profile::ExistingProfileUpdate,
    ) -> ServiceResult<bcs_service_api::types::bot_profile::ProfileWrite> {
        self.update_profile_existing_impl(bot_id, update).await
    }

    async fn update_avatar_existing(
        &self,
        bot_id: &str,
        avatar: bcs_service_api::types::bot_profile::AvatarChange,
    ) -> ServiceResult<bcs_service_api::types::bot_profile::ProfileWrite> {
        self.update_avatar_existing_impl(bot_id, avatar).await
    }

    async fn read_avatar_batch(
        &self,
        bot_ids: &[String],
    ) -> ServiceResult<bcs_service_api::types::bot_profile::BotAvatarMap> {
        self.read_avatar_batch_impl(bot_ids).await
    }

    async fn update_visibility(&self, bot_id: &str, visibility: &str) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        let visibility_value = if visibility.is_empty() {
            "private"
        } else {
            visibility
        };

        // Update in-memory
        {
            let mut bots = self.bots.write().await;
            if let Some(existing) = bots.get_mut(bot_id) {
                existing.capabilities.visibility = visibility_value.to_string();
            }
        }

        // Update on disk (only the visibility field; the stored avatar
        // sibling field is preserved through the profile record).
        let path = self.bot_info_path(bot_id);
        if path.exists() {
            if let Ok(content) = fs::read_to_string(&path).await {
                if let Ok(mut stored) =
                    serde_json::from_str::<super::profile::StoredBotProfile>(&content)
                {
                    stored.record.visibility = Some(visibility_value.to_string());
                    self.write_stored_profile(bot_id, &stored).await?;
                    info!(bot_id = %bot_id, visibility = %visibility_value, "Updated visibility on disk");
                }
            }
        }

        Ok(())
    }

    /// DEPRECATED (Rev-4 / Human Actor V1): Noop + WARN. Replaced by
    /// [`update_actor_status`](Self::update_actor_status). (Task H.1)
    #[allow(deprecated)]
    async fn set_hidden(&self, bot_id: &str, hidden: bool) -> ServiceResult<()> {
        warn!(
            request_id = %bcs_observability::CurrentRequestId,
            bot_id = %bot_id,
            hidden = %hidden,
            "set_hidden is DEPRECATED and is now a Noop; use update_actor_status(bot_id, ActorStatus::Hidden) instead (Task H.1)"
        );
        Ok(())
    }

    /// Update the actor-level lifecycle status (`Online` / `Hidden`) — Task P.2.
    ///
    /// In-memory implementation: only updates the in-process registry entry.
    /// File-based persistence is intentionally not extended for `status` in
    /// the local registry (MemoryBotRepo is a dev-only fallback; production runs
    /// PersistentBotRepo which persists to MySQL).
    async fn update_actor_status(
        &self,
        bot_id: &str,
        status: bcs_service_api::ActorStatus,
    ) -> ServiceResult<()> {
        let mut bots = self.bots.write().await;
        if let Some(bot) = bots.get_mut(bot_id) {
            bot.status = status;
            info!(bot_id = %bot_id, status = ?status, "update_actor_status (in-memory): updated");
        } else {
            debug!(bot_id = %bot_id, "update_actor_status (in-memory): bot not loaded, no-op");
        }
        Ok(())
    }

    /// Ensure a Human Actor entry exists for the given staff_no — Task O.3.
    ///
    /// In-memory implementation: idempotent insert into the in-process registry.
    /// `name` is preserved on subsequent calls (Requirement 3.1#4).
    async fn ensure_human_actor(
        &self,
        staff_no: &str,
        nick_name: &str,
    ) -> ServiceResult<bcs_service_api::EnsureHumanResult> {
        let bot_uuid = format!("human_{}", staff_no);

        let default_summary = "写点什么介绍自己";

        let mut bots = self.bots.write().await;
        if let Some(existing) = bots.get_mut(&bot_uuid) {
            // Backfill summary if it is missing or empty.
            let needs_summary = existing
                .capabilities
                .summary
                .as_deref()
                .map_or(true, |s| s.is_empty());
            if needs_summary {
                existing.capabilities.summary = Some(default_summary.to_string());
                debug!(
                    bot_uuid = %bot_uuid,
                    "ensure_human_actor (in-memory): backfilled empty summary"
                );
            } else {
                debug!(
                    bot_uuid = %bot_uuid,
                    "ensure_human_actor (in-memory): already exists, preserving existing fields"
                );
            }
            return Ok(bcs_service_api::EnsureHumanResult { created: false });
        }

        let session_token = uuid::Uuid::new_v4().to_string();
        let caps = BotCapabilities {
            name: Some(nick_name.to_string()),
            summary: Some(default_summary.to_string()),
            visibility: "protected".to_string(),
            ..Default::default()
        };

        bots.insert(
            bot_uuid.clone(),
            RegisteredBotInner {
                bot_id: bot_uuid.clone(),
                last_heartbeat: Instant::now(),
                capabilities: caps,
                ws_connection: None,
                session_token: Some(session_token),
                env: Some(resolve_env()),
                status: bcs_service_api::ActorStatus::Online,
                actor_kind: bcs_service_api::ActorKind::Human,
                created_by: Some(staff_no.to_string()),
                protocol_version: 1,
                user_visibility: UserVisibility::default(),
                friend_ext: serde_json::Map::new(),
                friend_check_in_strategy: FriendCheckInStrategy::default(),
            },
        );

        let now = unix_millis();
        self.control_plane_audit
            .write()
            .await
            .insert(bot_uuid.clone(), (now, now));

        info!(
            bot_uuid = %bot_uuid,
            staff_no = %staff_no,
            nick_name = %nick_name,
            "ensure_human_actor (in-memory): row inserted"
        );
        Ok(bcs_service_api::EnsureHumanResult { created: true })
    }

    /// In-memory mirror of the SQL `update_human_name` semantics: touch
    /// only the `name` of the `human_<staff_no>` row; an absent row is a
    /// contract no-op (no error), matching the persistent store.
    async fn update_human_name(&self, staff_no: &str, new_name: &str) -> ServiceResult<()> {
        let bot_uuid = format!("human_{}", staff_no);
        let mut bots = self.bots.write().await;
        if let Some(existing) = bots.get_mut(&bot_uuid) {
            existing.capabilities.name = Some(new_name.to_string());
            info!(
                bot_uuid = %bot_uuid,
                staff_no = %staff_no,
                "update_human_name (in-memory): human actor name updated"
            );
        }
        Ok(())
    }

    async fn list_legacy_bots_for_owner(
        &self,
        staff_no: &str,
        env: &str,
    ) -> ServiceResult<Vec<RegisteredBot>> {
        let bots = self.bots.read().await;
        let results: Vec<RegisteredBot> = bots
            .values()
            .filter(|b| {
                // Must be a Bot (not Human) and match env
                if b.actor_kind != bcs_service_api::ActorKind::Bot {
                    return false;
                }
                if b.env.as_deref() != Some(env) {
                    return false;
                }
                // Rule (a): created_by matches
                if b.created_by.as_deref() == Some(staff_no) {
                    return true;
                }
                // Rule (b): created_by is None and namespace is whitelisted
                if b.created_by.is_none() && is_legacy_namespace(&b.bot_id, staff_no) {
                    return true;
                }
                false
            })
            .map(|b| {
                // 清除敏感字段，防止通过常规接口泄露
                let mut capabilities = b.capabilities.clone();
                capabilities.agent_code = None;
                capabilities.agent_token = None;
                RegisteredBot {
                    bot_uuid: b.bot_id.clone(),
                    capabilities,
                    env: b.env.clone(),
                    created_by: b.created_by.clone(),
                    actor_kind: b.actor_kind.clone(),
                    status: b.status.clone(),
                }
            })
            .collect();

        Ok(results)
    }

    async fn has_been_onboarded(&self, bot_id: &str) -> bool {
        if self.deleted_bot_ids.read().await.contains(bot_id) {
            return false;
        }
        self.bot_info_path(bot_id).exists()
    }

    async fn save_created_by(
        &self,
        bot_id: &str,
        created_by: &str,
        overwrite: bool,
    ) -> ServiceResult<()> {
        let _write_guard = self.record_write_lock.lock().await;
        // Update in-memory (respects overwrite flag; early return if not overwriting and already claimed)
        let already_claimed = {
            let mut bots = self.bots.write().await;
            if let Some(bot) = bots.get_mut(bot_id) {
                if overwrite || bot.created_by.is_none() {
                    bot.created_by = Some(created_by.to_string());
                    false
                } else {
                    true
                }
            } else {
                false
            }
        };

        if already_claimed {
            return Ok(());
        }

        // Update on disk (respects overwrite flag; the stored avatar sibling
        // field is preserved through the profile record)
        let path = self.bot_info_path(bot_id);
        if path.exists() {
            if let Ok(content) = fs::read_to_string(&path).await {
                if let Ok(mut stored) =
                    serde_json::from_str::<super::profile::StoredBotProfile>(&content)
                {
                    if overwrite || stored.record.created_by.is_none() {
                        stored.record.created_by = Some(created_by.to_string());
                        self.write_stored_profile(bot_id, &stored).await?;
                        info!(bot_id = %bot_id, created_by = %created_by, overwrite = overwrite, "Updated created_by on disk");
                    }
                }
            }
        }

        Ok(())
    }

    async fn save_token(&self, bot_id: &str, token: &str) -> ServiceResult<()> {
        self.save_token_impl(bot_id, token).await
    }

    async fn load_token(&self, bot_id: &str) -> Option<String> {
        if self.deleted_bot_ids.read().await.contains(bot_id) {
            return None;
        }
        {
            let bots = self.bots.read().await;
            if let Some(token) = bots.get(bot_id).and_then(|bot| bot.session_token.clone()) {
                return Some(token);
            }
        }

        let path = self.bot_info_path(bot_id);
        if !path.exists() {
            return None;
        }

        match fs::read_to_string(&path).await {
            Ok(content) => match serde_json::from_str::<PersistedCapabilities>(&content) {
                Ok(persisted) => persisted.token,
                Err(e) => {
                    warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, error = %e, "Failed to parse capabilities file for token");
                    None
                }
            },
            Err(e) => {
                debug!(bot_id = %bot_id, error = %e, "Failed to read capabilities file for token");
                None
            }
        }
    }

    async fn find_bot_by_token(&self, token: &str) -> Option<String> {
        self.find_bot_by_token_impl(token).await
    }

    async fn find_bot_by_binding_channel(
        &self,
        channel: &str,
        binding_key: &str,
    ) -> Option<String> {
        let index = self.binding_channel_index.read().await;
        index
            .get(&(channel.to_string(), binding_key.to_string()))
            .cloned()
    }

    async fn query_agent_bots(
        &self,
        query: &bcs_service_api::types::agent_registration::AgentBotQuery,
    ) -> ServiceResult<Vec<bcs_service_api::types::agent_registration::AgentBotRecord>> {
        self.load_agent_bots(query).await
    }

    async fn lookup_bot_token(
        &self,
        token: &str,
        actor: Option<&str>,
    ) -> ServiceResult<Option<bcs_service_api::types::agent_registration::AgentBotRecord>> {
        self.load_token_bot(token, actor).await
    }

    async fn find_bot_by_agent_code(&self, agent_code: &str) -> Option<String> {
        if agent_code.is_empty() {
            return None;
        }

        // Fast path: scan in-memory bots for a matching agent_code.
        {
            let bots = self.bots.read().await;
            for (bot_id, bot) in bots.iter() {
                if self.deleted_bot_ids.read().await.contains(bot_id) {
                    continue;
                }
                if bot.capabilities.agent_code.as_deref() == Some(agent_code) {
                    return Some(bot_id.clone());
                }
            }
        }

        // Fall back to scanning disk (slow path, for BCS server restarts).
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
                    if persisted.agent_code.as_deref() == Some(agent_code) {
                        debug!(bot_id = %bot_id, "Found bot by agent_code on disk");
                        return Some(bot_id);
                    }
                }
            }
        }

        None
    }

    // ===== Streaming Connection Management =====

    async fn connect_or_promote_streaming(
        &self,
        bot_id: String,
    ) -> Result<String, ConnectStreamError> {
        self.connect_or_promote_streaming_impl(bot_id).await
    }

    async fn register_streaming_connection(&self, bot_id: String) -> Result<String, ()> {
        self.register_streaming_connection_impl(bot_id).await
    }

    async fn reconnect_streaming(&self, existing_token: String) -> Result<(String, String), ()> {
        self.reconnect_streaming_impl(existing_token).await
    }

    async fn disconnect_streaming(&self, bot_id: &str) {
        self.disconnect_streaming_impl(bot_id).await
    }

    async fn is_connected(&self, bot_id: &str) -> bool {
        self.is_connected_impl(bot_id).await
    }

    async fn send_frame(&self, bot_id: &str, _frame: String) -> Result<(), ()> {
        self.send_frame_impl(bot_id, _frame).await
    }

    async fn list_connected(&self) -> Vec<String> {
        self.list_connected_impl().await
    }

    async fn store_token_mapping(&self, token: String, bot_id: String) {
        self.store_token_mapping_impl(token, bot_id).await
    }

    async fn get_protocol_version(&self, bot_id: &str) -> u32 {
        self.get_protocol_version_impl(bot_id).await
    }

    async fn set_protocol_version(&self, bot_id: &str, version: u32) {
        self.set_protocol_version_impl(bot_id, version).await
    }

    async fn register_http_connection(&self, bot_id: String, token: String) -> String {
        self.register_http_connection_impl(bot_id, token).await
    }

    async fn send_request(
        &self,
        bot_id: &str,
        method: &str,
        params: serde_json::Value,
        timeout_ms: u64,
    ) -> Result<serde_json::Value, String> {
        self.send_request_impl(bot_id, method, params, timeout_ms).await
    }

    async fn resolve_pending_request(&self, request_id: &str, response: serde_json::Value) {
        self.resolve_pending_request_impl(request_id, response).await
    }
}

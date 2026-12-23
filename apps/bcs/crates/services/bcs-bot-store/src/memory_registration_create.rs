//! Atomic local creation with no replacement of existing memory or files.
//!
//! Files do not restore ownership or credentials into the live registry. A committed,
//! environment-tagged profile can prove offline delivery registration only. A worker
//! stages a private file; the caller publishes it under the registration guards so
//! cancellation cannot publish routing proof for an abandoned registration.

use std::io::{ErrorKind, Write};
use std::path::Path;

use bcs_domain::edge_permission::PermissionProfile;
use bcs_service_api::types::bot_policy::initial_usage;

use super::{
    BotCapabilities, Instant, MemoryBotRepo, PersistedCapabilities, RegisteredBotInner,
    ServiceError, ServiceResult, resolve_env, unix_millis,
};

impl MemoryBotRepo {
    pub(super) async fn load_registration_token(
        &self,
        bot_id: &str,
    ) -> ServiceResult<Option<String>> {
        // Match creation's lock order; hold the tombstone guard across the read
        // so deletion cannot be bypassed by the persisted-file fallback.
        let bots = self.bots.read().await;
        let deleted = self.deleted_bot_ids.read().await;
        if deleted.contains(bot_id) {
            return Ok(None);
        }
        if let Some(token) = bots.get(bot_id).and_then(|bot| bot.session_token.clone()) {
            return Ok(Some(token));
        }
        let content = match tokio::fs::read(self.bot_info_path(bot_id)).await {
            Ok(content) => content,
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error.into()),
        };
        let stored: PersistedCapabilities = serde_json::from_slice(&content).map_err(|_| {
            ServiceError::InternalError("invalid persisted Bot credential record".into())
        })?;
        if stored.bot_id != bot_id {
            return Err(ServiceError::InternalError(
                "persisted Bot credential identity mismatch".into(),
            ));
        }
        Ok(stored.token)
    }

    pub(crate) async fn create_registration_once(
        &self,
        bot_id: String,
        capabilities: BotCapabilities,
        created_by: &str,
        token: &str,
        provider: Option<&bcs_service_api::bot_provider::BotProviderRecord>,
    ) -> ServiceResult<bool> {
        let _write_guard = self.record_write_lock.lock().await;
        // Existing nested lock order is profiles -> bots -> tokens -> deleted
        // IDs. Retain these guards across persistence and publication so
        // another create or soft-delete cannot pass the absence check before
        // publication finishes.
        let env = resolve_env();
        let mut profiles = self.profiles.write().await;
        let mut bots = self.bots.write().await;
        if bots.contains_key(&bot_id) {
            return Ok(false);
        }
        let mut tokens = self.token_to_bot.write().await;
        let deleted = self.deleted_bot_ids.read().await;
        if deleted.contains(&bot_id) {
            return Ok(false);
        }
        if tokens
            .get(token)
            .is_some_and(|existing| existing != &bot_id)
        {
            return Err(ServiceError::InternalError(
                "Bot registration token already exists".into(),
            ));
        }
        // A new registration initializes the policy from the visibility it is
        // actually writing, before any Owner GET. A retained row (active or
        // tombstoned) blocks instead of being adopted.
        let mut staged_profiles = profiles.clone();
        staged_profiles.stage_policy_initialize(
            &env,
            &bot_id,
            initial_usage(&capabilities.visibility),
            "system",
        )?;
        let bot_policy = staged_profiles.policy_record(&env, &bot_id)?.cloned();
        let mut bindings = self.binding_channel_index.write().await;
        let mut audit = self.control_plane_audit.write().await;
        let now = unix_millis();
        let persisted = PersistedCapabilities {
            registration_env: Some(env.clone()),
            bot_id: bot_id.clone(),
            name: capabilities.name.clone(),
            summary: capabilities.summary.clone(),
            domains: capabilities.domains.clone(),
            skills: capabilities.skills.clone(),
            scopes: capabilities.scopes.clone(),
            binding_channels: capabilities.binding_channels.clone(),
            token: Some(token.into()),
            registered_at: now,
            hidden: false,
            created_by: Some(created_by.into()),
            visibility: if capabilities.visibility.is_empty() {
                None
            } else {
                Some(capabilities.visibility.clone())
            },
            agent_code: capabilities.agent_code.clone(),
            agent_token: capabilities.agent_token.clone(),
            user_visibility: Default::default(),
            friend_ext: Default::default(),
            friend_check_in_strategy: Default::default(),
        };
        let path = self.bot_info_path(&bot_id);
        let created = persist_once(self, path, persisted, bot_policy, provider, None).await?;
        if !created {
            return Ok(false);
        }

        // No awaits after the durable file publication: the complete record,
        // profile state and all indexes are installed while the already-
        // acquired guards are held.
        *profiles = staged_profiles;
        if let Some(channels) = &capabilities.binding_channels {
            for (channel, binding) in channels {
                bindings
                    .entry((channel.clone(), binding.binding_key.clone()))
                    .or_insert_with(|| bot_id.clone());
            }
        }
        tokens.insert(token.into(), bot_id.clone());
        audit.insert(bot_id.clone(), (now, now));
        bots.insert(
            bot_id.clone(),
            RegisteredBotInner {
                bot_id,
                last_heartbeat: Instant::now(),
                capabilities,
                ws_connection: None,
                session_token: Some(token.into()),
                env: Some(env),
                status: bcs_service_api::ActorStatus::Online,
                actor_kind: bcs_service_api::ActorKind::Bot,
                created_by: Some(created_by.into()),
                protocol_version: 1,
                user_visibility: Default::default(),
                friend_ext: Default::default(),
                friend_check_in_strategy: Default::default(),
            },
        );
        Ok(true)
    }
}

fn existing_record(path: &Path, bot_id: &str) -> ServiceResult<bool> {
    match std::fs::read(path) {
        Ok(bytes) => {
            let stored: PersistedCapabilities = serde_json::from_slice(&bytes).map_err(|_| {
                ServiceError::InternalError("invalid persisted Bot registration".into())
            })?;
            if stored.bot_id != bot_id {
                return Err(ServiceError::InternalError(
                    "persisted Bot registration identity mismatch".into(),
                ));
            }
            Ok(true)
        }
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

pub(super) async fn persist_once(
    repo: &MemoryBotRepo, path: std::path::PathBuf, record: PersistedCapabilities,
    bot_policy: Option<PermissionProfile>,
    provider: Option<&bcs_service_api::bot_provider::BotProviderRecord>,
    generated: Option<serde_json::Value>,
) -> ServiceResult<bool> {
    let bot_id = record.bot_id.clone();
    let stage_path = path.clone();
    let pending = tokio::task::spawn_blocking(move || -> ServiceResult<_> {
        if existing_record(&stage_path, &record.bot_id)? { return Ok(None); }
        let directory = stage_path.parent().ok_or_else(|| ServiceError::InternalError("invalid Bot registration path".into()))?;
        std::fs::create_dir_all(directory)?;
        let mut file = tempfile::NamedTempFile::new_in(directory)?;
        let stored = super::profile::StoredBotProfile {
            record, avatar_url: None, agent_card_revision: if generated.is_some() { 1 } else { 0 },
            agent_card: generated, bot_policy,
        };
        serde_json::to_writer_pretty(&mut file, &stored)?;
        file.flush()?;
        file.as_file().sync_all()?;
        Ok(Some(file))
    }).await.map_err(|_| ServiceError::InternalError("Bot registration persistence task failed".into()))??;
    let Some(pending) = pending else { return Ok(false); };
    // Duplicate warm, tombstoned and disk-only identities were refused before
    // this point. No accepted Provider registration may become routable without
    // its affiliation fence; the caller still holds the record writer lock.
    if let Some(provider) = provider {
        repo.save_affiliation_marker(provider).await?;
    }
    match pending.persist_noclobber(&path) {
        Ok(_) => Ok(true),
        Err(error) if error.error.kind() == ErrorKind::AlreadyExists => {
            if existing_record(&path, &bot_id)? {
                Ok(false)
            } else {
                Err(ServiceError::InternalError(
                    "conflicting Bot registration disappeared".into(),
                ))
            }
        }
        Err(error) => Err(error.error.into()),
    }
}

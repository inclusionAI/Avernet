//! Bot profile (capabilities + avatar) persistence for `MemoryBotRepo`
//! (bot-avatar plan Task 3).
//!
//! The avatar lives in the SAME persisted bot record (`<bot>/bot.json`) as a
//! sibling of the capability fields, never inside `BotCapabilities` and
//! never in a separate avatar cache. The persisted snapshot is
//! [`StoredBotProfile`]: it flattens the legacy record fields so files
//! written before the avatar field existed still load (missing field → no
//! avatar), and re-serializing a record preserves its stored avatar.
//!
//! Write ordering follows the repo's strict creation discipline: the
//! fallible record file write happens FIRST; the in-memory registry value
//! (capabilities, binding index, audit) publishes only afterwards, so a
//! failing durable write never replaces the live one. Tombstoned identities
//! refuse every write (SQL `is_deleted` parity) but their retained records
//! still serve tombstone display reads.

use std::collections::HashSet;
use std::io::ErrorKind;
use std::io::Write;
use std::time::Instant;

use bcs_domain::edge_permission::{PermissionProfile, ProfileStatus};
use serde::{Deserialize, Serialize};
use tokio::fs;
use tracing::info;

use bcs_service_api::types::bot_policy::POLICY_NAME;
use bcs_service_api::types::bot_profile::{
    AvatarChange, BotAvatarMap, ExistingProfileUpdate, ProfileWrite,
};
use bcs_service_api::{BotCapabilities, BotRepoPort, ServiceError, ServiceResult};

use super::{MemoryBotRepo, PersistedCapabilities, unix_millis};

/// Maximum number of distinct ids one batched avatar read accepts (same
/// bound as the SQL store side).
const AVATAR_BATCH_LIMIT: usize = 256;

/// The persisted bot record: the legacy capability/identity fields plus the
/// avatar as a sibling field. Flattened so historical files without the
/// avatar field deserialize to `avatar_url: None`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub(super) struct StoredBotProfile {
    #[serde(flatten)]
    pub(super) record: PersistedCapabilities,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) avatar_url: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) agent_card: Option<serde_json::Value>,
    #[serde(default, skip_serializing_if = "is_zero_revision")]
    pub(super) agent_card_revision: u64,
    /// The dedicated public-group policy owned by this registration.
    ///
    /// Read through [`read_policy`] so only a missing field means "no
    /// policy": explicit null, duplicate keys and corrupt text are errors and
    /// are never silently rewritten.
    #[serde(default, deserialize_with = "read_policy", skip_serializing_if = "Option::is_none")]
    pub(super) bot_policy: Option<PermissionProfile>,
}

fn is_zero_revision(value: &u64) -> bool { *value == 0 }

#[derive(Deserialize)]
struct PolicyRulesOnly {
    #[serde(rename = "rules_template")]
    rules_template: Box<serde_json::value::RawValue>,
}

/// Deserializes the stored `bot_policy` profile from its original JSON text.
///
/// The rules object is parsed by the T1 `policy_value` helper first, so
/// duplicate or non-boolean usage keys fail here exactly as the SQL store
/// rejects them. The full [`PermissionProfile`] is then parsed from the SAME
/// bytes; the intermediate text is never re-serialized.
fn read_policy<'de, D>(deserializer: D) -> Result<Option<PermissionProfile>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    use serde::de::Error as DeError;
    let raw = Box::<serde_json::value::RawValue>::deserialize(deserializer)?;
    let rules: PolicyRulesOnly = serde_json::from_str(raw.get())
        .map_err(|error| D::Error::custom(format!("invalid bot_policy rules: {error}")))?;
    let value = bcs_service_api::types::bot_policy::policy_value(Some(rules.rules_template.get()))
        .map_err(|_| D::Error::custom("invalid bot_policy rules"))?;
    if value.is_none() {
        return Err(D::Error::custom("invalid bot_policy rules"));
    }
    let profile: PermissionProfile = serde_json::from_str(raw.get())
        .map_err(|error| D::Error::custom(format!("invalid bot_policy profile: {error}")))?;
    Ok(Some(profile))
}

/// Validates the policy carried by a stored registration.
///
/// The `bot_policy` profile must belong to the same Bot and environment as the
/// owning registration, must stay non-default and active, and must hold a
/// valid usage boolean.
pub(super) fn validate_stored_policy(
    record: &PersistedCapabilities,
    profile: &PermissionProfile,
) -> ServiceResult<()> {
    if profile.bot_id != record.bot_id
        || profile.name != POLICY_NAME
        || profile.is_default
        || profile.status != ProfileStatus::Active
        || record.registration_env.as_deref() != Some(profile.env.as_str())
    {
        return Err(ServiceError::InternalError(
            "invalid persisted bot_policy".into(),
        ));
    }
    super::permission_profile::policy_usage(profile)?;
    Ok(())
}

/// Live registry projection used by the profile writes and reads.
/// Tombstone and file-backed identities have no snapshot.
struct MemoryBotSnapshot {
    registration_env: Option<String>,
    capabilities: BotCapabilities,
    created_by: Option<String>,
    actor_kind: bcs_service_api::ActorKind,
}

impl MemoryBotRepo {
    /// Read the persisted record of one bot. A missing file is `None`;
    /// unreadable or malformed files, and records carrying another
    /// identity, are closed errors.
    pub(super) async fn read_stored_profile(
        &self,
        bot_id: &str,
    ) -> ServiceResult<Option<StoredBotProfile>> {
        let path = self.bot_info_path(bot_id);
        let content = match fs::read_to_string(&path).await {
            Ok(content) => content,
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error.into()),
        };
        let stored: StoredBotProfile = serde_json::from_str(&content).map_err(|_| {
            ServiceError::InternalError("invalid persisted Bot record".into())
        })?;
        if stored.record.bot_id != bot_id {
            return Err(ServiceError::InternalError(
                "persisted Bot record identity mismatch".into(),
            ));
        }
        if let Some(policy) = &stored.bot_policy {
            validate_stored_policy(&stored.record, policy)?;
        }
        Ok(Some(stored))
    }

    /// Call under record_write_lock, before publishing any retirement. Retain the
    /// display/credential fields but revoke the independent cold routing proof.
    pub(super) async fn revoke_disk_registration(&self, id: &str) -> ServiceResult<()> {
        if !Self::is_local_profile_id(id) {
            return Err(ServiceError::InternalError("invalid local Bot registration identity".into()));
        }
        let bytes = match fs::read(self.bot_info_path(id)).await {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
            Err(error) => return Err(error.into()),
        };
        // Malformed or wrong-identity files are already inadmissible. They must
        // not prevent retiring the live identity or be rewritten as valid files.
        let Ok(serde_json::Value::Object(mut fields)) = serde_json::from_slice(&bytes) else { return Ok(()); };
        if fields.get("bot_id").and_then(|v| v.as_str()) == Some(id)
            && fields.get("registration_env").and_then(|v| v.as_str()) == Some(&super::resolve_env()) {
            // Revocation removes the routing proof and the policy owned by it
            // in the same atomic replacement.
            fields.remove("registration_env");
            fields.remove("bot_policy");
            self.write_profile_bytes(id, serde_json::to_vec_pretty(&fields)?).await?;
        }
        Ok(())
    }

    /// Build a capability record with the existing token preserved and the
    /// given resolved creator; internal attributes come from the live
    /// registry entry when present (legacy local-save semantics).
    async fn capabilities_record(
        &self,
        bot_id: &str,
        caps: &BotCapabilities,
        created_by: Option<String>,
        registration_env: Option<String>,
    ) -> ServiceResult<PersistedCapabilities> {
        let existing_token = self.load_token(bot_id).await;
        let (user_visibility, friend_ext, friend_check_in_strategy) = {
            let bots = self.bots.read().await;
            bots.get(bot_id)
                .map(|bot| {
                    (
                        bot.user_visibility,
                        bot.friend_ext.clone(),
                        bot.friend_check_in_strategy,
                    )
                })
                .unwrap_or_default()
        };
        Ok(PersistedCapabilities {
            registration_env,
            bot_id: bot_id.to_string(),
            name: caps.name.clone(),
            summary: caps.summary.clone(),
            domains: caps.domains.clone(),
            skills: caps.skills.clone(),
            scopes: caps.scopes.clone(),
            binding_channels: caps.binding_channels.clone(),
            token: existing_token,
            registered_at: unix_millis(),
            hidden: false,
            created_by,
            visibility: if caps.visibility.is_empty() {
                None
            } else {
                Some(caps.visibility.clone())
            },
            agent_code: caps.agent_code.clone(),
            agent_token: caps.agent_token.clone(),
            user_visibility,
            friend_ext,
            friend_check_in_strategy,
        })
    }

    /// Atomically replace a complete record. Callers hold `record_write_lock`
    /// from before reading their snapshot through memory publication.
    pub(super) async fn write_stored_profile(
        &self,
        bot_id: &str,
        stored: &StoredBotProfile,
    ) -> ServiceResult<()> {
        self.write_profile_bytes(bot_id, serde_json::to_vec_pretty(stored)?).await
    }

    /// Ordinary writes may be the first durable save of a plain registration.
    /// The record gate is held, but no profile lock is held by these callers.
    pub(super) async fn write_profile_preserving_policy(
        &self, bot_id: &str, mut stored: StoredBotProfile,
    ) -> ServiceResult<()> {
        if stored.bot_policy.is_none() && let Some(env) = &stored.record.registration_env {
            stored.bot_policy = self.profiles.read().await.policy_record(env, bot_id)?.cloned();
        }
        self.write_stored_profile(bot_id, &stored).await
    }

    async fn write_profile_bytes(&self, bot_id: &str, content: Vec<u8>) -> ServiceResult<()> {
        let path = self.bot_info_path(bot_id);
        let dir = path.parent().ok_or_else(|| {
            ServiceError::InternalError(format!("Invalid path for bot: {bot_id}"))
        })?.to_path_buf();
        // The worker prepares only a private file. If the caller is cancelled,
        // dropping its result cleans up the temporary file without a late write
        // to bot.json after the caller has released its serialization guard.
        let pending = tokio::task::spawn_blocking(move || -> std::io::Result<_> {
            std::fs::create_dir_all(&dir)?;
            let mut pending = tempfile::NamedTempFile::new_in(dir)?;
            pending.write_all(&content)?;
            pending.as_file().sync_all()?;
            Ok(pending)
        }).await.map_err(|_| ServiceError::InternalError(
            "Bot profile persistence task failed".into(),
        ))??;
        // Publish synchronously while the calling future holds the guard;
        // readers see either complete old JSON or complete new JSON.
        pending.persist(&path).map_err(|error| error.error)?;
        info!(bot_id = %bot_id, path = ?path, "Saved bot profile to disk");
        Ok(())
    }

    /// The ordinary capabilities save: write the record with the given
    /// capabilities while preserving everything outside them — token,
    /// creator and the stored avatar (`AvatarChange::Keep` never rewrites
    /// the avatar field).
    pub(super) async fn save_profile_to_disk(
        &self,
        bot_id: &str,
        caps: &BotCapabilities,
        avatar: &AvatarChange,
    ) -> ServiceResult<()> {
        let existing = self.read_stored_profile(bot_id).await?;
        let bots = self.bots.read().await;
        let live = bots.get(bot_id);
        let created_by = live.and_then(|b| b.created_by.clone());
        let registration_env = match live {
            Some(b) if b.actor_kind == bcs_service_api::ActorKind::Bot => b.env.clone(),
            Some(_) => None,
            None => existing.as_ref().and_then(|p| p.record.registration_env.clone()),
        };
        drop(bots);
        let avatar_url = match avatar {
            AvatarChange::Keep => existing.as_ref().and_then(|stored| stored.avatar_url.clone()),
            AvatarChange::Clear => None,
            AvatarChange::Set(url) => Some(url.clone()),
        };
        let stored = StoredBotProfile {
            record: self.capabilities_record(bot_id, caps, created_by, registration_env).await?,
            avatar_url,
            agent_card: existing.as_ref().and_then(|stored| stored.agent_card.clone()),
            agent_card_revision: existing.as_ref().map_or(0, |stored| stored.agent_card_revision),
            bot_policy: existing.as_ref().and_then(|stored| stored.bot_policy.clone()),
        };
        self.write_profile_preserving_policy(bot_id, stored).await
    }

    /// Existing-only profile write. Tombstoned or unknown targets are
    /// `Missing`; otherwise the record is written with the wholesale
    /// profile fields and the avatar transition, and only THEN does the
    /// live registry value (capabilities, binding index, audit) publish.
    /// The runtime registry identity (`agent_code`/`agent_token`) is
    /// registry-owned, never part of a profile write: the stored record and
    /// the in-memory publication both keep its current values — replacing
    /// them with an identity-less capabilities snapshot would silently skip
    /// the Bot's outbound interceptor chain (PR-3488 review).
    pub(super) async fn update_profile_existing_impl(
        &self,
        bot_id: &str,
        update: ExistingProfileUpdate,
    ) -> ServiceResult<ProfileWrite> {
        let _write_guard = self.record_write_lock.lock().await;
        if self.deleted_bot_ids.read().await.contains(bot_id) {
            return Ok(ProfileWrite::Missing);
        }
        let snapshot = self.memory_bot_snapshot(bot_id).await;
        let stored_existing = self.read_stored_profile(bot_id).await?;
        if snapshot.is_none() && stored_existing.is_none() {
            return Ok(ProfileWrite::Missing);
        }

        // Owner preservation: the live registry value wins; a file-backed
        // identity without a live creator keeps its stored creator.
        let created_by = snapshot
            .as_ref()
            .and_then(|snapshot| snapshot.created_by.clone())
            .or_else(|| {
                stored_existing
                    .as_ref()
                    .and_then(|stored| stored.record.created_by.clone())
            });
        // Identity preservation: same precedence as the owner — the live
        // registry value wins, the stored record is the fallback for a
        // file-backed identity without a live entry.
        let agent_code = snapshot
            .as_ref()
            .and_then(|snapshot| snapshot.capabilities.agent_code.clone())
            .or_else(|| {
                stored_existing
                    .as_ref()
                    .and_then(|stored| stored.record.agent_code.clone())
            });
        let agent_token = snapshot
            .as_ref()
            .and_then(|snapshot| snapshot.capabilities.agent_token.clone())
            .or_else(|| {
                stored_existing
                    .as_ref()
                    .and_then(|stored| stored.record.agent_token.clone())
            });
        // `Keep` resolves against the current record, so a capabilities
        // replacement never clears the stored avatar.
        let avatar_url = match &update.avatar {
            AvatarChange::Keep => stored_existing
                .as_ref()
                .and_then(|stored| stored.avatar_url.clone()),
            AvatarChange::Clear => None,
            AvatarChange::Set(url) => Some(url.clone()),
        };
        let registration_env = match &snapshot {
            Some(live) => live.registration_env.clone(),
            None => stored_existing.as_ref().and_then(|p| p.record.registration_env.clone()),
        };
        let mut record = self
            .capabilities_record(bot_id, &update.capabilities, created_by, registration_env)
            .await?;
        record.agent_code = agent_code;
        record.agent_token = agent_token;
        let revision = stored_existing.as_ref().map_or(0, |stored| stored.agent_card_revision);
        let agent_card = update.agent_card.clone()
            .or_else(|| stored_existing.as_ref().and_then(|stored| stored.agent_card.clone()));
        let agent_card_revision = if update.agent_card.is_some() {
            revision.checked_add(1).ok_or_else(|| ServiceError::InternalError("Card revision overflow".into()))?
        } else { revision };
        let stored = StoredBotProfile { record, avatar_url, agent_card, agent_card_revision,
            bot_policy: stored_existing.as_ref().and_then(|stored| stored.bot_policy.clone()) };

        // 先完成可失败的文件写入，再发布内存值。
        self.write_profile_preserving_policy(bot_id, stored).await?;

        self.sync_binding_channel_index(bot_id, &update.capabilities)
            .await;
        {
            let mut bots = self.bots.write().await;
            if let Some(existing) = bots.get_mut(bot_id) {
                existing.last_heartbeat = Instant::now();
                // Profile fields publish wholesale like the durable record;
                // the runtime identity keeps its current values.
                existing.capabilities.name = update.capabilities.name.clone();
                existing.capabilities.summary = update.capabilities.summary.clone();
                existing.capabilities.domains = update.capabilities.domains.clone();
                existing.capabilities.skills = update.capabilities.skills.clone();
                existing.capabilities.scopes = update.capabilities.scopes.clone();
                existing.capabilities.binding_channels =
                    update.capabilities.binding_channels.clone();
                existing.capabilities.visibility = update.capabilities.visibility.clone();
            }
        }
        let now = unix_millis();
        let mut audit = self.control_plane_audit.write().await;
        let entry = audit.entry(bot_id.to_string()).or_insert((now, now));
        entry.1 = now;
        info!(bot_id = %bot_id, "update_profile_existing (memory): profile published");
        Ok(ProfileWrite::Updated)
    }

    /// Existing-only avatar write: one transition of the record's avatar
    /// field. `Keep` only confirms the live target and writes nothing. The
    /// avatar never mirrors into the registry entry, so the record write is
    /// the publication itself.
    pub(super) async fn update_avatar_existing_impl(
        &self,
        bot_id: &str,
        avatar: AvatarChange,
    ) -> ServiceResult<ProfileWrite> {
        let _write_guard = self.record_write_lock.lock().await;
        if self.deleted_bot_ids.read().await.contains(bot_id) {
            return Ok(ProfileWrite::Missing);
        }
        let snapshot = self.memory_bot_snapshot(bot_id).await;
        let stored_existing = self.read_stored_profile(bot_id).await?;
        if snapshot.is_none() && stored_existing.is_none() {
            return Ok(ProfileWrite::Missing);
        }
        let avatar_url = match avatar {
            AvatarChange::Keep => return Ok(ProfileWrite::Updated),
            AvatarChange::Clear => None,
            AvatarChange::Set(url) => Some(url),
        };
        // Live registry entry without a record yet: persist it with the
        // same assembly as the ordinary save, carrying the avatar.
        let mut stored = match (stored_existing, snapshot) {
            (Some(stored), _) => stored,
            (None, Some(snapshot)) => StoredBotProfile {
                record: self
                    .capabilities_record(bot_id, &snapshot.capabilities, snapshot.created_by,
                        snapshot.registration_env)
                    .await?,
                avatar_url: None,
                agent_card: None, agent_card_revision: 0, bot_policy: None,
            },
            (None, None) => return Ok(ProfileWrite::Missing),
        };
        stored.avatar_url = avatar_url;
        self.write_profile_preserving_policy(bot_id, stored).await?;
        Ok(ProfileWrite::Updated)
    }

    /// Batched avatar read. Live registry identities and file-backed
    /// records (including tombstones — display reads retain them) each
    /// contribute their stored avatar; Human registry actors are excluded;
    /// unknown identities are absent from the map. Read failures of an
    /// existing record are errors, never a silent "no avatar".
    pub(super) async fn read_avatar_batch_impl(
        &self,
        bot_ids: &[String],
    ) -> ServiceResult<BotAvatarMap> {
        let mut distinct: Vec<String> = Vec::with_capacity(bot_ids.len());
        let mut seen: HashSet<&str> = HashSet::with_capacity(bot_ids.len());
        for bot_id in bot_ids {
            if seen.insert(bot_id.as_str()) {
                distinct.push(bot_id.clone());
            }
        }
        if distinct.is_empty() {
            return Ok(BotAvatarMap::new());
        }
        if distinct.len() > AVATAR_BATCH_LIMIT {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "bot avatar batch read accepts at most {AVATAR_BATCH_LIMIT} distinct bot ids"
                ),
                request_id: None,
            });
        }
        let mut avatars = BotAvatarMap::with_capacity(distinct.len());
        for bot_id in &distinct {
            let snapshot = self.memory_bot_snapshot(bot_id).await;
            // A Human may have a record written through ordinary profile/token
            // APIs. Exclude it before opening that file. After restart/deletion,
            // match load_agent_bots' reserved human_ namespace fallback because
            // legacy files do not carry actor_kind; live registry kind wins.
            let is_human = snapshot.as_ref().map_or_else(
                || bot_id.starts_with("human_"),
                |snapshot| snapshot.actor_kind == bcs_service_api::ActorKind::Human,
            );
            if is_human {
                continue;
            }
            let registry_bot = snapshot.is_some();
            let stored = self.read_stored_profile(bot_id).await?;
            match (registry_bot, stored) {
                (true, stored) => {
                    avatars.insert(bot_id.clone(), stored.and_then(|stored| stored.avatar_url));
                }
                (false, Some(stored)) => {
                    avatars.insert(bot_id.clone(), stored.avatar_url);
                }
                (false, None) => {}
            }
        }
        Ok(avatars)
    }

    async fn memory_bot_snapshot(&self, bot_id: &str) -> Option<MemoryBotSnapshot> {
        let bots = self.bots.read().await;
        bots.get(bot_id).map(|bot| MemoryBotSnapshot {
            registration_env: (bot.actor_kind == bcs_service_api::ActorKind::Bot).then(|| bot.env.clone()).flatten(),
            capabilities: bot.capabilities.clone(),
            created_by: bot.created_by.clone(),
            actor_kind: bot.actor_kind.clone(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const POLICY_BODY: &str = r#""permission_profile_id":7,"bot_id":"bot","env":"dev","name":"bot_policy","rules_template":{"allow_public_workflow_usage":false,"future_key":"kept"},"revision":2,"digest":"digest","is_default":false,"status":"active","created_by":"system""#;

    #[test]
    fn stored_policy_missing_field_is_absent() {
        // A real legacy bot.json without the policy sibling.
        let stored: StoredBotProfile =
            serde_json::from_str(r#"{"bot_id":"bot","registered_at":1,"token":"t","visibility":"public"}"#)
                .unwrap();
        assert!(stored.bot_policy.is_none());
    }

    #[test]
    fn stored_policy_null_duplicate_and_corrupt_text_are_errors() {
        for text in [
            // Explicit null is not "missing".
            r#"{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":null}"#.to_string(),
            // Duplicate usage key (including escape-aliased duplicates).
            r#"{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":{"permission_profile_id":1,"bot_id":"bot","env":"dev","name":"bot_policy","rules_template":{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false},"digest":"d","status":"active","created_by":"system"}}"#.to_string(),
            r#"{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":{"permission_profile_id":1,"bot_id":"bot","env":"dev","name":"bot_policy","rules_template":{"allow_public_workflow_usage":false,"allow_public_workflow_\u0075sage":true},"digest":"d","status":"active","created_by":"system"}}"#.to_string(),
            // Wrong value type and a non-object rules template.
            r#"{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":{"permission_profile_id":1,"bot_id":"bot","env":"dev","name":"bot_policy","rules_template":{"allow_public_workflow_usage":"yes"},"digest":"d","status":"active","created_by":"system"}}"#.to_string(),
            r#"{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":{"permission_profile_id":1,"bot_id":"bot","env":"dev","name":"bot_policy","rules_template":[],"digest":"d","status":"active","created_by":"system"}}"#.to_string(),
            // Truncated text.
            r#"{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":{"bot_id":"bot""#.to_string(),
        ] {
            assert!(
                serde_json::from_str::<StoredBotProfile>(&text).is_err(),
                "must reject: {text}"
            );
        }
    }

    #[test]
    fn stored_policy_parses_the_original_text_with_unknown_keys() {
        let text = format!(
            r#"{{"bot_id":"bot","registered_at":1,"registration_env":"dev","bot_policy":{{{POLICY_BODY}}}}}"#
        );
        let stored: StoredBotProfile = serde_json::from_str(&text).unwrap();
        let policy = stored.bot_policy.expect("present policy");
        assert_eq!(policy.permission_profile_id, 7);
        assert_eq!(policy.revision, 2);
        assert_eq!(
            policy.rules_template["future_key"],
            serde_json::json!("kept")
        );
        assert!(!super::super::permission_profile::policy_usage(&policy).unwrap());
    }

    #[test]
    fn cancelled_preparation_never_publishes_a_late_record() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("bot/bot.json");
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        let original = br#"{"bot_id":"bot","name":"Before","registered_at":1}"#;
        std::fs::write(&path, original).unwrap();
        let mut stored: StoredBotProfile = serde_json::from_slice(original).unwrap();
        stored.avatar_url = Some("https://example.test/cancelled.png".into());
        let repo = MemoryBotRepo::with_base_dir(dir.path().into());
        let runtime = tokio::runtime::Builder::new_current_thread()
            .max_blocking_threads(1).enable_all().build().unwrap();

        runtime.block_on(async {
            // Occupy the only blocking worker so preparation queues predictably.
            let (started_tx, started_rx) = std::sync::mpsc::channel();
            let (release_tx, release_rx) = std::sync::mpsc::channel();
            let blocker = tokio::task::spawn_blocking(move || {
                started_tx.send(()).unwrap();
                release_rx.recv().unwrap();
            });
            started_rx.recv().unwrap();
            let _guard = repo.record_write_lock.lock().await;
            let mut write = tokio_test::task::spawn(repo.write_stored_profile("bot", &stored));
            tokio_test::assert_pending!(write.poll());
            drop(write);
            release_tx.send(()).unwrap();
            blocker.await.unwrap();
        });
        // Runtime shutdown waits for any queued blocking preparation to finish.
        drop(runtime);
        assert_eq!(std::fs::read(&path).unwrap(), original);
        assert_eq!(std::fs::read_dir(path.parent().unwrap()).unwrap().count(), 1);
    }
}

//! Dedicated `bot_policy` profile for the in-memory repository.
//!
//! Semantics mirror the SQL twin exactly:
//!
//! - `facts` is the pure batch read used by admission. It never initializes;
//!   it only returns a boolean for live or positively registered cold Bots
//!   that already have a policy. A missing policy adds no fact.
//! - `ensure` (authenticated GET) returns an existing policy untouched.
//!   A missing one is seeded once from the CURRENT stored registration
//!   visibility (`public` → true, everything else → false) while the record
//!   write gate is held.
//! - `save` (authenticated PATCH) never calls `ensure`; it writes the
//!   Owner-requested boolean explicitly (including `false`), merges unknown
//!   future keys and keeps the profile id.
//!
//! The policy is owned by the registration record: it is persisted as the
//! `bot_policy` sibling of the durable `bot.json`, so restart and reconnect
//! never reinitialize from a default. Corrupt, duplicate or tombstoned state
//! is an integrity error, never a silent rewrite.
//!
//! Lock order: `record_write_lock` → `profiles.write()` → `bots.read()` →
//! `deleted_bot_ids.read()`. `facts` never re-acquires the record gate because
//! admission callers already hold it.

use std::collections::{BTreeMap, HashMap, HashSet};

use async_trait::async_trait;

use bcs_config::resolve_env_str as resolve_env;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{
    initial_usage, BotPolicyFact, PolicyChange, PolicyWrite, POLICY_BATCH,
};
use bcs_service_api::{ActorKind, BotCapabilities, ServiceError, ServiceResult};

use super::permission_profile::policy_usage;
use super::profile::{validate_stored_policy, StoredBotProfile};
use super::{unix_millis, MemoryBotRepo, PersistedCapabilities, RegisteredBotInner};

fn env_matches(stored: Option<&str>, env: &str) -> bool {
    stored.is_none_or(|stored| stored == env)
}

fn live_bot<'a>(
    bots: &'a BTreeMap<String, RegisteredBotInner>,
    deleted: &HashSet<String>,
    env: &str,
    id: &str,
) -> Option<&'a RegisteredBotInner> {
    if deleted.contains(id) {
        return None;
    }
    bots.get(id).filter(|bot| {
        bot.actor_kind == ActorKind::Bot && env_matches(bot.env.as_deref(), env)
    })
}

/// The visibility a missing policy must be seeded from.
///
/// A matching durable registration is the original record and wins over a
/// reconnection's default in-memory capabilities.
fn effective_visibility(
    stored: Option<&StoredBotProfile>,
    bot: Option<&RegisteredBotInner>,
) -> String {
    stored
        .and_then(|stored| stored.record.visibility.clone())
        .or_else(|| bot.map(|bot| bot.capabilities.visibility.clone()))
        .unwrap_or_default()
}

/// A complete record for a live Bot whose durable registration is absent (or
/// belongs to another environment). It is built from the live snapshot while
/// the caller holds every guard, and it never registers an unknown Bot: the
/// caller only reaches this path with a live registry entry.
fn synthesized_stored(
    bot: &RegisteredBotInner,
    env: &str,
    visibility: &str,
    previous: Option<&StoredBotProfile>,
) -> StoredBotProfile {
    let capabilities: &BotCapabilities = &bot.capabilities;
    StoredBotProfile {
        record: PersistedCapabilities {
            registration_env: Some(env.to_string()),
            bot_id: bot.bot_id.clone(),
            name: capabilities.name.clone(),
            summary: capabilities.summary.clone(),
            domains: capabilities.domains.clone(),
            skills: capabilities.skills.clone(),
            scopes: capabilities.scopes.clone(),
            binding_channels: capabilities.binding_channels.clone(),
            token: bot.session_token.clone(),
            registered_at: unix_millis(),
            hidden: false,
            created_by: bot.created_by.clone(),
            visibility: if visibility.is_empty() {
                None
            } else {
                Some(visibility.to_string())
            },
            agent_code: capabilities.agent_code.clone(),
            agent_token: capabilities.agent_token.clone(),
            user_visibility: bot.user_visibility,
            friend_ext: bot.friend_ext.clone(),
            friend_check_in_strategy: bot.friend_check_in_strategy,
        },
        avatar_url: previous.and_then(|stored| stored.avatar_url.clone()),
        agent_card: previous.and_then(|stored| stored.agent_card.clone()),
        agent_card_revision: previous.map_or(0, |stored| stored.agent_card_revision),
        bot_policy: None,
    }
}

impl MemoryBotRepo {
    /// The registration write gate shared with Memory Group admission.
    ///
    /// Consumers hold this gate while committing a public Group, then call
    /// [`BotPolicyRepoPort::facts`], which must not re-acquire it.
    pub fn policy_write_gate(&self) -> std::sync::Arc<tokio::sync::Mutex<()>> {
        std::sync::Arc::clone(&self.record_write_lock)
    }

    /// Read the durable record only for identities that may be policy
    /// targets: complete local IDs from the Bot namespace.
    async fn read_policy_candidate(
        &self,
        id: &str,
    ) -> ServiceResult<Option<StoredBotProfile>> {
        if id.starts_with("human_") || !Self::is_local_profile_id(id) {
            return Ok(None);
        }
        self.read_stored_profile(id).await
    }
}

#[async_trait]
impl BotPolicyRepoPort for MemoryBotRepo {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        if ids.is_empty() {
            return Ok(Vec::new());
        }
        if ids.len() > POLICY_BATCH {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "bot_policy batches carry at most {POLICY_BATCH} ids; got {}",
                    ids.len()
                ),
                request_id: None,
            });
        }
        let mut keys = ids.to_vec();
        keys.sort_unstable();
        keys.dedup();
        let env = resolve_env();

        // Decide which IDs need the durable record: unloaded hot policies and
        // every cold identity (the file is its registration proof).
        let mut need_disk = Vec::new();
        {
            let profiles = self.profiles.read().await;
            let bots = self.bots.read().await;
            let deleted = self.deleted_bot_ids.read().await;
            for id in &keys {
                let live = live_bot(&bots, &deleted, &env, id).is_some();
                if !live || profiles.policy_record(&env, id)?.is_none() {
                    need_disk.push(id.clone());
                }
            }
        }
        let mut disk = HashMap::with_capacity(need_disk.len());
        for id in need_disk {
            disk.insert(id.clone(), self.read_policy_candidate(&id).await?);
        }

        let mut profiles = self.profiles.write().await;
        let bots = self.bots.read().await;
        let deleted = self.deleted_bot_ids.read().await;
        let mut facts = Vec::new();
        for id in &keys {
            let stored = disk.get(id).and_then(Option::as_ref);
            let live = live_bot(&bots, &deleted, &env, id).is_some();
            if !live {
                // Only a same-environment positive registration is cold.
                let Some(stored) = stored.filter(|stored| {
                    stored.record.registration_env.as_deref() == Some(env.as_str())
                }) else {
                    continue;
                };
                if let Some(policy) = &stored.bot_policy {
                    validate_stored_policy(&stored.record, policy)?;
                }
            }
            if profiles.policy_record(&env, id)?.is_none() {
                let Some(policy) = stored
                    .filter(|stored| {
                        stored.record.registration_env.as_deref() == Some(env.as_str())
                    })
                    .and_then(|stored| stored.bot_policy.clone())
                else {
                    continue;
                };
                profiles.stage_policy_load(&env, id, policy)?;
            }
            if let Some(policy) = profiles.policy_record(&env, id)? {
                facts.push(BotPolicyFact {
                    id: id.clone(),
                    granted: policy_usage(policy)?,
                });
            }
        }
        Ok(facts)
    }

    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64> {
        Ok(self.profiles.read().await.registration_epoch(&resolve_env(), id))
    }

    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        let env = resolve_env();
        let _record = self.record_write_lock.lock().await;
        let mut profiles = self.profiles.write().await;
        if profiles.registration_epoch(&env, id) != epoch {
            return Ok(PolicyWrite::Conflict);
        }
        let bots = self.bots.read().await;
        let deleted = self.deleted_bot_ids.read().await;
        let live = live_bot(&bots, &deleted, &env, id);

        // A live Bot whose policy is already loaded returns it untouched.
        if live.is_some() {
            if let Some(policy) = profiles.policy_record(&env, id)? {
                return Ok(PolicyWrite::Saved(policy_usage(policy)?));
            }
        }

        let stored = self.read_policy_candidate(id).await?;
        let matching = stored
            .as_ref()
            .filter(|stored| stored.record.registration_env.as_deref() == Some(env.as_str()));

        let Some(bot) = live else {
            // Cold: the same-environment durable registration is required.
            let Some(stored) = matching else {
                return Ok(PolicyWrite::Missing);
            };
            if let Some(policy) = stored.bot_policy.clone() {
                profiles.stage_policy_load(&env, id, policy)?;
                let policy = profiles
                    .policy_record(&env, id)?
                    .ok_or_else(super::permission_profile::policy_corrupt)?;
                return Ok(PolicyWrite::Saved(policy_usage(policy)?));
            }
            let value = initial_usage(&effective_visibility(Some(stored), None));
            let mut staged = profiles.clone();
            staged.stage_policy_seed(&env, id, value, "system")?;
            let mut updated = stored.clone();
            updated.bot_policy = staged.policy_record(&env, id)?.cloned();
            self.write_stored_profile(id, &updated).await?;
            *profiles = staged;
            return Ok(PolicyWrite::Saved(value));
        };
        // Restore a durable policy that was not yet in the shared state
        // (restart, reconnect or eviction). It is never reinitialized.
        if let Some(policy) = matching.and_then(|stored| stored.bot_policy.clone()) {
            profiles.stage_policy_load(&env, id, policy)?;
            let policy = profiles
                .policy_record(&env, id)?
                .ok_or_else(super::permission_profile::policy_corrupt)?;
            return Ok(PolicyWrite::Saved(policy_usage(policy)?));
        }
        // A durable record without a policy (legacy or partial) seeds from its
        // original visibility; the live value is the fallback.
        let has_record = matching.is_some();
        let visibility = effective_visibility(matching, Some(bot));
        let value = initial_usage(&visibility);
        let mut staged = profiles.clone();
        staged.stage_policy_seed(&env, id, value, "system")?;
        let mut updated = match stored {
            Some(stored) if has_record => stored,
            previous => synthesized_stored(bot, &env, &visibility, previous.as_ref()),
        };
        updated.bot_policy = staged.policy_record(&env, id)?.cloned();
        self.write_stored_profile(id, &updated).await?;
        *profiles = staged;
        Ok(PolicyWrite::Saved(value))
    }

    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite> {
        let env = resolve_env();
        let _record = self.record_write_lock.lock().await;
        let mut profiles = self.profiles.write().await;
        if profiles.registration_epoch(&env, &change.id) != epoch {
            return Ok(PolicyWrite::Conflict);
        }
        let bots = self.bots.read().await;
        let deleted = self.deleted_bot_ids.read().await;
        let live = live_bot(&bots, &deleted, &env, &change.id);
        let stored = self.read_policy_candidate(&change.id).await?;
        let matching = stored
            .as_ref()
            .filter(|stored| stored.record.registration_env.as_deref() == Some(env.as_str()));

        if live.is_none() && matching.is_none() {
            return Ok(PolicyWrite::Missing);
        }

        let mut staged = profiles.clone();
        if staged.policy_record(&env, &change.id)?.is_none() {
            if let Some(policy) = matching.and_then(|stored| stored.bot_policy.clone()) {
                staged.stage_policy_load(&env, &change.id, policy)?;
            }
        }
        let value = staged.stage_policy_write(&env, &change.id, change.value, &change.actor)?;
        let policy = staged.policy_record(&env, &change.id)?.cloned();

        let mut updated = match (matching, live) {
            (Some(stored), _) => stored.clone(),
            (None, Some(bot)) => synthesized_stored(
                bot,
                &env,
                &effective_visibility(None, Some(bot)),
                stored.as_ref(),
            ),
            (None, None) => return Ok(PolicyWrite::Missing),
        };
        updated.bot_policy = policy;
        self.write_stored_profile(&change.id, &updated).await?;
        *profiles = staged;
        Ok(PolicyWrite::Saved(value))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_service_api::port::repo::BotRepoPort;
    use std::time::{Duration, Instant};

    fn public_bot() -> BotCapabilities {
        BotCapabilities {
            visibility: "public".into(),
            ..Default::default()
        }
    }

    #[tokio::test]
    async fn loaded_policy_survives_eviction_and_cold_writes_keep_the_registration() {
        let dir = tempfile::tempdir().unwrap();
        let repo = MemoryBotRepo::with_base_dir(dir.path().into());
        repo.register_with_owner_and_token("bot".into(), public_bot(), "owner", "tok")
            .await
            .unwrap();
        assert_eq!(repo.ensure("bot").await.unwrap(), PolicyWrite::Saved(true));

        // Evict the runtime registration without retiring it.
        {
            let mut bots = repo.bots.write().await;
            let bot = bots.get_mut("bot").unwrap();
            bot.session_token = None;
            bot.ws_connection = None;
            bot.last_heartbeat = Instant::now() - Duration::from_secs(600);
        }
        repo.cleanup_expired().await;
        assert!(repo.get("bot").await.is_none(), "evicted from the live map");

        assert_eq!(
            repo.facts(&["bot".into()]).await.unwrap(),
            vec![BotPolicyFact { id: "bot".into(), granted: true }],
        );
        assert_eq!(
            repo.save(&PolicyChange { id: "bot".into(), actor: "alice".into(), value: false })
                .await
                .unwrap(),
            PolicyWrite::Saved(false),
        );
        assert_eq!(repo.ensure("bot").await.unwrap(), PolicyWrite::Saved(false));

        let record: serde_json::Value = serde_json::from_slice(
            &std::fs::read(dir.path().join("bot/bot.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(record["token"], "tok");
        assert_eq!(record["registration_env"], bcs_config::resolve_env_str());
        assert_eq!(
            record["bot_policy"]["rules_template"]["allow_public_workflow_usage"],
            serde_json::json!(false),
        );
    }

    #[test]
    fn cancelled_policy_save_never_publishes_or_replaces_the_record() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("bot/bot.json");
        let runtime = tokio::runtime::Builder::new_current_thread()
            .max_blocking_threads(1)
            .enable_all()
            .build()
            .unwrap();
        runtime.block_on(async {
            let repo = MemoryBotRepo::with_base_dir(dir.path().into());
            repo.register_with_owner_and_token("bot".into(), public_bot(), "owner", "tok")
                .await
                .unwrap();
            assert_eq!(repo.ensure("bot").await.unwrap(), PolicyWrite::Saved(true));
            let before = std::fs::read(&path).unwrap();

            // Occupy the only blocking worker so the save's fallible file
            // preparation queues predictably.
            let (started_tx, started_rx) = std::sync::mpsc::channel();
            let (release_tx, release_rx) = std::sync::mpsc::channel();
            let blocker = tokio::task::spawn_blocking(move || {
                started_tx.send(()).unwrap();
                release_rx.recv().unwrap();
            });
            started_rx.recv().unwrap();
            let change = PolicyChange {
                id: "bot".into(),
                actor: "alice".into(),
                value: false,
            };
            let mut save = tokio_test::task::spawn(repo.save(&change));
            tokio_test::assert_pending!(save.poll());
            drop(save);
            release_tx.send(()).unwrap();
            blocker.await.unwrap();

            // Neither the in-memory policy nor the durable record moved.
            assert_eq!(repo.ensure("bot").await.unwrap(), PolicyWrite::Saved(true));
            assert_eq!(std::fs::read(&path).unwrap(), before);
        });
    }
}

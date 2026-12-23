//! Shared runtime PermissionProfile state on the same
//! [`MemoryBotRepo`] Arc (bot-authority plan 4.3a).
//!
//! The one `MemoryBotRepo` carries profile records, separate
//! `(env, bot_id)` indexes for `default` and `bot_policy` and a u64 ID
//! allocator (starting at 1). The wildcard/revision/
//! digest rules MIRROR the SQL store's
//! `ensure_default_profile` (D12 rule 2: an existing
//! default is never overwritten or re-revisioned).
//!
//! Atomicity: the trusted-registration composite stages
//! the profile inside a CLONE of this state and swaps the
//! clone inside its single write-guard span
//! (Task-2/3 pattern) — a failed registration publishes
//! neither a profile nor an allocator update, and the
//! profile port is never called under a state lock.

use std::collections::{BTreeMap, HashMap, HashSet};

use async_trait::async_trait;
use bcs_domain::edge_permission::{PermissionProfile, ProfileStatus};
use bcs_service_api::port::repo::PermissionProfileRepoPort;
use bcs_service_api::types::bot_policy::{merge_policy, policy_value, POLICY_NAME};
use bcs_service_api::{ServiceError, ServiceResult};
use tokio::sync::RwLock;

use bcs_config::resolve_env_str as resolve_env;

use super::MemoryBotRepo;
use crate::ownership as crate_ownership;

/// Wildcard-allow rules of the seeded default profile —
/// the same bytes the SQL store seeds (`D12 rule 2`
/// parity).
pub(crate) const WILDCARD_ALLOW: &str =
    bcs_edge_permission_store::lifecycle::TRUSTED_DEFAULT_RULES;

/// One shared profile state bucket. `next_id` starts at 1
/// and grows once per committed record.
#[derive(Debug, Clone)]
pub struct MemoryProfileState {
    records: BTreeMap<u64, PermissionProfile>,
    /// `(env, bot_id)` → profile id of the active default.
    active_default: HashMap<(String, String), u64>,
    /// `(env, bot_id)` → id of the active `bot_policy` profile. Kept
    /// separate from `active_default`: the reserved policy is never a runtime
    /// template and never counts as the Bot's default.
    active_policy: HashMap<(String, String), u64>,
    // Requests cannot survive a process restart. Advance on retirement even
    // for legacy registrations without a policy row, not on ownership changes.
    registration_epochs: HashMap<(String, String), u64>,
    next_id: u64,
}

impl Default for MemoryProfileState {
    fn default() -> Self {
        Self {
            records: BTreeMap::new(),
            active_default: HashMap::new(),
            active_policy: HashMap::new(),
            registration_epochs: HashMap::new(),
            next_id: 1,
        }
    }
}

pub(super) fn policy_corrupt() -> ServiceError {
    ServiceError::InternalError("invalid bot_policy".into())
}

/// The stored policy boolean. Identity and JSON shape are validated first, so
/// corrupt state is an error rather than a silent `false`.
pub(super) fn policy_usage(profile: &PermissionProfile) -> ServiceResult<bool> {
    let raw = serde_json::to_string(&profile.rules_template).map_err(|_| policy_corrupt())?;
    policy_value(Some(&raw))?.ok_or_else(policy_corrupt)
}

fn validate_policy_identity(
    profile: &PermissionProfile,
    env: &str,
    bot_id: &str,
) -> ServiceResult<()> {
    if profile.bot_id != bot_id
        || profile.env != env
        || profile.name != POLICY_NAME
        || profile.is_default
        || profile.status != ProfileStatus::Active
    {
        return Err(policy_corrupt());
    }
    policy_usage(profile)?;
    Ok(())
}

fn sha256_hex(input: &str) -> String {
    use sha2::{Digest, Sha256};
    hex::encode(Sha256::digest(input.as_bytes()))
}

/// Exact rules text of an inert policy tombstone (mirrors the SQL store's
/// `RETIRED_POLICY_RULES`).
pub(super) const RETIRED_POLICY_RULES: &str =
    bcs_edge_permission_store::lifecycle::RETIRED_POLICY_RULES;

fn retired_policy_digest() -> String {
    sha256_hex(RETIRED_POLICY_RULES)
}

/// The retained (any-status) policy row of one `(env, bot_id)`.
fn policy_rows<'a>(
    records: &'a BTreeMap<u64, PermissionProfile>,
    env: &str,
    bot_id: &str,
) -> Vec<(u64, &'a PermissionProfile)> {
    records
        .iter()
        .filter(|(_, record)| {
            record.env == env
                && record.bot_id == bot_id
                && record.name == POLICY_NAME
                && !record.is_default
        })
        .map(|(id, record)| (*id, record))
        .collect()
}

/// A fresh policy record in the same canonical text shape the SQL seed uses.
pub(super) fn policy_record_for_value(
    env: &str,
    bot_id: &str,
    id: u64,
    value: bool,
    actor: &str,
) -> ServiceResult<PermissionProfile> {
    let Some(raw) = merge_policy(None, value)? else {
        return Err(policy_corrupt());
    };
    Ok(PermissionProfile {
        permission_profile_id: id,
        bot_id: bot_id.to_string(),
        env: env.to_string(),
        name: POLICY_NAME.to_string(),
        description: None,
        rules_template: serde_json::from_str(&raw).map_err(|_| policy_corrupt())?,
        revision: 1,
        digest: sha256_hex(&raw),
        is_default: false,
        status: ProfileStatus::Active,
        created_by: actor.to_string(),
        updated_by: Some(actor.to_string()),
    })
}

impl MemoryProfileState {
    pub(super) fn registration_epoch(&self, env: &str, id: &str) -> u64 {
        self.registration_epochs.get(&(env.into(), id.into())).copied().unwrap_or(0)
    }

    /// FIXTURE surface: point the active-default index at
    /// a missing record so the composite's staged profile
    /// step deterministically fails on a corrupt state.
    pub fn corrupt_active_default(
        &mut self,
        env: &str,
        bot_id: &str,
        fake_id: u64,
    ) {
        self.active_default
            .insert((env.to_string(), bot_id.to_string()), fake_id);
    }

    /// FIXTURE surface: clear corrupt index entries.
    pub fn repair(&mut self) {
        let records = &self.records;
        self.active_default
            .retain(|_key, id| records.contains_key(id));
        self.active_policy
            .retain(|_key, id| records.contains_key(id));
    }

    /// The active `bot_policy` record for one `(env, bot_id)`.
    ///
    /// A missing index is `None`. A dangling index or a record whose
    /// identity/name/flag/status differs from the expected profile is corrupt
    /// state and stays an error.
    pub(super) fn policy_record<'a>(
        &'a self,
        env: &str,
        bot_id: &str,
    ) -> ServiceResult<Option<&'a PermissionProfile>> {
        let Some(id) = self
            .active_policy
            .get(&(env.to_string(), bot_id.to_string()))
        else {
            return Ok(None);
        };
        let record = self.records.get(id).ok_or_else(policy_corrupt)?;
        validate_policy_identity(record, env, bot_id)?;
        Ok(Some(record))
    }

    /// Restore a durable policy into the shared allocator.
    ///
    /// The disk id is not reused: the in-process allocator always hands out a
    /// new id, and an already-loaded policy keeps its current record.
    pub(super) fn stage_policy_load(
        &mut self,
        env: &str,
        bot_id: &str,
        mut profile: PermissionProfile,
    ) -> ServiceResult<u64> {
        validate_policy_identity(&profile, env, bot_id)?;
        let key = (env.to_string(), bot_id.to_string());
        if let Some(id) = self.active_policy.get(&key) {
            let record = self.records.get(id).ok_or_else(policy_corrupt)?;
            validate_policy_identity(record, env, bot_id)?;
            return Ok(*id);
        }
        let id = self.next_id;
        self.next_id = id
            .checked_add(1)
            .ok_or_else(|| ServiceError::InternalError("permission profile id overflow".into()))?;
        profile.permission_profile_id = id;
        self.records.insert(id, profile);
        self.active_policy.insert(key, id);
        Ok(id)
    }

    /// Seed a missing policy once; an existing record is returned untouched.
    ///
    /// A non-indexed retained row (a tombstone, or a duplicate history) is
    /// corrupt state: GET/backfill/PATCH never resurrect it by seeding a
    /// sibling row. Same-ID re-registration uses
    /// [`Self::stage_policy_reactivate`] instead.
    pub(super) fn stage_policy_seed(
        &mut self,
        env: &str,
        bot_id: &str,
        value: bool,
        actor: &str,
    ) -> ServiceResult<u64> {
        let key = (env.to_string(), bot_id.to_string());
        if let Some(id) = self.active_policy.get(&key) {
            let record = self.records.get(id).ok_or_else(policy_corrupt)?;
            validate_policy_identity(record, env, bot_id)?;
            return Ok(*id);
        }
        if !policy_rows(&self.records, env, bot_id).is_empty() {
            return Err(policy_corrupt());
        }
        let id = self.next_id;
        self.next_id = id
            .checked_add(1)
            .ok_or_else(|| ServiceError::InternalError("permission profile id overflow".into()))?;
        self.records
            .insert(id, policy_record_for_value(env, bot_id, id, value, actor)?);
        self.active_policy.insert(key, id);
        Ok(id)
    }

    /// Seed the policy of a brand-new registration.
    ///
    /// Unlike [`Self::stage_policy_seed`], a retained record for the same key
    /// (active OR tombstoned) BLOCKS the registration: a new identity must
    /// never silently adopt an old value. Same-ID reactivation uses
    /// [`Self::stage_policy_reactivate`] instead.
    pub(super) fn stage_policy_initialize(
        &mut self,
        env: &str,
        bot_id: &str,
        value: bool,
        actor: &str,
    ) -> ServiceResult<u64> {
        if !policy_rows(&self.records, env, bot_id).is_empty() {
            return Err(ServiceError::Conflict(
                "a retained bot_policy row blocks a new registration; it is never adopted"
                    .into(),
            ));
        }
        let id = self.next_id;
        self.next_id = id
            .checked_add(1)
            .ok_or_else(|| ServiceError::InternalError("permission profile id overflow".into()))?;
        self.records
            .insert(id, policy_record_for_value(env, bot_id, id, value, actor)?);
        self.active_policy.insert((env.to_string(), bot_id.to_string()), id);
        Ok(id)
    }

    /// Invalidate the active policy of a retiring Bot.
    ///
    /// The record keeps its ID but becomes inert (`status = Deleted`, empty
    /// object rules, real digest, revision + 1). The active index drops it,
    /// so reads see no policy until same-ID reactivation.
    pub(super) fn stage_policy_retire(
        &mut self,
        env: &str,
        bot_id: &str,
    ) -> ServiceResult<()> {
        let key = (env.to_string(), bot_id.to_string());
        let epoch = self.registration_epochs.entry(key.clone()).or_default();
        *epoch = epoch.checked_add(1).ok_or_else(policy_corrupt)?;
        let Some(id) = self.active_policy.get(&key).copied() else {
            return Ok(());
        };
        let record = self.records.get_mut(&id).ok_or_else(policy_corrupt)?;
        validate_policy_identity(record, env, bot_id)?;
        record.status = ProfileStatus::Deleted;
        record.rules_template = serde_json::from_str(RETIRED_POLICY_RULES)
            .map_err(|_| policy_corrupt())?;
        record.revision = record.revision.checked_add(1).ok_or_else(|| {
            ServiceError::InternalError("bot_policy revision overflow".into())
        })?;
        record.digest = retired_policy_digest();
        record.updated_by = Some("system".to_string());
        self.active_policy.remove(&key);
        Ok(())
    }

    /// Reactivate the retained tombstone of a same-ID registration.
    ///
    /// The original row ID is reused, revision moves, and the JSON/digest are
    /// rebuilt from the NEW registration's visibility — the old keys never
    /// come back. A residual ACTIVE row or duplicate history is refused.
    pub(super) fn stage_policy_reactivate(
        &mut self,
        env: &str,
        bot_id: &str,
        value: bool,
        actor: &str,
    ) -> ServiceResult<u64> {
        let key = (env.to_string(), bot_id.to_string());
        if self.active_policy.contains_key(&key) {
            return Err(ServiceError::Conflict(
                "same-ID reactivation cannot adopt a residual active bot_policy".into(),
            ));
        }
        let rows = policy_rows(&self.records, env, bot_id);
        let id = match rows.as_slice() {
            [] => return self.stage_policy_initialize(env, bot_id, value, actor),
            [(id, record)] => {
                if record.status != ProfileStatus::Deleted {
                    return Err(policy_corrupt());
                }
                *id
            }
            _ => {
                return Err(ServiceError::Conflict(
                    "multiple retained bot_policy rows block same-ID reactivation".into(),
                ))
            }
        };
        let raw = merge_policy(None, value)?
            .ok_or_else(|| ServiceError::InternalError("invalid bot_policy seed".into()))?;
        let record = self.records.get_mut(&id).ok_or_else(policy_corrupt)?;
        record.status = ProfileStatus::Active;
        record.rules_template =
            serde_json::from_str(&raw).map_err(|_| policy_corrupt())?;
        record.revision = record.revision.checked_add(1).ok_or_else(|| {
            ServiceError::InternalError("bot_policy revision overflow".into())
        })?;
        record.digest = sha256_hex(&raw);
        record.updated_by = Some(actor.to_string());
        self.active_policy.insert(key, id);
        Ok(id)
    }

    /// Write the Owner-requested boolean into the shared policy record.
    ///
    /// The value is always written explicitly (including `false`); unknown
    /// keys survive through [`merge_policy`], and an existing id keeps its
    /// identity while revision, digest and updater move. Returns the stored
    /// boolean.
    pub(super) fn stage_policy_write(
        &mut self,
        env: &str,
        bot_id: &str,
        value: bool,
        actor: &str,
    ) -> ServiceResult<bool> {
        let key = (env.to_string(), bot_id.to_string());
        let Some(id) = self.active_policy.get(&key).copied() else {
            let id = self.next_id;
            self.next_id = id.checked_add(1).ok_or_else(|| {
                ServiceError::InternalError("permission profile id overflow".into())
            })?;
            self.records
                .insert(id, policy_record_for_value(env, bot_id, id, value, actor)?);
            self.active_policy.insert(key, id);
            return Ok(value);
        };
        let record = self.records.get(&id).cloned().ok_or_else(policy_corrupt)?;
        validate_policy_identity(&record, env, bot_id)?;
        let raw = serde_json::to_string(&record.rules_template).map_err(|_| policy_corrupt())?;
        let Some(raw) = merge_policy(Some(&raw), value)? else {
            return policy_usage(&record);
        };
        let mut updated = record;
        updated.rules_template =
            serde_json::from_str(&raw).map_err(|_| policy_corrupt())?;
        updated.revision = updated.revision.checked_add(1).ok_or_else(|| {
            ServiceError::InternalError("bot_policy revision overflow".into())
        })?;
        updated.digest = sha256_hex(&raw);
        updated.updated_by = Some(actor.to_string());
        self.records.insert(id, updated);
        Ok(value)
    }

    /// FIXTURE surface: number of records for one
    /// (env, bot).
    pub fn records_for_bot(&self, env: &str, bot_id: &str) -> usize {
        self.records
            .values()
            .filter(|record| {
                record.env == env && record.bot_id == bot_id
            })
            .count()
    }

    /// FIXTURE surface: total record count.
    pub fn record_count(&self) -> usize {
        self.records.len()
    }

    /// FIXTURE surface: next allocated id (unchanged by a
    /// failed registration).
    pub fn next_id_for_check(&self) -> u64 {
        self.next_id
    }

    /// The active default profile id, if any.
    fn active_default_id(&self, bot_id: &str, env: &str) -> Option<u64> {
        self.active_default
            .get(&(env.to_string(), bot_id.to_string()))
            .copied()
    }

    /// The default profile record; `Err` when the index
    /// references a missing record (corrupt state — the
    /// composite treats that as a staging failure and
    /// commits nothing).
    fn default_record(
        &self,
        bot_id: &str,
        env: &str,
    ) -> Option<PermissionProfile> {
        let id = self.active_default_id(bot_id, env)?;
        self.records.get(&id).cloned()
    }
}

impl MemoryBotRepo {
    /// The shared atomic profile-state boundary. Contract
    /// fixtures drive the SAME fields the production
    /// composites and the runtime port use; this accessor
    /// is the fixture surface, not an application API.
    pub fn profile_state(&self) -> &RwLock<MemoryProfileState> {
        &self.profiles
    }
}

/// Stage (temporary) default-profile insertion on a CLONE of
/// the state — used by the registration composite inside its
/// single write-guard span. Reuses an existing default (D12
/// rule 2), allocates from the same allocator otherwise, and
/// fails on a corrupt index without publishing anything.
pub(super) fn stage_default_profile(
    staged: &mut MemoryProfileState,
    bot_id: &str,
    env: &str,
) -> ServiceResult<()> {
    if let Some(id) = staged.active_default_id(bot_id, env) {
        if staged.records.contains_key(&id) {
            return Ok(()); // reuse; never overwrite
        }
        return Err(crate_ownership::initialization_invalid_public(
            "profile state corrupted: active-default index \
             references a missing record",
        ));
    }
    let id = staged.next_id;
    staged
        .records
        .insert(id, default_profile_record(bot_id, env, id));
    staged
        .active_default
        .insert((env.to_string(), bot_id.to_string()), id);
    staged.next_id = id + 1;
    Ok(())
}

fn default_profile_record(
    bot_id: &str,
    env: &str,
    id: u64,
) -> PermissionProfile {
    PermissionProfile {
        permission_profile_id: id,
        bot_id: bot_id.to_string(),
        env: env.to_string(),
        name: bcs_edge_permission_store::lifecycle::TRUSTED_DEFAULT_PROFILE_NAME
            .to_string(),
        description: None,
        rules_template: serde_json::from_str(WILDCARD_ALLOW)
            .expect("wildcard rules JSON is fixed"),
        revision: 1,
        digest: bcs_edge_permission_store::lifecycle::default_rules_digest(),
        is_default: true,
        status: ProfileStatus::Active,
        created_by: "system".to_string(),
        updated_by: None,
    }
}

#[async_trait]
impl PermissionProfileRepoPort for MemoryBotRepo {
    /// Idempotent: a committed default is reused with its
    /// original id, revision, digest and rules (D12 rule 2).
    async fn ensure_default_profile(
        &self,
        bot_id: &str,
        env: &str,
    ) -> ServiceResult<u64> {
        let mut state = self.profiles.write().await;
        if let Some(existing) = state.default_record(bot_id, env) {
            return Ok(existing.permission_profile_id);
        }
        let id = state.next_id;
        state.records.insert(id, default_profile_record(bot_id, env, id));
        state
            .active_default
            .insert((env.to_string(), bot_id.to_string()), id);
        state.next_id = id + 1;
        Ok(id)
    }

    async fn get_active_default(
        &self,
        bot_id: &str,
        env: &str,
    ) -> Option<PermissionProfile> {
        let state = self.profiles.read().await;
        state.default_record(bot_id, env)
    }

    /// Bump rules/revision/digest in the SAME state; the
    /// profile id never changes (D12 rule 2).
    async fn upsert_revision(
        &self,
        profile: PermissionProfile,
    ) -> ServiceResult<()> {
        let mut state = self.profiles.write().await;
        let Some(existing) = state
            .records
            .get_mut(&profile.permission_profile_id)
        else {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "unknown permission profile id {}",
                    profile.permission_profile_id
                ),
                request_id: None,
            });
        };
        // Guard by the STORED row's name, never the caller-supplied one: the
        // reserved policy is frozen against ordinary template edits.
        if existing.name == POLICY_NAME {
            return Err(ServiceError::InternalError(
                "the reserved bot_policy profile is not a runtime template".into(),
            ));
        }
        existing.rules_template = profile.rules_template;
        existing.revision = profile.revision;
        existing.digest = profile.digest;
        existing.updated_by = profile.updated_by;
        Ok(())
    }

    async fn policy_profile_ids(
        &self,
        ids: &[u64],
    ) -> ServiceResult<HashSet<u64>> {
        let state = self.profiles.read().await;
        Ok(state
            .records
            .iter()
            .filter(|(id, record)| {
                ids.contains(*id)
                    && record.name == POLICY_NAME
            })
            .map(|(id, _)| *id)
            .collect())
    }
}

/// Runtime-consumable default read without the port trait
/// machinery (single-record projection used by tests).
#[allow(dead_code)]
pub(crate) async fn active_default(
    repo: &MemoryBotRepo,
    bot_id: &str,
) -> Option<PermissionProfile> {
    let env = resolve_env();
    repo.get_active_default(bot_id, &env).await
}

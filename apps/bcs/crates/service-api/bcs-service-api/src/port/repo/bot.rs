use async_trait::async_trait;

use crate::core::registry::ConnectStreamError;
use crate::types::{
    ActorStatus, AgentCredentials, BotCapabilities, EnsureHumanResult,
    RegisteredBot, ServiceResult,
};

/// Transitional repository contract for bot registry state implementations.
///
/// This is an outbound port for `BotCore`. It currently includes both
/// persistence primitives and process-local runtime connection primitives
/// because the legacy registry stored both concerns behind one boundary.
/// Implementations live in store crates and own DB/cache/file/memory details.
/// Follow-up refactors should split runtime connection/session state into a
/// separate port before treating this as a narrow persistence-only repository.
#[async_trait]
pub trait BotRepoPort: Send + Sync {
    /// Local stores retain affiliation as a fail-closed marker across restart.
    /// SQL stores already persist it atomically in the Bot row.
    async fn persist_provider_affiliation(&self, _record: &crate::bot_provider::BotProviderRecord) -> ServiceResult<()> { Ok(()) }
    async fn local_provider_affiliation(&self, _id: &str) -> ServiceResult<bool> { Ok(false) }
    /// Authoritative, read-only Agent registration lookup in the current BCN
    /// environment. Ignore process-local cache/heartbeat and Bot enabled state;
    /// exclude tombstones and non-Bot actors. Return Conflict on ambiguity and
    /// preserve storage/decoding failures. Provider fields reflect persisted
    /// affiliation (both null when absent), never credential payloads.
    async fn find_agent_registration(
        &self, _agent_code: &str,
    ) -> ServiceResult<Option<crate::types::AgentBotRegistration>> {
        Err(crate::types::ServiceError::InternalError("Agent registration lookup is not configured".into()))
    }

    /// Atomically create a registration identity only if no active OR deleted
    /// record exists. Existing rows, capabilities and credentials are untouched.
    /// Returns true only when created, false when already present. Read/write
    /// failures are errors; implementations must never use read-then-upsert.
    async fn create_registration_if_absent(
        &self, _bot_id: String, _capabilities: BotCapabilities,
        _created_by: &str, _token: &str,
    ) -> ServiceResult<bool> {
        Err(crate::types::ServiceError::InternalError("atomic registration creation is not configured".into()))
    }

    /// Trusted atomic registration with ownership initialization
    /// (bot authority spec §10.2).
    ///
    /// One store transaction commits: the Bot identity (created only
    /// when absent; existing active/deleted records are never
    /// updated, so a reused Bot ID never resets its owner), the
    /// Human for `initialization.owner_user_id` — the Human ACTOR
    /// row (`bcs_bots`) is ensured in the SAME transaction so the
    /// Task-2/3 human-existence guards accept the fresh owner —
    /// the approved owner edge, `ownership_version = 1`
    /// (never from a version-0 runtime path), the default runtime
    /// permission profile, the Provider gateway projection when the
    /// command needs one, and the `initialize` audit row. The
    /// owner is also the first `created_by`; later re-registrations
    /// or onboards only update their own fields and never reset the
    /// owner. Failure is all-or-nothing: everything unwritten, no
    /// token mapped, no cache publish and no runtime activation.
    ///
    /// `initialization.owner_user_id` comes only from a verified
    /// registration token; the mutation keeps the real initiator.
    async fn create_registration_if_absent_with_ownership(
        &self, _bot_id: String, _capabilities: BotCapabilities,
        _created_by: &str, _token: &str,
        _initialization: crate::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<bool> {
        Err(crate::types::ServiceError::InternalError("trusted ownership registration is not configured".into()))
    }

    /// Initialize ownership on an already-existing live Bot (governance
    /// backfill; never used for trusted registration, which uses
    /// [`Self::create_registration_if_absent_with_ownership`]).
    ///
    /// Returns the current owner view. When the Bot is already
    /// initialized (version > 0) nothing is written; a repeat by
    /// the SAME owner is idempotent and returns the CURRENT owner,
    /// while a different owner is REFUSED — a reused or transferred
    /// Bot ID never has its owner reset. Deleted IDs never
    /// resurrect ownership.
    async fn initialize_ownership(
        &self, _bot_id: &str, _owner_user_id: &str,
        _mutation: crate::types::bot_authority::AuthorityMutation,
    ) -> ServiceResult<crate::types::bot_authority::BotOwnershipView> {
        Err(crate::types::ServiceError::InternalError("ownership initialization is not configured".into()))
    }

    /// Provider-authenticated, create-only authority initialization. The application
    /// verifies Provider ownership of the Bot. Atomically initialize owner/version,
    /// initial managers and their Human actors/audit; version > 0 is never rewritten.
    /// This is not a replacement for Human edits or trusted-Service manager sync.
    async fn initialize_provider_authority(
        &self, _bot_id: &str,
        _initialization: crate::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<crate::types::bot_authority::BotOwnershipView> {
        Err(crate::ServiceError::InternalError("Provider authority initialization is not configured".into()))
    }

    /// Governance facts of ONE Bot for the bcs-admin
    /// ownership-backfill dry-run read (bot-authority spec
    /// §10.4/§10.5). Pure read over the SAME facts the
    /// [`Self::initialize_ownership`] guard checks — live
    /// state, `created_by`, the Human identity registry,
    /// the current version and the approved owner edges —
    /// so the dry-run classification and the apply write
    /// can never disagree about the world. `None` when the
    /// Bot is unknown; failures propagate.
    async fn ownership_governance_state(
        &self,
        _bot_id: &str,
    ) -> ServiceResult<Option<crate::types::bot_authority::BotOwnershipGovernance>> {
        Err(crate::types::ServiceError::InternalError("the ownership governance read is not configured".into()))
    }

    /// Atomic ordinary-Bot retirement (bot authority spec §7.1).
    /// Only physical Bot targets are supported. Human actors are rejected
    /// independently of caller authorization, including owners of live Bots.
    ///
    /// ONE transaction commits the Bot tombstone, the owner/
    /// manager edge revocation, the pending-transfer closure
    /// (system decision, fixed reason) and the `retire` audit —
    /// the real mutation actor is the audit initiator. This is
    /// the ordinary-retirement command; a Provider-managed Bot
    /// must go through `BotProviderRepoPort::retire_with_authority`
    /// instead (never chained one after the other). `Ok(true)`
    /// when this command executed the tombstone transition;
    /// `Ok(false)` when the Bot was already tombstoned
    /// (idempotent re-execution, no duplicate audit; the
    /// revocation/closure steps still run and are no-ops).
    async fn retire_with_authority(
        &self, _bot_id: &str,
        _mutation: crate::types::bot_authority::AuthorityMutation,
    ) -> ServiceResult<bool> {
        Err(crate::types::ServiceError::InternalError("bot retirement with authority is not configured".into()))
    }

    async fn register(&self, bot_id: String, capabilities: BotCapabilities) -> ServiceResult<()>;

    async fn register_with_owner_and_token(
        &self,
        bot_id: String,
        capabilities: BotCapabilities,
        created_by: &str,
        token: &str,
    ) -> ServiceResult<()> {
        let bot_id_for_followup = bot_id.clone();
        self.register(bot_id, capabilities).await?;
        self.save_created_by(&bot_id_for_followup, created_by, false)
            .await?;
        self.save_token(&bot_id_for_followup, token).await
    }

    /// Replace a bot's capabilities wholesale (including cleared/empty arrays).
    ///
    /// Unlike [`register`](Self::register), whose existing-bot merge skips
    /// empty `domains`/`skills`/`scopes`, this writes the given capabilities
    /// verbatim so a partial update that clears a field actually takes effect
    /// in the live registry. The default delegates to `register` for backward
    /// compatibility; stores that support wholesale replacement should
    /// override this to avoid the empty-array skip.
    async fn update_capabilities(
        &self,
        bot_id: &str,
        capabilities: BotCapabilities,
    ) -> ServiceResult<()> {
        self.register(bot_id.to_string(), capabilities).await
    }

    /// Renew a known registration heartbeat. The legacy payload is not
    /// retained and is no longer accepted on this internal port.
    async fn update_status(&self, bot_id: &str) -> bool;
    async fn get(&self, bot_id: &str) -> Option<RegisteredBot>;

    /// Read a Bot without hiding persistence failures.
    ///
    /// The compatibility default preserves existing repositories. Persistent
    /// repositories should override this method so application paths that
    /// distinguish "missing" from "store unavailable" can do so.
    async fn try_get(&self, bot_id: &str) -> ServiceResult<Option<RegisteredBot>> {
        Ok(self.get(bot_id).await)
    }

    /// Strict routing lookup; local stores may use a persisted, environment-scoped
    /// registration after heartbeat eviction. Does not establish caller identity.
    async fn try_get_for_delivery(&self, id: &str) -> ServiceResult<Option<RegisteredBot>> {
        self.try_get(id).await
    }

    /// Strict batch read (input order, deduplicated by bot_uuid,
    /// absent ids skipped): every persistence failure is an `Err`
    /// — never a silently omitted candidate. SQL stores SHOULD
    /// override with a real batched query instead of the strict
    /// per-id fallback below.
    async fn try_get_many(&self, bot_ids: &[String]) -> ServiceResult<Vec<RegisteredBot>> {
        let mut seen = std::collections::HashSet::new();
        let mut out = Vec::new();
        for bot_id in bot_ids {
            if !seen.insert(bot_id.as_str()) {
                continue;
            }
            if let Some(bot) = self.try_get(bot_id).await? {
                out.push(bot);
            }
        }
        Ok(out)
    }

    /// Registered physical Bots among these IDs. Persistent adapters read current-environment
    /// registrations directly, independent of heartbeat or process cache. Read errors propagate.
    async fn registered_bot_ids(&self, ids: &[String]) -> ServiceResult<std::collections::HashSet<String>> {
        Ok(self.try_get_many(ids).await?.into_iter().filter(|b| b.actor_kind == bcs_domain::ActorKind::Bot)
            .map(|b| b.bot_uuid).collect())
    }

    /// Like [`get`](Self::get) but also returns soft-deleted bots.
    ///
    /// Default implementation delegates to `get` (which excludes deleted bots),
    /// returning `None` for deleted bots; persistent stores override this to
    /// read the retained (soft-deleted) row so display-only callers can still
    /// resolve a removed bot's name snapshot.
    async fn get_including_deleted(&self, bot_id: &str) -> Option<RegisteredBot> {
        self.get(bot_id).await
    }
    async fn get_agent_credentials(&self, bot_id: &str) -> Option<AgentCredentials>;

    /// Set an in-memory extension field on a bot record by key.
    ///
    /// This is a process-local, non-persisted side channel for runtime
    /// attributes that do not belong in the persisted capabilities.
    ///
    /// Supported runtime keys include `"agent_token"`, the negotiated
    /// `"client_kind"`. Profile authorization is injected startup configuration.
    async fn add_bot_info(&self, _bot_id: &str, _key: &str, _value: String) {}

    /// Replace or clear one process-local runtime extension field.
    async fn set_bot_info(&self, bot_id: &str, key: &str, value: Option<String>) {
        if let Some(value) = value {
            self.add_bot_info(bot_id, key, value).await;
        }
    }

    /// Read an in-memory extension field set via [`add_bot_info`](Self::add_bot_info).
    async fn get_bot_info(&self, _bot_id: &str, _key: &str) -> Option<String> {
        None
    }

    async fn get_by_ids(&self, bot_ids: &[String]) -> Vec<RegisteredBot> {
        let mut seen = std::collections::HashSet::new();
        let mut results = Vec::new();
        for bot_id in bot_ids {
            if seen.insert(bot_id.as_str()) {
                if let Some(bot) = self.get(bot_id).await {
                    results.push(bot);
                }
            }
        }
        results
    }

    async fn list_active(&self) -> Vec<RegisteredBot>;
    async fn list_bots_by_creator(&self, created_by: &str) -> Vec<RegisteredBot>;

    /// Bounded, store-side ownership-migration candidates: live
    /// physical Bots whose stored creator matches `created_by`
    /// byte-for-byte and whose ownership is still uninitialized
    /// (`ownership_version = 0`), ordered by id and capped at
    /// `limit`. The `/bots/mine` legacy sweep reads ONLY this
    /// list, so a fully-migrated owner costs one indexed lookup
    /// instead of a per-Bot governance rescan of the whole
    /// creator backlist. Persistence failures must surface as
    /// errors — never collapse silently to an empty page.
    async fn list_uninitialized_bots_by_creator(
        &self,
        created_by: &str,
        limit: usize,
    ) -> ServiceResult<Vec<RegisteredBot>>;

    /// List Bots by creator without hiding persistence failures.
    ///
    /// The compatibility default preserves existing repositories. Persistent
    /// repositories should override this method for authorization paths that
    /// must distinguish "no owned Bots" from "ownership lookup unavailable".
    async fn try_list_bots_by_creator(
        &self,
        created_by: &str,
    ) -> ServiceResult<Vec<RegisteredBot>> {
        Ok(self.list_bots_by_creator(created_by).await)
    }

    async fn discover(&self, query: &str) -> Vec<RegisteredBot>;
    async fn find_by_skills(&self, skills: &[&str]) -> Vec<RegisteredBot>;
    async fn find_by_domains(&self, domains: &[&str]) -> Vec<RegisteredBot>;
    async fn find_by_scopes(&self, scopes: &[&str]) -> Vec<RegisteredBot>;

    async fn find_by_name(&self, name: &str) -> Vec<RegisteredBot> {
        let lower = name.to_lowercase();
        self.list_active()
            .await
            .into_iter()
            .filter(|b| {
                b.capabilities
                    .name
                    .as_ref()
                    .is_some_and(|n| n.to_lowercase().contains(&lower))
            })
            .collect()
    }

    async fn list_all_bots(&self) -> Vec<RegisteredBot> {
        self.list_active().await
    }

    async fn list_bots_by_name_and_cooperatable_with(
        &self,
        name: &str,
        bot_uuid: &str,
        cooperatable_only: bool,
        friend_uuids: &std::collections::HashSet<String>,
        offset: usize,
        limit: usize,
    ) -> (Vec<(RegisteredBot, bool)>, usize) {
        let bots = self.list_all_bots().await;
        let name_lower = name.to_lowercase();

        let filtered: Vec<(RegisteredBot, bool)> = bots
            .into_iter()
            .filter(|b| b.bot_uuid != bot_uuid)
            .filter(|b| {
                if !name.is_empty() {
                    b.capabilities
                        .name
                        .as_ref()
                        .map(|n| n.to_lowercase().contains(&name_lower))
                        .unwrap_or(false)
                } else {
                    true
                }
            })
            .filter_map(|b| {
                let is_friend = friend_uuids.contains(&b.bot_uuid);
                let vis = b.capabilities.visibility.as_str();
                if cooperatable_only {
                    if vis == "public" || is_friend {
                        Some((b, is_friend))
                    } else {
                        None
                    }
                } else if vis == "public" || vis == "protected" {
                    Some((b, is_friend))
                } else {
                    None
                }
            })
            .collect();

        let total = filtered.len();
        let page = filtered.into_iter().skip(offset).take(limit).collect();

        (page, total)
    }

    async fn unregister(&self, bot_id: &str) -> bool;

    /// Soft-delete a bot from default registry/query/token lookup paths.
    ///
    /// Implementations that do not have a separate soft-delete marker may
    /// remove process-local state, but persistent DB-backed implementations
    /// should mark `bcs_bots.is_deleted = 1` instead of deleting the row.
    async fn soft_delete(&self, bot_id: &str) -> bool {
        self.unregister(bot_id).await
    }

    async fn cleanup_expired(&self);
    async fn load_from_storage(&self, bot_id: &str) -> Option<BotCapabilities>;
    async fn save_to_storage(&self, bot_id: &str, caps: &BotCapabilities) -> ServiceResult<()>;

    /// Existing-only Bot profile write (bot-authority spec, bot-avatar plan
    /// Task 3): atomically replace the live record's stored capabilities and
    /// apply `update.avatar` to the record's dedicated avatar field in the
    /// same write/transaction boundary.
    ///
    /// The write targets an already-existing live record only — no INSERT
    /// and no upsert: a missing or soft-deleted target returns
    /// [`ProfileWrite::Missing`] and leaves storage untouched, and existing
    /// owner/token fields are never part of the statement. The runtime
    /// registry identity (`agent_code`/`agent_token`) is never part of the
    /// statement either and keeps its current stored and published values.
    /// `AvatarChange::Keep`
    /// must not appear in the storage `SET` clause, so a capabilities
    /// replacement cannot clear the stored avatar. Backends where an
    /// unchanged value reports zero affected rows (MySQL without
    /// found-rows semantics) must not misclassify those writes as `Missing`.
    async fn update_profile_existing(
        &self,
        _bot_id: &str,
        _update: crate::types::bot_profile::ExistingProfileUpdate,
    ) -> ServiceResult<crate::types::bot_profile::ProfileWrite> {
        Err(crate::types::ServiceError::InternalError(
            "bot profile update is not configured".into(),
        ))
    }

    /// Existing-only avatar write: apply one avatar transition to the live
    /// record's dedicated avatar field without touching any other field.
    ///
    /// Same existing-only contract as
    /// [`update_profile_existing`](Self::update_profile_existing):
    /// `Missing` writes nothing, `Keep` writes nothing for the avatar and
    /// only confirms the live record, and a `Set`/`Clear` of an already
    /// stored value still reports [`ProfileWrite::Updated`].
    async fn update_avatar_existing(
        &self,
        _bot_id: &str,
        _avatar: crate::types::bot_profile::AvatarChange,
    ) -> ServiceResult<crate::types::bot_profile::ProfileWrite> {
        Err(crate::types::ServiceError::InternalError(
            "bot avatar update is not configured".into(),
        ))
    }

    /// Batched avatar read (display face): the stored avatar URL for every
    /// requested Bot id, keyed in one map.
    ///
    /// The input is deduplicated and bounded (at most 256 distinct ids;
    /// more is an `InvalidOperation` error and an empty input queries
    /// nothing). The read keeps the repository's current environment
    /// isolation, excludes Human actor rows, and retains live and
    /// soft-deleted (tombstone display) Bot rows: a present `None` value is
    /// a record without an avatar, while an absent key resolved to no
    /// record.
    async fn read_avatar_batch(
        &self,
        _bot_ids: &[String],
    ) -> ServiceResult<crate::types::bot_profile::BotAvatarMap> {
        Err(crate::types::ServiceError::InternalError(
            "bot avatar batch read is not configured".into(),
        ))
    }

    async fn update_visibility(&self, bot_id: &str, visibility: &str) -> ServiceResult<()>;
    async fn set_hidden(&self, bot_id: &str, hidden: bool) -> ServiceResult<()>;

    async fn update_actor_status(&self, bot_id: &str, status: ActorStatus) -> ServiceResult<()> {
        let _ = (bot_id, status);
        Ok(())
    }

    async fn ensure_human_actor(
        &self,
        staff_no: &str,
        nick_name: &str,
    ) -> ServiceResult<EnsureHumanResult> {
        let _ = (staff_no, nick_name);
        Ok(EnsureHumanResult { created: false })
    }

    async fn list_legacy_bots_for_owner(
        &self,
        staff_no: &str,
        env: &str,
    ) -> ServiceResult<Vec<RegisteredBot>> {
        let _ = (staff_no, env);
        Ok(vec![])
    }

    async fn update_human_name(&self, staff_no: &str, new_name: &str) -> ServiceResult<()> {
        let _ = (staff_no, new_name);
        Ok(())
    }

    async fn has_been_onboarded(&self, bot_id: &str) -> bool;
    async fn save_created_by(
        &self,
        bot_id: &str,
        created_by: &str,
        overwrite: bool,
    ) -> ServiceResult<()>;
    async fn save_token(&self, bot_id: &str, token: &str) -> ServiceResult<()>;
    async fn load_token(&self, bot_id: &str) -> Option<String>;

    /// Read the current credential without hiding storage failures as absence.
    /// Missing/deleted identities return None. Legacy load_token is unchanged.
    async fn try_load_token(&self, _bot_id: &str) -> ServiceResult<Option<String>> {
        Err(crate::types::ServiceError::InternalError("fallible credential lookup is not configured".into()))
    }
    async fn find_bot_by_token(&self, token: &str) -> Option<String>;

    /// Find a bot by its dedicated `agent_code` column. Returns `bot_uuid` if
    /// found. Auth plugins can use this to resolve provider-registered bots
    /// whose `agent_code` was set to their `provider_bot_ref`.
    ///
    /// Default impl returns `None` so test/noop repos need not implement it.
    async fn query_agent_bots(&self, _query: &crate::types::agent_registration::AgentBotQuery) -> ServiceResult<Vec<crate::types::agent_registration::AgentBotRecord>> {
        Err(crate::types::ServiceError::InternalError("Agent Bot query is not configured".into()))
    }

    async fn lookup_bot_token(&self, _token: &str, _actor: Option<&str>) -> ServiceResult<Option<crate::types::agent_registration::AgentBotRecord>> {
        Err(crate::types::ServiceError::InternalError("Bot credential query is not configured".into()))
    }

    async fn find_bot_by_agent_code(&self, agent_code: &str) -> Option<String> {
        let _ = agent_code;
        None
    }

    async fn find_bot_by_binding_channel(
        &self,
        channel: &str,
        binding_key: &str,
    ) -> Option<String> {
        let _ = (channel, binding_key);
        None
    }

    async fn register_streaming_connection(&self, bot_id: String) -> Result<String, ()>;
    /// Connect or promote a streaming connection by `bot_id`, deciding
    /// atomically inside the store:
    /// - bot absent            → create with a fresh real token + attach ws
    /// - bot exists, MOCK token → promote: replace MOCK with a real token +
    ///   attach ws (and persist the real token back to `bcs_bots`)
    /// - bot exists, real token, no ws → `AlreadyRegistered` (anti-hijack)
    /// - bot exists, real token, ws present → `AlreadyConnected`
    ///
    /// Default impl delegates to [`register_streaming_connection`]
    /// (preserving legacy semantics for noop/test repos).
    async fn connect_or_promote_streaming(
        &self,
        bot_id: String,
    ) -> Result<String, ConnectStreamError> {
        let id = bot_id.clone();
        self.register_streaming_connection(bot_id)
            .await
            .map_err(|_| ConnectStreamError::AlreadyConnected(id))
    }
    async fn reconnect_streaming(&self, existing_token: String) -> Result<(String, String), ()>;
    async fn disconnect_streaming(&self, bot_id: &str);
    async fn is_connected(&self, bot_id: &str) -> bool;

    async fn is_effectively_online(&self, bot_id: &str) -> bool {
        if !self.is_connected(bot_id).await {
            return false;
        }
        match self.get(bot_id).await {
            Some(bot) => bot.status == ActorStatus::Online,
            None => false,
        }
    }

    async fn send_frame(&self, bot_id: &str, frame: String) -> Result<(), ()>;

    async fn send_request(
        &self,
        bot_id: &str,
        method: &str,
        params: serde_json::Value,
        timeout_ms: u64,
    ) -> Result<serde_json::Value, String> {
        let _ = (bot_id, method, params, timeout_ms);
        Err("send_request not implemented".to_string())
    }

    async fn resolve_pending_request(&self, _request_id: &str, _response: serde_json::Value) {}

    async fn list_connected(&self) -> Vec<String>;
    async fn store_token_mapping(&self, token: String, bot_id: String);

    async fn get_protocol_version(&self, bot_id: &str) -> u32 {
        let _ = bot_id;
        1
    }

    async fn set_protocol_version(&self, bot_id: &str, version: u32) {
        let _ = (bot_id, version);
    }

    async fn register_http_connection(&self, bot_id: String, token: String) -> String;
}

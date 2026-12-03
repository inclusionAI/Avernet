//! Bot-authority projection on [`MemoryBotRepo`].
//!
//! Implements `BotAuthorityRepoPort` against the SAME shared
//! `MemoryBotRepo` state (own `RwLock` facet, per spec §7: Memory 的
//! Bot/Human/authority/转交/审计记录 共享一个原子状态边界 — the
//! facet below folds into the unified atomic boundary as the
//! lifecycle write paths land).
//!
//! Semantics mirror the SQL authority Store in
//! `bcs-edge-permission-store/src/authority/reads.rs` exactly:
//!
//! - strict role/ownership reads, owner completeness enforced only
//!   for initialized (version > 0) bots;
//! - byte-exact (case-sensitive) id comparison, edges keyed by env;
//! - only approved owner/manager edges in the unified shape
//!   (`grant_ref_id = 0`) count; runtime kinds never grant authority;
//! - transfer rows carry the spec §4.3 fields; pending rows project
//!   to expired past their `expires_at` read-time only;
//! - write commands mirror the SQL authority store
//!   (`managers` and the Task-3 transfer state machine
//!   below) inside one write-guard span per command.
//!
//! Env: like every other Memory repo read, this facet resolves the
//! process env (`bcs_config::resolve_env_str`) per call; the seeded
//! state is env-keyed so tests/fixtures drive isolation explicitly.

use std::collections::{BTreeSet, HashMap, HashSet};

use async_trait::async_trait;

use bcs_service_api::port::repo::BotAuthorityRepoPort;
use bcs_service_api::types::bot_authority::{
    AuthorityActor, AuthorityActorKind, AuthorityConflictCode, BotAccessRelation,
    BotOwnershipView, BotRoleQuery, ManagerEdit, ManagerEditAction, ManagerListQuery,
    ManagerPage, ManagerSetChange, ManagerSync, OwnershipChange, OwnershipSync,
    TransferAction, TransferChange, TransferCommand, TransferDirection, TransferKey,
    TransferListQuery, TransferOutcome, TransferPage, TransferStatus, TransferView,
    check_page_bounds, human_actor_id, human_user_id_of_actor,
};
use bcs_service_api::{ServiceError, ServiceResult};

pub(super) use bcs_config::resolve_env_str as resolve_env;
use tokio::sync::RwLock;
use tracing::warn;

use super::MemoryBotRepo;

/// Shared clock for the read-time expiry projection (ms).
pub(crate) fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

/// Edge kinds tracked by the memory projection. Runtime kinds are
/// only written by the conformance fixtures (runtime edges do not
/// otherwise exist in this projection yet) so the reads can prove
/// they never satisfy authority reads (A16 read direction).
#[allow(dead_code, reason = "runtime kinds exist only for A16 fixtures")]
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum MemoryAuthorityEdgeKind {
    Owner,
    Manager,
    PermissionProfile,
    Rules,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MemoryAuthorityEdgeStatus {
    Approved,
    Revoked,
}

/// One transfer row in the memory projection (spec §4.3 fields).
/// `expected_ownership_version` and the decision fields are written
/// by the Task-3 transfer path; the Task-1 read path projects the
/// rest.
#[allow(dead_code, reason = "written by the Task-3 transfer path")]
#[derive(Debug, Clone)]
pub struct MemoryTransferRow {
    pub bot_id: String,
    pub target_owner_actor_id: String,
    pub from_owner_actor_id: String,
    pub expected_ownership_version: u64,
    pub status: TransferStatus,
    pub requested_at: u64,
    pub expires_at: u64,
    pub updated_at: u64,
    pub decided_at: Option<u64>,
    pub decided_by_kind: Option<AuthorityActorKind>,
    pub decided_by_id: Option<String>,
    pub reason: Option<String>,
    pub result_ownership_version: Option<u64>,
    pub bot_name_snapshot: Option<String>,
}

/// One manager-command audit row (spec §4.4) mirrored in
/// the memory projection so the write scenarios can pin
/// "no-op leaves no audit" and rollback semantics.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MemoryAuthorityAuditRow {
    pub env: String,
    pub bot_id: String,
    pub mutation_id: String,
    pub sequence: u64,
    pub action: String,
    pub actor_kind: String,
    pub actor_id: String,
    pub subject_id: String,
    pub before_state: Option<String>,
    pub after_state: String,
    pub created_ms: u64,
}

/// Shared authority state bucket (same `MemoryBotRepo`
/// Arc). This is the single atomic boundary of the memory
/// projection (spec §7): write paths validate against a
/// staged clone of it and swap once on success; the
/// conformance fixtures drive the SAME fields — the
/// accessor is the fixture surface, not an application
/// API.
///
/// Human existence lives on the shared bots registry
/// (`MemoryBotRepo::bots` Human actor rows), not here:
/// the guards read a registry snapshot before they enter
/// this write-guard span.
#[derive(Debug, Default, Clone)]
pub struct MemoryAuthorityState {
    /// `ownership_version` per `(env, bot_id)`; absent = 0.
    pub ownership_versions: HashMap<(String, String), u64>,
    /// `(env, bot_id, actor_id, kind)` → (status, grant_ref_id).
    /// Approved authority edges carry `grant_ref_id = 0`.
    pub edges: HashMap<
        (String, String, String, MemoryAuthorityEdgeKind),
        (MemoryAuthorityEdgeStatus, u64),
    >,
    /// `(env, bot_id, target_actor)` → transfer row.
    pub transfers:
        HashMap<(String, String, String), MemoryTransferRow>,
    /// Bots the Provider COMMANDS own (metadata or
    /// binding membership): the ordinary retirement
    /// refuses them (two commands, two contracts;
    /// NEVER chained, spec §7.1).
    pub provider_managed: HashSet<(String, String)>,
    /// Permission-scope audit rows (spec §4.4), append-only.
    pub audit: Vec<MemoryAuthorityAuditRow>,
}

#[async_trait]
impl BotAuthorityRepoPort for MemoryBotRepo {
    async fn role(
        &self,
        user_id: &str,
        bot_id: &str,
    ) -> ServiceResult<Option<BotAccessRelation>> {
        let env = resolve_env();
        let state = self.authority.read().await;
        let version = state.ownership_versions.get(&(env.clone(), bot_id.to_owned())).copied().unwrap_or(0);
        if !self.authority_target_exists(bot_id, version).await? {
            return Ok(None);
        }
        if version == 0 {
            // Migration-window shim: a version-0 Bot answers the
            // legacy created_by arm; a miss denies as before. The
            // live-Human registry gate deliberately does not apply
            // here (unmigrated operators predate that registry);
            // version > 0 states are never shadowed.
            if self
                    .legacy_created_by_fallback
                    .load(std::sync::atomic::Ordering::SeqCst) {
                // created_by is the raw legacy User ID; compare
                // against the actor id's human suffix (arbitrary
                // non-prefixed actor strings never match).
                let creator = self
                    .bots
                    .read()
                    .await
                    .get(bot_id)
                    .and_then(|bot| bot.created_by.clone());
                if user_id.strip_prefix("human_").is_some_and(|user| creator.as_deref() == Some(user)) {
                    return Ok(Some(BotAccessRelation::Owner));
                }
            }
            return Ok(None); // uninitialized denies
        }
        // Owner completeness is part of the state: corrupt states
        // error out for uninvolved principals too (spec §3.2.2).
        let owner_count = approved_owner_count(&state, &env, bot_id);
        let owner = if owner_count != 1 {
            return Err(owner_integrity_error(bot_id, owner_count));
        } else {
            state
                .edges
                .iter()
                .find(|(key, (status, ref_id))| {
                    key.0 == env
                        && key.1 == bot_id
                        && key.3 == MemoryAuthorityEdgeKind::Owner
                        && *status == MemoryAuthorityEdgeStatus::Approved
                        && *ref_id == 0
                })
                .map(|(key, _)| key.2.clone())
                .expect("count promised one owner")
        };
        if human_user_id_of_actor(&owner).is_none() {
            return Err(owner_integrity_error_message(format!(
                "owner edge subject '{owner}' is not a Human actor id"
            )));
        }
        // spec §3.1: only a LIVE Human actor authorizes
        // through an edge — a deleted or never-ensured
        // operator denies; lifecycle is an ordinary deny,
        // not an integrity error.
        if !memory_human_alive(self, user_id).await {
            return Ok(None);
        }
        Ok(match approved_edge_kind(&state, &env, bot_id, user_id) {
            Some(MemoryAuthorityEdgeKind::Owner) => Some(BotAccessRelation::Owner),
            Some(MemoryAuthorityEdgeKind::Manager) => Some(BotAccessRelation::Manager),
            _ => None,
        })
    }

    async fn roles_for(
        &self,
        queries: &[BotRoleQuery],
    ) -> ServiceResult<Vec<Option<BotAccessRelation>>> {
        // In process the whole state is one snapshot: read it once.
        let env = resolve_env();
        let state = self.authority.read().await;
        let mut results = Vec::with_capacity(queries.len());
        let mut targets = HashMap::new();
        for query in queries {
            let version = state.ownership_versions.get(&(env.clone(), query.bot_id.clone())).copied().unwrap_or(0);
            let exists = match targets.get(&query.bot_id) {
                Some(value) => *value,
                None => {
                    let exists = self.authority_target_exists(&query.bot_id, version).await?;
                    targets.insert(query.bot_id.clone(), exists);
                    exists
                }
            };
            if !exists { results.push(None); continue; }
            if version == 0 {
                // Migration-window shim, same arm as the single role read.
                let legacy = if self
                    .legacy_created_by_fallback
                    .load(std::sync::atomic::Ordering::SeqCst) {
                    self.bots
                        .read()
                        .await
                        .get(&query.bot_id)
                        .and_then(|bot| bot.created_by.clone())
                        .zip(query.user_id.strip_prefix("human_"))
                        .filter(|(creator, legacy_user)| creator == legacy_user)
                        .map(|_| BotAccessRelation::Owner)
                } else {
                    None
                };
                results.push(legacy);
                continue;
            }
            let owner_count = approved_owner_count(&state, &env, &query.bot_id);
            // Integrity first (spec §3.2.2): a corrupt owner
            // state errors the batch for every principal.
            match owner_count {
                1 => {}
                0 => {
                    return Err(owner_integrity_error(&query.bot_id, 0));
                }
                count => {
                    return Err(owner_integrity_error(&query.bot_id, count));
                }
            }
            // spec §3.1: only live Human actors resolve any
            // relation; a tombstoned or never-ensured
            // operator denies per query.
            if !memory_human_alive(self, &query.user_id).await {
                results.push(None);
                continue;
            }
            let edges = approved_edges(&state, &env, &query.bot_id, &query.user_id);
            results.push(match edges.first().copied() {
                Some(MemoryAuthorityEdgeKind::Owner) => Some(BotAccessRelation::Owner),
                Some(MemoryAuthorityEdgeKind::Manager) => Some(BotAccessRelation::Manager),
                _ => None,
            });
        }
        Ok(results)
    }

    async fn ownership(&self, bot_id: &str) -> ServiceResult<BotOwnershipView> {
        let env = resolve_env();
        let state = self.authority.read().await;
        let version = state.ownership_versions.get(&(env.clone(), bot_id.to_string())).copied().unwrap_or(0);
        if !self.authority_target_exists(bot_id, version).await? {
            return Err(ServiceError::BotNotFound(bot_id.to_string()));
        }
        if version == 0 { return Err(not_initialized_error(bot_id)); }
        let owner_count = approved_owner_count(&state, &env, bot_id);
        if owner_count != 1 {
            return Err(owner_integrity_error(bot_id, owner_count));
        }
        let owner = state
            .edges
            .iter()
            .find(|(key, (status, ref_id))| {
                // Env-scoped like every other read: another
                // env's owner identity must never leak.
                key.0 == env
                    && key.1 == bot_id
                    && key.3 == MemoryAuthorityEdgeKind::Owner
                    && *status == MemoryAuthorityEdgeStatus::Approved
                    && *ref_id == 0
            })
            .map(|(key, _)| key.2.clone())
            .expect("count promised one owner");
        Ok(BotOwnershipView {
            bot_id: bot_id.to_string(),
            owner_user_id: human_user_id_of_actor(&owner).ok_or_else(|| {
                owner_integrity_error_message(format!(
                    "owner edge subject '{owner}' is not a Human actor id"
                ))
            })?,
            owner_actor_id: owner,
        })
    }

    async fn ownerships_for(
        &self,
        bot_ids: &[String],
    ) -> ServiceResult<Vec<Option<BotOwnershipView>>> {
        // The batch spine lives in `memory_ownerships_batch.rs`
        // (mirrors the SQL reads_ownerships split).
        self.memory_ownership_projection(bot_ids).await
    }
    async fn managers(&self, query: ManagerListQuery) -> ServiceResult<ManagerPage> {
        check_page_bounds(query.offset, query.limit)?;
        let env = resolve_env();
        let state = self.authority.read().await;
        let version = state.ownership_versions.get(&(env.clone(), query.bot_id.clone())).copied().unwrap_or(0);
        if !self.authority_target_exists(&query.bot_id, version).await? {
            return Err(ServiceError::BotNotFound(query.bot_id.clone()));
        }
        if version == 0 { return Err(not_initialized_error(&query.bot_id)); }
        let owner_count = approved_owner_count(&state, &env, &query.bot_id);
        if owner_count != 1 {
            return Err(owner_integrity_error(&query.bot_id, owner_count));
        }
        let owner = state
            .edges
            .iter()
            .find(|(key, (status, ref_id))| {
                // Env-scoped like every other read: another
                // env's owner identity must never leak.
                key.0 == env
                    && key.1 == query.bot_id
                    && key.3 == MemoryAuthorityEdgeKind::Owner
                    && *status == MemoryAuthorityEdgeStatus::Approved
                    && *ref_id == 0
            })
            .map(|(key, _)| key.2.clone())
            .expect("count promised one owner");
        let mut managers: Vec<String> = state
            .edges
            .iter()
            .filter(|(key, (status, ref_id))| {
                key.0 == env
                    && key.1 == query.bot_id
                    && key.3 == MemoryAuthorityEdgeKind::Manager
                    && *status == MemoryAuthorityEdgeStatus::Approved
                    && *ref_id == 0
            })
            .map(|(key, _)| key.2.clone())
            .collect();
        managers.sort();
        managers.dedup();
        let owner_ref = owner.clone();
        let owner_label = human_user_id_of_actor(&owner_ref).ok_or_else(|| {
            owner_integrity_error_message(format!(
                "owner edge subject '{owner_ref}' is not a Human actor id"
            ))
        })?;
        let total = managers.len() as u64;
        let items = managers
            .into_iter()
            .skip(query.offset.min(total) as usize)
            .take(query.limit as usize)
            .map(|actor| {
                human_user_id_of_actor(&actor).ok_or_else(|| {
                    owner_integrity_error_message(format!(
                        "manager edge subject '{actor}' is not a Human actor id"
                    ))
                })
            })
            .collect::<ServiceResult<Vec<_>>>()?;
        Ok(ManagerPage {
            owner: BotOwnershipView {
                bot_id: query.bot_id,
                owner_user_id: owner_label,
                owner_actor_id: owner,
            },
            items,
            total,
        })
    }

    async fn transfer(&self, key: &TransferKey) -> ServiceResult<Option<TransferView>> {
        let state = self.authority.read().await;
        transfer_view(&state, key)
    }

    async fn transfers(&self, query: TransferListQuery) -> ServiceResult<TransferPage> {
        check_page_bounds(query.offset, query.limit)?;
        let env = resolve_env();
        let state = self.authority.read().await;
        let now = now_ms();
        let mut views: Vec<TransferView> = state
            .transfers
            .iter()
            .filter(|(key, row)| {
                if key.0 != env {
                    return false;
                }
                let hit = match query.direction {
                    TransferDirection::Received => {
                        row.target_owner_actor_id == query.user_id
                    }
                    TransferDirection::Sent => row.from_owner_actor_id == query.user_id,
                };
                if !hit {
                    return false;
                }
                if !query.statuses.is_empty() {
                    query.statuses.contains(&effective_status(row, now))
                } else {
                    true
                }
            })
            .map(|(_key, row)| view_from_row(row, now))
            .collect();
        views.sort_by(|left, right| {
            right
                .requested_at
                .cmp(&left.requested_at)
                .then_with(|| left.bot_id.cmp(&right.bot_id))
                .then_with(|| {
                    left.target_owner_actor_id
                        .cmp(&right.target_owner_actor_id)
                })
        });
        let total = views.len() as u64;
        let items = views
            .into_iter()
            .skip(query.offset.min(total) as usize)
            .take(query.limit as usize)
            .collect();
        Ok(TransferPage { items, total })
    }

    async fn edit_manager(&self, command: ManagerEdit) -> ServiceResult<ManagerSetChange> {
        manager_edit_impl(self, command).await
    }

    async fn sync_managers(&self, command: ManagerSync) -> ServiceResult<ManagerSetChange> {
        manager_sync_impl(self, command).await
    }

    async fn sync_ownership(&self, command: OwnershipSync) -> ServiceResult<OwnershipChange> {
        super::ownership_sync::ownership_sync_impl(self, command).await
    }

    async fn change_transfer(&self, command: TransferCommand) -> ServiceResult<TransferOutcome> {
        transfer_change_impl(self, command).await
    }
}

// ==================== Task-2 manager write paths ====================
//
// Both commands acquire the shared boundary's write
// guard exactly ONCE per command and stage/validate/
// mutate/swap inside that span: the whole command is
// pure in-memory computation, so no interleaved
// command can validate against a stale base and
// silently discard another writer's committed change.

/// Max deduped users per sync request (spec §5.2) — the
/// memory projection enforces the same input/stock caps as
/// the SQL store for harness parity.
const MANAGER_INPUT_CAP: usize = 1_000;
const MANAGER_STOCK_BOUND: u64 = 10_000;

pub(super) fn memory_human_unknown(detail: String) -> ServiceError {
    ServiceError::InvalidOperation {
        message: format!(
            "{}: {detail}",
            bcs_service_api::application::v1::bot_authority::ERROR_BOT_AUTHORITY_HUMAN_UNKNOWN
        ),
        request_id: None,
    }
}

pub(super) fn memory_operator_forbidden(detail: &str) -> ServiceError {
    ServiceError::Forbidden(format!(
        "{}: {detail}",
        bcs_service_api::application::v1::bot_authority::ERROR_BOT_AUTHORITY_OPERATOR_FORBIDDEN
    ))
}

fn memory_input_limit() -> ServiceError {
    ServiceError::InvalidOperation {
        message: format!(
            "{}: a synced manager set exceeds the 1,000 deduped-user input cap",
            bcs_service_api::application::v1::bot_authority::ERROR_BOT_MANAGER_INPUT_LIMIT
        ),
        request_id: None,
    }
}

fn memory_stock_limit(count: u64) -> ServiceError {
    ServiceError::Conflict(format!(
        "{}: bot's current manager set has {count} rows, beyond \
         the frozen 10,000 stock bound; the whole request is rejected",
        bcs_service_api::application::v1::bot_authority::ERROR_BOT_MANAGER_STOCK_LIMIT
    ))
}

fn memory_owner_not_manager_target() -> ServiceError {
    ServiceError::Conflict(format!(
        "{}: the owner is not addressable as a manager target",
        bcs_service_api::application::v1::bot_authority::ERROR_OWNER_NOT_MANAGER
    ))
}

fn memory_audit_conflict(mutation_id: &str, sequence: u64) -> ServiceError {
    ServiceError::InternalError(format!(
        "bot authority memory store: audit row already exists for \
         mutation {mutation_id}, sequence {sequence}"
    ))
}

impl MemoryBotRepo {
    /// A cold registration can identify an initialized authority target, but
    /// must never enable the version-0 historical creator fallback. Read under
    /// the authority guard and take the registry facets in writer order.
    async fn authority_target_exists(&self, id: &str, version: u64) -> ServiceResult<bool> {
        let bots = self.bots.read().await;
        let deleted = self.deleted_bot_ids.read().await;
        if deleted.contains(id) { return Ok(false); }
        if let Some(bot) = bots.get(id) {
            return Ok(bot.actor_kind == bcs_service_api::ActorKind::Bot);
        }
        drop(deleted);
        drop(bots);
        Ok(version != 0 && self.disk_agent_bot(id).await?.is_some())
    }

    /// The shared atomic authority state boundary (spec
    /// §7). Contract fixtures drive the SAME fields the
    /// production facets read and write — this accessor is
    /// the fixture surface, not an application API.
    pub fn authority_state(&self) -> &RwLock<MemoryAuthorityState> {
        &self.authority
    }

    /// Fixture surface (same role as [`Self::authority_state`]):
    /// the control-plane audit entries (`created_at`,
    /// `updated_at` per row) so ordering-sensitive list
    /// tests pin deterministic timestamps. Production
    /// facets keep owning every write; fixtures only tune
    /// what they seeded.
    pub fn control_plane_audit_state(
        &self,
    ) -> &RwLock<HashMap<String, (u64, u64)>> {
        &self.control_plane_audit
    }

    /// Fixture surface (same role as [`Self::authority_state`]):
    /// seed one live Human ACTOR row on the shared bots
    /// registry, in the explicitly given env. The
    /// human-existence guards read THIS registry (spec
    /// §3.1: a Human exists iff its `human_<user_id>` actor
    /// row is live in the bound env), so the fixtures seed
    /// the same row shape the production
    /// `ensure_human_actor` path creates.
    pub async fn seed_human_actor_in(&self, env: &str, user_id: &str) {
        use bcs_service_api::{ActorStatus, BotCapabilities};

        let bot_id = human_actor_id(user_id);
        let mut bots = self.bots.write().await;
        if let Some(existing) = bots.get_mut(&bot_id) {
            existing.env = Some(env.to_string());
        } else {
            bots.insert(
                bot_id.clone(),
                super::RegisteredBotInner {
                    bot_id: bot_id.clone(),
                    last_heartbeat: std::time::Instant::now(),
                    capabilities: BotCapabilities {
                        name: Some(user_id.to_string()),
                        visibility: "protected".to_string(),
                        ..Default::default()
                    },
                    ws_connection: None,
                    // A persisted-session row so the registry's
                    // expiry sweep never reaps a fixture Human.
                    session_token: Some(format!(
                        "fixture-token-{env}-{bot_id}",
                    )),
                    env: Some(env.to_string()),
                    status: ActorStatus::Online,
                    actor_kind: bcs_service_api::ActorKind::Human,
                    created_by: Some(user_id.to_string()),
                    protocol_version: 1,
                    user_visibility: Default::default(),
                    friend_ext: Default::default(),
                    friend_check_in_strategy: Default::default(),
                },
            );
        }
        // A re-seed RESTORES a previously tombstoned row (a
        // seeded Human is live, matching the insert-only
        // seeding semantics the identity-set fixture had).
        self.deleted_bot_ids.write().await.remove(&bot_id);
    }

    /// Fixture surface: mark one Human ACTOR row tombstoned
    /// (the departed-Human scenario; env participates only
    /// through the seeded row's env field, tombstones are
    /// id-keyed like the memory repo's own soft delete).
    pub async fn remove_human_actor_in(&self, user_id: &str) {
        self.deleted_bot_ids
            .write()
            .await
            .insert(human_actor_id(user_id));
    }
}

pub(super) struct MemoryWriteContext {
    pub env: String,
    pub bot_id: String,
}

/// Bot existence + tombstone check shared by both write
/// commands. Deliberately completed BEFORE the single
/// write-guard span so no other-lock await happens while
/// holding the shared atomic boundary.
pub(super) async fn memory_require_live_bot(
    repo: &MemoryBotRepo,
    bot_id: &str,
) -> ServiceResult<MemoryWriteContext> {
    let env = resolve_env();
    if repo.deleted_bot_ids.read().await.contains(bot_id)
        || !repo.bots.read().await.contains_key(bot_id)
    {
        return Err(ServiceError::BotNotFound(bot_id.to_string()));
    }
    Ok(MemoryWriteContext {
        env,
        bot_id: bot_id.to_string(),
    })
}

/// Soft live-bot classification for the lenient sync
/// (spec §5.2 ruling): `Ok(None)` means missing/tombstoned
/// and the caller returns success zeros with a warn log;
/// the single-item edit and the transfer paths keep the
/// strict erroring variant above.
pub(super) async fn memory_bot_ctx_opt(
    repo: &MemoryBotRepo,
    bot_id: &str,
) -> ServiceResult<Option<MemoryWriteContext>> {
    let env = resolve_env();
    if repo.deleted_bot_ids.read().await.contains(bot_id)
        || !repo.bots.read().await.contains_key(bot_id)
    {
        return Ok(None);
    }
    Ok(Some(MemoryWriteContext {
        env,
        bot_id: bot_id.to_string(),
    }))
}

/// Human ACTOR registry snapshot (user ids) read BEFORE
/// the command's write-guard span: the guards need the
/// shared bots map, and the documented lock order is
/// The LIVE Human registry projection (spec §3.1): the
/// shared bots map is the Human ACTOR registry —
/// `actor_kind == Human`, env-bound, not tombstoned.
///
/// Callers read it INSIDE their authority write-guard
/// span (lock order authority → bots → deleted IDs; no
/// writer ever takes authority while holding bots, so
/// awaiting the reads here cannot deadlock). Read-side
/// authorization (`role`/`roles_for`) uses the same
/// registry per principal through `memory_human_alive`.
pub(super) async fn memory_live_humans(
    repo: &MemoryBotRepo,
) -> HashSet<String> {
    let env = resolve_env();
    let bots = repo.bots.read().await;
    let tombstoned = repo.deleted_bot_ids.read().await;
    bots.iter()
        .filter(|(id, bot)| {
            bot.actor_kind == bcs_service_api::ActorKind::Human
                && bot.env.as_deref() == Some(env.as_str())
                && !tombstoned.contains(*id)
        })
        .filter_map(|(id, _)| human_user_id_of_actor(id))
        .collect()
}

/// One principal's live-Human fact from the actor
/// registry (same registry as [`memory_live_humans`]):
/// the actor id is Human-shaped, a live actor row exists
/// — Human kind, env-bound — and no tombstone covers it.
pub(super) async fn memory_human_alive(repo: &MemoryBotRepo, actor_id: &str) -> bool {
    if human_user_id_of_actor(actor_id).is_none() {
        return false;
    }
    let env = resolve_env();
    if repo.deleted_bot_ids.read().await.contains(actor_id) {
        return false;
    }
    match repo.bots.read().await.get(actor_id) {
        Some(bot) => {
            bot.actor_kind == bcs_service_api::ActorKind::Human
                && bot.env.as_deref() == Some(env.as_str())
        }
        None => false,
    }
}

/// Version + owner-completeness validation, run against
/// the staged clone INSIDE the command's single
/// write-guard span.
pub(super) fn memory_require_initialized(
    staged: &MemoryAuthorityState,
    ctx: &MemoryWriteContext,
) -> ServiceResult<u64> {
    let version = staged
        .ownership_versions
        .get(&(ctx.env.clone(), ctx.bot_id.clone()))
        .copied()
        .unwrap_or(0);
    if version == 0 {
        return Err(not_initialized_error(&ctx.bot_id));
    }
    let owner_count = approved_owner_count(staged, &ctx.env, &ctx.bot_id);
    if owner_count != 1 {
        return Err(owner_integrity_error(&ctx.bot_id, owner_count));
    }
    Ok(version)
}

/// Owner actor id of the bot; integrity errors preserve
/// the strict-read semantics.
pub(super) fn memory_state_owner(state: &MemoryAuthorityState, ctx: &MemoryWriteContext) -> String {
    state
        .edges
        .iter()
        .find(|(key, (status, ref_id))| {
            key.0 == ctx.env
                && key.1 == ctx.bot_id
                && key.3 == MemoryAuthorityEdgeKind::Owner
                && *status == MemoryAuthorityEdgeStatus::Approved
                && *ref_id == 0
        })
        .map(|(key, _)| key.2.clone())
        .expect("count promised one owner")
}

#[path = "memory_authority_managers.rs"]
mod managers;
#[path = "memory_authority_transfers.rs"]
mod transfers;
use managers::{manager_edit_impl, manager_sync_impl};
use transfers::transfer_change_impl;
pub(super) use managers::memory_append_audit;
pub(super) use transfers::{CLOSING_SYSTEM_ACTOR, memory_set_edge, transfer_audit_state};

// Helpers shared with the facet's write paths to come.
fn approved_owner_count(
    state: &MemoryAuthorityState,
    env: &str,
    bot_id: &str,
) -> usize {
    state
        .edges
        .iter()
        .filter(|(key, (status, ref_id))| {
            key.0 == env
                && key.1 == bot_id
                && key.3 == MemoryAuthorityEdgeKind::Owner
                && *status == MemoryAuthorityEdgeStatus::Approved
                && *ref_id == 0
        })
        .count()
}

fn approved_edges(
    state: &MemoryAuthorityState,
    env: &str,
    bot_id: &str,
    actor_id: &str,
) -> Vec<MemoryAuthorityEdgeKind> {
    let mut kinds: Vec<MemoryAuthorityEdgeKind> = state
        .edges
        .iter()
        .filter(|(key, (status, ref_id))| {
            key.0 == env
                && key.1 == bot_id
                && key.2 == actor_id
                && *status == MemoryAuthorityEdgeStatus::Approved
                && *ref_id == 0
                && matches!(
                    key.3,
                    MemoryAuthorityEdgeKind::Owner | MemoryAuthorityEdgeKind::Manager
                )
        })
        .map(|(key, _)| key.3)
        .collect();
    // Owner first, matching the SQL reader's union order.
    kinds.sort_by_key(|kind| match kind {
        MemoryAuthorityEdgeKind::Owner => 0,
        MemoryAuthorityEdgeKind::Manager => 1,
        _ => 2,
    });
    kinds
}

fn approved_edge_kind(
    state: &MemoryAuthorityState,
    env: &str,
    bot_id: &str,
    actor_id: &str,
) -> Option<MemoryAuthorityEdgeKind> {
    approved_edges(state, env, bot_id, actor_id)
        .into_iter()
        .next()
}

fn effective_status(row: &MemoryTransferRow, now_ms: u64) -> TransferStatus {
    if row.status == TransferStatus::Pending && now_ms >= row.expires_at {
        TransferStatus::Expired
    } else {
        row.status
    }
}

fn view_from_row(row: &MemoryTransferRow, now_ms: u64) -> TransferView {
    TransferView {
        bot_id: row.bot_id.clone(),
        target_owner_actor_id: row.target_owner_actor_id.clone(),
        from_owner_actor_id: row.from_owner_actor_id.clone(),
        status: effective_status(row, now_ms),
        requested_at: row.requested_at,
        expires_at: row.expires_at,
        updated_at: row.updated_at,
        decided_at: row.decided_at,
        decided_by_kind: row.decided_by_kind,
        decided_by_id: row.decided_by_id.clone(),
        reason: row.reason.clone(),
        result_ownership_version: row.result_ownership_version,
        bot_name_snapshot: row.bot_name_snapshot.clone(),
    }
}

fn transfer_view(
    state: &MemoryAuthorityState,
    key: &TransferKey,
) -> ServiceResult<Option<TransferView>> {
    let env = resolve_env();
    Ok(state
        .transfers
        .get(&(env, key.bot_id.clone(), key.target_owner_actor_id.clone()))
        .map(|row| view_from_row(row, now_ms())))
}

pub(super) fn owner_integrity_error(bot_id: &str, owner_count: usize) -> ServiceError {
    owner_integrity_error_message(if owner_count == 0 {
        format!("bot {bot_id} has no approved owner edge")
    } else {
        format!("bot {bot_id} has {owner_count} approved owner edges")
    })
}

pub(super) fn owner_integrity_error_message(detail: String) -> ServiceError {
    ServiceError::InternalError(format!(
        "{}: {}",
        bcs_service_api::application::v1::bot_authority::ERROR_BOT_OWNER_INTEGRITY,
        detail
    ))
}

pub(super) fn not_initialized_error(bot_id: &str) -> ServiceError {
    ServiceError::Conflict(format!(
        "{}: bot {} not initialized in this environment",
        bcs_service_api::application::v1::bot_authority::ERROR_BOT_AUTHORITY_NOT_INITIALIZED,
        bot_id
    ))
}

//! In-process implementations of the four edge-permission repository ports.
//!
//! These back the **in-memory bootstrap path** (`BcsServer::new` /
//! `new_allowing_private_outbound_for_tests`) and unit tests, so the
//! single-process server runs the same edge-permission `ConnectService` the
//! DB-backed deployments run.
//!
//! Scope note: unlike the retired JSON persistence, these stores do
//! **not** persist to `bots_base_dir`. They are process-local by design: the
//! in-memory server is a dev/test convenience, and the durable
//! `edge_grants` / `permission_profiles` / `permission_requests` tables remain
//! the source of truth in every deployment profile.
//!
//! Semantics follow the SQL store in [`crate`] (`DbEdgeGrantStore`,
//! `DbPermissionProfileStore`, `DbPermissionRequestStore`):
//!
//! - grants are unique on `(from_id, to_id, env, grant_kind, grant_ref_id)`
//!   and the insert upserts: the conflicting row is refreshed in place and
//!   keeps its id (a re-add after a revoke reactivates the revoked edge);
//! - a *friend* edge is an approved `PermissionProfile` edge whose
//!   `grant_ref_id` is the peer's active default profile id (D12);
//! - request `gmt_create`/`gmt_modified` are store-managed timestamps.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use bcs_domain::edge_permission::{
    BotActorConfig, EdgeGrant, EdgeStatus, GrantKind, PermissionProfile, PermissionRequest,
    ProfileStatus, RequestKind, RequestStatus,
};
use bcs_service_api::port::repo::edge_grant::{FriendIdsPage, FriendListQuery};
use bcs_service_api::port::repo::{
    BotActorConfigRepoPort, ConnectCreationOutcome, ConnectDecisionCommand, ConnectDecisionOutcome, EdgeGrantRepoPort,
    PermissionProfileRepoPort, PermissionRequestRepoPort,
};
use bcs_service_api::{ActorKind, BotRegistryCoreService, ServiceError, ServiceResult};
use bcs_domain::ActorStatus;
use tokio::sync::RwLock;

fn now_epoch_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_millis() as u64)
        .unwrap_or_default()
}

/// Strictly increasing millisecond clock.
///
/// `gmt_modified` ordering is observable (list_inbox/list_sent are
/// `updated_at DESC`), and two writes inside the same wall-clock millisecond
/// would otherwise tie. Bumping by one keeps the in-process ordering
/// deterministic without changing the epoch scale.
#[derive(Default)]
struct MonotonicClock {
    last: AtomicU64,
}

impl MonotonicClock {
    fn next(&self) -> u64 {
        let now = now_epoch_ms();
        loop {
            let last = self.last.load(Ordering::Relaxed);
            let next = if now > last { now } else { last + 1 };
            if self
                .last
                .compare_exchange_weak(last, next, Ordering::Relaxed, Ordering::Relaxed)
                .is_ok()
            {
                return next;
            }
        }
    }
}

fn next_id(counter: &AtomicU64) -> u64 {
    counter.fetch_add(1, Ordering::Relaxed) + 1
}

// ---------------------------------------------------------------------------
// permission_profiles
// ---------------------------------------------------------------------------

/// In-process [`PermissionProfileRepoPort`].
#[derive(Default)]
pub struct MemoryPermissionProfileStore {
    profiles: RwLock<Vec<PermissionProfile>>,
    next_profile_id: AtomicU64,
}

impl MemoryPermissionProfileStore {
    pub fn new() -> Self {
        Self::default()
    }

    fn active_default<'a>(
        profiles: &'a [PermissionProfile],
        bot_id: &str,
        env: &str,
    ) -> Option<&'a PermissionProfile> {
        profiles.iter().find(|profile| {
            profile.bot_id == bot_id
                && profile.env == env
                && profile.name == "default"
                && profile.is_default
                && profile.status == ProfileStatus::Active
        })
    }

    #[cfg(test)]
    pub(crate) async fn set_profile_status_for_test(&self, profile_id: u64, status: ProfileStatus) {
        let mut profiles = self.profiles.write().await;
        if let Some(profile) = profiles.iter_mut().find(|profile| profile.permission_profile_id == profile_id) {
            profile.status = status;
        }
    }

    /// FIXTURE surface: store an already-shaped profile (for example the
    /// reserved `bot_policy` row) through the same allocator production uses.
    #[cfg(test)]
    pub(crate) async fn insert_profile_for_test(&self, profile: PermissionProfile) -> u64 {
        let mut profiles = self.profiles.write().await;
        let id = next_id(&self.next_profile_id);
        profiles.push(PermissionProfile {
            permission_profile_id: id,
            ..profile
        });
        id
    }
}

#[async_trait]
impl PermissionProfileRepoPort for MemoryPermissionProfileStore {
    async fn ensure_default_profile(&self, bot_id: &str, env: &str) -> ServiceResult<u64> {
        let mut profiles = self.profiles.write().await;
        // D12 rule 2: never overwrite or bump an existing default.
        if let Some(existing) = Self::active_default(&profiles, bot_id, env) {
            return Ok(existing.permission_profile_id);
        }
        // The wildcard-allow seed is a compile-time constant, so its JSON
        // parse cannot fail; allow `expect_used` at the smallest scope (F6).
        #[allow(
            clippy::expect_used,
            reason = "static wildcard-allow seed is a compile-time constant"
        )]
        let profile = PermissionProfile {
            permission_profile_id: next_id(&self.next_profile_id),
            bot_id: bot_id.to_string(),
            env: env.to_string(),
            name: "default".to_string(),
            description: None,
            rules_template: serde_json::from_str(crate::WILDCARD_ALLOW)
                .expect("wildcard-allow seed is valid JSON"),
            revision: 1,
            digest: crate::sha256_hex(crate::WILDCARD_ALLOW),
            is_default: true,
            status: ProfileStatus::Active,
            created_by: "system".to_string(),
            updated_by: None,
        };
        let id = profile.permission_profile_id;
        profiles.push(profile);
        Ok(id)
    }

    async fn get_active_default(&self, bot_id: &str, env: &str) -> Option<PermissionProfile> {
        let profiles = self.profiles.read().await;
        Self::active_default(&profiles, bot_id, env).cloned()
    }

    async fn upsert_revision(&self, profile: PermissionProfile) -> ServiceResult<()> {
        let mut profiles = self.profiles.write().await;
        let Some(existing) = profiles
            .iter_mut()
            .find(|existing| existing.permission_profile_id == profile.permission_profile_id)
        else {
            return Ok(());
        };
        // Guard by the STORED row's name: a forged payload cannot relabel the
        // reserved policy as an ordinary template.
        if existing.name == bcs_service_api::types::bot_policy::POLICY_NAME {
            return Err(ServiceError::InternalError(
                "the reserved bot_policy profile is not a runtime template".into(),
            ));
        }
        // Only rules_template / revision / digest / updated_by move (D12 rule 2).
        existing.rules_template = profile.rules_template;
        existing.revision = profile.revision;
        existing.digest = profile.digest;
        existing.updated_by = profile.updated_by;
        Ok(())
    }

    async fn policy_profile_ids(&self, ids: &[u64]) -> ServiceResult<HashSet<u64>> {
        let profiles = self.profiles.read().await;
        Ok(profiles
            .iter()
            .filter(|profile| {
                profile.name == bcs_service_api::types::bot_policy::POLICY_NAME
                    && ids.contains(&profile.permission_profile_id)
            })
            .map(|profile| profile.permission_profile_id)
            .collect())
    }
}

// ---------------------------------------------------------------------------
// edge_grants
// ---------------------------------------------------------------------------

/// In-process [`EdgeGrantRepoPort`].
///
/// Holds the shared [`PermissionProfileRepoPort`] because the friend-edge predicate
/// is defined against the peer's default profile id — the same join the SQL
/// implementation performs.
pub struct MemoryEdgeGrantStore {
    profiles: Arc<dyn PermissionProfileRepoPort>,
    grants: RwLock<Vec<EdgeGrant>>,
    next_edge_id: AtomicU64,
    lifecycle: Arc<RwLock<()>>,
}

impl MemoryEdgeGrantStore {
    pub fn new(profiles: Arc<dyn PermissionProfileRepoPort>) -> Self {
        Self {
            profiles,
            grants: RwLock::new(Vec::new()),
            next_edge_id: AtomicU64::new(0),
            lifecycle: Arc::new(RwLock::new(())),
        }
    }

    async fn default_profile_id(&self, bot_id: &str, env: &str) -> Option<u64> {
        self.profiles
            .get_active_default(bot_id, env)
            .await
            .map(|profile| profile.permission_profile_id)
    }

    /// Per-direction `(peer_id, grant_ref_id)` candidates, read under one lock.
    async fn friend_edge_candidates(
        &self,
        actor: &str,
        env: &str,
        peer_ids: Option<&HashSet<String>>,
    ) -> (Vec<(String, u64)>, Vec<(String, u64)>) {
        let grants = self.grants.read().await;
        let outbound = grants
            .iter()
            .filter(|grant| {
                grant.from_id == actor
                    && peer_ids.is_none_or(|ids| ids.contains(&grant.to_id))
                    && grant.env == env
                    && grant.status == EdgeStatus::Approved
                    && grant.grant_kind == GrantKind::PermissionProfile
            })
            .map(|grant| (grant.to_id.clone(), grant.grant_ref_id))
            .collect();
        let inbound = grants
            .iter()
            .filter(|grant| {
                grant.to_id == actor
                    && peer_ids.is_none_or(|ids| ids.contains(&grant.from_id))
                    && grant.env == env
                    && grant.status == EdgeStatus::Approved
                    && grant.grant_kind == GrantKind::PermissionProfile
            })
            .map(|grant| (grant.from_id.clone(), grant.grant_ref_id))
            .collect();
        (outbound, inbound)
    }

    /// Distinct friend actor ids (`list_friends` / paginated base set).
    async fn friend_ids(
        &self,
        actor: &str,
        env: &str,
        peer_ids: Option<&HashSet<String>>,
    ) -> Vec<String> {
        let (outbound, inbound) = self.friend_edge_candidates(actor, env, peer_ids).await;
        let mut cache: HashMap<String, Option<u64>> = HashMap::new();
        let mut outbound_bots = HashSet::new();
        for (peer, grant_ref_id) in outbound {
            if peer == actor || peer.starts_with("human_") {
                continue;
            }
            let default = match cache.get(&peer) {
                Some(default) => *default,
                None => {
                    let default = self.default_profile_id(&peer, env).await;
                    cache.insert(peer.clone(), default);
                    default
                }
            };
            if default == Some(grant_ref_id) {
                outbound_bots.insert(peer);
            }
        }

        let friends = if actor.starts_with("human_") {
            outbound_bots
        } else if let Some(actor_default) = self.default_profile_id(actor, env).await {
            inbound.into_iter().filter_map(|(peer, grant_ref_id)| {
                (grant_ref_id == actor_default && (peer.starts_with("human_") || outbound_bots.contains(&peer)))
                    .then_some(peer)
            }).collect()
        } else {
            HashSet::new()
        };
        let mut out: Vec<String> = friends.into_iter().collect();
        out.sort();
        out
    }

    /// Fail closed before any write: every `PermissionProfile` reference in
    /// `grants` must have been classified as an ordinary template. A
    /// classification error propagates; a reserved id rejects the whole batch
    /// so an atomic Connect path can never write only its first edge.
    async fn reject_policy_profile_refs(&self, grants: &[EdgeGrant]) -> ServiceResult<()> {
        let ids: Vec<u64> = grants
            .iter()
            .filter(|grant| grant.grant_kind == GrantKind::PermissionProfile)
            .map(|grant| grant.grant_ref_id)
            .collect();
        if ids.is_empty() {
            return Ok(());
        }
        let policy = self.profiles.policy_profile_ids(&ids).await?;
        if ids.iter().any(|id| policy.contains(id)) {
            return Err(ServiceError::InternalError(
                "the reserved bot_policy profile is not a runtime template".into(),
            ));
        }
        Ok(())
    }

    fn upsert_grant_locked(&self, grants: &mut Vec<EdgeGrant>, grant: EdgeGrant, operation: &'static str) -> u64 {
        if let Some(existing) = grants.iter_mut().find(|existing| {
            existing.from_id == grant.from_id
                && existing.to_id == grant.to_id
                && existing.env == grant.env
                && existing.grant_kind == grant.grant_kind
                && existing.grant_ref_id == grant.grant_ref_id
        }) {
            let edge_id = existing.edge_id;
            let previous = super::edge_status_str(existing.status);
            existing.rules = grant.rules;
            existing.status = grant.status;
            existing.originator_policy_type = grant.originator_policy_type;
            existing.originator_policy_data = grant.originator_policy_data;
            super::logging::log_edge_change(operation, existing, Some(previous));
            return edge_id;
        }
        let edge_id = next_id(&self.next_edge_id);
        let grant = EdgeGrant { edge_id, ..grant };
        grants.push(grant.clone());
        super::logging::log_edge_change(operation, &grant, None);
        edge_id
    }
}

#[async_trait]
impl EdgeGrantRepoPort for MemoryEdgeGrantStore {
    async fn list_active_grants(&self, from: &str, to: &str, env: &str) -> Vec<EdgeGrant> {
        // Copy the candidates first and drop the `grants` read lock before the
        // profile classification await: the classifier may itself take profile
        // locks and must never run under the grant lock.
        let mut candidates: Vec<EdgeGrant> = {
            let grants = self.grants.read().await;
            grants
                .iter()
                .filter(|grant| {
                    grant.from_id == from
                        && grant.to_id == to
                        && grant.env == env
                        && grant.status == EdgeStatus::Approved
                        // Runtime grants only: owner/manager metadata edges never
                        // surface as runtime authorization (spec §3.2.5 / A16).
                        && matches!(
                            grant.grant_kind,
                            GrantKind::PermissionProfile | GrantKind::Rules
                        )
                })
                .cloned()
                .collect()
        };
        let ids: Vec<u64> = candidates
            .iter()
            .filter(|grant| grant.grant_kind == GrantKind::PermissionProfile)
            .map(|grant| grant.grant_ref_id)
            .collect();
        if !ids.is_empty() {
            match self.profiles.policy_profile_ids(&ids).await {
                Ok(policy) => candidates.retain(|grant| {
                    grant.grant_kind != GrantKind::PermissionProfile
                        || !policy.contains(&grant.grant_ref_id)
                }),
                Err(error) => {
                    // Without classification we must not surface a reference
                    // that might be the reserved policy; Rules edges are safe.
                    tracing::warn!(error = %error, "profile classification failed");
                    candidates.retain(|grant| grant.grant_kind == GrantKind::Rules);
                }
            }
        }
        candidates
    }

    async fn is_authorized(&self, from: &str, to: &str, env: &str) -> bool {
        !self.list_active_grants(from, to, env).await.is_empty()
    }

    async fn find_friend_peers(
        &self,
        actor: &str,
        env: &str,
        peer_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        if peer_ids.is_empty() {
            return Ok(HashSet::new());
        }
        let requested: HashSet<String> = peer_ids.iter().cloned().collect();
        Ok(self.friend_ids(actor, env, Some(&requested)).await.into_iter().collect())
    }

    async fn list_friends(&self, actor: &str, env: &str) -> ServiceResult<Vec<String>> {
        Ok(self.friend_ids(actor, env, None).await)
    }

    async fn list_friends_paginated(
        &self,
        actor: &str,
        env: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendIdsPage> {
        if query.limit == 0 || query.limit > 100 || query.offset > i64::MAX as u64 {
            return Err(ServiceError::InvalidOperation {
                message: "invalid friend pagination bounds".into(),
                request_id: None,
            });
        }
        // Human IDs start with the exact, case-sensitive prefix `human_`.
        let filtered: Vec<String> = self
            .friend_ids(actor, env, None)
            .await
            .into_iter()
            .filter(|peer| match query.target_type {
                None => true,
                Some(ActorKind::Human) => peer.starts_with("human_"),
                Some(ActorKind::Bot) => !peer.starts_with("human_"),
            })
            .collect();
        let total = filtered.len() as u64;
        let start = query.offset as usize;
        let items = if start >= filtered.len() {
            Vec::new()
        } else {
            let end = start.saturating_add(query.limit as usize).min(filtered.len());
            filtered[start..end].to_vec()
        };
        Ok(FriendIdsPage { items, total })
    }

    async fn insert_grant(&self, grant: EdgeGrant) -> ServiceResult<u64> {
        // Classify before taking the write lock; a reserved policy reference
        // (or an unclassifiable one) never becomes a runtime grant.
        if grant.grant_kind == GrantKind::PermissionProfile {
            self.reject_policy_profile_refs(std::slice::from_ref(&grant))
                .await?;
        }
        let mut grants = self.grants.write().await;
        Ok(self.upsert_grant_locked(&mut grants, grant, "insert_grant"))
    }

    async fn revoke_grant(&self, edge_id: u64, env: &str) -> ServiceResult<()> {
        let mut grants = self.grants.write().await;
        if let Some(grant) = grants
            .iter_mut()
            .find(|grant| grant.edge_id == edge_id && grant.env == env)
        {
            let previous = super::edge_status_str(grant.status);
            grant.status = EdgeStatus::Revoked;
            super::logging::log_edge_change("revoke_grant", grant, Some(previous));
        }
        Ok(())
    }


    async fn revoke_friend_relation(
        &self,
        actor: &str,
        peer: &str,
        env: &str,
    ) -> ServiceResult<Vec<u64>> {
        let _lifecycle = self.lifecycle.write().await;
        let actor_default = self.default_profile_id(actor, env).await;
        let peer_default = self.default_profile_id(peer, env).await;
        let mut grants = self.grants.write().await;
        let mut candidates: Vec<usize> = grants
            .iter()
            .enumerate()
            .filter(|(_, grant)| {
                grant.env == env
                    && grant.status == EdgeStatus::Approved
                    && grant.grant_kind == GrantKind::PermissionProfile
                    && ((grant.from_id == actor && grant.to_id == peer && Some(grant.grant_ref_id) == peer_default)
                        || (grant.from_id == peer && grant.to_id == actor && Some(grant.grant_ref_id) == actor_default))
            })
            .map(|(index, _)| index)
            .collect();
        candidates.sort_by_key(|index| grants[*index].edge_id);
        let revoked = candidates.iter().map(|index| grants[*index].edge_id).collect();
        for index in candidates {
            grants[index].status = EdgeStatus::Revoked;
            super::logging::log_edge_change("revoke_friend_relation", &grants[index], Some("approved"));
        }
        Ok(revoked)
    }

    async fn get_default_profile_id(&self, bot_id: &str, env: &str) -> Option<u64> {
        self.default_profile_id(bot_id, env).await
    }
}

// ---------------------------------------------------------------------------
// permission_requests
// ---------------------------------------------------------------------------

/// In-process [`PermissionRequestRepoPort`].
#[derive(Default)]
pub struct MemoryPermissionRequestStore {
    requests: RwLock<Vec<PermissionRequest>>,
    clock: MonotonicClock,
    lifecycle: Arc<RwLock<()>>,
    edge_grants: Option<Arc<MemoryEdgeGrantStore>>,
}

impl MemoryPermissionRequestStore {
    pub fn new() -> Self {
        Self::default()
    }

    /// Bind Connect requests to the same lifecycle and grant state as the
    /// supplied edge store. Standalone request-only tests may keep `new()`.
    pub fn for_connect(edge_grants: Arc<MemoryEdgeGrantStore>) -> Self {
        Self {
            lifecycle: edge_grants.lifecycle.clone(),
            edge_grants: Some(edge_grants),
            ..Self::default()
        }
    }

    /// A Profile application needs the shared classifier. A store that was
    /// not bound to an edge/profile owner cannot discriminate the reserved
    /// policy, so it refuses instead of guessing. Pure Connect requests never
    /// reach this lookup.
    async fn reject_policy_profile_request(&self, request: &PermissionRequest) -> ServiceResult<()> {
        if request.request_kind != RequestKind::PermissionProfile {
            return Ok(());
        }
        let Some(ref_id) = request.requested_ref_id else {
            return Ok(());
        };
        let edge_grants = self.edge_grants.as_ref().ok_or_else(|| {
            ServiceError::InternalError(
                "permission profile request isolation is unavailable".into(),
            )
        })?;
        let policy = edge_grants.profiles.policy_profile_ids(&[ref_id]).await?;
        if policy.contains(&ref_id) {
            return Err(ServiceError::InternalError(
                "the reserved bot_policy profile is not requestable".into(),
            ));
        }
        Ok(())
    }

    /// Validate the whole approval-edge batch before the first write. Atomic
    /// Connect paths must not leave a prefix of the edges committed.
    async fn reject_policy_approval_edges(&self, edges: &[EdgeGrant]) -> ServiceResult<()> {
        let ids: Vec<u64> = edges
            .iter()
            .filter(|edge| edge.grant_kind == GrantKind::PermissionProfile)
            .map(|edge| edge.grant_ref_id)
            .collect();
        if ids.is_empty() {
            return Ok(());
        }
        let edge_grants = self.edge_grants.as_ref().ok_or_else(|| {
            ServiceError::InternalError("memory Connect creation is not bound to edge grants".into())
        })?;
        let policy = edge_grants.profiles.policy_profile_ids(&ids).await?;
        if ids.iter().any(|id| policy.contains(id)) {
            return Err(ServiceError::InternalError(
                "the reserved bot_policy profile is not a runtime template".into(),
            ));
        }
        Ok(())
    }

    async fn list(
        &self,
        actor_matches: impl Fn(&PermissionRequest) -> bool,
        env: &str,
        status: Option<RequestStatus>,
    ) -> Vec<PermissionRequest> {
        let mut requests: Vec<PermissionRequest> = self
            .requests
            .read()
            .await
            .iter()
            .filter(|request| {
                request.env == env
                    && actor_matches(request)
                    && status.is_none_or(|status| request.status == status)
            })
            .cloned()
            .collect();
        requests.sort_by(|left, right| {
            right
                .updated_at
                .cmp(&left.updated_at)
                .then_with(|| right.request_id.cmp(&left.request_id))
        });
        requests
    }
}

#[async_trait]
impl PermissionRequestRepoPort for MemoryPermissionRequestStore {
    async fn insert(&self, request: PermissionRequest) -> ServiceResult<()> {
        self.reject_policy_profile_request(&request).await?;
        let mut requests = self.requests.write().await;
        // Idempotent on the request id, matching the store's insert contract.
        if requests
            .iter()
            .any(|existing| existing.request_id == request.request_id)
        {
            return Ok(());
        }
        let timestamp = self.clock.next();
        requests.push(PermissionRequest {
            // Store-managed timestamps override the caller placeholders.
            created_at: timestamp,
            updated_at: timestamp,
            ..request
        });
        Ok(())
    }

    async fn create_connect_requests(
        &self,
        requests: Vec<PermissionRequest>,
        approval_edges: Vec<EdgeGrant>,
    ) -> ServiceResult<ConnectCreationOutcome> {
        if requests.is_empty() || requests.len() > 2
            || requests.iter().any(|request| request.request_kind != RequestKind::Connect)
        {
            return Err(ServiceError::InternalError("atomic Connect creation requires one or two Connect requests".into()));
        }
        let status = requests[0].status;
        let approved = status == RequestStatus::Approved;
        if requests.iter().any(|request| request.status != status)
            || (approved && approval_edges.len() != requests.len())
            || (!approved && (status != RequestStatus::Pending || !approval_edges.is_empty()))
        {
            return Err(ServiceError::InternalError("atomic Connect creation needs pending rows without edges or approved rows with matching edges".into()));
        }
        // The whole batch is classified once, before the first write and
        // before any store lock is taken.
        self.reject_policy_approval_edges(&approval_edges).await?;
        let _lifecycle = self.lifecycle.write().await;
        let mut stored = self.requests.write().await;
        let first = &requests[0];
        if let Some(edges) = &self.edge_grants {
            if edges.has_friend_edge(&first.from_id, &first.to_id, &first.env).await? {
                return Ok(ConnectCreationOutcome::AlreadyFriends);
            }
        }
        if let Some(existing) = stored.iter().find(|r| {
            r.env == first.env && r.status == RequestStatus::Pending && r.request_kind == RequestKind::Connect
                && r.created_by == r.from_id && ((r.from_id == first.from_id && r.to_id == first.to_id)
                    || (r.from_id == first.to_id && r.to_id == first.from_id))
        }) {
            return Ok(ConnectCreationOutcome::ExistingPending(existing.request_id.clone()));
        }
        let mut unique = HashSet::new();
        if requests.iter().any(|request| !unique.insert(request.request_id.clone())
            || stored.iter().any(|existing| existing.request_id == request.request_id))
        {
            return Err(ServiceError::InternalError("atomic Connect creation request id already exists".into()));
        }

        let edge_ids = if approved {
            let edge_grants = self.edge_grants.as_ref().ok_or_else(|| {
                ServiceError::InternalError("memory Connect creation is not bound to edge grants".into())
            })?;
            let mut grants = edge_grants.grants.write().await;
            approval_edges.into_iter().map(|edge| edge_grants.upsert_grant_locked(&mut grants, edge, "create_connect_requests")).collect()
        } else {
            Vec::new()
        };
        for (index, mut request) in requests.into_iter().enumerate() {
            let timestamp = self.clock.next();
            request.edge_id = edge_ids.get(index).copied();
            request.created_at = timestamp;
            request.updated_at = timestamp;
            if approved {
                request.decided_at = Some(timestamp);
            }
            stored.push(request);
        }
        Ok(ConnectCreationOutcome::Created(edge_ids))
    }

    async fn get(&self, request_id: &str, env: &str) -> Option<PermissionRequest> {
        self.requests
            .read()
            .await
            .iter()
            .find(|request| request.request_id == request_id && request.env == env)
            .cloned()
    }

    async fn get_strict(&self, request_id: &str, env: &str) -> ServiceResult<Option<PermissionRequest>> {
        Ok(self.get(request_id, env).await)
    }

    async fn decide_connect(&self, command: ConnectDecisionCommand) -> ServiceResult<ConnectDecisionOutcome> {
        super::connect_write::validate_decision(&command)?;
        // Classify the full edge batch before claiming the request, so a
        // rejected approval leaves the request pending and writes no edge.
        self.reject_policy_approval_edges(&command.approval_edges).await?;
        let approving = command.status == RequestStatus::Approved;
        let _lifecycle = self.lifecycle.write().await;
        let mut requests = self.requests.write().await;
        let Some(forward_index) = requests.iter().position(|request| {
            request.request_id == command.request_id
                && request.env == command.env
                && request.request_kind == RequestKind::Connect
                && request.status == RequestStatus::Pending
        }) else {
            return Ok(ConnectDecisionOutcome::NotPending);
        };
        let reverse_index = match &command.reverse_request_id {
            Some(reverse_id) => {
                let index = requests.iter().position(|request| {
                    request.request_id == *reverse_id
                        && request.env == command.env
                        && request.request_kind == RequestKind::Connect
                        && request.created_by != request.from_id
                }).ok_or_else(|| ServiceError::InternalError("missing generated reverse Connect request".into()))?;
                match requests[index].status {
                    RequestStatus::Pending => Some(index),
                    RequestStatus::Rejected | RequestStatus::Cancelled if !approving => None,
                    _ => return Err(ServiceError::InternalError("incompatible terminal Connect mirror".into())),
                }
            }
            None => None,
        };

        let timestamp = self.clock.next();
        let edge_ids = if approving {
            let edge_grants = self.edge_grants.as_ref().ok_or_else(|| {
                ServiceError::InternalError("memory Connect approval is not bound to edge grants".into())
            })?;
            let mut grants = edge_grants.grants.write().await;
            command.approval_edges.into_iter()
                .map(|edge| edge_grants.upsert_grant_locked(&mut grants, edge, "decide_connect"))
                .collect::<Vec<_>>()
        } else {
            Vec::new()
        };

        {
            let forward = &mut requests[forward_index];
            forward.status = command.status;
            forward.decided_by = Some(command.decided_by.clone());
            forward.decision_reason = command.decision_reason.clone();
            forward.decided_at = Some(timestamp);
            forward.updated_at = timestamp;
            forward.edge_id = edge_ids.first().copied();
        }
        if let Some(reverse_index) = reverse_index {
            let reverse = &mut requests[reverse_index];
            reverse.status = command.status;
            reverse.decided_by = Some(command.decided_by);
            reverse.decision_reason = command.decision_reason;
            reverse.decided_at = Some(timestamp);
            reverse.updated_at = timestamp;
            reverse.edge_id = edge_ids.get(1).copied();
        }
        Ok(ConnectDecisionOutcome::Applied { edge_ids })
    }

    async fn find_generated_reverse_connect(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        let rows = self.requests.read().await;
        let pending = |r: &&PermissionRequest| r.request_kind == RequestKind::Connect
            && r.env == env && r.status == RequestStatus::Pending && r.created_by == to_id;
        let mut mirrors = rows.iter().filter(pending).filter(|r| r.from_id == from_id && r.to_id == to_id
            && !(r.request_id.len() == 32 && r.request_id.as_bytes()[12] == b'8'));
        let Some(mirror) = mirrors.next() else { return Ok(None); };
        if mirrors.next().is_some() || rows.iter().filter(pending).filter(|r| r.from_id == to_id && r.to_id == from_id).nth(1).is_some() {
            return Err(ServiceError::InternalError("ambiguous historical pending Connect mirror".into()));
        }
        Ok(Some(mirror.clone()))
    }

    async fn find_request(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> Option<PermissionRequest> {
        // Same recency tie-break as `list` (updated_at DESC, request_id DESC).
        let mut matches: Vec<PermissionRequest> = self
            .requests
            .read()
            .await
            .iter()
            .filter(|request| {
                request.env == env
                    && request.from_id == from_id
                    && request.to_id == to_id
                    && request.request_kind == request_kind
                    && request.status == status
                    && request.created_by == created_by
            })
            .cloned()
            .collect();
        matches.sort_by(|left, right| {
            right
                .updated_at
                .cmp(&left.updated_at)
                .then_with(|| right.request_id.cmp(&left.request_id))
        });
        matches.into_iter().next()
    }

    async fn find_request_strict(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        Ok(self.find_request(from_id, to_id, env, request_kind, status, created_by).await)
    }

    async fn list_inbox(
        &self,
        to_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> ServiceResult<Vec<PermissionRequest>> {
        Ok(self.list(|request| request.to_id == to_id, env, status).await)
    }

    async fn list_sent(
        &self,
        from_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> ServiceResult<Vec<PermissionRequest>> {
        Ok(self.list(|request| request.from_id == from_id, env, status)
            .await)
    }

    async fn decide(
        &self,
        request_id: &str,
        env: &str,
        status: RequestStatus,
        decided_by: &str,
        decision_reason: Option<&str>,
    ) -> ServiceResult<()> {
        let timestamp = self.clock.next();
        let mut requests = self.requests.write().await;
        if let Some(request) = requests
            .iter_mut()
            .find(|request| request.request_id == request_id && request.env == env)
        {
            request.status = status;
            request.decided_by = Some(decided_by.to_string());
            request.decision_reason = decision_reason.map(str::to_string);
            request.decided_at = Some(timestamp);
            request.updated_at = timestamp;
        }
        Ok(())
    }

    async fn backfill_edge_id(&self, request_id: &str, env: &str, edge_id: u64) -> ServiceResult<()> {
        let timestamp = self.clock.next();
        let mut requests = self.requests.write().await;
        if let Some(request) = requests
            .iter_mut()
            .find(|request| request.request_id == request_id && request.env == env)
        {
            request.edge_id = Some(edge_id);
            request.updated_at = timestamp;
        }
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// bot actor config
// ---------------------------------------------------------------------------

/// In-process [`BotActorConfigRepoPort`] projected from the in-memory bot
/// registry.
///
/// The in-memory registry is single-process and effectively single-env, so
/// the registry facts are projected at the queried `env` — the same
/// `(bot_id, env)` keying the DB-backed store uses — instead of trusting the
/// registration's process-stamped env, which follows `resolve_env_str()` and
/// differs across shells (dev/local/pre). The
/// bot-internal attributes (`user_visibility`, `friend_check_in_strategy`,
/// `friend_ext`) are not part of `RegisteredBot`; the in-memory path projects
/// the product defaults (`protected` / `APPROVAL` / empty map) instead of
/// inventing a second in-memory side table.
pub struct MemoryBotActorConfigStore {
    registry: Arc<dyn BotRegistryCoreService>,
}

impl MemoryBotActorConfigStore {
    pub fn new(registry: Arc<dyn BotRegistryCoreService>) -> Self {
        Self { registry }
    }
}

#[async_trait]
impl BotActorConfigRepoPort for MemoryBotActorConfigStore {
    async fn get(&self, bot_id: &str, env: &str) -> Option<BotActorConfig> {
        let bot = self.registry.get(bot_id).await?;
        Some(BotActorConfig {
            bot_id: bot.bot_uuid,
            env: env.to_string(),
            name: bot.capabilities.name.clone().unwrap_or_default(),
            visibility: bot.capabilities.visibility.clone(),
            status: match bot.status {
                ActorStatus::Online => "online".to_string(),
                ActorStatus::Hidden => "hidden".to_string(),
            },
            created_by: bot.created_by,
            user_visibility: "protected".to_string(),
            friend_check_in_strategy: "APPROVAL".to_string(),
            friend_ext: serde_json::Map::new(),
        })
    }
}

#[cfg(test)]
#[path = "memory_tests.rs"]
mod tests;

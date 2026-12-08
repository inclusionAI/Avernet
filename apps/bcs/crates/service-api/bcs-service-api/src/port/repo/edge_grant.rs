//! `EdgeGrantRepoPort` — persistence port for `edge_grants`.
use std::collections::HashSet;

use async_trait::async_trait;
use bcs_domain::edge_permission::EdgeGrant;
use bcs_domain::ActorKind;

use crate::core::error::{ServiceError, ServiceResult};

/// Transport-neutral friend query. None includes both actor kinds.
/// Callers supply limit in 1..=100 and offset <= i64::MAX.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FriendListQuery {
    pub target_type: Option<ActorKind>,
    pub offset: u64,
    pub limit: u32,
}

/// Distinct internal actor IDs, ordered by case-sensitive UTF-8 byte order.
/// total counts filtered peers before pagination, including for empty pages.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FriendIdsPage {
    pub items: Vec<String>,
    pub total: u64,
}

/// One leased, transition-bound TC teardown. The request token and attempt
/// token jointly fence completion; an expired/older attempt cannot finish a
/// replacement token. SQL stores persist private Revoke requests, not history
/// inferred from Connect approvals.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FriendAuthRevokeClaim {
    pub human_id: String,
    pub bot_id: String,
    pub request_id: String,
    pub claim_id: String,
    pub edge_id: u64,
}

#[async_trait]
pub trait EdgeGrantRepoPort: Send + Sync {
    /// Active approved edges `from -> to` in `env` (friend + non-friend).
    async fn list_active_grants(&self, from: &str, to: &str, env: &str) -> Vec<EdgeGrant>;

    /// Is `from` authorized to reach `to` in `env`? True iff at least one
    /// active approved edge `from → to` exists (friend OR non-friend: rules,
    /// non-default profile, etc.). This is the admission-edge superset of
    /// [`Self::has_friend_edge`] — it admits via ANY active edge, not just the
    /// default-profile friend edge (D12).
    async fn is_authorized(&self, from: &str, to: &str, env: &str) -> bool;

    /// Return the distinct requested peers joined to `actor` by an approved
    /// active-default-profile edge in either direction (D12). Implementations
    /// deduplicate candidates and bound each storage read to at most 100 IDs.
    /// Empty input performs no read. Storage failures never become an empty or
    /// partially populated friend set.
    async fn find_friend_peers(
        &self,
        actor: &str,
        env: &str,
        peer_ids: &[String],
    ) -> ServiceResult<HashSet<String>>;

    /// `are_friends(x, y)` = any approved default-profile edge x→y OR y→x (D12).
    async fn has_friend_edge(&self, x: &str, y: &str, env: &str) -> ServiceResult<bool> {
        let ids = [y.to_owned()];
        Ok(self.find_friend_peers(x, env, &ids).await?.contains(y))
    }

    /// Friends of `actor` (any direction, default-profile edge) — ordered actor
    /// IDs only. This compatibility read is unpaged; pair/candidate checks must
    /// use the bounded methods above instead of filtering this full relation.
    async fn list_friends(&self, actor: &str, env: &str) -> ServiceResult<Vec<String>>;

    /// Store-owned filtering, deduplication, counting and pagination of approved
    /// active-default-profile edges in either direction. Human IDs start with
    /// the exact, case-sensitive prefix `human_`; all other IDs are Bots.
    /// Read failures are errors, never successful empty/partial pages.
    async fn list_friends_paginated(
        &self,
        actor: &str,
        env: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendIdsPage>;

    /// Candidate-bound Human → Bot friendship read: approved edges on each
    /// requested Bot's active default permission profile in `env`.
    /// Storage errors must fail the read, not become missing or allowed edges.
    async fn find_human_friend_bots(
        &self,
        _human_id: &str,
        _env: &str,
        _bot_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        Err(ServiceError::InternalError("Human friend lookup is unavailable".into()))
    }

    async fn insert_grant(&self, grant: EdgeGrant) -> ServiceResult<u64>;

    async fn revoke_grant(&self, edge_id: u64, env: &str) -> ServiceResult<()>;

    /// Revoke every current default-profile friend edge between `actor` and
    /// `peer` in `env` as one atomic operation, in stable edge-id order.
    /// Returns the IDs this call actually transitioned. No live friend edge is
    /// a successful empty result; every read, decode and write failure is an
    /// error and durable implementations roll the whole relation back.
    async fn revoke_friend_relation(
        &self,
        _actor: &str,
        _peer: &str,
        _env: &str,
    ) -> ServiceResult<Vec<u64>> {
        Err(ServiceError::InternalError("atomic friend revoke is unavailable".into()))
    }

    /// Explicit opt-in for TC auth sync: revoke a Human→Bot default-profile
    /// friend edge and record its private pending Revoke token atomically.
    /// New transitions supersede older pair tokens; a no-op creates none.
    /// Ordinary revoke_friend_relation remains independent of request storage.
    async fn revoke_friend_relation_with_auth_sync(
        &self, _human: &str, _bot: &str, _env: &str,
    ) -> ServiceResult<Vec<u64>> {
        Err(ServiceError::InternalError("tracked friend revoke is unavailable".into()))
    }

    /// Claim at most one private pending Human→Bot teardown with a 30-second
    /// lease (the TC adapter timeout is 10 seconds). Only a revoked exact edge
    /// with no current live friendship qualifies. Concurrent instances cannot
    /// claim an unexpired attempt; abandoned attempts can be reclaimed.
    async fn claim_friend_auth_revoke(
        &self, _human: &str, _bot: &str, _env: &str,
    ) -> ServiceResult<Option<FriendAuthRevokeClaim>> {
        Err(ServiceError::InternalError("friend auth revoke claims are unavailable".into()))
    }

    /// Success completes only this pending token/attempt. Failure releases its
    /// lease for a later DELETE. Stale completions are no-ops; storage errors
    /// propagate (including acknowledgement writes after successful HTTP IO).
    async fn finish_friend_auth_revoke(
        &self, _claim: &FriendAuthRevokeClaim, _env: &str, _synced: bool,
    ) -> ServiceResult<()> {
        Err(ServiceError::InternalError("friend auth revoke completion is unavailable".into()))
    }

    /// Cached source for friend-edge discrimination: `(bot_id, env) -> default profile_id`.
    async fn get_default_profile_id(&self, bot_id: &str, env: &str) -> Option<u64>;
}

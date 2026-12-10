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

#[async_trait]
pub trait EdgeGrantRepoPort: Send + Sync {
    /// Active approved edges `from -> to` in `env` (friend + non-friend).
    async fn list_active_grants(&self, from: &str, to: &str, env: &str) -> Vec<EdgeGrant>;

    /// Is `from` authorized to reach `to` in `env`? True iff at least one
    /// active approved edge `from → to` exists (friend OR non-friend: rules,
    /// non-default profile, etc.). This is directed authorization; it does not
    /// imply friendship and does not require a reverse grant.
    async fn is_authorized(&self, from: &str, to: &str, env: &str) -> bool;

    /// For two distinct Bots, require an approved edge in EACH direction to that
    /// direction's target Bot's active default profile in `env`. For Human/Bot,
    /// only Human→Bot qualifies and the peer is visible from either end. Implementations
    /// deduplicate candidates and bound each storage read to at most 100 IDs.
    /// Empty input performs no read. Storage failures never become an empty or
    /// partially populated friend set.
    async fn find_friend_peers(
        &self,
        actor: &str,
        env: &str,
        peer_ids: &[String],
    ) -> ServiceResult<HashSet<String>>;

    /// Pair form of the same reciprocal Bot / directed Human friendship predicate.
    async fn has_friend_edge(&self, x: &str, y: &str, env: &str) -> ServiceResult<bool> {
        let ids = [y.to_owned()];
        Ok(self.find_friend_peers(x, env, &ids).await?.contains(y))
    }

    /// Friends of `actor` using the same predicate as `find_friend_peers` — ordered actor
    /// IDs only. This compatibility read is unpaged; pair/candidate checks must
    /// use the bounded methods above instead of filtering this full relation.
    async fn list_friends(&self, actor: &str, env: &str) -> ServiceResult<Vec<String>>;

    /// Store-owned filtering, deduplication, counting and pagination of the
    /// same friend peers as `list_friends`. Human IDs start with
    /// the exact, case-sensitive prefix `human_`; all other IDs are Bots.
    /// Read failures are errors, never successful empty/partial pages.
    async fn list_friends_paginated(
        &self,
        actor: &str,
        env: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendIdsPage>;

    /// Human-only view of `find_friend_peers`. Reject a non-Human actor before
    /// reading; for a Human, use the same bounded, fallible friendship query.
    async fn find_human_friend_bots(
        &self,
        human_id: &str,
        env: &str,
        bot_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        if !human_id.starts_with("human_") {
            return Err(ServiceError::InvalidOperation {
                message: "Human friend lookup requires a human_ actor ID".into(),
                request_id: None,
            });
        }
        self.find_friend_peers(human_id, env, bot_ids).await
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

    /// Cached source for friend-edge discrimination: `(bot_id, env) -> default profile_id`.
    async fn get_default_profile_id(&self, bot_id: &str, env: &str) -> Option<u64>;
}

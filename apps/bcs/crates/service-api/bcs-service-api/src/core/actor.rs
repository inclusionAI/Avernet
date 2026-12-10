use async_trait::async_trait;

use super::ServiceResult;

pub use bcs_domain::{
    ActorKind, ActorStatus, EnsureHumanResult, EnsureOwnerEdgesResult, RelationEdge,
};

/// Service for managing the BCS social/relation graph (`bcs_actor_relations`).
///
/// See `docs/specs/bcs-human-actor/design.md` §4.3 for SQL templates and
/// rationale. V1 only uses `is_creator`; `kinds` / `allow` / `deny` are
/// always 0 in V1.
#[async_trait]
pub trait RelationCoreService: Send + Sync {
    /// Insert or update a relation edge.
    ///
    /// `is_creator=TRUE` MUST NOT be downgraded to `FALSE` by subsequent
    /// upserts (use `GREATEST(is_creator, VALUES(is_creator))`).
    async fn upsert_edge(&self, edge: RelationEdge) -> ServiceResult<()>;

    /// Delete a relation edge by `(from_id, to_id, env)` triple.
    /// Idempotent: deleting a non-existent edge returns Ok.
    async fn delete_edge(&self, from_id: &str, to_id: &str, env: &str) -> ServiceResult<()>;

    /// Get a relation edge by `(from_id, to_id, env)` triple.
    /// Returns `None` if no edge exists.
    async fn get_edge(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
    ) -> ServiceResult<Option<RelationEdge>>;

    /// Ensure the two owner edges for a creator/bot pair exist.
    ///
    /// Writes (idempotently):
    /// - `(from=human_id, to=bot_id, env, is_creator=TRUE)`
    /// - `(from=bot_id, to=human_id, env, is_creator=FALSE)`
    async fn ensure_owner_edges(
        &self,
        human_id: &str,
        bot_id: &str,
        env: &str,
    ) -> ServiceResult<()>;

    /// Ensure the two owner edges and return per-edge creation/upgrade counts.
    ///
    /// Same semantics as [`ensure_owner_edges`](Self::ensure_owner_edges) but
    /// returns an [`EnsureOwnerEdgesResult`] so the `/me/ensure-human` handler
    /// can report accurate `edges_created` / `edges_upgraded` counts.
    ///
    /// **No default impl is provided** — all `RelationCoreService` implementations
    /// MUST explicitly implement this to avoid silently returning zero counts.
    async fn ensure_owner_edges_counted(
        &self,
        human_id: &str,
        bot_id: &str,
        env: &str,
    ) -> ServiceResult<EnsureOwnerEdgesResult>;

    /// Add a single one-way relation edge `(caller -> target)`.
    ///
    /// Used by the "invite a public actor to collaborate" path (caller subscribes
    /// to / delegates to the target, but they do NOT become friends). Only the
    /// `caller -> target` edge is written; the reverse edge is NOT inserted.
    async fn add_relation_edge(&self, caller: &str, target: &str, env: &str) -> ServiceResult<()>;

}

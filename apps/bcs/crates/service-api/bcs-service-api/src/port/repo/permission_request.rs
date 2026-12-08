//! `PermissionRequestRepoPort` — persistence port for `permission_requests`.
use async_trait::async_trait;
use bcs_domain::edge_permission::{PermissionRequest, RequestKind, RequestStatus};

use crate::core::error::ServiceResult;

#[async_trait]
pub trait PermissionRequestRepoPort: Send + Sync {
    async fn insert(&self, request: PermissionRequest) -> ServiceResult<()>;

    async fn get(&self, request_id: &str, env: &str) -> Option<PermissionRequest>;

    /// Bounded existence read: the most recent request `from_id -> to_id`
    /// of `request_kind` and `status` authored by `created_by` in `env`,
    /// if any.
    ///
    /// Serves duplicate-guard checks that must not materialize the actor's
    /// whole request history — implementations MUST bound the read at the
    /// storage layer (SQL `LIMIT 1`), never page an unbounded list and
    /// filter in memory.
    async fn find_request(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> Option<PermissionRequest>;

    /// Query and row-decoding failures propagate; never return partial/empty success.
    /// Owner inbox: requests whose `to_id == to_id` (optionally filtered by status).
    async fn list_inbox(
        &self,
        to_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> ServiceResult<Vec<PermissionRequest>>;

    /// Sent outbox: requests whose `from_id == from_id` (optionally filtered
    /// by status). Mirrors [`Self::list_inbox`] but keyed on the sender. Used
    /// by the `Sent`/`All` directions of `ConnectService::list_requests`.
    async fn list_sent(
        &self,
        from_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> ServiceResult<Vec<PermissionRequest>>;

    /// Compare-and-set the request status.
    ///
    /// Only transitions a row whose current status is `expected`, so an
    /// approval that loses a race to a cancel (or vice versa) observes the
    /// winner's terminal state instead of overwriting it. Returns `true` when
    /// this call performed the transition, `false` when the row no longer
    /// matched `expected`. Implementations MUST express this as a single
    /// conditional UPDATE (`... WHERE request_id = ? AND env = ? AND status = ?`).
    async fn decide(
        &self,
        request_id: &str,
        env: &str,
        expected: RequestStatus,
        status: RequestStatus,
        decided_by: &str,
        decision_reason: Option<&str>,
    ) -> ServiceResult<bool>;

    /// Atomically transition a Pending Connect, write its friend edge(s), and
    /// approve/backfill any Pending reverse rows when a reverse edge is needed.
    /// `None` means the Pending claim lost; it must not write any edges.
    async fn approve_connect(
        &self,
        request: &PermissionRequest,
        decider: &str,
        target_default: u64,
        reverse_default: Option<u64>,
    ) -> ServiceResult<Option<Vec<u64>>>;

    /// Back-fill `edge_id` after approval creates the edge.
    async fn backfill_edge_id(&self, request_id: &str, env: &str, edge_id: u64) -> ServiceResult<()>;
}

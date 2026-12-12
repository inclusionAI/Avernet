//! `PermissionRequestRepoPort` — persistence port for `permission_requests`.
use async_trait::async_trait;
use bcs_domain::edge_permission::{EdgeGrant, PermissionRequest, RequestKind, RequestStatus};

use crate::core::error::{ServiceError, ServiceResult};

/// One conditional Connect decision. Pending claim, optional edge writes and
/// the generated reverse-row decision are one persistence operation.
#[derive(Debug, Clone)]
pub struct ConnectDecisionCommand {
    pub request_id: String,
    pub env: String,
    pub status: RequestStatus,
    pub decided_by: String,
    pub decision_reason: Option<String>,
    pub reverse_request_id: Option<String>,
    /// Approved friend edges in forward-then-reverse order. Empty for
    /// reject/cancel, one for Human→Bot approval and two for Bot↔Bot approval.
    pub approval_edges: Vec<EdgeGrant>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ConnectDecisionOutcome {
    Applied { edge_ids: Vec<u64> },
    NotPending,
}

/// Result of the store-side create claim. Only `Created` owns post-commit effects.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ConnectCreationOutcome {
    Created(Vec<u64>),
    ExistingPending(String),
    AlreadyFriends,
}

#[async_trait]
pub trait PermissionRequestRepoPort: Send + Sync {
    async fn insert(&self, request: PermissionRequest) -> ServiceResult<()>;

    /// Atomically create the one or two rows of a logical Connect request.
    /// Pending rows have no `approval_edges`; approved snapshots have one edge
    /// per row. Concurrent attempts return the committed existing state; only a fresh
    /// creation returns edge IDs corresponding to `approval_edges` in order.
    async fn create_connect_requests(
        &self,
        _requests: Vec<PermissionRequest>,
        _approval_edges: Vec<EdgeGrant>,
    ) -> ServiceResult<ConnectCreationOutcome> {
        Err(ServiceError::InternalError("atomic Connect creation is unavailable".into()))
    }

    async fn get(&self, request_id: &str, env: &str) -> Option<PermissionRequest>;

    /// Strict committed-state read used after a conditional decision misses.
    /// Unlike the compatibility `get`, query and row-decoding failures propagate.
    async fn get_strict(&self, _request_id: &str, _env: &str) -> ServiceResult<Option<PermissionRequest>> {
        Err(ServiceError::InternalError("strict permission request read is unavailable".into()))
    }

    /// Claim and complete a Connect decision atomically. A non-pending or
    /// non-Connect request changes no edge and returns `NotPending`; the caller
    /// then resolves idempotency/conflict semantics from `get_strict`.
    async fn decide_connect(&self, _command: ConnectDecisionCommand) -> ServiceResult<ConnectDecisionOutcome> {
        Err(ServiceError::InternalError("atomic Connect decision is unavailable".into()))
    }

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

    /// Strict form of [`Self::find_request`] for authoritative duplicate guards.
    /// Storage and row-decoding failures propagate instead of becoming `None`.
    async fn find_request_strict(
        &self,
        _from_id: &str,
        _to_id: &str,
        _env: &str,
        _request_kind: RequestKind,
        _status: RequestStatus,
        _created_by: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        Err(ServiceError::InternalError("strict permission request duplicate lookup is unavailable".into()))
    }

    /// Resolve an unambiguous generated mirror of an already-issued native Connect
    /// pair with independent IDs. An absent mirror does not authorize a Bot↔Bot approval.
    async fn find_generated_reverse_connect(
        &self,
        _from_id: &str,
        _to_id: &str,
        _env: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        Err(ServiceError::InternalError("generated reverse Connect lookup is unavailable".into()))
    }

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

    async fn decide(
        &self,
        request_id: &str,
        env: &str,
        status: RequestStatus,
        decided_by: &str,
        decision_reason: Option<&str>,
    ) -> ServiceResult<()>;

    /// Back-fill `edge_id` after approval creates the edge.
    async fn backfill_edge_id(&self, request_id: &str, env: &str, edge_id: u64) -> ServiceResult<()>;
}

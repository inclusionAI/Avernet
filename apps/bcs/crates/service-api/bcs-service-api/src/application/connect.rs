//! `ConnectService` — inbound use case for friend connect lifecycle.
//!
//! Route-facing; called by `routes/friends.rs`. Orchestrates `PermissionRequestRepo`,
//! `EdgeGrantRepo`, `PermissionProfileRepo` (wired in a later installment).
use std::collections::HashSet;

use async_trait::async_trait;
use bcs_domain::edge_permission::{FriendListEntry, PermissionRequest, RequestKind, RequestStatus};

use crate::core::error::{ServiceError, ServiceResult};
use crate::principal::RequestAuthHeaders;
pub use crate::port::repo::edge_grant::FriendListQuery;

/// Enriched page; ordering and filtered total are supplied by the repository.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FriendEntriesPage {
    pub items: Vec<FriendListEntry>,
    pub total: u64,
}

/// Outcome of `create_connect`. Mirrors `POST /friends/request` response.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ConnectStatus {
    Pending,
    Approved,
    /// Historical runtime admission result for public discoverability;
    /// explicit friend-add auto-approval should still create durable edges.
    PublicNoEdge,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConnectResult {
    pub request_ids: Vec<String>,
    pub edge_ids: Vec<u64>,
    pub status: ConnectStatus,
    pub auto_accepted: bool,
}

/// Direction filter for `list_requests` (mirrors `GET /friends/requests?direction=`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RequestDirection {
    /// Requests received by the actor (default).
    Received,
    /// Requests sent by the actor.
    Sent,
    /// Both sent and received.
    All,
}

/// Paginated result of `ConnectService::list_requests`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RequestsPage {
    pub items: Vec<PermissionRequest>,
    pub total: u32,
    pub page: u32,
    pub page_size: u32,
}

#[async_trait]
pub trait ConnectService: Send + Sync {
    /// Human→Bot: 1 request (+1 edge on approve). Bot↔Bot: 2 requests (+2 edges).
    /// The second Bot↔Bot row is a generated reverse mirror, not an independent
    /// peer request; it cannot be decided directly.
    async fn create_connect(
        &self,
        caller: &str,
        to_bot: &str,
        message: Option<String>,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<ConnectResult>;

    /// Legacy ingress authenticated the caller as this Bot. The Connect
    /// decision is unchanged; only delivery of a new approval event may use
    /// the applicant Bot's verified ownership when no Human is present.
    async fn create_connect_as_legacy_bot(
        &self,
        caller: &str,
        to_bot: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<ConnectResult> {
        self.create_connect(caller, to_bot, None, request_auth).await
    }

    /// Owner (or auto) approves; same-tx builds edge(s) + back-fills request.edge_id.
    /// Returns created edge_ids. Idempotent on already-approved.
    ///
    /// `request_auth` carries the inbound HTTP principal headers so the
    /// friend-auth-sync trigger (Task 11b) can forward them to the backend.
    async fn approve(
        &self,
        request_id: &str,
        decider: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>>;

    async fn reject(
        &self,
        request_id: &str,
        decider: &str,
        reason: Option<String>,
    ) -> ServiceResult<()>;

    /// Caller withdraws a pending request.
    async fn cancel(&self, request_id: &str) -> ServiceResult<()>;

    /// Fetch a Connect request by ID for delivery-layer authorization checks. Other request kinds are not found.
    async fn get_request(&self, request_id: &str) -> ServiceResult<PermissionRequest>;

    /// Unfriend: revoke friend edge(s) only (human→bot 1 / bot↔bot 2). Other edges untouched.
    /// Returns the revoked edge_ids.
    ///
    /// `request_auth` carries the inbound HTTP principal headers so the
    /// friend-auth-sync revoke trigger (Task 11d) can forward them to the backend.
    async fn revoke_friend(
        &self,
        caller: &str,
        target: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>>;

    /// Owner-initiated removal: revoke the friend-profile edge(s) between the
    /// two given actors, mirroring the orientation rules the caller chooses
    /// (human→bot auth-sync fires only for a human `first` argument). The
    /// default delegates to `revoke_friend`; the durable implementation
    /// overrides to revoke atomically per edge and also emit the
    /// `RemovedByOwner` notice when at least one edge actually transitioned.
    async fn revoke_friend_as_owner(
        &self,
        first: &str,
        second: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>> {
        self.revoke_friend(first, second, request_auth).await
    }

    /// Friend list (reciprocal Bot edges or a directed Human→Bot edge), enriched.
    async fn list_friends(&self, actor: &str) -> ServiceResult<Vec<FriendListEntry>>;

    /// Bounded friend list with the same directional semantics as list_friends.
    /// Filtering and pagination MUST run in the repository, not on a full list.
    async fn list_friends_paginated(
        &self,
        actor: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendEntriesPage>;

    /// Return the requested Bot IDs with active friendship from this Human in
    /// the service environment. Never consult legacy relation mirrors.
    async fn find_human_friend_bots(
        &self,
        _human_id: &str,
        _bot_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        Err(ServiceError::InternalError("Human friend lookup is unavailable".into()))
    }

    /// Owner inbox / sent list (`GET /friends/requests`). Paginated.
    /// Other request kinds and generated reverse Connect mirrors are excluded before totals and pagination.
    async fn list_requests(
        &self,
        actor: &str,
        direction: RequestDirection,
        status: Option<RequestStatus>,
        page: u32,
        page_size: u32,
    ) -> ServiceResult<RequestsPage>;

    /// The caller's own pending Connect request toward `to`, if one exists —
    /// the legacy duplicate-pending (409) guard read.
    ///
    /// The default scans ONE bounded page so compatibility fakes keep
    /// compiling; production implementations MUST override with a bounded
    /// existence query (`LIMIT 1` at the store) instead of materializing
    /// the caller's whole request history.
    async fn find_pending_self_connect(
        &self,
        caller: &str,
        to: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        let page = self
            .list_requests(
                caller,
                RequestDirection::Sent,
                Some(RequestStatus::Pending),
                1,
                100,
            )
            .await?;
        Ok(page
            .items
            .into_iter()
            .find(|request| {
                request.request_kind == RequestKind::Connect
                    && request.to_id == to
                    && request.created_by == caller
            }))
    }
}

//! Shared stateful fake for the OpenAPI V1 invitation/friend-connection facade tests.
//!
//! The V1 friend-connection facade is converged onto the edge-permission
//! `ConnectService`. The fake records the exact commands the facade forwards
//! and serves stateful results, so the tests assert the facade's real
//! forwarding, authorization and projection behavior instead of re-implementing
//! it in the test.

#![allow(dead_code, reason = "each test binary uses a subset of the fakes")]

use std::sync::Mutex;

use async_trait::async_trait;
use bcs_domain::edge_permission::{FriendListEntry as EdgeFriendListEntry, PermissionRequest};
use bcs_service_api::application::connect::{
    ConnectResult, ConnectService, ConnectStatus, FriendEntriesPage, FriendListQuery,
    RequestDirection, RequestsPage,
};
use bcs_service_api::{RequestAuthHeaders, ServiceError, ServiceResult};

fn lock<T>(mutex: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    mutex.lock().expect("fake mutex poisoned")
}

/// Stateful `ConnectService` fake: a small request store plus a friendship
/// list the revoke paths can trim. Entry points the facade must not call
/// panic, so a wiring bug fails the test instead of passing silently.
#[derive(Default)]
pub struct FakeConnectService {
    requests: Mutex<Vec<PermissionRequest>>,
    next_request_id: Mutex<u64>,
    clock: Mutex<u64>,
    friendships: Mutex<Vec<(String, String)>>,
    revoke_calls: Mutex<Vec<(String, String)>>,
    revoke_error: Mutex<Option<ServiceError>>,
    get_error: Mutex<Option<ServiceError>>,
    /// Inbound auth context each mutating command carried, in call order.
    request_auths: Mutex<Vec<(&'static str, Option<RequestAuthHeaders>)>>,
}

impl FakeConnectService {
    pub fn new() -> Self {
        let fake = Self::default();
        *lock(&fake.clock) = 1_000;
        fake
    }

    /// Seed a request row exactly as the connect store would hold it.
    pub fn seed(&self, request: PermissionRequest) {
        lock(&self.requests).push(request);
    }

    /// Seed a symmetric friendship edge the revoke path can remove.
    pub fn add_friendship(&self, bot_uuid: &str, friend_bot_uuid: &str) {
        lock(&self.friendships).push((
            bot_uuid.to_string(),
            friend_bot_uuid.to_string(),
        ));
    }

    /// Every `revoke_friend(caller, target)` call the facade made, in order.
    pub fn revoke_calls(&self) -> Vec<(String, String)> {
        lock(&self.revoke_calls).clone()
    }

    /// Inbound auth context carried by each mutating command, in call order.
    pub fn request_auths(&self) -> Vec<(&'static str, Option<RequestAuthHeaders>)> {
        lock(&self.request_auths).clone()
    }

    /// Current status of a seeded/created request.
    pub fn status_of(&self, request_id: &str) -> Option<bcs_domain::edge_permission::RequestStatus> {
        lock(&self.requests)
            .iter()
            .find(|request| request.request_id == request_id)
            .map(|request| request.status.clone())
    }

    pub fn fail_revoke_with(&self, error: ServiceError) {
        *lock(&self.revoke_error) = Some(error);
    }

    pub fn fail_get_with(&self, error: ServiceError) {
        *lock(&self.get_error) = Some(error);
    }

    fn next_timestamp(&self) -> u64 {
        let mut clock = lock(&self.clock);
        let now = *clock;
        *clock += 10;
        now
    }
}

#[async_trait]
impl ConnectService for FakeConnectService {
    async fn create_connect(
        &self,
        caller: &str,
        to_bot: &str,
        _message: Option<String>,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<ConnectResult> {
        lock(&self.request_auths).push(("create", request_auth));
        let id = {
            let mut next = lock(&self.next_request_id);
            *next += 1;
            format!("connect-req-{:032x}", *next)
        };
        let now = self.next_timestamp();
        lock(&self.requests).push(PermissionRequest {
            request_id: id.clone(),
            edge_id: None,
            env: "dev".to_string(),
            from_id: caller.to_string(),
            to_id: to_bot.to_string(),
            request_kind: bcs_domain::edge_permission::RequestKind::Connect,
            requested_ref_id: None,
            requested_rules: None,
            message: None,
            status: bcs_domain::edge_permission::RequestStatus::Pending,
            decision_reason: None,
            created_by: caller.to_string(),
            decided_by: None,
            decided_at: None,
            created_at: now,
            updated_at: now,
        });
        Ok(ConnectResult {
            request_ids: vec![id],
            edge_ids: Vec::new(),
            status: ConnectStatus::Pending,
            auto_accepted: false,
        })
    }

    async fn approve(
        &self,
        request_id: &str,
        decider: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>> {
        lock(&self.request_auths).push(("approve", request_auth));
        let mut requests = lock(&self.requests);
        let Some(request) = requests
            .iter_mut()
            .find(|request| request.request_id == request_id)
        else {
            return Err(ServiceError::FriendRequestNotFound(request_id.to_string()));
        };
        request.status = bcs_domain::edge_permission::RequestStatus::Approved;
        request.decided_by = Some(decider.to_string());
        Ok(Vec::new())
    }

    async fn reject(
        &self,
        request_id: &str,
        decider: &str,
        _reason: Option<String>,
    ) -> ServiceResult<()> {
        let mut requests = lock(&self.requests);
        let Some(request) = requests
            .iter_mut()
            .find(|request| request.request_id == request_id)
        else {
            return Err(ServiceError::FriendRequestNotFound(request_id.to_string()));
        };
        request.status = bcs_domain::edge_permission::RequestStatus::Rejected;
        request.decided_by = Some(decider.to_string());
        Ok(())
    }

    async fn cancel(&self, request_id: &str) -> ServiceResult<()> {
        let mut requests = lock(&self.requests);
        let Some(request) = requests
            .iter_mut()
            .find(|request| request.request_id == request_id)
        else {
            return Err(ServiceError::FriendRequestNotFound(request_id.to_string()));
        };
        request.status = bcs_domain::edge_permission::RequestStatus::Cancelled;
        Ok(())
    }

    async fn get_request(&self, request_id: &str) -> ServiceResult<PermissionRequest> {
        if let Some(error) = lock(&self.get_error).take() {
            return Err(error);
        }
        lock(&self.requests)
            .iter()
            .find(|request| request.request_id == request_id)
            .cloned()
            .ok_or_else(|| ServiceError::FriendRequestNotFound(request_id.to_string()))
    }

    async fn revoke_friend(
        &self,
        caller: &str,
        target: &str,
        _request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>> {
        lock(&self.revoke_calls).push((caller.to_string(), target.to_string()));
        if let Some(error) = lock(&self.revoke_error).take() {
            return Err(error);
        }
        let mut friendships = lock(&self.friendships);
        let before = friendships.len();
        friendships.retain(|(left, right)| {
            !((left == caller && right == target) || (left == target && right == caller))
        });
        let revoked = before - friendships.len();
        Ok((1..=revoked as u64).collect())
    }

    async fn list_friends(&self, _actor: &str) -> ServiceResult<Vec<EdgeFriendListEntry>> {
        unreachable!("the V1 facade must not fetch the full friend list")
    }

    async fn list_friends_paginated(
        &self,
        _actor: &str,
        _query: FriendListQuery,
    ) -> ServiceResult<FriendEntriesPage> {
        unreachable!("tests page friends through FriendListConnect, not this fake")
    }

    async fn list_requests(
        &self,
        _actor: &str,
        _direction: RequestDirection,
        _status: Option<bcs_domain::edge_permission::RequestStatus>,
        _page: u32,
        _page_size: u32,
    ) -> ServiceResult<RequestsPage> {
        unreachable!("the V1 facade list path is not exercised by these tests")
    }
}

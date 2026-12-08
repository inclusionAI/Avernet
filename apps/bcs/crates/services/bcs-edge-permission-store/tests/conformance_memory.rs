//! Rule 25 conformance drivers for the in-memory edge-permission stores.
//!
//! Same reusable contract functions the SQLite/MySQL drivers run, so the
//! in-memory bootstrap path is held to the same repo-port behavior as the
//! durable stores.

use std::sync::Arc;

use bcs_edge_permission_store::memory::{
    MemoryEdgeGrantStore, MemoryPermissionProfileStore, MemoryPermissionRequestStore,
};
use bcs_domain::edge_permission::{PermissionRequest, RequestKind, RequestStatus};
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort, PermissionRequestRepoPort};
use bcs_test_support::contract::repo::{
    run_edge_grant_repo_contract, run_permission_profile_repo_contract,
    run_permission_request_repo_contract,
};

const ENV: &str = "test";

#[tokio::test]
async fn memory_edge_grant_repo_contract() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    profiles
        .ensure_default_profile("bot_target:001", ENV)
        .await
        .expect("seed default profile");
    let store = MemoryEdgeGrantStore::new(profiles);
    run_edge_grant_repo_contract(&store, ENV, "bot_target:001", "human_1").await;
}

#[tokio::test]
async fn memory_permission_profile_repo_contract() {
    let store = MemoryPermissionProfileStore::new();
    run_permission_profile_repo_contract(&store, ENV).await;
}

#[tokio::test]
async fn memory_permission_request_repo_contract() {
    let store = MemoryPermissionRequestStore::new();
    run_permission_request_repo_contract(&store, ENV).await;
}
#[tokio::test]
async fn memory_connect_approval_commits_request_and_edge() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let profile = profiles.ensure_default_profile("bot_target:001", ENV).await.unwrap();
    let edges = Arc::new(MemoryEdgeGrantStore::new(profiles));
    let store = MemoryPermissionRequestStore::with_edge_grants(edges.clone());
    let request = PermissionRequest {
        request_id: "request-1".into(),
        edge_id: None,
        env: ENV.into(),
        from_id: "human_1".into(),
        to_id: "bot_target:001".into(),
        request_kind: RequestKind::Connect,
        requested_ref_id: None,
        requested_rules: None,
        message: None,
        status: RequestStatus::Pending,
        decision_reason: None,
        created_by: "human_1".into(),
        decided_by: None,
        decided_at: None,
        created_at: 0,
        updated_at: 0,
    };
    store.insert(request.clone()).await.unwrap();
    let committed = store.approve_connect(&request, "owner", profile, None).await.unwrap().unwrap();
    let stored = store.get(&request.request_id, ENV).await.unwrap();
    assert_eq!(stored.status, RequestStatus::Approved);
    assert_eq!(stored.edge_id, Some(committed[0]));
    assert!(edges.has_friend_edge("human_1", "bot_target:001", ENV).await);
    assert_eq!(store.approve_connect(&request, "owner", profile, None).await.unwrap(), None);
}

//! Wire-level regression: tombstones and Human actors must reach Fuse DELETE.
use std::sync::Arc;
use std::time::Duration;

use async_trait::async_trait;
use bcs_config_api::BcsFuseConfig;
use bcs_service_api::port::repo::a2a_bot::{A2aCatalogRepoPort, CatalogCardSnapshot};
use bcs_service_api::port::repo::bot_control_plane::BotControlPlaneRepoPort;
use bcs_service_api::types::{BotCandidateReadQuery, BotCandidateReadRecord, BotControlPlaneDescriptor,
    BotControlPlaneOwnedQuery, BotControlPlanePatch, BotControlPlaneRecord, BotSearchCandidateQuery, BotTaskModesQuery};
use bcs_service_api::{ActorKind, ActorStatus, ServiceResult, UserVisibility};
use bcs_test_support::NoopGroupCoreService;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use super::{CardChangeQueue, FuseCardSyncLifecycle};
use bcs_fuse_client::FuseClient;
use bcs_service_api::lifecycle::ServiceLifecycle;
use bcs_service_api::port::CatalogChangePort;

struct ControlPlane;
fn record(id: &str, kind: ActorKind) -> BotControlPlaneRecord {
    BotControlPlaneRecord {
        bot_id: id.into(), kind, name: "Prior Catalog Entry".into(),
        visibility: "public".into(), status: ActorStatus::Online, env: "test".into(),
        created_by: None, descriptor: BotControlPlaneDescriptor {
            summary: "old".into(), domains: vec![], skills: vec![], scopes: vec![],
        }, agent_code: None, task_claim_mode: false, task_dream_mode: false,
        created_at: 0, updated_at: 0, user_visibility: UserVisibility::Protected,
        friend_ext: Default::default(), friend_check_in_strategy: Default::default(),
    }
}
#[async_trait]
impl BotControlPlaneRepoPort for ControlPlane {
    async fn get_control_plane(&self, id: &str, _: &str) -> ServiceResult<Option<BotControlPlaneRecord>> {
        Ok(match id {
            // Simulates a control-plane adapter/cache lagging the soft-delete,
            // while the live Card snapshot already excludes the deleted row.
            "soft-deleted" => Some(record(id, ActorKind::Bot)),
            "converted-human" => Some(record(id, ActorKind::Human)),
            "absent" => None,
            _ => panic!("unexpected id"),
        })
    }
    async fn list_control_plane_candidates(&self, _: BotCandidateReadQuery) -> ServiceResult<(Vec<BotCandidateReadRecord>, u64)> { panic!("unused") }
    async fn search_control_plane_candidates(&self, _: BotSearchCandidateQuery) -> ServiceResult<(Vec<BotCandidateReadRecord>, u64)> { panic!("unused") }
    async fn list_control_plane_by_creator(&self, _: BotControlPlaneOwnedQuery) -> ServiceResult<Vec<BotControlPlaneRecord>> { panic!("unused") }
    async fn list_control_plane_by_task_modes(&self, _: BotTaskModesQuery) -> ServiceResult<Vec<BotControlPlaneRecord>> { panic!("unused") }
    async fn patch_control_plane(&self, _: &str, _: &str, _: BotControlPlanePatch) -> ServiceResult<Option<BotControlPlaneRecord>> { panic!("unused") }
}

struct CardRows;
#[async_trait]
impl A2aCatalogRepoPort for CardRows {
    async fn catalog_snapshot(&self, id: &str) -> ServiceResult<Option<CatalogCardSnapshot>> {
        assert_eq!(id, "soft-deleted", "Human/absent must not read stale Card or labels");
        Ok(None) // bcs_bots.is_deleted=1; old Card/labels can be malformed.
    }
}

struct PublishingControlPlane;
#[async_trait]
impl BotControlPlaneRepoPort for PublishingControlPlane {
    async fn get_control_plane(&self, id: &str, _: &str) -> ServiceResult<Option<BotControlPlaneRecord>> {
        assert_eq!(id, "no-card-rejected", "only the rejected Bot publishes");
        Ok(Some(record(id, ActorKind::Bot)))
    }
    async fn list_control_plane_candidates(&self, _: BotCandidateReadQuery) -> ServiceResult<(Vec<BotCandidateReadRecord>, u64)> { panic!("unused") }
    async fn search_control_plane_candidates(&self, _: BotSearchCandidateQuery) -> ServiceResult<(Vec<BotCandidateReadRecord>, u64)> { panic!("unused") }
    async fn list_control_plane_by_creator(&self, _: BotControlPlaneOwnedQuery) -> ServiceResult<Vec<BotControlPlaneRecord>> { panic!("unused") }
    async fn list_control_plane_by_task_modes(&self, _: BotTaskModesQuery) -> ServiceResult<Vec<BotControlPlaneRecord>> { panic!("unused") }
    async fn patch_control_plane(&self, _: &str, _: &str, _: BotControlPlanePatch) -> ServiceResult<Option<BotControlPlaneRecord>> { panic!("unused") }
}

struct PublishingCardRows;
#[async_trait]
impl A2aCatalogRepoPort for PublishingCardRows {
    async fn catalog_snapshot(&self, id: &str) -> ServiceResult<Option<CatalogCardSnapshot>> {
        assert_eq!(id, "no-card-rejected", "only the rejected Bot publishes");
        // A live row without a committed Card keeps the generic projection:
        // the write must be a PUT, not a DELETE.
        Ok(Some(CatalogCardSnapshot {
            agent_card: None,
            catalog_labels: Default::default(),
        }))
    }
}

/// Serve `status` for every request and report the collected request lines.
///
/// The accept loop spawns eagerly: a bound-but-unpolled listener would park
/// connections in the backlog until the client times out instead of being
/// refused, so the server must be live before the first request is made.
fn rejecting_server(
    listener: tokio::net::TcpListener,
    status: &'static str,
) -> tokio::sync::oneshot::Receiver<Vec<String>> {
    use tokio::sync::mpsc;
    let (tx, mut rx) = mpsc::channel::<String>(16);
    tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else { break };
            let mut bytes = Vec::new();
            while !bytes.windows(4).any(|window| window == b"\r\n\r\n") {
                let mut chunk = [0u8; 1024];
                let size = socket.read(&mut chunk).await.unwrap();
                assert!(size > 0, "request ended without headers");
                bytes.extend_from_slice(&chunk[..size]);
            }
            let line = String::from_utf8(bytes).unwrap().lines().next().unwrap().to_string();
            let response = format!("HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
            socket.write_all(response.as_bytes()).await.unwrap();
            if tx.send(line).await.is_err() { break; }
        }
    });
    let (done, receiver) = tokio::sync::oneshot::channel::<Vec<String>>();
    tokio::spawn(async move {
        let mut requests = Vec::new();
        // The retry backoff between attempts stays far below this idle
        // window, so collection stops once the caller goes quiet.
        while let Ok(line) = tokio::time::timeout(Duration::from_millis(250), rx.recv()).await {
            match line {
                Some(line) => requests.push(line),
                None => break,
            }
        }
        let _ = done.send(requests);
    });
    receiver
}

/// A permanent Fuse rejection (HTTP 400) must not burn the retry budget: the
/// Card is published once, then the worker waits for the next change.
#[tokio::test]
async fn permanent_rejection_publishes_once_and_waits_for_next_change() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "400 Bad Request");
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(PublishingControlPlane),
        Some(Arc::new(PublishingCardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("no-card-rejected");
    // The obsolete behavior retried the same rejection ten times; the idle
    // window is wide enough for all those retries to arrive before asserting.
    let requests = server.await.expect("collected requests");
    assert_eq!(requests, ["PUT /api/v2/agent-cards/no-card-rejected HTTP/1.1"]);
    worker.shutdown().await.unwrap();
}

/// Transient failures keep the full bounded retry window before giving up.
#[tokio::test]
async fn transient_failures_still_retry_to_exhaustion() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "503 Service Unavailable");
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(PublishingControlPlane),
        Some(Arc::new(PublishingCardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("no-card-rejected");
    let requests = server.await.expect("collected requests");
    assert_eq!(requests.len(), 10, "transient failures must keep the retry budget");
    assert!(requests.iter().all(|line| line == "PUT /api/v2/agent-cards/no-card-rejected HTTP/1.1"));
    worker.shutdown().await.unwrap();
}

#[tokio::test]
async fn worker_deletes_missing_human_and_soft_deleted_even_with_stale_control_plane() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = tokio::spawn(async move {
        let mut requests = Vec::new();
        for _ in 0..3 {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut bytes = Vec::new();
            while !bytes.windows(4).any(|window| window == b"\r\n\r\n") {
                let mut chunk = [0u8; 1024];
                let size = socket.read(&mut chunk).await.unwrap();
                assert!(size > 0, "request ended without headers");
                bytes.extend_from_slice(&chunk[..size]);
            }
            requests.push(String::from_utf8(bytes).unwrap().lines().next().unwrap().to_string());
            let body = r#"{"deleted":true}"#;
            let response = format!("HTTP/1.1 202 Accepted\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            socket.write_all(response.as_bytes()).await.unwrap();
        }
        requests
    });
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(ControlPlane),
        Some(Arc::new(CardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    for id in ["soft-deleted", "converted-human", "absent"] { queue.agent_changed(id); }
    let requests = tokio::time::timeout(Duration::from_secs(5), server).await.expect("three DELETEs").unwrap();
    assert_eq!(requests, [
        "DELETE /api/v2/agent-cards/soft-deleted HTTP/1.1",
        "DELETE /api/v2/agent-cards/converted-human HTTP/1.1",
        "DELETE /api/v2/agent-cards/absent HTTP/1.1",
    ]);
    worker.shutdown().await.unwrap();
}

/// An unauthorized verdict is the auth-deny case for Card writes: permanent,
/// never retried, and surfaced once like every other deterministic rejection.
#[tokio::test]
async fn unauthorized_rejection_is_permanent_and_not_retried() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "401 Unauthorized");
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(PublishingControlPlane),
        Some(Arc::new(PublishingCardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("no-card-rejected");
    let requests = server.await.expect("collected requests");
    assert_eq!(requests, ["PUT /api/v2/agent-cards/no-card-rejected HTTP/1.1"]);
    worker.shutdown().await.unwrap();
}

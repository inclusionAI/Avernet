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
use tracing_subscriber::{layer::SubscriberExt, Layer};

/// In-memory sink for `tracing` events emitted by the spawned card-sync worker.
#[derive(Clone, Default)]
struct CapturedLogs(Arc<std::sync::Mutex<Vec<u8>>>);

impl std::io::Write for CapturedLogs {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
}

impl CapturedLogs {
    /// Parsed JSON event records, one per emitted event line.
    fn events(&self) -> Vec<serde_json::Value> {
        let text = String::from_utf8(self.0.lock().unwrap().clone()).unwrap();
        text.lines()
            .filter(|line| !line.trim().is_empty())
            .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
            .collect()
    }
}

/// Install a thread-local subscriber that captures `card_sync` worker logs
/// and return its buffer plus a guard to hold for the whole test.
///
/// The publish loop runs on a `tokio::spawn`'d task, so a per-task
/// `with_subscriber` wrapper cannot observe it. The `#[tokio::test]`
/// current-thread runtime polls that task on the calling thread, and holding
/// the `set_default` guard for the test duration routes the worker's events
/// into `logs` instead of the global sink — which is what lets a test pin the
/// log *level* of the rejection, not just the request count.
fn capture_card_sync_events() -> (CapturedLogs, tracing::subscriber::DefaultGuard) {
    let logs = CapturedLogs::default();
    let sink = logs.clone();
    let subscriber = tracing_subscriber::registry().with(
        tracing_subscriber::fmt::layer()
            .json()
            .with_writer(move || sink.clone())
            .with_filter(
                tracing_subscriber::filter::Targets::new()
                    .with_target("bcs_fusion::core::card_sync", tracing::Level::TRACE),
            ),
    );
    let guard = tracing::subscriber::set_default(subscriber);
    (logs, guard)
}

/// Levels at which the worker reported a Card sync rejection, in order.
fn rejection_levels(logs: &CapturedLogs) -> Vec<String> {
    logs.events()
        .into_iter()
        .filter_map(|event| {
            let message = event.get("fields")?.get("message")?.as_str()?;
            if message.starts_with("Card sync rejected") {
                event.get("level").and_then(|level| level.as_str()).map(str::to_owned)
            } else {
                None
            }
        })
        .collect()
}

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

/// A committed Card that is not a JSON object cannot be projected, so the
/// publish fails locally before it reaches Fuse transport — the case the
/// `Permanent` arm must keep at error since there is no transport-layer warn
/// to fall back on.
struct MalformedCardRows;
#[async_trait]
impl A2aCatalogRepoPort for MalformedCardRows {
    async fn catalog_snapshot(&self, id: &str) -> ServiceResult<Option<CatalogCardSnapshot>> {
        assert_eq!(id, "no-card-rejected", "only the rejected Bot publishes");
        Ok(Some(CatalogCardSnapshot {
            agent_card: Some(serde_json::json!("not-an-object")),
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
/// Card is published once, then the worker waits for the next change. The
/// rejection is also pinned to the warn level, so swapping the warn and error
/// arms still fails the assertion — not just the request count.
#[tokio::test]
async fn permanent_rejection_publishes_once_and_waits_for_next_change() {
    let (logs, _guard) = capture_card_sync_events();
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
    // A content-rejected Card write (PUT 400) is surfaced once at warn and
    // never at error: it is treated as a non-service fault that does not
    // reopen the online-error patrol, and the Fuse transport already
    // records the failed write at warn. Swapping the warn and error arms
    // must fail this assertion, not just the request count above.
    assert_eq!(
        rejection_levels(&logs),
        vec!["WARN".to_owned()],
        "a PUT 400 content rejection must surface at warn, never error"
    );
}

/// Transient failures keep the full bounded retry window before giving up,
/// and the level split survives the exhaustion path: the queued retries stay
/// at warn while the final abandoned attempt surfaces at error.
#[tokio::test]
async fn transient_failures_still_retry_to_exhaustion() {
    let (logs, _guard) = capture_card_sync_events();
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
    let events = logs.events();
    let queued = events.iter().filter(|event| {
        let message = event.get("fields").and_then(|f| f.get("message")).and_then(|m| m.as_str());
        message.map(|m| m.starts_with("Card sync failed; queued for retry")).unwrap_or(false)
            && event.get("level").and_then(|level| level.as_str()) == Some("WARN")
    }).count();
    let exhausted = events.iter().filter(|event| {
        let message = event.get("fields").and_then(|f| f.get("message")).and_then(|m| m.as_str());
        message.map(|m| m.starts_with("Card sync exhausted retries")).unwrap_or(false)
            && event.get("level").and_then(|level| level.as_str()) == Some("ERROR")
    }).count();
    assert_eq!(queued, 9, "the nine queued retries stay at warn before the final attempt");
    assert_eq!(exhausted, 1, "retry exhaustion must still surface at error, not warn");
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

/// An unauthorized verdict is the auth-deny case for Card publishes (PUT):
/// permanent, never retried, and surfaced once like every other deterministic
/// rejection. A rejected publish self-heals on the next change, so it needs
/// no retry budget. Deletes are covered separately below. The auth verdict is
/// pinned to the error level so it does not lose patrol visibility to the
/// content-rejection downgrade.
#[tokio::test]
async fn unauthorized_rejection_is_permanent_and_not_retried() {
    let (logs, _guard) = capture_card_sync_events();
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
    assert_eq!(
        rejection_levels(&logs),
        vec!["ERROR".to_owned()],
        "an auth-class PUT rejection (401) must stay at error, not be downgraded to warn"
    );
}

/// A transient auth-class verdict during a Fuse auth configuration switch
/// must not abandon a Card delete after one attempt: a failed delete leaves
/// residue that no later change or scan would correct, so 401/403 on a
/// DELETE keep the bounded backoff window and are exhausted visibly.
#[tokio::test]
async fn delete_auth_rejection_keeps_bounded_retry_window() {
    for status in ["401 Unauthorized", "403 Forbidden"] {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let server = rejecting_server(listener, status);
        let queue = Arc::new(CardChangeQueue::default());
        let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
        let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(ControlPlane),
            Some(Arc::new(CardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
        worker.initialize().await.unwrap();
        queue.agent_changed("soft-deleted");
        let requests = server.await.expect("collected requests");
        assert_eq!(requests.len(), 10, "{status}: auth-class DELETE rejections must keep the retry budget");
        assert!(requests.iter().all(|line| line == "DELETE /api/v2/agent-cards/soft-deleted HTTP/1.1"));
        worker.shutdown().await.unwrap();
    }
}

/// Recovery within the retry window: when the auth outage ends, the bounded
/// retries complete the cleanup on their own — the delete succeeds on the
/// next attempt without any new change event.
#[tokio::test]
async fn delete_auth_rejection_recovers_within_retry_window() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let mut server = scripted_server(listener, vec![
        ("401 Unauthorized", ""),
        ("202 Accepted", r#"{"deleted":true}"#),
    ]);
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(ControlPlane),
        Some(Arc::new(CardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("soft-deleted");
    for attempt in 1..=2 {
        let (line, _) = tokio::time::timeout(Duration::from_secs(5), server.recv())
            .await.unwrap_or_else(|_| panic!("DELETE attempt {attempt} recorded")).unwrap();
        assert_eq!(line, "DELETE /api/v2/agent-cards/soft-deleted HTTP/1.1");
    }
    assert!(tokio::time::timeout(Duration::from_millis(400), server.recv()).await
        .is_err(), "the delete succeeded inside the retry window; no further requests");
    worker.shutdown().await.unwrap();
}

/// The auth-class carve-out is narrow: a content-class rejection on a DELETE
/// stays deterministic-permanent, so it publishes once and waits like a PUT,
/// and it keeps error-level visibility — a delete has no next-change self-heal
/// path, so it is not downgraded with the PUT content-rejection warn.
#[tokio::test]
async fn delete_content_rejection_stays_permanent() {
    let (logs, _guard) = capture_card_sync_events();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "400 Bad Request");
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(ControlPlane),
        Some(Arc::new(CardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("soft-deleted");
    let requests = server.await.expect("collected requests");
    assert_eq!(requests, ["DELETE /api/v2/agent-cards/soft-deleted HTTP/1.1"]);
    worker.shutdown().await.unwrap();
    assert_eq!(
        rejection_levels(&logs),
        vec!["ERROR".to_owned()],
        "a DELETE 400 has no next-change self-heal and must stay at error, not warn"
    );
}

/// A routing verdict (HTTP 404) reaches Fuse but the resource is unreachable,
/// so it is not a content rejection: the write is published once and stays at
/// error, pinning that a routing misconfiguration does not lose patrol
/// visibility to the content-rejection downgrade and `is_content_rejection`
/// does not silently grow beyond HTTP 400.
#[tokio::test]
async fn routing_404_rejection_stays_at_error() {
    let (logs, _guard) = capture_card_sync_events();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "404 Not Found");
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(PublishingControlPlane),
        Some(Arc::new(PublishingCardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("no-card-rejected");
    let requests = server.await.expect("collected requests");
    assert_eq!(requests, ["PUT /api/v2/agent-cards/no-card-rejected HTTP/1.1"]);
    worker.shutdown().await.unwrap();
    assert_eq!(
        rejection_levels(&logs),
        vec!["ERROR".to_owned()],
        "a PUT 404 routing rejection must stay at error, not be downgraded to warn like a 400 content rejection"
    );
}

/// A malformed local projection (a stored Card that is not a JSON object)
/// fails before any Card write reaches Fuse, so there is no transport-layer
/// warn to fall back on. It must surface at error and must not be silently
/// downgraded: this pins that the over-broad permanent-branch downgrade the
/// PR narrowed away cannot creep back over genuine local failures.
#[tokio::test]
async fn malformed_local_projection_stays_at_error_without_transport() {
    let (logs, _guard) = capture_card_sync_events();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    // The server returns success if contacted; the invariant is that it is
    // never contacted, because the projection fails before transport.
    let server = rejecting_server(listener, "202 Accepted");
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(PublishingControlPlane),
        Some(Arc::new(MalformedCardRows)), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    queue.agent_changed("no-card-rejected");
    let requests = server.await.expect("collected requests");
    assert!(
        requests.is_empty(),
        "a malformed local projection fails before transport, so no Card write is attempted"
    );
    worker.shutdown().await.unwrap();
    assert_eq!(
        rejection_levels(&logs),
        vec!["ERROR".to_owned()],
        "a malformed local projection has no transport warn fallback and must stay at error, not be downgraded to warn"
    );
}

/// Card rows whose snapshot can be switched between saves, simulating a user
/// correcting a rejected profile and saving again.
struct SwitchableCardRows(std::sync::Mutex<Option<serde_json::Value>>);

#[async_trait]
impl A2aCatalogRepoPort for SwitchableCardRows {
    async fn catalog_snapshot(&self, id: &str) -> ServiceResult<Option<CatalogCardSnapshot>> {
        assert_eq!(id, "no-card-rejected", "only the rejected Bot publishes");
        Ok(Some(CatalogCardSnapshot {
            agent_card: self.0.lock().unwrap().clone(),
            catalog_labels: Default::default(),
        }))
    }
}

/// Serve a scripted response sequence, capturing each request line and body.
///
/// Each connection receives the response at `script[index]` (the script's
/// last entry repeats for any further request); every request is reported
/// as `(request line, body)` through the returned receiver so tests can
/// assert per-request behavior while the worker stays running.
fn scripted_server(
    listener: tokio::net::TcpListener,
    script: Vec<(&'static str, &'static str)>,
) -> tokio::sync::mpsc::Receiver<(String, String)> {
    let (tx, rx) = tokio::sync::mpsc::channel(16);
    tokio::spawn(async move {
        let mut index = 0;
        while let Ok((mut socket, _)) = listener.accept().await {
            let mut bytes = Vec::new();
            while !bytes.windows(4).any(|window| window == b"\r\n\r\n") {
                let mut chunk = [0u8; 1024];
                let size = socket.read(&mut chunk).await.unwrap();
                assert!(size > 0, "request ended without headers");
                bytes.extend_from_slice(&chunk[..size]);
            }
            let head_end = bytes.windows(4).position(|window| window == b"\r\n\r\n").unwrap() + 4;
            let head = String::from_utf8(bytes[..head_end].to_vec()).unwrap();
            let content_length: usize = head.lines()
                .find_map(|line| line.split_once(':')
                    .filter(|(name, _)| name.eq_ignore_ascii_case("content-length"))
                    .and_then(|(_, value)| value.trim().parse().ok()))
                .unwrap_or(0);
            while bytes.len() < head_end + content_length {
                let mut chunk = [0u8; 1024];
                let size = socket.read(&mut chunk).await.unwrap();
                assert!(size > 0, "request ended before body");
                bytes.extend_from_slice(&chunk[..size]);
            }
            let line = head.lines().next().unwrap().to_string();
            let body = String::from_utf8(bytes[head_end..head_end + content_length].to_vec()).unwrap();
            let (status, response_body) = script[index.min(script.len() - 1)];
            index += 1;
            let response = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{response_body}",
                response_body.len(),
            );
            socket.write_all(response.as_bytes()).await.unwrap();
            if tx.send((line, body)).await.is_err() { break; }
        }
    });
    rx
}

/// A permanently rejected publish must not poison later saves of the same
/// Bot: after the user corrects the profile, the next change publishes the
/// latest snapshot — a second PUT carrying the corrected Card, not the
/// stale rejected payload. The same worker stays running throughout, so a
/// regression that parks the Bot as unsyncable, or kills the worker on a
/// permanent rejection, fails this test.
#[tokio::test]
async fn rejected_publish_replays_latest_profile_on_next_change() {
    let profile_a = serde_json::json!({
        "version": "1.0.0",
        "description": "profile-a description",
        "supportedInterfaces": [{"url": "https://example.org/a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0", "tenant": "default:39464"}],
        "skills": [{"id": "profile-a", "name": "Profile A", "description": "first draft", "tags": ["a"]}],
        "domains": ["profile-a"],
        "scopes": ["profile-a:read"],
    });
    let profile_b = serde_json::json!({
        "version": "1.0.0",
        "description": "profile-b description",
        "supportedInterfaces": [{"url": "https://example.org/b", "protocolBinding": "JSONRPC", "protocolVersion": "1.0", "tenant": "default:39464"}],
        "skills": [{"id": "profile-b", "name": "Profile B", "description": "second draft", "tags": ["b"]}],
        "domains": ["profile-b"],
        "scopes": ["profile-b:read"],
    });
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let mut server = scripted_server(listener, vec![
        ("400 Bad Request", ""),
        ("202 Accepted", r#"{"saved":true,"card_version":1}"#),
    ]);
    let rows = Arc::new(SwitchableCardRows(std::sync::Mutex::new(Some(profile_a))));
    let queue = Arc::new(CardChangeQueue::default());
    let client = Arc::new(FuseClient::new(&BcsFuseConfig { url, ..Default::default() }).unwrap());
    let worker = FuseCardSyncLifecycle::new(queue.clone(), client, Arc::new(PublishingControlPlane),
        Some(rows.clone()), Arc::new(NoopGroupCoreService), "test".into(), 1);
    worker.initialize().await.unwrap();
    // First save (profile A): rejected once, and the same worker keeps running.
    queue.agent_changed("no-card-rejected");
    let (line, first_body) = tokio::time::timeout(Duration::from_secs(5), server.recv())
        .await.expect("first PUT recorded").unwrap();
    assert_eq!(line, "PUT /api/v2/agent-cards/no-card-rejected HTTP/1.1");
    assert!(first_body.contains("profile-a"), "the rejected PUT carried profile A");
    // Waiting past the whole retry window must not produce extra requests.
    assert!(tokio::time::timeout(Duration::from_millis(400), server.recv()).await
        .is_err(), "a permanent rejection must not be retried");
    // Second save (profile B): the worker re-reads the current snapshot and
    // publishes again; Fuse accepts the corrected Card.
    *rows.0.lock().unwrap() = Some(profile_b);
    queue.agent_changed("no-card-rejected");
    let (line, second_body) = tokio::time::timeout(Duration::from_secs(5), server.recv())
        .await.expect("second PUT after the corrected save").unwrap();
    assert_eq!(line, "PUT /api/v2/agent-cards/no-card-rejected HTTP/1.1");
    let published: serde_json::Value = serde_json::from_str(&second_body)
        .expect("the second PUT body is a Card write request");
    assert_eq!(published["card"]["description"], "profile-b description");
    assert_eq!(published["card"]["domains"], serde_json::json!(["profile-b"]));
    assert!(!second_body.contains("profile-a"), "the second PUT must not replay the rejected payload");
    assert!(tokio::time::timeout(Duration::from_millis(400), server.recv()).await
        .is_err(), "an accepted publication needs no further writes");
    worker.shutdown().await.unwrap();
}

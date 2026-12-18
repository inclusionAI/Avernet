//! Permanent transport rejections must stop the worker-sync retry loop.
//!
//! A 4xx verdict from Fuse cannot be fixed by replaying the identical request,
//! so the bounded backoff window is only for transient failures.

use std::time::Duration;

use bcs_config_api::BcsFuseConfig;
use bcs_fuse_client::{FuseClient, SyncWorkerRequest};
use bcs_fusion::sync_worker_with_retry;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::mpsc;

/// Serve `status` for every request and report the collected request lines.
///
/// The accept loop spawns eagerly: a bound-but-unpolled listener would park
/// connections in the backlog until the client times out instead of being
/// refused, so the server must be live before the first request is made.
fn rejecting_server(
    listener: tokio::net::TcpListener,
    status: &'static str,
) -> tokio::sync::oneshot::Receiver<Vec<String>> {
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

fn request() -> SyncWorkerRequest {
    SyncWorkerRequest {
        worker_type: "bot".into(),
        name: "Prior Catalog Entry".into(),
        description: None,
        responsibilities: vec![],
        domains: vec![],
        capabilities: vec![],
        skills: vec![],
        availability: "protected".into(),
        trust_level: "guarded".into(),
        profile_key: None,
        profile: bcs_fuse_client::SyncProfileData {
            profile_id: "default".into(),
            display_name: None,
            soul_md: None,
            contents: Default::default(),
            skill_sets: vec![],
            activate: true,
        },
    }
}

#[tokio::test]
async fn worker_sync_stops_on_permanent_rejection() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "400 Bad Request");
    let config = BcsFuseConfig { url, sync_retry_base_ms: 1, ..Default::default() };
    let client = FuseClient::new(&config).unwrap();
    // If the retry loop ignores the classification this call hangs for the
    // full backoff window; the idle-collection still records every attempt.
    tokio::time::timeout(Duration::from_secs(10), sync_worker_with_retry(
        &config, &client, "worker-400", &request()))
        .await.expect("worker sync returns");
    let requests = server.await.expect("collected requests");
    assert_eq!(requests, ["POST /v1/workers/worker-400/sync HTTP/1.1"]);
}

#[tokio::test]
async fn worker_sync_keeps_backoff_for_transient_failures() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = rejecting_server(listener, "503 Service Unavailable");
    let config = BcsFuseConfig { url, sync_retry_base_ms: 1, ..Default::default() };
    let client = FuseClient::new(&config).unwrap();
    tokio::time::timeout(Duration::from_secs(10), sync_worker_with_retry(
        &config, &client, "worker-503", &request()))
        .await.expect("worker sync returns");
    let requests = server.await.expect("collected requests");
    assert_eq!(requests.len(), 10, "transient failures must keep the retry budget");
    assert!(requests.iter().all(|line| line == "POST /v1/workers/worker-503/sync HTTP/1.1"));
}

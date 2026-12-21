//! Contract for the default V2 HTTP Fuse Card writer.

use std::sync::Arc;

use bcs_fuse_client::{BcsFuseConfig, FuseClient};
use bcs_fusion::HttpFuseCardCatalogWritePort;
use bcs_service_api::port::fuse_card_catalog_write::{
    FuseCardCatalogWritePort, FuseCardCatalogWriteRequest, FuseCardResourceType,
};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

async fn write_endpoint(
    status: &'static str,
    body: Value,
) -> (
    FuseClient,
    tokio::task::JoinHandle<(String, Value)>,
) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let config = BcsFuseConfig { url: format!("http://{}", listener.local_addr().unwrap()), ..Default::default() };
    let client = FuseClient::new(&config).unwrap();
    let task = tokio::spawn(async move {
        let (mut socket, _) = listener.accept().await.unwrap();
        let mut bytes = Vec::new();
        let end = loop {
            let mut chunk = [0; 1024];
            let count = socket.read(&mut chunk).await.unwrap();
            assert!(count > 0);
            bytes.extend_from_slice(&chunk[..count]);
            if let Some(end) = bytes.windows(4).position(|value| value == b"\r\n\r\n") { break end + 4; }
        };
        let headers = String::from_utf8(bytes[..end].to_vec()).unwrap();
        let size: usize = headers.lines().find_map(|line| {
            let (key, value) = line.split_once(':')?;
            key.eq_ignore_ascii_case("content-length").then(|| value.trim().parse().unwrap())
        }).unwrap_or(0);
        while bytes.len() < end + size {
            let mut chunk = [0; 1024];
            let count = socket.read(&mut chunk).await.unwrap();
            bytes.extend_from_slice(&chunk[..count]);
        }
        let request = if size == 0 { Value::Null } else { serde_json::from_slice(&bytes[end..end + size]).unwrap() };
        let body = body.to_string();
        socket.write_all(format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes()).await.unwrap();
        (headers.lines().next().unwrap().to_owned(), request)
    });
    (client, task)
}

#[tokio::test]
async fn http_adapter_preserves_v2_put_and_delete_semantics() {
    let (client, task) = write_endpoint("202 Accepted", json!({
        "saved": true, "card_version": 9, "warnings_json": {"issues":["missing-name"]}
    })).await;
    let writer = HttpFuseCardCatalogWritePort::new(Arc::new(client));
    let ack = writer.upsert("agent-1", FuseCardCatalogWriteRequest {
        resource_type: FuseCardResourceType::Agent,
        labels: [("visibility".into(), vec!["public".into()])].into(),
        card: json!({"name":"Agent One"}),
    }).await.unwrap();
    assert_eq!(ack.saved, true);
    assert_eq!(ack.card_version, 9);
    assert_eq!(ack.warnings_json, json!({"issues":["missing-name"]}));
    assert_eq!(ack.deleted, false);
    let (line, request) = task.await.unwrap();
    assert_eq!(line, "PUT /api/v2/agent-cards/agent-1 HTTP/1.1");
    assert_eq!(request, json!({
        "resource_type":"agent",
        "labels":{"visibility":["public"]},
        "card":{"name":"Agent One"}
    }));

    let (client, task) = write_endpoint("202 Accepted", json!({"deleted":true})).await;
    let writer = HttpFuseCardCatalogWritePort::new(Arc::new(client));
    let ack = writer.delete("agent-1").await.unwrap();
    assert_eq!(ack, bcs_service_api::port::fuse_card_catalog_write::FuseCardCatalogWriteAck::deleted());
    let (line, request) = task.await.unwrap();
    assert_eq!(line, "DELETE /api/v2/agent-cards/agent-1 HTTP/1.1");
    assert_eq!(request, Value::Null);
}

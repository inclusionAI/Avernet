//! Wire-capture contracts of the group A2A client wrapper (group A2A
//! publication spec §5, T4). A local raw TCP server captures the exact
//! request lines, headers and bodies the pinned SDK emits, so every test
//! asserts what actually travels: per-request negotiation headers, the
//! request-level `metadata[U]` carrier, the single
//! `BCS-Group-Caller-Params` header carrier (non-ASCII JSON-escaped), and
//! the real SDK's decode of the spec §5 error bodies.

use std::sync::Arc;

use a2a::{CancelTaskRequest, GetTaskRequest, ListTasksRequest, SendMessageRequest, SubscribeToTaskRequest, TaskId};
use a2a as group_test_sdk;
use reqwest_e2e as reqwest;
#[path = "support/group_test_peer.rs"] mod group_test_peer;
use group_test_peer::GroupTestPeer;
use bcs_a2a_client_support::group_client::{
    CALL_METADATA_EXTENSION_URI, GROUP_CALLER_EXTENSION_URI, GroupCaller, GroupProgress,
    bind_group_rest_client,
};
use serde_json::{Value, json};


use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
};

const U: &str = GROUP_CALLER_EXTENSION_URI;
const P: &str = CALL_METADATA_EXTENSION_URI;

/// One captured request: the raw head plus the body bytes.
struct Captured {
    head: String,
    body: Vec<u8>,
}

impl Captured {
    fn header(&self, name: &str) -> Option<String> {
        self.head
            .lines()
            .find_map(|line| {
                let (key, value) = line.split_once(':')?;
                key.eq_ignore_ascii_case(name.trim())
                    .then(|| value.trim().to_string())
            })
    }
    fn body_json(&self) -> Value {
        serde_json::from_slice(&self.body).expect("captured request body is JSON")
    }
    fn request_line(&self) -> &str {
        self.head.lines().next().unwrap_or_default()
    }
}

async fn server(count: usize, response: &'static str) -> (String, tokio::task::JoinHandle<Vec<Captured>>) {
    let socket = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", socket.local_addr().unwrap());
    let handle = tokio::spawn(async move {
        let mut captured = Vec::new();
        for _ in 0..count {
            let (mut stream, _) = socket.accept().await.unwrap();
            let mut buffer = vec![0u8; 16 * 1024];
            let mut head_end = None;
            let mut total = 0;
            loop {
                let size = stream.read(&mut buffer[total..]).await.unwrap();
                assert!(size > 0, "client closed before a full request head");
                total += size;
                if head_end.is_none()
                    && let Some(position) = buffer[..total]
                        .windows(4)
                        .position(|window| window == b"\r\n\r\n")
                {
                    head_end = Some(position);
                }
                if let Some(head_end) = head_end {
                    let head = String::from_utf8_lossy(&buffer[..head_end]).to_string();
                    let content_length = head
                        .lines()
                        .find_map(|line| {
                            let (key, value) = line.split_once(':')?;
                            if !key.eq_ignore_ascii_case("content-length") {
                                return None;
                            }
                            value.trim().parse::<usize>().ok()
                        })
                        .unwrap_or(0);
                    if total >= head_end + 4 + content_length {
                        stream.write_all(response.as_bytes()).await.unwrap();
                        captured.push(Captured { head, body: buffer[head_end + 4..total].to_vec() });
                        break;
                    }
                }
            }
        }
        captured
    });
    (url, handle)
}

fn group_client(base_url: String) -> bcs_a2a_client_support::group_client::GroupRestClient {
    let transport = reqwest::Client::builder().no_proxy().build().unwrap();
    bind_group_rest_client(Arc::new(GroupTestPeer(transport)), base_url)
}

fn send_request(message_id: &str) -> SendMessageRequest {
    SendMessageRequest {
        message: a2a::Message {
            message_id: message_id.to_string(),
            role: a2a::Role::User,
            parts: vec![a2a::Part::text("检查订单")],
            context_id: None,
            task_id: None,
            metadata: None,
            extensions: None,
            reference_task_ids: None,
        },
        configuration: None,
        metadata: None,
        tenant: None,
    }
}

fn list_request() -> ListTasksRequest {
    ListTasksRequest {
        context_id: None,
        status: None,
        page_size: None,
        page_token: None,
        history_length: None,
        status_timestamp_after: None,
        include_artifacts: None,
        tenant: None,
    }
}

fn get_request(id: &str) -> GetTaskRequest {
    GetTaskRequest { id: TaskId::from(id), history_length: None, tenant: None }
}

fn cancel_request(id: &str) -> CancelTaskRequest {
    CancelTaskRequest { id: TaskId::from(id), metadata: None, tenant: None }
}

fn subscribe_request(id: &str) -> SubscribeToTaskRequest {
    SubscribeToTaskRequest { id: TaskId::from(id), tenant: None }
}

fn json_response_line(status_line: &str, body: Value) -> &'static str {
    let body = body.to_string();
    let head = format!(
        "{status_line}\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    );
    head.leak()
}

fn not_configured_503() -> &'static str {
    json_response_line(
        "HTTP/1.1 503 Service Unavailable",
        json!({"error": {"code": 503, "status": "UNAVAILABLE",
            "message": "Group execution is not configured",
            "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "GROUP_EXECUTION_NOT_CONFIGURED", "domain": "bcs.avernet.com"}]}}),
    )
}

#[tokio::test]
async fn send_carries_the_caller_in_request_metadata_and_the_negotiation_header() {
    let (url, captured) = server(1, not_configured_503()).await;
    let client = group_client(format!("{url}/groups/orders"));
    let caller = GroupCaller::new("order-service").with_name("订单服务");
    assert!(
        client
            .send_message(&caller, &send_request("order-42"), GroupProgress::Omitted)
            .await
            .is_err(),
        "the canned 503 is an error through the real SDK"
    );
    let captured = captured.await.unwrap();
    assert_eq!(captured.len(), 1);
    let request = &captured[0];
    assert!(request.request_line().starts_with("POST /groups/orders/message:send "));
    assert_eq!(request.header("A2A-Version").as_deref(), Some("1.0"));
    assert_eq!(request.header("A2A-Extensions").as_deref(), Some(U));
    assert!(
        request.header("content-type").unwrap().starts_with("application/a2a+json"),
        "the pinned SDK speaks its own JSON binding"
    );
    let body = request.body_json();
    assert_eq!(body["metadata"][U]["caller"]["id"], "order-service");
    assert_eq!(body["metadata"][U]["caller"]["name"], "订单服务");
    assert!(
        body["metadata"].get("includeProgress").is_none(),
        "an omitted progress adds no flag field"
    );
    assert!(body["message"].get("metadata").is_none(), "message.metadata stays free");
    assert!(body.get("caller").is_none(), "no top-level caller is invented");
}

#[tokio::test]
async fn an_explicit_progress_value_activates_p_and_writes_the_request_level_flag() {
    for progress in [true, false] {
        let (url, captured) = server(1, not_configured_503()).await;
        let client = group_client(format!("{url}/groups/orders"));
        let _ = client
            .send_message(
                &GroupCaller::new("order-service"),
                &send_request("order-43"),
                GroupProgress::Include(progress),
            )
            .await;
        let captured = captured.await.unwrap();
        let body = captured[0].body_json();
        assert_eq!(captured[0].header("A2A-Extensions").unwrap(), format!("{U}, {P}"));
        assert_eq!(body["metadata"]["includeProgress"], json!(progress));
        assert!(
            body["metadata"][U]["caller"].get("includeProgress").is_none(),
            "the flag never rides inside the caller object"
        );
    }
}

#[tokio::test]
async fn duplicate_extension_parameters_are_refused_before_any_byte_leaves() {
    // A listener that must stay silent proves the refusal is local.
    let silent = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", silent.local_addr().unwrap());
    let client = group_client(url);

    let mut duplicated = send_request("order-44");
    let mut metadata = std::collections::HashMap::new();
    metadata.insert(U.to_string(), json!({"caller": {"id": "someone-else"}}));
    duplicated.metadata = Some(metadata);
    let outcome = client
        .send_message(&GroupCaller::new("order-service"), &duplicated, GroupProgress::Omitted)
        .await;
    let error = outcome.unwrap_err();
    assert!(
        error.message.contains("group caller extension"),
        "the refusal names the duplicate, not a transport fault: {}",
        error.message
    );

    let mut with_progress = send_request("order-45");
    let mut metadata = std::collections::HashMap::new();
    metadata.insert("includeProgress".to_string(), json!(true));
    with_progress.metadata = Some(metadata);
    let outcome = client
        .send_message(
            &GroupCaller::new("order-service"),
            &with_progress,
            GroupProgress::Include(true),
        )
        .await;
    assert!(
        outcome.unwrap_err().message.contains("includeProgress"),
        "an existing includeProgress is never coerced"
    );
    assert!(
        tokio::time::timeout(std::time::Duration::from_millis(150), silent.accept())
            .await
            .is_err(),
        "no request ever reached the wire"
    );
}

#[tokio::test]
async fn list_get_and_cancel_keep_their_binding_carriers_exactly() {
    // GET /tasks — the raw HTTP list (no SDK convenience exists) with the
    // single caller header (non-ASCII JSON-escaped) and no query caller.
    let (url, captured) = server(1, not_configured_503()).await;
    let client = group_client(format!("{url}/groups/orders"));
    let caller = GroupCaller::new("订单🚀服务-92").with_name("阅");
    let mut list = list_request();
    list.context_id = Some("ctx-7".to_string());
    list.page_token = Some("next".to_string());
    list.history_length = Some(11);
    list.status_timestamp_after = Some("2026-12-01T01:02:03Z".parse().unwrap());
    assert!(client.list_tasks(&caller, &list).await.is_err());
    let captured = captured.await.unwrap();
    assert!(captured[0].request_line().starts_with("GET /groups/orders/tasks"));
    let query = captured[0].request_line().split_once('?').unwrap().1.split(' ').next().unwrap();
    assert!(query.contains("contextId=ctx-7"), "{query}");
    assert!(query.contains("pageToken=next"), "{query}");
    assert!(query.contains("historyLength=11"), "{query}");
    assert!(query.contains("statusTimestampAfter=2026-12-01T01%3A02%3A03Z"), "{query}");
    assert!(!query.contains("caller"), "no bare query caller");
    let header = captured[0].header("BCS-Group-Caller-Params").unwrap();
    assert!(
        header.bytes().all(|byte| byte.is_ascii()),
        "non-ASCII caller data rides JSON-escaped inside one header: {header}"
    );
    let parsed: Value = serde_json::from_str(&header).unwrap();
    assert_eq!(parsed["caller"]["id"], "订单🚀服务-92");
    assert_eq!(parsed["caller"]["name"], "阅");
    assert_eq!(captured[0].header("A2A-Extensions").unwrap(), U);

    // GET /tasks/{id}: same carriers, path segment as-is.
    let (url, captured) = server(1, not_configured_503()).await;
    let client = group_client(format!("{url}/groups/orders"));
    let mut get = get_request("task-1");
    get.history_length = Some(3);
    assert!(client.get_task(&caller, &get).await.is_err());
    let captured = captured.await.unwrap();
    // The pinned SDK percent-encodes task ids aggressively (even `-`).
    assert!(
        captured[0]
            .request_line()
            .starts_with("GET /groups/orders/tasks/task%2D1"),
        "{}",
        captured[0].request_line()
    );
    assert!(captured[0].request_line().contains("historyLength=3"));
    assert!(captured[0].header("BCS-Group-Caller-Params").is_some());
    assert_eq!(captured[0].header("A2A-Extensions").unwrap(), U);
}

#[tokio::test]
async fn cancel_and_subscribe_bind_their_actions_and_carriers() {
    // cancel: request-level metadata[U] on a standard POST task address.
    let (url, captured) = server(1, not_configured_503()).await;
    let client = group_client(format!("{url}/groups/orders"));
    let caller = GroupCaller::new("order-service");
    let cancel = cancel_request("task-1");
    assert!(client.cancel_task(&caller, &cancel).await.is_err());
    let captured = captured.await.unwrap();
    assert!(captured[0].request_line().starts_with("POST /groups/orders/tasks/task%2D1:cancel "));
    let body = captured[0].body_json();
    assert_eq!(body["metadata"][U]["caller"]["id"], "order-service");
    assert!(!captured[0].body_json()["metadata"].to_string().contains("includeProgress"));
    assert_eq!(captured[0].header("A2A-Extensions").unwrap(), U);

    // subscribe: the standard binding uses POST with an SSE accept and the
    // header carrier — never the legacy GET annotation.
    let (url, captured) = server(1, not_configured_503()).await;
    let client = group_client(format!("{url}/groups/orders"));
    let subscribe = subscribe_request("task-1");
    assert!(client.subscribe_to_task(&caller, &subscribe).await.is_err());
    let captured = captured.await.unwrap();
    assert!(
        captured[0]
            .request_line()
            .starts_with("POST /groups/orders/tasks/task%2D1:subscribe "),
        "{}",
        captured[0].request_line()
    );
    assert_eq!(captured[0].header("Accept").unwrap(), "text/event-stream");
    assert_eq!(captured[0].header("A2A-Version").as_deref(), Some("1.0"));
    assert!(captured[0].header("BCS-Group-Caller-Params").is_some());
}

fn typed_reason(error: &a2a::A2AError) -> (i32, String, String) {
    let detail = error
        .details
        .as_ref()
        .and_then(|details| details.first())
        .expect("typed details survive the decode");
    (
        error.code,
        detail.value.get("reason").and_then(Value::as_str).unwrap_or_default().to_string(),
        detail.value.get("domain").and_then(Value::as_str).unwrap_or_default().to_string(),
    )
}

#[tokio::test]
async fn the_real_sdk_decodes_the_spec_error_bodies() {
    // 400 EXTENSION_SUPPORT_REQUIRED: a standard reason the pinned SDK maps
    // to one of its own codes.
    let body = json!({"error": {"code": 400, "status": "FAILED_PRECONDITION",
        "message": "The required group caller extension is not negotiated",
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "reason": "EXTENSION_SUPPORT_REQUIRED", "domain": "a2a-protocol.org"}]}});
    let response = json_response_line("HTTP/1.1 400 Bad Request", body);
    let (url, captured) = server(1, response).await;
    let client = group_client(format!("{url}/groups/orders"));
    let error = client
        .send_message(&GroupCaller::new("order-service"), &send_request("m"), GroupProgress::Omitted)
        .await
        .unwrap_err();
    let (code, reason, domain) = typed_reason(&error);
    assert_eq!(code, a2a::error_code::EXTENSION_SUPPORT_REQUIRED);
    assert_eq!(reason, "EXTENSION_SUPPORT_REQUIRED");
    assert_eq!(domain, "a2a-protocol.org");
    let _ = captured.await;

    // 400 CALL_METADATA_NOT_ACTIVATED: a BCS reason on the BCS domain.
    let body = json!({"error": {"code": 400, "status": "INVALID_ARGUMENT",
        "message": "includeProgress is only allowed when the call metadata extension is activated",
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "reason": "CALL_METADATA_NOT_ACTIVATED", "domain": "bcs.avernet.com"}]}});
    let response = json_response_line("HTTP/1.1 400 Bad Request", body);
    let (url, captured) = server(1, response).await;
    let client = group_client(format!("{url}/groups/orders"));
    let error = client
        .send_message(&GroupCaller::new("order-service"), &send_request("m"), GroupProgress::Include(true))
        .await
        .unwrap_err();
    let (code, reason, domain) = typed_reason(&error);
    assert_ne!(code, a2a::error_code::EXTENSION_SUPPORT_REQUIRED);
    assert_eq!(reason, "CALL_METADATA_NOT_ACTIVATED");
    assert_eq!(domain, "bcs.avernet.com");
    let _ = captured.await;

    // Two distinct 503 business reasons through two operations.
    let (url, captured) = server(1, not_configured_503()).await;
    let client = group_client(format!("{url}/groups/orders"));
    let get = get_request("task-1");
    let error = client.get_task(&GroupCaller::new("order-service"), &get).await.unwrap_err();
    let (_, reason, _) = typed_reason(&error);
    assert_eq!(reason, "GROUP_EXECUTION_NOT_CONFIGURED");
    let _ = captured.await;

    let body = json!({"error": {"code": 503, "status": "UNAVAILABLE",
        "message": "Group publication is temporarily unavailable",
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "reason": "PUBLICATION_UNAVAILABLE", "domain": "bcs.avernet.com"}]}});
    let response = json_response_line("HTTP/1.1 503 Service Unavailable", body);
    let (url, captured) = server(1, response).await;
    let client = group_client(format!("{url}/groups/orders"));
    let cancel = cancel_request("task-1");
    let error = client.cancel_task(&GroupCaller::new("order-service"), &cancel).await.unwrap_err();
    let (_, reason, _) = typed_reason(&error);
    assert_eq!(reason, "PUBLICATION_UNAVAILABLE");
    let _ = captured.await;
}

#[tokio::test]
async fn one_client_two_concurrent_callers_never_cross_identities() {
    let (url, captured) = server(2, not_configured_503()).await;
    let client = Arc::new(group_client(format!("{url}/groups/orders")));
    let first = {
        let client = client.clone();
        async move {
            let _ = client
                .send_message(&GroupCaller::new("alpha-app"), &send_request("m-1"), GroupProgress::Omitted)
                .await;
        }
    };
    let second = {
        let client = client.clone();
        async move {
            let _ = client
                .send_message(&GroupCaller::new("beta-app"), &send_request("m-2"), GroupProgress::Omitted)
                .await;
        }
    };
    tokio::join!(first, second);
    let captured = captured.await.unwrap();
    assert_eq!(captured.len(), 2);
    let ids: Vec<String> = captured
        .iter()
        .map(|request| {
            request.body_json()["metadata"][U]["caller"]["id"]
                .as_str()
                .expect("each concurrent request carries its own caller")
                .to_string()
        })
        .collect();
    assert!(
        ids.contains(&"alpha-app".to_string()) && ids.contains(&"beta-app".to_string()),
        "{ids:?}"
    );
}

#[tokio::test]
async fn a_shared_host_transport_does_not_inherit_group_headers() {
    let (url, captures) = server(2, not_configured_503()).await;
    let peer = reqwest::Client::builder().no_proxy().build().unwrap();
    let group = bind_group_rest_client(Arc::new(GroupTestPeer(peer.clone())), url.clone());
    let _ = group.send_message(&GroupCaller::new("one"), &send_request("group"), GroupProgress::Omitted).await;
    peer.post(format!("{url}/message:send")).json(&send_request("ordinary")).send().await.unwrap();
    let captures = captures.await.unwrap();
    assert_eq!(captures[0].header("A2A-Extensions").as_deref(), Some(U));
    assert!(captures[1].header("A2A-Extensions").is_none());
    assert!(captures[1].header("BCS-Group-Caller-Params").is_none());
    assert!(captures[1].body_json().get("metadata").is_none());
}

#[tokio::test]
async fn host_successes_return_typed_list_and_stream_results() {
    use futures::StreamExt;
    let caller = GroupCaller::new("support-test");
    let (url, requests) = server(1, json_response_line("HTTP/1.1 200 OK", json!({
        "tasks": [], "nextPageToken": "next", "pageSize": 5, "totalSize": 0,
    }))).await;
    let list = group_client(url).list_tasks(&caller, &list_request()).await.unwrap();
    assert_eq!(list.next_page_token, "next");
    requests.await.unwrap();
    let body = "data: {\"message\":{\"messageId\":\"reply\",\"role\":\"ROLE_AGENT\",\"parts\":[{\"text\":\"ok\"}]}}\n\n";
    let response = format!("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}",body.len());
    let (url, requests) = server(1, response.leak()).await;
    let mut events = group_client(url).subscribe_to_task(&caller, &subscribe_request("one")).await.unwrap();
    let event = events.next().await.unwrap().unwrap();
    assert_eq!(serde_json::to_value(event).unwrap()["message"]["messageId"], "reply");
    assert!(events.next().await.is_none());
    requests.await.unwrap();
}

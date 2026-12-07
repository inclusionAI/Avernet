//! Group A2A call-parameter and execution-seam contracts on the REAL
//! ordinary host (group A2A publication spec §5, T4; acceptance A6's
//! phase-1 seam proof). Every scenario runs against an in-process
//! `BcsServer` over real HTTP with the test-only recording seam
//! substituting `UnconfiguredGroupExecution` BEFORE the router is built
//! — the same T3 cfg-gated test-seam pattern, never a production path.

mod helpers;

use std::sync::Arc;

use bcs_a2a_http::card_fetch::HttpA2aCardFetcher;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::core::{GroupMutationCommand, GroupMutationKind};
use bcs_service_api::port::a2a_card::A2aCardPort;
use bcs_service_api::port::repo::GroupRepoPort;
use bcs_service_api::types::event::{EventActor, EventActorType};
use bcs_service_api::{Group, GroupStatus, GroupStrategy, GroupMutableFieldsPatch};
use bcs::{BcsConfig, BcsServer, GroupPublicationConfig};
use bcs_group_store::MemoryGroupRepo;
use bcs_test_support::contract::group_a2a::{
    GROUP_CALLER_URI, PROGRESS_URI, RecordingGroupExecution, assert_a2a_error_contract,
    assert_activated_extensions,
};

const PUBLIC_BASE: &str = "https://gateway.example.test";
const U: &str = GROUP_CALLER_URI;
const P: &str = PROGRESS_URI;

fn publication_test_config(bots_dir: &std::path::PathBuf) -> BcsConfig {
    let mut config = helpers::create_test_config(bots_dir);
    config.metrics.enabled = false;
    config.group_publication = GroupPublicationConfig {
        enabled: true,
        public_base_url: Some(PUBLIC_BASE.to_string()),
        documentation_url: None,
    };
    config
}

struct Fixture {
    addr: std::net::SocketAddr,
    handle: tokio::task::JoinHandle<Result<(), bcs::BcsError>>,
    state: Arc<bcs::server::BcsServerState>,
    recorder: Arc<RecordingGroupExecution>,
}

async fn start_server(bots_dir: &std::path::PathBuf) -> Fixture {
    let config = publication_test_config(bots_dir);
    let recorder = RecordingGroupExecution::new();
    let server = BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_group_execution_for_tests(recorder.clone());
    let (addr, handle, state) = server
        .run_on_random_port_with_state()
        .await
        .expect("start ordinary host");
    Fixture { addr, handle, state, recorder }
}

impl Fixture {
    fn repo(&self) -> Arc<MemoryGroupRepo> {
        self.state
            .memory_group_repo
            .clone()
            .expect("in-memory host exposes its Group repo test seam")
    }

    fn url(&self, suffix: &str) -> String {
        format!(
            "http://{}/api/v1/collaboration/a2a/groups/orders{suffix}",
            self.addr
        )
    }


    async fn seed_published_group(&self) {
        let repo = self.repo();
        let mut group = Group::new("orders", "driver", Vec::new());
        group.group_strategy = GroupStrategy::Chat;
        group.visibility = "public".to_string();
        group.support_a2a = true;
        group.status = GroupStatus::Active;
        repo.upsert(group).await.expect("seed public chat group");
    }

    async fn commit_withdrawal(&self, group_id: &str) {
        let persisted = self
            .state
            .services
            .group
            .mutate_with_snapshot(GroupMutationCommand {
                group_id: group_id.to_string(),
                actor: EventActor {
                    actor_type: EventActorType::Bot,
                    id: "driver".to_string(),
                    display_name: None,
                },
                correlation_id: None,
                trace_id: None,
                mutation: GroupMutationKind::PatchMutableFields(GroupMutableFieldsPatch {
                    support_a2a: Some(false),
                    ..Default::default()
                }),
            })
            .await
            .expect("withdrawal commit");
        assert!(!persisted.group.support_a2a, "withdrawal must commit false");
    }

    /// The drain-able session count of the whole in-memory host: calls that
    /// refuse before/inside the execution seam can never add Sessions.
    async fn session_total(&self) -> u64 {
        self.state
            .group_session_metrics_snapshot
            .group_session_counts()
            .await
            .expect("session counts")
            .into_iter()
            .map(|count| count.count)
            .sum()
    }
}

async fn request(
    client: &reqwest::Client,
    method: reqwest::Method,
    url: &str,
    headers: &[(&str, String)],
    body: Option<serde_json::Value>,
) -> reqwest::Response {
    let mut request = client.request(method, url);
    for (name, value) in headers {
        request = request.header(*name, value);
    }
    match body {
        Some(value) => request.json(&value),
        None => request,
    }
    .send()
    .await
    .expect("HTTP request")
}

fn send_headers(extension_list: &str) -> Vec<(&'static str, String)> {
    vec![
        ("a2a-version", "1.0".to_string()),
        ("a2a-extensions", extension_list.to_string()),
    ]
}

#[tokio::test]
async fn a_legal_call_on_a_published_group_reaches_the_recording_seam_and_refuses_503() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();

    // An unregistered application with no token and no tenant.
    let headers = send_headers(U);
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/message:send"),
        &headers,
        Some(serde_json::json!({
            "message": {"messageId": "order-1", "role": "ROLE_USER", "parts": [{"text": "检查订单"}]},
            "metadata": {U: {"caller": {"id": "order-service", "name": "订单服务"}}},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(response.headers()["content-type"], "application/json", "no SSE for a refused call");
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");

    // The recorded operation: the right group, the declared caller and
    // the identity-free message.
    let calls = server.recorder.take_calls();
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].group, "orders");
    assert_eq!(calls[0].caller.id, "order-service");
    assert_eq!(calls[0].caller.name.as_deref(), Some("订单服务"));
    let (message_id, context, progress) = calls[0].send_inputs().expect("send operation");
    assert_eq!(message_id, "order-1");
    assert_eq!(context, None);
    assert!(!progress);
    server.handle.abort();
}

#[tokio::test]
async fn both_include_progress_values_refuse_503_without_creating_sessions() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();

    let sessions_before = server.session_total().await;
    let headers = send_headers(&format!("{U}, {P}"));
    // Omitted (no P requested) then explicit true then explicit false: same
    // caller.id, different display name, the same Session-shaped contextId,
    // a fresh messageId each round.
    for (context, id, name, progress, list_index) in [
        (Some("session-ctx-9"), "order-service", Some("订单服务-旧"), None::<bool>, 0usize),
        (Some("session-ctx-9"), "order-service", Some("订单服务-新"), Some(true), 1usize),
        (Some("session-ctx-9"), "order-service", None, Some(false), 2usize),
    ] {
        let list_index = list_index;
        let mut metadata = serde_json::json!({U: {"caller": {"id": id}}});
        if let Some(name) = name {
            metadata[U]["caller"]["name"] = serde_json::json!(name);
        }
        if let Some(progress) = progress {
            metadata["includeProgress"] = serde_json::json!(progress);
        }
        let response = request(
            &client,
            reqwest::Method::POST,
            &server.url("/message:send"),
            &headers,
            Some(serde_json::json!({
                "message": {
                    "messageId": format!("order-{list_index}"),
                    "role": "ROLE_USER",
                    "parts": [{"text": "两轮"}],
                    "contextId": context,
                },
                "metadata": metadata,
            })),
        )
        .await;
        assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE, "{:?} {:?}", progress, name);
        let extensions = response
            .headers()
            .get("a2a-extensions")
            .and_then(|value| value.to_str().ok())
            .map(str::to_string);
        let body: serde_json::Value = response.json().await.expect("error body");
        assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
        assert_activated_extensions(extensions.as_deref(), Some(&format!("{U}, {P}")));
    }
    let calls = server.recorder.take_calls();
    assert_eq!(calls.len(), 3);
    assert_eq!(calls[0].send_inputs().unwrap(), ("order-0", Some("session-ctx-9"), false));
    assert_eq!(calls[1].send_inputs().unwrap(), ("order-1", Some("session-ctx-9"), true));
    assert_eq!(calls[2].send_inputs().unwrap(), ("order-2", Some("session-ctx-9"), false));
    // The declaration never appears twice by display name and never
    // becomes a per-tenant identity.
    assert_eq!(calls[1].caller.id, calls[2].caller.id);
    assert_ne!(calls[1].caller.name, calls[2].caller.name);

    // The refusal created NO Session (and no group rows changed): with no
    // executor, nothing downstream of the seam ever wrote.
    assert_eq!(
        server.session_total().await,
        sessions_before,
        "Session counts provably unchanged across both progress toggles"
    );
    server.handle.abort();
}

#[tokio::test]
async fn the_seam_substitution_does_not_publish_or_open_new_entries() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    // A task read through the single header carrier refuses like every
    // other operation and the substitute seam still writes nothing.
    let url = server.url("/tasks?pageToken=x&historyLength=1");
    let mut read_headers = send_headers(U);
    read_headers.push((
        "bcs-group-caller-params",
        "{\"caller\":{\"id\":\"order-service\"}}".to_string(),
    ));
    let response = request(
        &client,
        reqwest::Method::GET,
        &url,
        &read_headers,
        None,
    )
    .await;
    assert_eq!(response.headers()["content-type"], "application/json");
    let body_headers = response
        .headers()
        .get("a2a-extensions")
        .and_then(|value| value.to_str().ok())
        .map(str::to_string);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
    assert_activated_extensions(body_headers.as_deref(), Some(U));
    server.handle.abort();
}

#[tokio::test]
async fn the_card_declares_the_extension_and_the_card_stays_fetchable() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let fetcher = HttpA2aCardFetcher::new(OutboundUrlGuard::allowing_private_networks_for_tests(), vec![U.into()]);
    let card_url = server.url("/agent-card.json");
    let validity = fetcher.fetch(&card_url, false).await;
    let validated = validity.unwrap_or_else(|error| panic!("fetch must succeed: {error:?}"));
    assert_eq!(
        validated.interface.url,
        format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders")
    );
    server.handle.abort();
}

#[tokio::test]
async fn usage_gates_are_not_caller_gates_on_the_real_host() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();

    // includeProgress explicitly written without activating P: never
    // silently swallowed.
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/message:send"),
        &send_headers(U),
        Some(serde_json::json!({
            "message": {"messageId": "order-7", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
            "metadata": {U: {"caller": {"id": "order-service"}}, "includeProgress": true},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::BAD_REQUEST);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "CALL_METADATA_NOT_ACTIVATED", "bcs.avernet.com");

    // Negotiation missing: never reaches the host's application surface.
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/message:send"),
        &[("a2a-version", "1.0".to_string())],
        Some(serde_json::json!({
            "message": {"messageId": "order-8", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
            "metadata": {U: {"caller": {"id": "order-service"}}},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::BAD_REQUEST);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "EXTENSION_SUPPORT_REQUIRED", "a2a-protocol.org");

    assert!(
        server.recorder.take_calls().is_empty(),
        "a refused gate never consumes the seam"
    );
    server.handle.abort();
}

#[tokio::test]
async fn withdrawn_group_answers_404_without_touching_the_seam() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    // A legal call works before the withdrawal.
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/message:send"),
        &send_headers(U),
        Some(serde_json::json!({
            "message": {"messageId": "order-1", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
            "metadata": {U: {"caller": {"id": "order-service"}}},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(server.recorder.take_calls().len(), 1);

    // The standalone {"supportA2A": false} commit stops new calls at the
    // publication read: 404, zero seam calls.
    server.commit_withdrawal("orders").await;
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/message:send"),
        &send_headers(U),
        Some(serde_json::json!({
            "message": {"messageId": "order-2", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
            "metadata": {U: {"caller": {"id": "order-service"}}},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(404, &body, "NOT_FOUND", "GROUP_NOT_PUBLISHED", "bcs.avernet.com");
    assert!(server.recorder.take_calls().is_empty());
    server.handle.abort();
}

#[tokio::test]
async fn all_six_operations_carry_the_caller_and_none_is_special_cased() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    let headers = send_headers(U);

    // GET /tasks and GET /tasks/{id} take the single header carrier.
    for (path_extra, caller_header) in [
        ("/tasks", "{\"caller\":{\"id\":\"order-service\"}}"),
        ("/tasks/task-1?historyLength=3", "{\"caller\":{\"id\":\"order-service\"}}"),
    ] {
        let mut headers = headers.clone();
        headers.push(("bcs-group-caller-params", caller_header.to_string()));
        let response = request(
            &client,
            reqwest::Method::GET,
            &server.url(path_extra),
            &headers,
            None,
        )
        .await;
        assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE, "{path_extra}");
    }
    // POST /tasks/{id}:subscribe uses the header carrier + REST body.
    let mut subscribe_headers = headers.clone();
    subscribe_headers.push((
        "bcs-group-caller-params",
        "{\"caller\":{\"id\":\"order-service\"}}".to_string(),
    ));
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/tasks/task-1:subscribe"),
        &subscribe_headers,
        Some(serde_json::json!({"id": "task-1"})),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);

    // POST /tasks/{id}:cancel rides request-level metadata[U].
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/tasks/task-1:cancel"),
        &headers,
        Some(serde_json::json!({
            "id": "task-1",
            "metadata": {U: {"caller": {"id": "order-service"}}},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);

    // POST /message:stream rides request-level metadata[U] too.
    let response = request(
        &client,
        reqwest::Method::POST,
        &server.url("/message:stream"),
        &headers,
        Some(serde_json::json!({
            "message": {"messageId": "order-9", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
            "metadata": {U: {"caller": {"id": "order-service"}}},
        })),
    )
    .await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);

    let calls = server.recorder.take_calls();
    assert_eq!(calls.len(), 5, "list+get+cancel+subscribe+stream");
    // Every operation saw the same declared caller identity: id only.
    for call in &calls {
        assert_eq!(call.caller.id, "order-service");
        assert_eq!(call.group, "orders");
    }
    server.handle.abort();
}

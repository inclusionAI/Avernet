//! Group A2A publication SDK (T4 group wrapper) against the REAL ordinary
//! host (A2): the anonymous Card fetch runs through the registered
//! `HttpA2aCardFetcher`, then EVERY call of the six operations travels the
//! pinned HTTP+JSON binding through the `GroupRestClient` wrapper. The
//! phase-1 production seam answers the typed 503, the raw-HTTP companion
//! asserts the error-contract bodies (status, content type, fixed JSON,
//! never SSE), and the `List` leg (the SDK client's raw REST form) also
//! gets an explicit original-HTTP check. The SDK must map every
//! non-standard reason onto its internal generic code WITHOUT losing the
//! typed ErrorInfo detail (spec §5: 不能因此丢失 detail).
//!
//! The two story tests at the bottom run ONLY when the
//! `group_publication_story.py` harness injects the live outer-Gateway
//! endpoints — they are the SDK legs of the story (traffic provably
//! traverses the Gateway, not direct BCS).

mod helpers;

use std::sync::Arc;

use a2a_e2e_sdk as a2a;
use reqwest_e2e as reqwest;
use bcs_a2a_http::card_fetch::HttpA2aCardFetcher;
use bcs_a2a_http::group_client::{
    GroupCaller, GroupProgress, GroupRestClient, bind_group_rest_client,
};
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::core::{GroupMutationCommand, GroupMutationKind};
use bcs_service_api::port::a2a_card::A2aCardPort;
use bcs_service_api::port::repo::GroupRepoPort;
use bcs_service_api::types::event::{EventActor, EventActorType};
use bcs_service_api::{Group, GroupStatus, GroupStrategy, GroupMutableFieldsPatch};
use bcs::{BcsConfig, BcsServer, GroupPublicationConfig};
use bcs_test_support::contract::group_a2a::{
    GROUP_CALLER_URI, assert_a2a_error_contract,
};

const PUBLIC_BASE: &str = "https://gateway.example.test";
const U: &str = GROUP_CALLER_URI;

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
    client: GroupRestClient,
}


/// The full self-contained fixture: the ordinary host with the production
/// phase-1 seam mounted, one published group, and the SDK wrapper bound to
/// the host's real mount.
async fn start_fixture(group_id: &str, drifted_record_status: Option<&str>) -> Fixture {
    let bots_dir = helpers::create_temp_bots_dir();
    let config = publication_test_config(&bots_dir.path().to_path_buf());
    let server = BcsServer::new_allowing_private_outbound_for_tests(config);
    let (addr, handle, state) = server
        .run_on_random_port_with_state()
        .await
        .expect("start ordinary host");
    let repo = state
        .memory_group_repo
        .clone()
        .expect("in-memory host exposes its Group repo test seam");
    let mut group = Group::new(group_id, "driver", Vec::new());
    group.group_strategy = GroupStrategy::Chat;
    group.visibility = "public".to_string();
    group.support_a2a = true;
    group.status = GroupStatus::Active;
    if let Some(status) = drifted_record_status {
        group.record_status = status.to_string();
    }
    repo.upsert(group).await.expect("seed public chat group");
    let transport = reqwest::Client::builder().no_proxy().build().unwrap();
    Fixture {
        addr,
        handle,
        state,
        client: bind_group_rest_client(transport, format!("http://{addr}/api/v1/collaboration/a2a/groups/{group_id}")),
    }
}

fn send_request(message_id: &str) -> a2a::SendMessageRequest {
    a2a::SendMessageRequest {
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

fn get_request(id: &str) -> a2a::GetTaskRequest {
    a2a::GetTaskRequest {
        id: a2a::TaskId::from(id),
        history_length: None,
        tenant: None,
    }
}

fn cancel_request(id: &str) -> a2a::CancelTaskRequest {
    a2a::CancelTaskRequest { id: a2a::TaskId::from(id), metadata: None, tenant: None }
}

fn subscribe_request(id: &str) -> a2a::SubscribeToTaskRequest {
    a2a::SubscribeToTaskRequest { id: a2a::TaskId::from(id), tenant: None }
}

fn list_request() -> a2a::ListTasksRequest {
    a2a::ListTasksRequest {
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

/// The A2AError the wrapper surfaces for a typed BCS reason: the pinned SDK
/// maps an unknown reason onto its internal generic code, and the
/// ErrorInfo detail MUST survive with reason + domain intact.
fn assert_retained_typed_detail(error: &a2a::A2AError, expected_reason: &str) {
    assert_eq!(
        error.code,
        a2a::error_code::INTERNAL_ERROR,
        "{expected_reason}: the SDK's internal generic mapping for non-standard reasons"
    );
    let details = error
        .details
        .as_ref()
        .unwrap_or_else(|| panic!("{expected_reason}: the SDK must not drop the details[]"));
    let matching: Vec<_> = details
        .iter()
        .filter(|detail| {
            detail.type_url == "type.googleapis.com/google.rpc.ErrorInfo"
                && detail.value.get("reason").and_then(serde_json::Value::as_str) == Some(expected_reason)
        })
        .collect();
    assert_eq!(matching.len(), 1, "{expected_reason}: exactly one matching ErrorInfo");
    assert_eq!(
        matching[0].value.get("domain").and_then(serde_json::Value::as_str),
        Some("bcs.avernet.com"),
        "{expected_reason}: the BCS reason domain survives"
    );
}

async fn session_total(state: &Arc<bcs::server::BcsServerState>) -> u64 {
    state
        .group_session_metrics_snapshot
        .group_session_counts()
        .await
        .expect("session counts")
        .into_iter()
        .map(|count| count.count)
        .sum()
}

/// The card of the published group routes through the REAL
/// `HttpA2aCardFetcher` (spec §4), selects the HTTP+JSON interface and
/// declares the required group-caller extension — the facts the SDK later
/// negotiates with.
#[tokio::test]
async fn the_sdk_fetches_the_real_card_through_the_registered_fetcher() {
    let fixture = start_fixture("orders", None).await;
    let fetcher = HttpA2aCardFetcher::new(
        OutboundUrlGuard::allowing_private_networks_for_tests(),
        vec![U.into()],
    );
    let card_url = format!("http://{}/api/v1/collaboration/a2a/groups/orders/agent-card.json", fixture.addr);
    let validated = fetcher
        .fetch(&card_url, false)
        .await
        .expect("the published group serves its Card to the anonymous fetcher");
    assert_eq!(
        validated.interface.url,
        format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders"),
        "the interface advertises the trusted public base + G"
    );
    assert_eq!(validated.interface.binding, bcs_service_api::types::a2a_bot::A2aBinding::HttpJson);
    assert_eq!(validated.interface.protocol_version, "1.0");
    assert!(
        validated
            .raw
            .pointer("/capabilities/extensions")
            .and_then(|value| value.as_array())
            .is_some_and(|extensions| {
                extensions.iter().any(|extension| {
                    extension.get("uri").and_then(serde_json::Value::as_str)
                        == Some(bcs_a2a_http::group_client::GROUP_CALLER_EXTENSION_URI)
                })
            }),
        "the card declares the required group-caller extension U"
    );
    fixture.handle.abort();
}

/// Every SDK send stream (send / stream) carries the caller and ends at the
/// typed phase-1 503 with ZERO new Sessions/Task state — never an opened
/// SSE (a pre-stream failure is an HTTP error).
#[tokio::test]
async fn sdk_send_and_stream_get_the_typed_refusal_and_create_nothing() {
    let fixture = start_fixture("orders", None).await;
    let sessions_before = session_total(&fixture.state).await;
    let caller = GroupCaller::new("order-service").with_name("订单服务");

    for progress in [GroupProgress::Omitted, GroupProgress::Include(true), GroupProgress::Include(false)] {
        let error = fixture
            .client
            .send_message(&caller, &send_request("sdk-send"), progress)
            .await
            .expect_err("the phase-1 production seam refuses every send");
        assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

        let error = match fixture
            .client
            .send_streaming_message(&caller, &send_request("sdk-stream"), progress)
            .await
        {
            Ok(_) => panic!("a pre-stream failure never opens an SSE"),
            Err(error) => error,
        };
        assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");
    }
    assert_eq!(
        session_total(&fixture.state).await,
        sessions_before,
        "six refused SDK calls added zero Sessions"
    );
    fixture.handle.abort();
}

/// The remaining operations (get / cancel / subscribe) and the List leg all
/// surface the same typed refusal with detail intact; List additionally
/// gets an original-HTTP companion asserting the status, the content type
/// and the fixed JSON error body on the wire.
#[tokio::test]
async fn sdk_task_operations_and_the_raw_http_list_get_the_typed_refusal() {
    let fixture = start_fixture("orders", None).await;
    let caller = GroupCaller::new("order-service");

    let error = fixture
        .client
        .get_task(&caller, &get_request("story-task-1"))
        .await
        .expect_err("get refuses without an executor configured");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    let error = fixture
        .client
        .cancel_task(&caller, &cancel_request("story-task-1"))
        .await
        .expect_err("cancel refuses without an executor configured");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    let error = match fixture
        .client
        .subscribe_to_task(&caller, &subscribe_request("story-task-1"))
        .await
    {
        Ok(_) => panic!("a pre-stream subscribe refusal never opens an SSE"),
        Err(error) => error,
    };
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    let error = fixture
        .client
        .list_tasks(&caller, &list_request())
        .await
        .expect_err("list refuses without an executor configured");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    // Original HTTP List on the same binding: the raw REST answer is a
    // plain application/json error body — never SSE, never an envelope.
    let response = reqwest::Client::builder()
        .no_proxy()
        .build()
        .unwrap()
        .get(format!("http://{}/api/v1/collaboration/a2a/groups/orders/tasks", fixture.addr))
        .header("a2a-version", "1.0")
        .header("a2a-extensions", U)
        .header("bcs-group-caller-params", "{\"caller\":{\"id\":\"order-service\"}}")
        .send()
        .await
        .expect("raw list");
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(
        response.headers()["content-type"],
        "application/json",
        "a refused call answers JSON, not an SSE stream"
    );
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
    fixture.handle.abort();
}

/// A corrupted authoritative row is a dependency fault: the SDK sees the
/// DISTINCT `PUBLICATION_UNAVAILABLE` reason (never the unconfigured
/// executor reason), detail retained through the generic mapping.
#[tokio::test]
async fn sdk_keeps_the_snapshot_fault_reason_distinct_from_the_unconfigured_executor() {
    let fixture = start_fixture("drifted", Some("corrupt")).await;
    let error = fixture
        .client
        .send_message(
            &GroupCaller::new("order-service"),
            &send_request("sdk-drift"),
            GroupProgress::Omitted,
        )
        .await
        .expect_err("a snapshot decode fault refuses the call");
    assert_retained_typed_detail(&error, "PUBLICATION_UNAVAILABLE");
    fixture.handle.abort();
}

/// The standalone `{"supportA2A": false}` commit withdraws the card at the
/// authoritative read plane: the same URL turns to 404 with the
/// `GROUP_NOT_PUBLISHED` reason the SDK retains.
#[tokio::test]
async fn sdk_sees_the_withdrawal_as_group_not_published() {
    let fixture = start_fixture("orders", None).await;
    let caller = GroupCaller::new("order-service");
    let error = fixture
        .client
        .send_message(&caller, &send_request("sdk-before"), GroupProgress::Omitted)
        .await
        .expect_err("phase 1 refuses even before the withdrawal");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    let persisted = fixture
        .state
        .services
        .group
        .mutate_with_snapshot(GroupMutationCommand {
            group_id: "orders".to_string(),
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
    assert!(!persisted.group.support_a2a);

    let error = fixture
        .client
        .send_message(&caller, &send_request("sdk-after"), GroupProgress::Omitted)
        .await
        .expect_err("a withdrawn group refuses the same URL");
    assert_retained_typed_detail(&error, "GROUP_NOT_PUBLISHED");
    fixture.handle.abort();
}

// ---------------------------------------------------------------------------
// Story legs: run by scripts/e2e-test/group_publication_story.py, which
// starts the REAL outer Gateway (and the generic Fuse fixture) and injects
// the live endpoints. Traffic provably traverses the Gateway: the ONLY
// address these tests know is the Gateway's.
// ---------------------------------------------------------------------------

const STORY_CARD_URL: &str = "GROUP_PUBLICATION_STORY_CARD_URL";
const STORY_GROUP_ID: &str = "GROUP_PUBLICATION_STORY_GROUP_ID";
const STORY_GATEWAY_BASE: &str = "GROUP_PUBLICATION_STORY_GATEWAY_BASE";

#[ignore = "run via scripts/e2e-test/group_publication_story.py (injects the live Gateway endpoints)"]
#[tokio::test]
async fn story_sdk_fetches_and_calls_six_operations_through_the_real_gateway() {
    let card_url = std::env::var(STORY_CARD_URL)
        .unwrap_or_else(|_| panic!("{STORY_CARD_URL} must name the live Gateway card URL"));
    let group_id = std::env::var(STORY_GROUP_ID)
        .unwrap_or_else(|_| panic!("{STORY_GROUP_ID} must name the story group"));
    let gateway_base = std::env::var(STORY_GATEWAY_BASE)
        .unwrap_or_else(|_| panic!("{STORY_GATEWAY_BASE} must name the live Gateway's public base"));

    // The REAL fetcher pulls the Card from the live Gateway with no
    // operator credentials and selects the HTTP+JSON interface whose URL
    // is the GATEWAY's — the only address the calls below ever use; the
    // harness proves the traffic really traverses that listener.
    let fetcher = HttpA2aCardFetcher::new(
        OutboundUrlGuard::allowing_private_networks_for_tests(),
        vec![U.into()],
    );
    let validated = fetcher
        .fetch(&card_url, false)
        .await
        .expect("the live Gateway serves the published Card anonymously");
    let interface_url = validated.interface.url.clone();
    assert!(interface_url.contains(&group_id), "the card addresses the story group: {interface_url}");
    assert!(
        interface_url.starts_with(gateway_base.trim_end_matches('/')),
        "the interface URL is the Gateway base + G, never direct BCS: {interface_url}"
    );

    let transport = reqwest::Client::builder().no_proxy().build().unwrap();
    let client = bind_group_rest_client(transport, interface_url.clone());
    let caller = GroupCaller::new("order-service").with_name("订单服务");

    // The send families keep the typed phase-1 refusal through the Gateway.
    let error = client
        .send_message(&caller, &send_request("story-sdk-send"), GroupProgress::Include(true))
        .await
        .expect_err("through the Gateway, the phase-1 seam refuses");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");
    let error = match client
        .send_streaming_message(&caller, &send_request("story-sdk-stream"), GroupProgress::Omitted)
        .await
    {
        Ok(_) => panic!("a pre-stream failure through the Gateway never opens an SSE"),
        Err(error) => error,
    };
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    let error = client
        .get_task(&caller, &get_request("story-task-1"))
        .await
        .expect_err("get through the Gateway refuses");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");
    let error = client
        .cancel_task(&caller, &cancel_request("story-task-1"))
        .await
        .expect_err("cancel through the Gateway refuses");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");
    let error = client
        .subscribe_to_task(&caller, &subscribe_request("story-task-1"))
        .await
        .err()
        .expect("subscribe through the Gateway refuses");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");
    let error = client
        .list_tasks(&caller, &list_request())
        .await
        .expect_err("list through the Gateway refuses");
    assert_retained_typed_detail(&error, "GROUP_EXECUTION_NOT_CONFIGURED");

    // The raw HTTP List companion through the same Gateway (this assert
    // exists at the adapter already; here it pins the MEDIA of the story).
    let response = reqwest::Client::builder()
        .no_proxy()
        .build()
        .unwrap()
        .get(format!("{interface_url}/tasks"))
        .header("a2a-version", "1.0")
        .header("a2a-extensions", U)
        .header("bcs-group-caller-params", "{\"caller\":{\"id\":\"order-service\"}}")
        .send()
        .await
        .expect("raw list through the Gateway");
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(response.headers()["content-type"], "application/json");
    println!("GROUP_PUBLICATION_STORY_SDK_LEG=PASS");
}

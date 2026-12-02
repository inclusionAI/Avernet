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
//! The live Gateway SDK leg runs in the test-only caller companion.

mod helpers;

use std::sync::Arc;

#[path = "../../../auxiliary/bcs-a2a-client-support/tests/support/group_test_peer.rs"] mod group_test_peer;
use a2a_e2e_sdk as group_test_sdk;
use reqwest_e2e as reqwest;
use bcs_a2a_card::card_fetch::HttpA2aCardFetcher;
use bcs_a2a_client_support::group_client::{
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
        client: bind_group_rest_client(std::sync::Arc::new(group_test_peer::GroupTestPeer(transport)), format!("http://{addr}/api/v1/collaboration/a2a/groups/{group_id}")),
    }
}

#[path = "caller_channel/group_requests.rs"]
mod group_requests;
use group_requests::*;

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
                        == Some(bcs_a2a_client_support::group_client::GROUP_CALLER_EXTENSION_URI)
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

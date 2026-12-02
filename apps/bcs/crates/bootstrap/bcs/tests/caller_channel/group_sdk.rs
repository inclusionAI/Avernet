//! Exercise the production SDK against the live Group Gateway (including in coverage builds).
use super::group_requests::*;
#[path = "../../../../auxiliary/bcs-a2a-client-support/tests/support/group_test_peer.rs"] mod group_test_peer;
use a2a_e2e_sdk as group_test_sdk;
use reqwest_e2e as reqwest;
use bcs_a2a_card::card_fetch::HttpA2aCardFetcher;
use bcs_a2a_client_support::group_client::{
    bind_group_rest_client, GroupCaller, GroupProgress, GROUP_CALLER_EXTENSION_URI as U,
};
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::port::a2a_card::A2aCardPort;

const STORY_CARD_URL: &str = "GROUP_PUBLICATION_STORY_CARD_URL";
const STORY_GROUP_ID: &str = "GROUP_PUBLICATION_STORY_GROUP_ID";
const STORY_GATEWAY_BASE: &str = "GROUP_PUBLICATION_STORY_GATEWAY_BASE";

pub(super) async fn run() {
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
    let client = bind_group_rest_client(std::sync::Arc::new(group_test_peer::GroupTestPeer(transport)), interface_url.clone());
    let caller = GroupCaller::new("order-service").with_name("订单🚀服务");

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
    let list = a2a_e2e_sdk::ListTasksRequest {
        status_timestamp_after: Some("2026-12-01T01:02:03Z".parse().unwrap()),
        history_length: Some(3), page_token: Some("a+b".into()), page_size: Some(10),
        status: Some(a2a_e2e_sdk::TaskState::Working), include_artifacts: Some(true),
        context_id: Some("ctx".into()), ..list_request()
    };
    let error = client.list_tasks(&caller, &list)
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

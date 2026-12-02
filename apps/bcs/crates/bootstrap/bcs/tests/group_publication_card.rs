//! Public HTTP Card projection on the REAL ordinary host (group A2A
//! publication spec §4, T3).
//!
//! Every scenario runs against an in-process `BcsServer` over real HTTP:
//! the anonymous `GET G/agent-card.json` is fetched through the registered
//! `HttpA2aCardFetcher` (`A2aCardPort`), and groups are committed through the store
//! the same management commits use.

use std::sync::Arc;

use bcs_a2a_http::card_fetch::HttpA2aCardFetcher;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::port::a2a_card::A2aCardPort;
use bcs_service_api::port::repo::GroupRepoPort;
use bcs_service_api::core::{GroupMutationCommand, GroupMutationKind};
use bcs_service_api::{Group, GroupKind, GroupMutableFieldsPatch, GroupStatus, GroupStrategy};
use bcs::{BcsConfig, BcsServer, GroupPublicationConfig};
use bcs_group_store::MemoryGroupRepo;
use bcs_service_api::types::event::EventActor;

const PUBLIC_BASE: &str = "https://gateway.example.test";
const DOCUMENTATION_URL: &str = "https://gateway.example.test/docs/group-a2a";
// The negotiated extension URIs are the normative-doc URLs from the
// single-encoder crate; the parameter Schema `$id`s are only the
// `params.metadataSchema.$ref` values.
use bcs_group_a2a_card::{
    CALL_METADATA_EXTENSION_URI as P, CALL_METADATA_SCHEMA_ID as P_SCHEMA,
    GROUP_CALLER_EXTENSION_URI as U, GROUP_CALLER_SCHEMA_ID as U_SCHEMA,
};

mod helpers;

struct Fixture {
    addr: std::net::SocketAddr,
    handle: tokio::task::JoinHandle<Result<(), bcs::BcsError>>,
    state: Arc<bcs::server::BcsServerState>,
}

fn publication_test_config(bots_dir: &std::path::PathBuf) -> BcsConfig {
    let mut config = helpers::create_test_config(bots_dir);
    config.metrics.enabled = false;
    config.group_publication = GroupPublicationConfig {
        enabled: true,
        public_base_url: Some(PUBLIC_BASE.to_string()),
        documentation_url: Some(DOCUMENTATION_URL.to_string()),
    };
    config
}

async fn start_server(bots_dir: &std::path::PathBuf) -> Fixture {
    let config = publication_test_config(bots_dir);
    let server = BcsServer::new_allowing_private_outbound_for_tests(config);
    let (addr, handle, state) = server
        .run_on_random_port_with_state()
        .await
        .expect("start ordinary host");
    Fixture { addr, handle, state }
}

impl Fixture {
    fn repo(&self) -> Arc<MemoryGroupRepo> {
        self.state
            .memory_group_repo
            .clone()
            .expect("in-memory host exposes its Group repo test seam")
    }

    fn card_url(&self, group_id: &str) -> String {
        format!(
            "http://{}/api/v1/collaboration/a2a/groups/{group_id}/agent-card.json",
            self.addr
        )
    }



    async fn commit_withdrawal(&self, group_id: &str) {
        // The exact mutation kind the standalone `{"supportA2A": false}`
        // PATCH commits through the V1 application use case.
        let persisted = self
            .state
            .services
            .group
            .mutate_with_snapshot(GroupMutationCommand {
                group_id: group_id.to_string(),
                actor: EventActor {
                    actor_type: bcs_service_api::types::event::EventActorType::Bot,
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
}

/// A committed public normal group with the switch already decided.
fn public_normal_group(id: &str, strategy: GroupStrategy) -> Group {
    let mut group = Group::new(id, "driver", Vec::new());
    group.group_strategy = strategy;
    group.visibility = "public".to_string();
    group
}

fn u_supporting_fetcher() -> HttpA2aCardFetcher {
    HttpA2aCardFetcher::new(OutboundUrlGuard::allowing_private_networks_for_tests(), vec![U.into()])
}

async fn get(url: &str, accept: Option<&str>, host: Option<&str>) -> reqwest::Response {
    let mut request = reqwest::Client::builder()
        .no_proxy()
        .build()
        .expect("client")
        .get(url);
    if let Some(accept) = accept {
        request = request.header("accept", accept);
    }
    if let Some(host) = host {
        request = request.header("host", host);
    }
    request.send().await.expect("Card GET")
}

fn raw_card_bytes(card: &serde_json::Value) {
    // The Card GET contract (spec §4) on the full serialized document.
    assert_eq!(
        card["supportedInterfaces"],
        serde_json::json!([{"url": format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders"),
            "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"}]),
        "one final-binding interface at public base + G, no method suffix"
    );
    assert_eq!(card["skills"].as_array().map(Vec::len), Some(1));
    assert_eq!(card["skills"][0]["id"], "group.execute");
    assert_eq!(card["capabilities"]["streaming"], true);
    for (uri, schema_id, required) in [
        (U, U_SCHEMA, serde_json::json!(true)),
        (P, P_SCHEMA, serde_json::json!(false)),
    ] {
        let declared: Vec<_> = card["capabilities"]["extensions"]
            .as_array()
            .expect("extensions")
            .iter()
            .filter(|extension| extension["uri"].as_str() == Some(uri))
            .collect();
        assert_eq!(declared.len(), 1, "{uri} declared exactly once");
        assert_eq!(declared[0]["required"], required, "{uri}");
        assert_eq!(
            declared[0]["params"]["metadataSchema"]["$ref"].as_str(),
            Some(schema_id),
            "{uri}: the $ref names the parameter Schema $id, not the URI"
        );
    }
    let text = card.to_string();
    assert!(!text.contains("securitySchemes"), "no security schemes");
    assert!(!text.contains("securityRequirements"), "no security requirements");
    assert!(!text.contains("security"), "no interface-level security");
    assert!(!text.contains("tenant"), "no tenant declaration");
    assert!(!text.contains("LOCAL"), "no LOCAL projection inheritance");
    assert_eq!(
        card["documentationUrl"].as_str(),
        Some(DOCUMENTATION_URL),
        "documentationUrl from trusted configuration"
    );
}

#[tokio::test]
async fn anonymous_fetcher_selects_the_published_card_of_a_public_chat_group() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    let repo = server.repo();
    let mut orders = public_normal_group("orders", GroupStrategy::Chat);
    orders.label = Some("订单协作".to_string());
    orders.support_a2a = true;
    repo.upsert(orders).await.expect("seed public chat group");
    // A public normal group stores no LOCAL template (Chat strategy), so
    // the served Card must be the new HTTP projection, not a template.

    let card_url = server.card_url("orders");
    // The registered group-caller extension U is already supported here;
    // this fetch runs without any Bearer credentials.
    let validated = u_supporting_fetcher().fetch(&card_url, false).await;
    let validated = validated.unwrap_or_else(|error| panic!("fetch must succeed: {error:?}"));
    assert_eq!(validated.interface.protocol_version, "1.0");
    assert_eq!(
        validated.interface.binding,
        bcs_service_api::types::a2a_bot::A2aBinding::HttpJson
    );
    assert_eq!(
        validated.interface.url,
        format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders")
    );
    raw_card_bytes(&validated.raw);

    // The same Card serves both content negotiation arms with `Vary:
    // Accept`, and tampered Host/forwarded headers cannot move the base.
    let json = get(&card_url, Some("application/json"), None).await;
    assert_eq!(json.status(), reqwest::StatusCode::OK);
    assert_eq!(json.headers()["content-type"], "application/json");
    assert_eq!(json.headers()["vary"], "Accept");
    assert_eq!(json.headers()["cache-control"], "no-store");
    let json_body: serde_json::Value = json.json().await.expect("json Card");
    let a2a = get(
        &card_url,
        Some("application/a2a+json"),
        Some("evil.example.test"),
    )
    .await;
    assert_eq!(a2a.status(), reqwest::StatusCode::OK);
    assert_eq!(a2a.headers()["content-type"], "application/a2a+json");
    assert_eq!(a2a.headers()["vary"], "Accept");
    let a2a_body: serde_json::Value = a2a.json().await.expect("a2a Card");
    assert_eq!(json_body, a2a_body, "both Accept variants serve one Card");
    raw_card_bytes(&a2a_body);
    assert_eq!(
        a2a_body["supportedInterfaces"][0]["url"].as_str().unwrap(),
        format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders"),
        "Host/forwarded tampering cannot change the trusted base"
    );

    server.handle.abort();
}

#[tokio::test]
async fn each_public_normal_strategy_serves_a_card() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    let repo = server.repo();
    for (id, strategy) in [
        ("chat-group", GroupStrategy::Chat),
        ("manager-worker", GroupStrategy::ManagerWorker),
        ("state-machine", GroupStrategy::StateMachine),
    ] {
        let mut group = public_normal_group(id, strategy);
        group.support_a2a = true;
        group.status = GroupStatus::Active;
        repo.upsert(group).await.unwrap_or_else(|e| panic!("seed {id}: {e}"));
        let fetched = u_supporting_fetcher().fetch(&server.card_url(id), false).await;
        let fetched = fetched.unwrap_or_else(|error| panic!("{id} fetch: {error:?}"));
        assert_eq!(fetched.raw["name"], id, "{id} blank label falls back to ID");
    }
    // Completed groups can still serve a card (Active|Completed lifecycle).
    let mut done = public_normal_group("done-group", GroupStrategy::Chat);
    done.support_a2a = true;
    done.status = GroupStatus::Completed;
    server.repo().upsert(done).await.expect("seed completed group");
    let fetched = u_supporting_fetcher().fetch(&server.card_url("done-group"), false).await;
    assert!(fetched.is_ok(), "Completed group is still effectively published");

    server.handle.abort();
}

#[tokio::test]
async fn unpublished_local_states_answer_404() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    let repo = server.repo();
    // support=false on a public chat group.
    let off = public_normal_group("off-group", GroupStrategy::Chat);
    repo.upsert(off).await.expect("seed switched-off group");
    // private normal group with the switch is impossible to commit; a
    // private row simply reads `support_a2a=false`.
    let mut private = public_normal_group("private-group", GroupStrategy::Chat);
    private.visibility = "private".to_string();
    repo.upsert(private).await.expect("seed private group");
    // DM groups never publish.
    let mut dm = public_normal_group("dm-group", GroupStrategy::Chat);
    dm.group_kind = GroupKind::Dm;
    dm.dm_pair_key = Some("a|b".to_string());
    repo.upsert(dm).await.expect("seed DM");
    // provisioning record_status does not publish even with the switch on.
    let mut provisioning = public_normal_group("provisioning", GroupStrategy::Chat);
    provisioning.support_a2a = true;
    provisioning.record_status = "provisioning".to_string();
    repo.upsert(provisioning).await.expect("seed provisioning group");
    // lifecycle states outside Active|Completed.
    for (id, status) in [
        ("closed", GroupStatus::Closed),
        ("errored", GroupStatus::Error),
        ("inactive", GroupStatus::Inactive),
    ] {
        let mut group = public_normal_group(id, GroupStrategy::Chat);
        group.support_a2a = true;
        group.status = status;
        repo.upsert(group).await.unwrap_or_else(|e| panic!("seed {id}: {e}"));
    }
    for id in [
        "off-group",
        "private-group",
        "dm-group",
        "provisioning",
        "closed",
        "errored",
        "inactive",
        "never-created",
    ] {
        let response = get(&server.card_url(id), None, None).await;
        assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND, "{id}");
        let body: serde_json::Value = response.json().await.expect("error body");
        assert_eq!(body["error"]["code"], 404, "{id}");
        assert_eq!(body["error"]["details"][0]["reason"], "GROUP_NOT_PUBLISHED", "{id}");
    }
    server.handle.abort();
}

#[tokio::test]
async fn withdrawal_stops_serving_cards() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    let repo = server.repo();
    let mut group = public_normal_group("withdrawn-group", GroupStrategy::Chat);
    group.support_a2a = true;
    repo.upsert(group).await.expect("seed published group");
    let fetched = u_supporting_fetcher().fetch(&server.card_url("withdrawn-group"), false).await;
    assert!(fetched.is_ok(), "group must publish before the withdrawal");
    // The standalone `{"supportA2A": false}` commit (the T2 withdrawal
    // leg): the same URL must stop serving immediately.
    server.commit_withdrawal("withdrawn-group").await;
    let after = get(&server.card_url("withdrawn-group"), None, None).await;
    assert_eq!(after.status(), reqwest::StatusCode::NOT_FOUND);
    server.handle.abort();
}

#[tokio::test]
async fn corrupted_snapshots_answer_503_and_backfilled_low_grade_rows_do_not_publish() {
    let bots_dir = helpers::create_temp_bots_dir();
    let server = start_server(&bots_dir.path().to_path_buf()).await;
    let repo = server.repo();
    // A drift enum on the authoritative row is a dependency fault, never
    // a fake 404.
    let mut drifted = public_normal_group("drifted", GroupStrategy::Chat);
    drifted.support_a2a = true;
    drifted.record_status = "corrupt".to_string();
    repo.upsert(drifted).await.expect("seed drifted record_status");
    let response = get(&server.card_url("drifted"), None, None).await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_eq!(body["error"]["details"][0]["reason"], "PUBLICATION_UNAVAILABLE");
    assert_eq!(body["error"]["status"], "UNAVAILABLE");
    // An unknown visibility with the switch still on never became seeded
    // above (the store rejects those writes); the drifted record_status row
    // already proves the behavior. Now the historical backfill case: a
    // public normal row with an unaddressable ID keeps `true` after the
    // one-time upgrade but must not serve a Card URL.
    let mut legacy = public_normal_group("legacy/old.id", GroupStrategy::Chat);
    legacy.support_a2a = true;
    repo.upsert(legacy).await.expect("seed backfilled legacy row");
    let response = get(&server.card_url("legacy/old.id"), None, None).await;
    assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND);
    // A percent-encoded traversal in the ID segment opens nothing new.
    let traversal = &server.card_url("leg");
    let traversal = traversal.replace("/groups/leg", "/groups/leg%2Fold.id");
    let response = get(&traversal, None, None).await;
    assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND);
    server.handle.abort();
}

#[tokio::test]
async fn unconfigured_entry_keeps_the_card_route_unmounted() {
    let bots_dir = helpers::create_temp_bots_dir();
    let mut config = helpers::create_test_config(&bots_dir.path().to_path_buf());
    config.metrics.enabled = false;
    let server = BcsServer::new_allowing_private_outbound_for_tests(config);
    let (addr, handle, _state) = server
        .run_on_random_port_with_state()
        .await
        .expect("start ordinary host without the publication entry");
    let url = format!(
        "http://{addr}/api/v1/collaboration/a2a/groups/orders/agent-card.json"
    );
    let response = reqwest::Client::new().get(&url).send().await.expect("GET");
    assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND);
    handle.abort();
}

use bcs_a2a_card::card_fetch::HttpA2aCardFetcher;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::port::a2a_card::A2aCardPort;
use serde_json::json;
use tokio::{io::{AsyncReadExt, AsyncWriteExt}, net::TcpListener};

async fn server(status: &str, headers: &str, body: String) -> (String, tokio::task::JoinHandle<String>) {
    let socket = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/card", socket.local_addr().unwrap());
    let response = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n{headers}\r\n{body}", body.len());
    let handle = tokio::spawn(async move {
        let (mut stream, _) = socket.accept().await.unwrap();
        let mut request = vec![0; 8192];
        let size = stream.read(&mut request).await.unwrap();
        stream.write_all(response.as_bytes()).await.unwrap();
        String::from_utf8(request[..size].to_vec()).unwrap()
    });
    (url, handle)
}

fn card() -> String {
    json!({"name":"demo", "description":"test", "version":"1",
        "supportedInterfaces":[{"url":"http://127.0.0.1:9000/a2a/bots/demo",
            "protocolBinding":"HTTP+JSON", "protocolVersion":"1.0"}],
        "capabilities":{"streaming":true}, "defaultInputModes":["text/plain"],
        "defaultOutputModes":["text/plain"], "skills":[], "future":{"keep":true}}).to_string()
}

#[tokio::test]
async fn public_card_is_fetched_without_credentials_and_preserved() {
    let (url, request) = server("200 OK", "Content-Type: application/json; charset=UTF-8\r\nCache-Control: max-age=300\r\n", card()).await;
    let fetcher = HttpA2aCardFetcher::new(OutboundUrlGuard::new(true, true), vec![]);
    let validated = fetcher.fetch(&url, true).await.unwrap();
    assert_eq!(validated.raw["future"]["keep"], true);
    let request = request.await.unwrap().to_ascii_lowercase();
    assert!(request.starts_with("get /card "));
    assert!(!request.contains("authorization:"));
}

#[tokio::test]
async fn rejects_redirects_media_type_and_oversized_body() {
    for (status, headers, body) in [
        ("302 Found", "Location: http://127.0.0.1:1/secret\r\n", String::new()),
        ("200 OK", "Content-Type: text/html\r\n", card()),
        ("200 OK", "Content-Type: application/json\r\n", " ".repeat(1_048_577)),
    ] {
        let (url, request) = server(status, headers, body).await;
        let fetcher = HttpA2aCardFetcher::new(OutboundUrlGuard::new(true, true), vec![]);
        assert!(fetcher.fetch(&url, true).await.is_err());
        // Large rejected bodies can close before the test server finishes writing.
        let _ = request.await;
    }
}

#[tokio::test]
async fn outbound_policy_is_enforced_for_card_and_selected_interface() {
    let fetcher = HttpA2aCardFetcher::new(OutboundUrlGuard::strict(), vec![]);
    assert!(fetcher.fetch("http://127.0.0.1:1/card", true).await.is_err());
    let mut body: serde_json::Value = serde_json::from_str(&card()).unwrap();
    body["supportedInterfaces"][0]["url"] = json!("https://169.254.169.254/agent");
    let (url, request) = server("200 OK", "Content-Type: application/json\r\n", body.to_string()).await;
    let fetcher = HttpA2aCardFetcher::new(OutboundUrlGuard::new(true, true), vec![]);
    assert!(fetcher.fetch(&url, true).await.is_err());
    request.await.unwrap();
}

#[tokio::test]
async fn http_card_fetch_conformance() {
    use bcs_test_support::contract::a2a_bot::a2a_card_port_contract_tests;
    let (url, request) = server("200 OK", "Content-Type: application/json\r\n", card()).await;
    let fetcher = HttpA2aCardFetcher::new(OutboundUrlGuard::new(true, true), vec![]);
    a2a_card_port_contract_tests(&fetcher, &url).await;
    assert!(request.await.unwrap().starts_with("GET /card "));
}

#[tokio::test]
async fn inline_card_uses_the_same_validation_without_fetching_or_executing() {
    let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
    let mut raw:serde_json::Value=serde_json::from_str(&card()).unwrap();
    raw["supportedInterfaces"][0]["url"]=json!(format!("http://{}/a2a",listener.local_addr().unwrap()));
    raw["unknown"] = json!({"retained":true});
    let fetcher=HttpA2aCardFetcher::new(OutboundUrlGuard::new(true,true),vec![]);
    let checked=fetcher.validate(raw.clone(),true).await.unwrap();assert_eq!(checked.raw,raw);
    let derived=bcs_service_api::types::a2a_bot::select_a2a_interface(&raw,|binding,url|binding==bcs_service_api::types::a2a_bot::A2aBinding::HttpJson && OutboundUrlGuard::new(true,true).validate_configured_http_url(url).is_ok()).unwrap();
    assert_eq!(derived,checked.interface);
    assert!(tokio::time::timeout(std::time::Duration::from_millis(25),listener.accept()).await.is_err());
    raw["capabilities"]["extensions"]=json!([{"uri":"https://example.org/unknown","required":true}]);
    assert!(fetcher.validate(raw,true).await.is_err());
    assert!(fetcher.validate(json!(["not a Card"]),true).await.is_err());
}

#[tokio::test]
async fn non_loopback_http_interfaces_follow_outbound_network_policy() {
    use bcs_a2a_card::card_fetch::guarded_client;
    use bcs_service_api::types::a2a_bot::{http_interface_address_allowed, select_a2a_interface};
    for binding in ["HTTP+JSON", "JSONRPC"] {
        for scheme in ["http", "https"] {
            for (address, private) in [("1.1.1.1", false), ("10.0.0.1", true)] {
                let url = format!("{scheme}://{address}:9000/a2a");
                let mut raw: serde_json::Value = serde_json::from_str(&card()).unwrap();
                raw["supportedInterfaces"][0]["url"] = json!(url);
                raw["supportedInterfaces"][0]["protocolBinding"] = json!(binding);
                for block_private in [false, true] {
                    let guard = OutboundUrlGuard::new(block_private, false);
                    let fetcher = HttpA2aCardFetcher::new(guard.clone(), vec![]);
                    let admitted = fetcher.validate(raw.clone(), false).await;
                    let derived = select_a2a_interface(&raw, |_, url|
                        http_interface_address_allowed(url) && guard.validate_configured_http_url(url).is_ok());
                    // Client construction checks addresses but makes no request.
                    let client = guarded_client(&guard, &url).await;
                    let allowed = !(private && block_private);
                    assert_eq!(admitted.is_ok(), allowed, "{url}, block_private={block_private}");
                    assert_eq!(derived.is_ok(), allowed);
                    assert_eq!(client.is_ok(), allowed);
                    if allowed {
                        let admitted = admitted.unwrap();
                        assert_eq!(admitted.interface, derived.unwrap());
                        assert_eq!(admitted.raw, raw);
                    }
                }
            }
        }
    }
}

#[tokio::test]
async fn explicit_registration_accepts_cache_control_and_jsonrpc_interfaces() {
    let mut raw:serde_json::Value=serde_json::from_str(&card()).unwrap();
    raw["supportedInterfaces"][0]["protocolBinding"]=json!("JSONRPC");
    for directive in ["no-store","no-cache"] {
        let (url,request)=server("200 OK",&format!("Content-Type: application/json\r\nCache-Control: {directive}\r\n"),raw.to_string()).await;
        let fetcher=HttpA2aCardFetcher::new(OutboundUrlGuard::new(true,true),vec![]);
        let selected=fetcher.fetch(&url,false).await.unwrap();
        assert_eq!(selected.interface.binding,bcs_service_api::types::a2a_bot::A2aBinding::JsonRpc);
        assert_eq!(selected.raw,raw);request.await.unwrap();
    }
}

#[tokio::test]
async fn a_bcs_address_never_admits_a_card_without_a_business_route() {
    use bcs_service_api::types::a2a_bot::a2a_card_bcs_interfaces::{BcsInterface, BcsInterfacePolicy};
    let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address=listener.local_addr().unwrap();
    // Only a retired BCS address is configured: `active` is empty.
    let policy=std::sync::Arc::new(BcsInterfacePolicy::new(vec![], vec![BcsInterface {
        url:format!("http://{address}/a2a/agents/{{bot_id}}"),protocol_binding:"JSONRPC".into(),
        protocol_version:"1.0".into(),tenant:None}]).unwrap());
    let mut raw:serde_json::Value=serde_json::from_str(&card()).unwrap();
    raw["supportedInterfaces"]=json!([
        {"url":format!("http://{address}/a2a/agents/some-bot"),"protocolBinding":"JSONRPC","protocolVersion":"1.0"},
        {"url":"grpc://business.example.org:9000","protocolBinding":"GRPC","protocolVersion":"1.0"}]);
    let plain=HttpA2aCardFetcher::new(OutboundUrlGuard::new(true,true),vec![]);
    assert!(plain.validate(raw.clone(),true).await.is_ok(),"without the policy the BCS address is admitted");
    let fetcher=HttpA2aCardFetcher::new(OutboundUrlGuard::new(true,true),vec![]).with_bcs_interfaces(policy);
    assert!(fetcher.validate(raw.clone(),true).await.is_err());
    // A deliverable business interface listed after the BCS address is selected.
    let business=format!("http://{address}/business/a2a");
    raw["supportedInterfaces"].as_array_mut().unwrap().push(json!({"url":business,"protocolBinding":"HTTP+JSON","protocolVersion":"1.0"}));
    assert_eq!(fetcher.validate(raw,true).await.unwrap().interface.url,business);
}

/// The public collaboration-group Card as the shared projection encoder
/// builds it: the required caller extension U and optional progress
/// extension P, the single HTTP+JSON binding at the trusted base plus `G`.
fn group_card_json() -> String {
    let card = bcs_group_a2a_card::http_group_card(
        "https://gateway.example.test",
        "orders",
        "订单协作",
    )
    .expect("the shared encoder builds the group Card");
    serde_json::to_string(&card).expect("serializable group Card")
}

#[tokio::test]
async fn group_cards_required_extension_selects_only_for_supporting_clients() {
    use bcs_a2a_client_support::card::select_card_with_bindings;
    let group_card = group_card_json();
    let raw: serde_json::Value = serde_json::from_str(&group_card).unwrap();

    // The shared encoder's own projection facts survive round-trip through
    // the pinned SDK shapes: one final-binding interface, streaming and
    // the two extension declarations with their Schema $refs.
    let (url, request) = server(
        "200 OK",
        "Content-Type: application/json\r\n",
        group_card.clone(),
    )
    .await;
    // A group client that DECLARES support for the required caller
    // extension selects the interface without any Bearer credentials.
    let fetcher = HttpA2aCardFetcher::new(
        OutboundUrlGuard::allowing_private_networks_for_tests(),
        vec![bcs_group_a2a_card::GROUP_CALLER_EXTENSION_URI.into()],
    );
    let selected = fetcher.fetch(&url, false).await.unwrap();
    assert_eq!(
        selected.interface.url,
        "https://gateway.example.test/api/v1/collaboration/a2a/groups/orders"
    );
    assert_eq!(selected.interface.binding, bcs_service_api::types::a2a_bot::A2aBinding::HttpJson);
    assert_eq!(selected.raw, raw);
    request.await.unwrap();

    // An empty extension support set still DOWNLOADS the raw Card — the
    // capture proves the anonymous GET arrived without any negotiation or
    // credentials — but selecting the interface refuses the unknown
    // REQUIRED extension.
    let (url, request) = server(
        "200 OK",
        "Content-Type: application/json\r\n",
        group_card.clone(),
    )
    .await;
    let unaware = HttpA2aCardFetcher::new(OutboundUrlGuard::allowing_private_networks_for_tests(), vec![]);
    let rejected = unaware.fetch(&url, false).await.unwrap_err();
    assert!(
        rejected.to_string().contains("UNSUPPORTED_DECLARATION"),
        "required extension must refuse selection: {rejected}"
    );
    let captured = request.await.unwrap();
    assert!(captured.starts_with("GET /card "));
    assert!(!captured.to_ascii_lowercase().contains("authorization:"));
    assert!(!captured.to_ascii_lowercase().contains("a2a-extensions"));
    // And the selection contract refuses the unknown required extension on
    // the direct path with no allowlist fallback.
    let selected = select_card_with_bindings(
        serde_json::from_str::<serde_json::Value>(&group_card_json()).unwrap(),
        &[],
        false,
        &["HTTP+JSON"],
        |interface| OutboundUrlGuard::allowing_private_networks_for_tests()
            .validate_configured_http_url(&interface.url).is_ok(),
    );
    assert_eq!(
        selected.unwrap_err(),
        bcs_a2a_client_support::card::CardError::RequiredExtensionUnsupported(
            bcs_group_a2a_card::GROUP_CALLER_EXTENSION_URI.to_string()
        ),
        "an empty support set cannot select a Card that requires U"
    );
    // U must not be reachable through any generic global allowlist: only
    // the explicit supported-extension list admits it.
    let uri = bcs_group_a2a_card::GROUP_CALLER_EXTENSION_URI;
    assert!(!bcs_a2a_binding_api::tools::is_extension(uri));
    assert_ne!(bcs_a2a_binding_api::delivery::DEDUP_EXTENSION, uri);
    assert_ne!(bcs_a2a_binding_api::structured_exec::EXTENSION, uri);
}

use bcs_domain::a2a::{http_interface_address_allowed, select_a2a_interface, A2aBinding};
use serde_json::json;

#[test]
fn http_and_https_interfaces_are_not_limited_to_loopback() {
    for address in ["agent.example.org", "10.0.0.1", "127.0.0.1", "localhost", "[::1]", "[fd00::1]"] {
        for scheme in ["http", "https"] {
            let url = format!("{scheme}://{address}:9000/a2a");
            assert!(http_interface_address_allowed(&url), "{url}");
            for (binding, expected) in [("HTTP+JSON", A2aBinding::HttpJson), ("JSONRPC", A2aBinding::JsonRpc)] {
                let card = json!({"supportedInterfaces":[{"url":url,
                    "protocolBinding":binding,"protocolVersion":"1.0"}]});
                let selected = select_a2a_interface(&card, |_, url| http_interface_address_allowed(url)).unwrap();
                assert_eq!(selected.url, url);
                assert_eq!(selected.binding, expected);
            }
        }
    }
}

#[test]
fn unsafe_and_non_http_interface_addresses_remain_rejected() {
    for url in ["", "/a2a", "not a URL", "http://", "https://", "file:///a2a", "ftp://example.org/a2a",
        "http://user@example.org/a2a", "https://user:password@example.org/a2a",
        "http://example.org/a2a#fragment", "https://example.org/a2a#fragment",
        " http://example.org/a2a", "https://example.org/a2a "] {
        assert!(!http_interface_address_allowed(url), "{url}");
    }
}

#[test]
fn chat_gateway_requires_an_explicit_http_or_https_origin_and_a_secret() {
    use bcs_domain::a2a::ChatGatewayConfig;
    let config = |url: &str| ChatGatewayConfig { base_url: url.into(), token_secret: "test-key".into(), ..Default::default() };
    for origin in ["http://gateway.example.org", "http://gateway.example.org:8080/", "https://gateway.example.org"] {
        assert!(config(origin).validate().is_ok(), "{origin}");
    }
    for invalid in ["gateway.example.org", "ftp://gateway.example.org", "http://user@gateway.example.org",
        "http://gateway.example.org/rpc", "http://gateway.example.org?x", "http://gateway.example.org#fragment"] {
        assert!(config(invalid).validate().is_err(), "{invalid}");
    }
    let mut missing_key = config("http://gateway.example.org");
    missing_key.token_secret.clear();
    assert!(missing_key.validate().is_err());

    use bcs_domain::a2a::ChatGatewayContextMode;
    let empty_caller: ChatGatewayConfig = serde_json::from_value(serde_json::json!({
        "context_mode": "caller_provided"
    })).unwrap();
    assert_eq!(empty_caller.context_mode, ChatGatewayContextMode::CallerProvided);
    assert!(!empty_caller.is_configured());
    let configured: ChatGatewayConfig = serde_json::from_value(serde_json::json!({
        "base_url": "http://gateway.example.org",
        "token_secret": "test-key"
    })).unwrap();
    assert_eq!(configured.context_mode, ChatGatewayContextMode::DownstreamAssigned);
    assert!(configured.is_configured());
    assert!(serde_json::from_value::<ChatGatewayConfig>(serde_json::json!({
        "context_mode": "unknown"
    })).is_err());
}

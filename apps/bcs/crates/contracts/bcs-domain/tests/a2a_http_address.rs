use bcs_domain::a2a::{http_interface_address_allowed, select_a2a_interface, A2aBinding};
use serde_json::json;

#[test]
fn connector_excludes_gateway_origin_and_local_listener() {
    use bcs_domain::a2a::{ConnectorA2aPolicy, ConnectorAuthMode};

    let policy = ConnectorA2aPolicy {
        auth_mode: ConnectorAuthMode::ProviderDownlink,
        gateway_url: "https://gateway.example.org".parse().unwrap(),
        gateway_listen: "127.0.0.1:18080".parse().unwrap(),
    };
    for address in [
        "https://GATEWAY.example.org.:443/a2a/agents/other",
        "http://gateway.example.org:18080/rpc",
        "http://gateway.example.org:443/rpc",
        "http://localhost.:18080", "http://127.0.0.2:18080",
        "http://[::1]:18080", "http://[::ffff:127.0.0.1]:18080",
    ] {
        assert!(!policy.allows_http(address), "{address}");
    }
    for address in ["https://bridge.example.org/rpc", "http://127.0.0.1:8322", "http://10.0.0.7:18080"] {
        assert!(policy.allows_http(address), "{address}");
    }
}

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

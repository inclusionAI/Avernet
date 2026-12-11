use super::*;
use serde_json::json;

fn entry(url: &str, binding: &str) -> BcsInterface {
    BcsInterface { url: url.into(), protocol_binding: binding.into(), protocol_version: "1.0".into(), tenant: None }
}
const NEW: &str = "https://bcs.example.com/bcs/a2a/agents/{bot_id}";
const OLD: &str = "https://bcs-old.example.com/a2a/agents/{bot_id}";
fn biz() -> Value {
    json!({"url": "https://biz.example.com/a2a", "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0", "tenant": "t1"})
}
fn card(interfaces: Vec<Value>) -> Value {
    json!({"name": "Billing", "description": "d", "supportedInterfaces": interfaces, "x": {"keep": true}})
}
fn policy() -> BcsInterfacePolicy {
    BcsInterfacePolicy::new(vec![entry(NEW, "JSONRPC")], vec![entry(OLD, "JSONRPC")]).unwrap()
}
fn bcs(bot: &str) -> Value {
    json!({"url": format!("https://bcs.example.com/bcs/a2a/agents/{bot}"), "protocolBinding": "JSONRPC", "protocolVersion": "1.0"})
}

#[test]
fn prepends_active_and_keeps_business_interfaces_and_other_fields() {
    let out = policy().normalize("bot-1", &card(vec![biz()])).unwrap();
    assert_eq!(out, card(vec![bcs("bot-1"), biz()]));
}

#[test]
fn normalizing_twice_or_resubmitting_read_card_is_unchanged() {
    let p = policy();
    let once = p.normalize("bot-1", &card(vec![biz()])).unwrap();
    assert_eq!(p.normalize("bot-1", &once).unwrap(), once);
}

#[test]
fn strips_previous_addresses_and_canonical_variants() {
    let old = json!({"url": "HTTPS://BCS-OLD.example.com:443/a2a/agents/bot-1/", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"});
    let out = policy().normalize("bot-1", &card(vec![old, biz()])).unwrap();
    assert_eq!(out, card(vec![bcs("bot-1"), biz()]));
}

#[test]
fn other_bots_and_other_deployments_are_business_addresses() {
    let other = bcs("bot-2");
    let foreign = json!({"url": "https://other-bcs.example.com/bcs/a2a/agents/bot-1", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"});
    let out = policy().normalize("bot-1", &card(vec![other.clone(), foreign.clone()])).unwrap();
    assert_eq!(out, card(vec![bcs("bot-1"), other, foreign]));
}

#[test]
fn card_with_only_bcs_addresses_is_rejected() {
    let error = policy().normalize("bot-1", &card(vec![bcs("bot-1")])).unwrap_err();
    assert_eq!((error.code, error.field.as_str(), error.reason),
        (ManagementCode::InvalidCard, "agent_card.supportedInterfaces", "BUSINESS_INTERFACE_REQUIRED"));
    let strip_only = BcsInterfacePolicy::new(vec![], vec![entry(NEW, "JSONRPC")]).unwrap();
    assert_eq!(strip_only.normalize("bot-1", &card(vec![bcs("bot-1")])).unwrap_err().reason, "BUSINESS_INTERFACE_REQUIRED");
}

#[test]
fn disabled_returns_the_card_unchanged() {
    let original = card(vec![bcs("bot-1"), biz()]);
    assert_eq!(BcsInterfacePolicy::disabled().normalize("bot-1", &original).unwrap(), original);
    assert!(!BcsInterfacePolicy::disabled().is_bcs_url("bot-1", "https://bcs.example.com/bcs/a2a/agents/bot-1"));
}

#[test]
fn previous_only_strips_without_adding() {
    let p = BcsInterfacePolicy::new(vec![], vec![entry(NEW, "JSONRPC")]).unwrap();
    assert_eq!(p.normalize("bot-1", &card(vec![bcs("bot-1"), biz()])).unwrap(), card(vec![biz()]));
}

#[test]
fn bot_id_is_encoded_as_one_path_segment_and_tenant_is_verbatim() {
    let mut grpc = entry("https://bcs-grpc.example.com:443", "GRPC");
    grpc.tenant = Some("prod:{bot_id}".into());
    let p = BcsInterfacePolicy::new(vec![entry(NEW, "JSONRPC"), grpc], vec![]).unwrap();
    let out = p.normalize("bot/opaque.", &card(vec![biz()])).unwrap();
    let list = out["supportedInterfaces"].as_array().unwrap();
    assert_eq!(list[0]["url"], "https://bcs.example.com/bcs/a2a/agents/bot%2Fopaque%2E");
    assert_eq!(list[1], json!({"url": "https://bcs-grpc.example.com:443", "protocolBinding": "GRPC", "protocolVersion": "1.0", "tenant": "prod:bot/opaque."}));
    assert!(p.is_bcs_url("bot/opaque.", "https://bcs.example.com/bcs/a2a/agents/bot%2fopaque%2e"));
}

#[test]
fn shared_url_is_recognized_whatever_the_tenant_so_tenant_changes_rewrite() {
    let mut grpc = entry("https://bcs-grpc.example.com", "GRPC");
    grpc.tenant = Some("{bot_id}".into());
    let p = BcsInterfacePolicy::new(vec![grpc], vec![]).unwrap();
    let stale = json!({"url": "https://bcs-grpc.example.com:443/", "protocolBinding": "GRPC", "protocolVersion": "1.0", "tenant": "old-format"});
    let out = p.normalize("bot-1", &card(vec![stale, biz()])).unwrap();
    assert_eq!(out["supportedInterfaces"][0]["tenant"], "bot-1");
    assert_eq!(out["supportedInterfaces"].as_array().unwrap().len(), 2);
}

#[test]
fn unparseable_urls_are_business_addresses() {
    assert!(!policy().is_bcs_url("bot-1", "not a url"));
    let odd = json!({"url": 7, "protocolBinding": "CUSTOM", "protocolVersion": "1.0"});
    let out = policy().normalize("bot-1", &card(vec![odd.clone()])).unwrap();
    assert_eq!(out, card(vec![bcs("bot-1"), odd]));
}

#[test]
fn missing_interfaces_is_invalid() {
    let error = policy().normalize("bot-1", &json!({"name": "x"})).unwrap_err();
    assert_eq!(error.reason, "NONEMPTY_ARRAY_REQUIRED");
}

#[test]
fn configuration_is_validated() {
    let bad = |active: Vec<BcsInterface>, previous: Vec<BcsInterface>| BcsInterfacePolicy::new(active, previous).unwrap_err();
    assert!(bad(vec![entry("https://bcs.example.com/{bot}", "JSONRPC")], vec![]).contains("placeholder"));
    assert!(bad(vec![entry("https://bcs.example.com/{bot_id}/{bot_id}", "JSONRPC")], vec![]).contains("at most once"));
    assert!(bad(vec![entry("https://{bot_id}.example.com/a", "JSONRPC")], vec![]).contains("path"));
    assert!(bad(vec![entry("https://bcs.example.com/a?x=1", "JSONRPC")], vec![]).contains("query"));
    assert!(bad(vec![entry("https://bcs.example.com/a#f", "JSONRPC")], vec![]).contains("fragment"));
    assert!(bad(vec![entry("https://u:p@bcs.example.com/a", "JSONRPC")], vec![]).contains("user"));
    assert!(bad(vec![entry("https://bcs.example.com/a", "CUSTOM")], vec![]).contains("protocol_binding"));
    let mut version = entry(NEW, "JSONRPC");
    version.protocol_version = "0.3".into();
    assert!(bad(vec![version], vec![]).contains("protocol_version"));
    let mut tenant = entry(NEW, "JSONRPC");
    tenant.tenant = Some("{tenant}".into());
    assert!(bad(vec![tenant], vec![]).contains("tenant"));
    let mut empty_tenant = entry(NEW, "JSONRPC");
    empty_tenant.tenant = Some(" ".into());
    assert!(bad(vec![empty_tenant], vec![]).contains("tenant"));
    assert!(bad(vec![entry(&format!("https://bcs.example.com/{}", "a".repeat(1100)), "JSONRPC")], vec![]).contains("1024"));
    assert!(bad(vec![entry(NEW, "JSONRPC"); 9], vec![]).contains("at most 8"));
    assert!(bad(vec![], vec![entry(NEW, "JSONRPC"); 17]).contains("at most 16"));
    assert!(bad(vec![entry(NEW, "JSONRPC"), entry("HTTPS://BCS.example.com:443/bcs/a2a/agents/{bot_id}/", "JSONRPC")], vec![]).contains("duplicate"));
    assert!(bad(vec![entry(NEW, "JSONRPC")], vec![entry(NEW, "HTTP+JSON")]).contains("also listed in active"));
    assert!(bad(vec![], vec![entry("https://bcs.example.com/{x}", "JSONRPC")]).contains("previous[0]"));
    // One URL may serve several bindings.
    assert!(BcsInterfacePolicy::new(vec![entry(NEW, "JSONRPC"), entry(NEW, "HTTP+JSON")], vec![]).is_ok());
}

#[test]
fn canonical_url_rules() {
    assert_eq!(canonical_url("HTTPS://Example.COM:443/A/%2f/").as_deref(), Some("https://example.com/A/%2F"));
    assert_eq!(canonical_url("https://example.com/").as_deref(), Some("https://example.com"));
    assert_eq!(canonical_url("https://example.com").as_deref(), Some("https://example.com"));
    assert_eq!(canonical_url("http://example.com:8080/x").as_deref(), Some("http://example.com:8080/x"));
}

#[test]
fn signed_cards_are_never_rewritten() {
    let mut signed = card(vec![biz()]);
    signed["signatures"] = json!([{"protected": "e30", "signature": "sig"}]);
    let error = policy().normalize("bot-1", &signed).unwrap_err();
    assert_eq!((error.field.as_str(), error.reason), ("agent_card.signatures", "SIGNED_CARD_REWRITE_UNSUPPORTED"));
    // A signed Card that already has the normalized form is accepted unchanged.
    let mut already = card(vec![bcs("bot-1"), biz()]);
    already["signatures"] = signed["signatures"].clone();
    assert_eq!(policy().normalize("bot-1", &already).unwrap(), already);
    // Stripping a retired BCS address also changes the signed content.
    let previous_only = BcsInterfacePolicy::new(vec![], vec![entry(OLD, "JSONRPC")]).unwrap();
    let mut with_old = card(vec![json!({"url": "https://bcs-old.example.com/a2a/agents/bot-1", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}), biz()]);
    with_old["signatures"] = signed["signatures"].clone();
    assert!(previous_only.normalize("bot-1", &with_old).is_err());
    // Empty signatures and the disabled policy change nothing.
    let mut empty = card(vec![biz()]);
    empty["signatures"] = json!([]);
    assert!(policy().normalize("bot-1", &empty).is_ok());
    assert_eq!(BcsInterfacePolicy::disabled().normalize("bot-1", &signed).unwrap(), signed);
}

#[test]
fn bcs_addresses_of_any_bot_are_recognized_before_a_bot_id_exists() {
    let p = policy();
    for url in [
        "https://bcs.example.com/bcs/a2a/agents/bot-1",
        "HTTPS://BCS.example.com:443/bcs/a2a/agents/other/",
        "https://bcs-old.example.com/a2a/agents/bot%2Fopaque%2E",
    ] {
        assert!(p.is_bcs_address(url), "{url}");
    }
    for url in [
        "https://bcs.example.com/bcs/a2a/agents/",
        "https://bcs.example.com/bcs/a2a/agents/a/b",
        "https://bcs.example.com/bcs/a2a/agents/a?x=1",
        "https://bcs.example.com/bcs/a2a/agent/bot-1",
        "https://biz.example.com/a2a",
        "not a url",
    ] {
        assert!(!p.is_bcs_address(url), "{url}");
    }
    let fixed = BcsInterfacePolicy::new(vec![entry("grpc://bcs-mesh.example.com:9000", "GRPC")], vec![]).unwrap();
    assert!(fixed.is_bcs_address("grpc://bcs-mesh.example.com:9000"));
    assert!(!fixed.is_bcs_address("grpc://bcs-mesh.example.com:9001"));
    assert!(!BcsInterfacePolicy::disabled().is_bcs_address("https://bcs.example.com/bcs/a2a/agents/bot-1"));
}

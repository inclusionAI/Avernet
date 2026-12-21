use super::*;

#[test]
fn reads_both_encodings_without_changing_bytes() {
    let raw = " { \"summary\": \"多语言 \\\"quoted\\\"\\n\\\\\", \"other\": [1] } ";
    let encoded = serde_json::to_string(raw).unwrap();
    let original = raw.to_owned();
    let expected = Some("多语言 \"quoted\"\n\\".to_string());
    assert_eq!(summary_from_bot_info(Some(raw)).unwrap(), expected);
    assert_eq!(summary_from_bot_info(Some(&encoded)).unwrap(), expected);
    assert_eq!(raw, original);
}

#[test]
fn absence_is_not_corruption() {
    for raw in [None, Some("null"), Some("{}"), Some("{\"summary\":null}")] {
        assert_eq!(summary_from_bot_info(raw).unwrap(), None);
    }
    for value in [json!({"summary":""}), json!({"summary":"  \n"})] {
        let raw = value.to_string();
        assert_eq!(summary_from_bot_info(Some(&raw)).unwrap().as_deref(), value["summary"].as_str());
    }
    for value in [json!([]), json!(false), json!(1), json!({"summary":1}),
        json!({"summary":{}}), json!({"summary":[]}), json!("null"), json!("[]"),
        json!("invalid"), json!("\"{}\"")] {
        assert!(summary_from_bot_info(Some(&value.to_string())).is_err(), "{value}");
    }
    assert!(summary_from_bot_info(Some("{broken")).is_err());
}

#[test]
fn template_preserves_tenant_and_description() {
    let template = AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://rpc.example.test/a2a/rpc".into()).unwrap();
    for id in ["default:123", "desktop_bot_123:456", "stable:entity-id", "20261216_ut51cowh:197262"] {
        for summary in [None, Some(""), Some("  \n"), Some("简介")] {
            let card = template.build(id, "Example Bot", summary).unwrap();
            assert_eq!(card["description"], summary.unwrap_or(""));
            assert_eq!(card["version"], "1.0.0");
            assert_eq!(card["supportedInterfaces"], json!([{
                "url":format!("https://runtime.example.test/a2a/agents/{}", id.replace(':', "%3A")),
                "protocolBinding":"JSONRPC", "protocolVersion":"1.0"
            }, {
                "url":"https://rpc.example.test/a2a/rpc", "tenant":id,
                "protocolBinding":"JSONRPC", "protocolVersion":"1.0"
            }]));
            assert_eq!(card["capabilities"]["streaming"], true);
            assert_eq!(card["defaultInputModes"], json!(["text/plain"]));
            assert_eq!(card["defaultOutputModes"], json!(["text/plain"]));
            assert_eq!(card["skills"], json!([]));
        }
    }
    assert!(template.build("", "Bot", None).is_err());
    assert!(template.build(" id ", "Bot", None).is_err());
    assert!(template.build("id", "", None).is_err());
    assert!(AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "not a URL".into()).is_err());
}

#[test]
fn runtime_template_expands_only_the_path_segment_and_preserves_the_rpc_tenant() {
    let rpc = "https://rpc.example.test/a2a/rpc";
    for invalid in ["", "broken", "ftp://runtime.example.test/{bot_id}", "https://user@runtime.example.test/{bot_id}",
        "https://runtime.example.test", "https://runtime.example.test/path", "https://{bot_id}.example.test/path",
        "https://runtime.example.test/{other}", "https://runtime.example.test/{bot_id}/{bot_id}",
        "https://runtime.example.test/prefix-{bot_id}", "https://runtime.example.test/{bot_id}/../other",
        "https://runtime.example.test/{bot_id}?x", "https://runtime.example.test/{bot_id}#x",
        "https://runtime.example.test/path?x={bot_id}", "https://runtime.example.test/{bot_id}/{unknown}"] {
        assert!(AgentCardTemplate::new(invalid.into(), rpc.into()).is_err(), "{invalid}");
    }
    let template = AgentCardTemplate::new("https://runtime.example.test/custom/v2/{bot_id}/invoke".into(), rpc.into()).unwrap();
    let id = "part/other:42?x#%3A";
    let card = template.build(id, "Bot", None).unwrap();
    assert_eq!(card["supportedInterfaces"][0]["url"],
        "https://runtime.example.test/custom/v2/part%2Fother%3A42%3Fx%23%253A/invoke");
    assert_eq!(card["supportedInterfaces"][1]["tenant"], id);
    for id in [".", ".."] { assert!(template.build(id, "Bot", None).is_err()); }
}

#[test]
fn generated_runtime_url_matches_chat_gateway_without_decoding_or_rewriting_tenant() {
    let gateway = bcs_domain::a2a::ChatGatewayConfig {
        base_url: "https://runtime.example.test".into(), token_secret: "fixture".into(),
        ..Default::default()
    };
    let template = AgentCardTemplate::new(format!("{}/a2a/agents/{{bot_id}}", gateway.base_url), "https://rpc.example.test/a2a/rpc".into()).unwrap();
    for (id, segment) in [
        ("20261216_ut51cowh:197262", "20261216_ut51cowh%3A197262"),
        ("a:b:c", "a%3Ab%3Ac"), ("a%3Ab", "a%253Ab"),
        ("a.b+@~_-/ x", "a%2Eb%2B%40~_-%2F%20x"),
        ("中:42", "%E4%B8%AD%3A42"),
    ] {
        let card = template.build(id, "Bot", None).unwrap();
        let interfaces = &card["supportedInterfaces"];
        assert_eq!(interfaces[0]["url"], format!("https://runtime.example.test/a2a/agents/{segment}"));
        assert_eq!(interfaces[0]["url"], gateway.endpoint(id));
        assert!(interfaces[0].get("tenant").is_none());
        assert_eq!(interfaces[1]["tenant"], id);
    }
}

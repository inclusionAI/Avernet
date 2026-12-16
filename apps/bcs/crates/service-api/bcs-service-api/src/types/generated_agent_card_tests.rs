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
    let template = AgentCardTemplate::new("https://rpc.example.test/a2a/rpc".into()).unwrap();
    for id in ["default:123", "desktop_bot_123:456", "stable:entity-id"] {
        for summary in [None, Some(""), Some("  \n"), Some("简介")] {
            let card = template.build(id, "Example Bot", summary).unwrap();
            assert_eq!(card["description"], summary.unwrap_or(""));
            assert_eq!(card["version"], "1.0.0");
            assert_eq!(card["supportedInterfaces"][0], json!({
                "url":"https://rpc.example.test/a2a/rpc", "tenant":id,
                "protocolBinding":"JSONRPC", "protocolVersion":"1.0"
            }));
            assert_eq!(card["capabilities"]["streaming"], true);
            assert_eq!(card["defaultInputModes"], json!(["text/plain"]));
            assert_eq!(card["defaultOutputModes"], json!(["text/plain"]));
            assert_eq!(card["skills"], json!([]));
        }
    }
    assert!(template.build("", "Bot", None).is_err());
    assert!(template.build(" id ", "Bot", None).is_err());
    assert!(template.build("id", "", None).is_err());
    assert!(AgentCardTemplate::new("not a URL".into()).is_err());
}

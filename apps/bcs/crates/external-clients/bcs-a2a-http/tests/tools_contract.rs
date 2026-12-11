use a2a::{Message, Role};
use bcs_a2a_http::tools::{Tools, EXTENSION, EXTENSION_V2};
use serde_json::{json, Value};

fn v1(record: Value) -> Message {
    serde_json::from_value(json!({
        "messageId": "observation", "role": "ROLE_AGENT",
        "metadata": {EXTENSION: {"version": "1"}}, "parts": [{"data": record}]
    })).unwrap()
}

fn v2(record: Value) -> Message {
    serde_json::from_value(json!({
        "messageId": "observation-v2", "role": "ROLE_AGENT", "extensions": [EXTENSION_V2],
        "parts": [{"data": record, "metadata": {"serverId": "mcp-1"}}]
    })).unwrap()
}

fn start() -> Value { json!({"phase":"start","toolCallId":"call","name":"query_order","args":{"id":"order"}}) }
fn result() -> Value { json!({"phase":"result","toolCallId":"call","name":"query_order","isError":false,
    "result":{"content":[{"type":"text","text":"ok"}]}}) }

#[test]
fn tools_require_negotiation_and_validate_roles_and_payloads() {
    assert!(Tools::default().decode(&v1(start())).is_err());
    let mut tools = Tools::with_versions(true, false);
    let mut malformed = start();
    malformed["args"] = json!([]);
    assert!(tools.decode(&v1(malformed)).is_err());
    let mut wrong_role = v1(start());
    wrong_role.role = Role::User;
    assert!(tools.decode(&wrong_role).is_err());
}

#[test]
fn observations_deduplicate_without_fabricating_start() {
    let mut tools = Tools::with_versions(true, false);
    let message = v1(start());
    assert_eq!(tools.decode(&message).unwrap()[0]["state"], "tool_call_start");
    assert!(tools.decode(&message).unwrap().is_empty());
    let mut conflict = start();
    conflict["args"] = json!({"id":"another"});
    assert!(tools.decode(&v1(conflict)).is_err());
    let recovered = Tools::with_versions(true, false).decode(&v1(result())).unwrap();
    assert_eq!(recovered.len(), 1);
    assert_eq!(recovered[0]["state"], "tool_call_end");
    assert_eq!(recovered[0]["data"]["isError"], false);
}

#[test]
fn remote_routing_is_never_forwarded() {
    let mut record = start();
    record["run_id"] = json!("spoof");
    record["routing"] = json!({"target":"victim"});
    let outputs = Tools::with_versions(true, false).decode(&v1(record)).unwrap();
    assert!(outputs[0].get("run_id").is_none());
    assert!(outputs[0].get("routing").is_none());
    assert!(outputs[0]["data"].get("run_id").is_none());
    assert!(outputs[0]["data"].get("routing").is_none());
}

#[test]
fn tools_v2_uses_message_extensions_and_optional_fields() {
    let minimal_start = v2(json!({"phase":"start","toolCallId":"call-v2","name":"search"}));
    let minimal_result = v2(json!({"phase":"result","toolCallId":"call-v2","name":"search"}));
    assert!(Tools::with_versions(true, false).decode(&minimal_start).is_err());
    let mut tools = Tools::with_versions(false, true);
    assert!(tools.decode(&v1(start())).is_err());
    let outputs = tools.decode(&minimal_start).unwrap();
    assert_eq!(outputs.len(), 1);
    assert_eq!(outputs[0]["state"], "tool_call_start");
    assert!(outputs[0]["data"].get("args").is_none());
    assert!(tools.decode(&minimal_start).unwrap().is_empty());
    let outputs = tools.decode(&minimal_result).unwrap();
    assert_eq!(outputs[0]["state"], "tool_call_end");
    assert!(outputs[0]["data"].get("result").is_none());
    assert!(outputs[0]["data"].get("isError").is_none());
    let mut record = json!({"phase":"start","toolCallId":"call-bad","name":"search","args":[]});
    assert!(tools.decode(&v2(record.clone())).is_err());
    record["args"] = json!({"q":"ok"});
    assert_eq!(tools.decode(&v2(record)).unwrap()[0]["data"]["args"], json!({"q":"ok"}));
    let mut ambiguous = v1(start());
    ambiguous.extensions = Some(vec![EXTENSION_V2.into()]);
    assert!(Tools::with_versions(true, true).decode(&ambiguous).is_err());
}

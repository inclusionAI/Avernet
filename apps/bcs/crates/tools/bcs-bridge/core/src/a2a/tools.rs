//! Map engine-neutral observations, not raw engine events or approval requests.
use std::collections::HashMap;
use bcs_protocol::stream::{ToolData, ToolPhase};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

pub(super) const URI: &str = "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/tools/v2.md";

#[derive(Default)]
pub(super) struct Records(HashMap<String, Call>);
struct Call { name: String, phases: [Option<[u8; 32]>; 2] }

impl Records {
    pub fn observe(&mut self, tool: ToolData) -> Result<Option<Value>, &'static str> {
        let (phase, index) = match tool.phase {
            ToolPhase::Start => ("start", 0), ToolPhase::Result => ("result", 1), ToolPhase::Update => return Ok(None),
        };
        let Some(id) = tool.tool_call_id.filter(|s| !s.trim().is_empty()) else { return Ok(None) };
        let previous = self.0.get(&id);
        let Some(name) = tool.name.as_deref().filter(|s| !s.trim().is_empty()).or_else(|| previous.map(|call| call.name.as_str())) else { return Ok(None) };
        if previous.is_some_and(|call| call.name != name) { return Err("tool name changed"); }
        if id.len() > 1024 || name.len() > 1024 || (previous.is_none() && self.0.len() >= 1024) { return Err("tool identity limit"); }
        let mut data = json!({"toolCallId":id, "name":name, "phase":phase});
        if index == 0 {
            if let Some(args) = tool.args.filter(Value::is_object) { data["args"] = args; }
        } else {
            if let Some(error) = tool.is_error { data["isError"] = json!(error); }
            if let Some(parts) = tool.result.and_then(text_parts) { data["result"] = json!({"content":parts}); }
        }
        let encoded = serde_json::to_vec(&data).map_err(|_| "invalid tool data")?;
        // A single structured DataPart is atomic: don't split or truncate its JSON.
        if encoded.len() > super::task::CHUNK_BYTES { return Err("tool observation size limit"); }
        let digest = Sha256::digest(&encoded).into();
        let name = name.to_owned();
        let call = self.0.entry(id).or_insert_with(|| Call { name, phases: [None; 2] });
        match call.phases[index] {
            Some(prior) if prior == digest => Ok(None), Some(_) => Err("conflicting tool observation"),
            None => { call.phases[index] = Some(digest); Ok(Some(data)) }
        }
    }
}

// Project only supported content, never stringify an arbitrary engine object.
fn text_parts(value: Value) -> Option<Vec<Value>> {
    if let Value::String(text) = value { return Some(vec![json!({"type":"text", "text":text})]); }
    value.get("content").unwrap_or(&value).as_array()?.iter().map(|part| {
        if part.get("type")?.as_str()? != "text" { return None; }
        Some(json!({"type":"text", "text":part.get("text")?.as_str()?}))
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    fn tool(v: Value) -> ToolData { serde_json::from_value(v).unwrap() }

    #[test]
    fn observed_identity_is_task_local_and_conflicts_are_not_emitted() {
        let mut records = Records::default();
        let start = tool(json!({"phase":"start","name":"lookup","toolCallId":"a","cwd":"private"}));
        assert_eq!(records.observe(start.clone()).unwrap().unwrap(), json!({"name":"lookup","phase":"start","toolCallId":"a"}));
        assert!(records.observe(start).unwrap().is_none());
        for bad in [json!({"name":"other","phase":"result"}), json!({"name":"lookup","phase":"start","args":{}})] {
            let mut bad = bad; bad["toolCallId"] = json!("a");
            assert!(records.observe(tool(bad)).is_err());
        }
        let result = tool(json!({"phase":"result","toolCallId":"a","result":{"content":[{"type":"text","text":""},{"type":"text","text":"2"}],"secret":"private"}}));
        assert!(Records::default().observe(result.clone()).unwrap().is_none());
        assert_eq!(records.observe(result).unwrap().unwrap(), json!({"phase":"result","name":"lookup","toolCallId":"a","result":{"content":[{"type":"text","text":""},{"type":"text","text":"2"}]}}));
        let recovered = tool(json!({"phase":"result","toolCallId":"b","name":"read"}));
        assert_eq!(records.observe(recovered).unwrap().unwrap(), json!({"phase":"result","toolCallId":"b","name":"read"}));
        let huge = tool(json!({"phase":"start","toolCallId":"c","name":"read","args":{"arg":"x".repeat(1024*1024)}}));
        assert!(records.observe(huge).is_err());
    }
}

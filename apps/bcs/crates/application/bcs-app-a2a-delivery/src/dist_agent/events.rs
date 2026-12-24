//! Serialize public A2A frames once. Only admission, binding and transport policy
//! are decided here. The Runner interprets the committed protocol content.
use a2a::{StreamResponse, TaskState};
use bcs_dist_model::{AgentEventKind, Payload, RemoteTaskRef, TaskStatus, THINKING_V1};
use bcs_service_api::port::dist_agent::RemoteEvent;
use serde_json::{Value, json};

// Keep route evidence on RemoteTaskRef. Never project the remote context into
// the local task or remove identically named fields from metadata/DataParts.
pub(super) fn frame_payload(mut frame: Value) -> Payload {
    fn detach(value: &mut Value) {
        if let Some(fields) = value.as_object_mut() {
            fields.remove("contextId");
            fields.remove("taskId");
        }
    }
    if let Some(body) = frame.as_object_mut().and_then(|fields| fields.values_mut().next()) {
        detach(body);
        if let Some(message) = body.pointer_mut("/status/message") { detach(message); }
    }
    Payload::Inline(frame)
}

pub(super) struct Mapper {
    pub(super) context_id: Option<String>,
    tools: (bool, bool),
    last_tool: Option<sha2::digest::Output<sha2::Sha256>>,
    budget: ThinkingBudget,
}

/// Our task status for a remote state.
pub(super) fn status_of(state: &TaskState) -> Option<TaskStatus> {
    Some(match state {
        TaskState::Submitted => TaskStatus::Submitted,
        TaskState::Working => TaskStatus::Working,
        TaskState::Unspecified => return None,
        TaskState::InputRequired => TaskStatus::InputRequired,
        TaskState::AuthRequired => TaskStatus::AuthRequired,
        TaskState::Completed => TaskStatus::Completed,
        TaskState::Failed => TaskStatus::Failed,
        TaskState::Canceled => TaskStatus::Canceled,
        TaskState::Rejected => TaskStatus::Rejected,
    })
}

/// The remote task reference; an empty context id is no context id.
pub(super) fn remote_of(task_id: &str, context_id: &str) -> RemoteTaskRef {
    RemoteTaskRef {
        hitl: false,
        task_id: task_id.to_owned(),
        context_id: Some(context_id.to_owned()).filter(|context| !context.is_empty()),
    }
}

impl Mapper {
    pub fn new(v1: bool, v2: bool, bytes: usize) -> Self {
        Self { context_id: None, tools: (v1, v2), last_tool: None, budget: ThinkingBudget::new(bytes) }
    }

    /// Validate each record before forwarding. Preserve v2 part metadata and
    /// ordering, including the original index after repeated records. Only the
    /// legacy negotiated v1 form needs normalization to v2.
    fn tools(&mut self, msg: &mut a2a::Message, deduplicate: bool) -> bool {
        let v1 = msg.metadata.as_ref().is_some_and(|m| m.contains_key(crate::tools::EXTENSION));
        if !v1 && !marked(msg, crate::tools::EXTENSION_V2) { return true; }
        let parts = std::mem::take(&mut msg.parts);
        let mut single = msg.clone();
        if v1 {
            if let Some(meta) = &mut msg.metadata { meta.remove(crate::tools::EXTENSION); }
            msg.extensions.get_or_insert_default().push(crate::tools::EXTENSION_V2.into());
        }
        for part in parts {
            use sha2::Digest;
            single.parts = vec![part];
            let mut decoder = crate::tools::Tools::with_versions(self.tools.0, self.tools.1);
            let Some(record) = decoder.decode(&single).ok().and_then(|mut parts| parts.pop()) else { continue };
            let Some(mut part) = single.parts.pop() else { continue };
            if v1 {
                let mut wire = json!(part);
                wire["data"] = record["data"].clone();
                let Ok(normalized) = serde_json::from_value(wire) else { continue };
                part = normalized;
            }
            if deduplicate {
                let digest = sha2::Sha256::digest(json!(part).to_string().as_bytes());
                if self.last_tool.replace(digest).as_ref() == Some(&digest) { continue; }
            }
            msg.parts.push(part);
        }
        !msg.parts.is_empty()
    }

    pub fn map(&mut self, mut response: StreamResponse) -> Option<RemoteEvent> {
        let mut forward = true;
        let (remote, kind) = match &mut response {
            StreamResponse::Task(task) => {
                forward = task.status.state != TaskState::Unspecified;
                task.history = None;
                if task.status.message.as_mut().is_some_and(|m| marked(m, THINKING_V1) || !self.tools(m, false)) {
                    task.status.message = None;
                }
                (remote_of(&task.id, &task.context_id), classify(&task.status.state))
            }
            StreamResponse::ArtifactUpdate(u) => {
                u.append.get_or_insert(false);
                u.last_chunk.get_or_insert(false);
                (remote_of(&u.task_id, &u.context_id), AgentEventKind::ArtifactDelta)
            }
            StreamResponse::StatusUpdate(u) => {
                let ordinary = matches!(u.status.state, TaskState::Working | TaskState::Submitted);
                forward = u.status.state != TaskState::Unspecified;
                if let Some(msg) = &mut u.status.message
                    && (!self.tools(msg, ordinary) || (!ordinary && marked(msg, THINKING_V1)))
                {
                    u.status.message = None;
                    forward &= !ordinary;
                }
                (remote_of(&u.task_id, &u.context_id), classify(&u.status.state))
            }
            StreamResponse::Message(m) => (
                RemoteTaskRef { hitl: false, task_id: m.task_id.clone().unwrap_or_default(), context_id: m.context_id.clone() },
                AgentEventKind::from_status(TaskStatus::Completed),
            ),
        };
        let new_context = remote.context_id.as_ref().filter(|id| self.context_id.as_ref() != Some(id)).cloned();
        if new_context.is_some() { self.context_id.clone_from(&new_context); }
        let (kind, payload) = if forward && self.budget.admit(&mut response) {
            (kind, frame_payload(json!(response)))
        } else {
            (AgentEventKind::ContextBound { context_id: new_context? }, Payload::Inline(Value::Null))
        };
        Some(RemoteEvent { remote, kind, payload, event_id: None, cursor: None })
    }
}

fn classify(state: &TaskState) -> AgentEventKind {
    status_of(state).map(AgentEventKind::from_status).unwrap_or(AgentEventKind::Stream)
}

fn marked(message: &a2a::Message, uri: &str) -> bool {
    message.extensions.iter().flatten().any(|u| u == uri)
}

/// Keep the original per-stream accounting basis independent of the Inbox
/// envelope. Only a segment that reached the Inbox can receive a closing part.
struct ThinkingBudget {
    remaining: usize,
    open: Option<String>,
}

impl ThinkingBudget {
    fn new(bytes: usize) -> Self { Self { remaining: bytes, open: None } }

    fn admit(&mut self, frame: &mut StreamResponse) -> bool {
        if let StreamResponse::StatusUpdate(u) = frame
            && let Some(message) = &mut u.status.message && marked(message, THINKING_V1)
        {
            if self.remaining == 0 && self.open.is_none() { return false; }
            let mut body = json!({"state":"working", "message":message});
            if let Some(obj) = body["message"].as_object_mut() {
                obj.remove("taskId");
                obj.remove("contextId");
            }
            if let Some(timestamp) = &u.status.timestamp { body["timestamp"] = json!(timestamp); }
            if let Some(metadata) = &u.metadata { body["metadata"] = json!(metadata); }
            let data = &body["message"]["parts"][0]["data"];
            let Some(id) = data["thinkingId"].as_str() else { return false };
            let end = match data["phase"].as_str() {
                Some("end") if self.open.as_deref() == Some(id) => true,
                Some("delta") => false,
                _ => return false,
            };
            if let Some(remaining) = self.remaining.checked_sub(body.to_string().len()) {
                self.remaining = remaining;
                self.open = (!end).then(|| id.to_owned());
            } else {
                self.remaining = 0;
                let Some(previous) = self.open.take() else { return false };
                let part = json!({"data":{"phase":"end","thinkingId":previous},"metadata":{"truncated":true}});
                let Ok(end) = serde_json::from_value(part) else { return false };
                message.parts = vec![end];
            }
        } else {
            self.open = None;
        }
        true
    }
}

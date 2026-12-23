//! Map task lifecycle controls independently from the original message. Remote
//! binding IDs are held separately. Never classify ordinary progress as thinking.
use a2a::{StreamResponse, Task, TaskState, TaskStatus as RemoteStatus};
use bcs_dist_model::{AgentEventKind, InputId, Payload, RemoteTaskRef, TaskStatus};
use bcs_service_api::port::dist_agent::RemoteEvent;
use serde_json::{Value, json};

/// Turns stream responses of one remote task into remote events.
pub(super) struct Mapper {
    /// Preserve a context change even if its status has no content to report.
    pub(super) context_id: Option<String>,
    /// Tool-record decoder; remembers the records already seen in this
    /// stream, so a repeated record is recognised.
    tools: (bool, bool),
    last_tool: Option<sha2::digest::Output<sha2::Sha256>>,
}

/// Filled by Connector when assigning the Inbox key.
fn question() -> InputId {
    InputId(String::new())
}

/// The status message as JSON, if any.
fn message_of(status: &RemoteStatus) -> Option<Value> {
    status.message.as_ref().and_then(message_payload)
}

pub(super) fn message_payload(message: &a2a::Message) -> Option<Value> {
    let mut value = serde_json::to_value(message).ok()?;
    if let Some(object) = value.as_object_mut() {
        object.remove("contextId");
        object.remove("taskId");
    }
    Some(value)
}

/// Kind and payload a task state implies; `None` for a state without content
/// of its own (submitted, working, unspecified). Full tasks can supply artifacts
/// with a suspension or a terminal state.
fn state_event(state: &TaskState, message: Option<Value>, artifacts: Option<Value>) -> Option<(AgentEventKind, Value)> {
    let mut payload = json!({});
    if let Some(message) = message {
        payload["message"] = message;
    }
    let (kind, word, code) = match state {
        TaskState::Completed => (AgentEventKind::Final, "completed", None),
        TaskState::Failed => (AgentEventKind::Error, "failed", Some("agent_failed")),
        TaskState::Canceled => (AgentEventKind::Error, "canceled", Some("agent_canceled")),
        TaskState::Rejected => (AgentEventKind::Error, "rejected", Some("agent_rejected")),
        TaskState::InputRequired => (AgentEventKind::InputRequired { interaction: question() }, "input_required", None),
        TaskState::AuthRequired => (AgentEventKind::AuthRequired { interaction: question() }, "auth_required", None),
        TaskState::Submitted | TaskState::Working | TaskState::Unspecified => return None,
    };
    payload["state"] = json!(word);
    if let Some(code) = code {
        payload["code"] = json!(code);
    }
    if let Some(artifacts) = artifacts {
        payload["artifacts"] = artifacts;
    }
    Some((kind, payload))
}

/// A whole task as an event: its state when that is terminal or a question,
/// otherwise a snapshot.
///
/// The `Snapshot` fallback covers a task that is still submitted or working:
/// there is no state event to report, so the task itself (without its
/// message history) is the payload, as `{"task": {...}}`. `query` uses this payload as its snapshot.
pub(super) fn task_event(task: &Task) -> (AgentEventKind, Value) {
    let artifacts = task.artifacts.as_ref().and_then(|a| serde_json::to_value(a).ok());
    if let Some((kind, mut payload)) = state_event(&task.status.state, message_of(&task.status), artifacts) {
        if let Some(timestamp) = &task.status.timestamp { payload["timestamp"] = json!(timestamp); }
        if let Some(metadata) = &task.metadata { payload["taskMetadata"] = json!(metadata); }
        return (kind, payload);
    }
    {
        let mut snapshot = serde_json::to_value(task).unwrap_or(Value::Null);
        if let Some(object) = snapshot.as_object_mut() {
            object.remove("history");
            object.remove("contextId");
        }
        if let Some(message) = snapshot.pointer_mut("/status/message").and_then(Value::as_object_mut) {
            message.remove("contextId");
            message.remove("taskId");
        }
        (AgentEventKind::Snapshot, json!({ "task": snapshot }))
    }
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
    /// `v1_negotiated` / `v2_negotiated`: whether tools v1 or v2 were negotiated with
    /// this agent; when not, tool records are dropped.
    pub fn new(v1_negotiated: bool, v2_negotiated: bool) -> Self {
        Self {
            context_id: None,
            tools: (v1_negotiated, v2_negotiated),
            last_tool: None,
        }
    }

    pub(super) fn take_tools(&mut self, message: &mut Option<a2a::Message>) -> Vec<Payload> {
        let Some(mut msg) = message.take_if(|m| {
            m.metadata.as_ref().is_some_and(|meta| meta.contains_key(crate::tools::EXTENSION))
                || m.extensions.as_ref().is_some_and(|uris| uris.iter().any(|uri| uri == crate::tools::EXTENSION_V2))
        }) else { return Vec::new() };
        // The decoder may remove duplicate records. Decode one original part
        // at a time so a later result always retains its own data and metadata.
        let parts = std::mem::take(&mut msg.parts);
        let mut single = msg.clone();
        if let Some(meta) = &mut msg.metadata { meta.remove(crate::tools::EXTENSION); }
        let uris = msg.extensions.get_or_insert_default();
        if !uris.iter().any(|e| e == crate::tools::EXTENSION_V2) { uris.push(crate::tools::EXTENSION_V2.into()); }
        let Some(template) = message_payload(&msg) else { return Vec::new() };
        parts.into_iter().filter_map(|part| {
            use sha2::Digest;
            single.parts = vec![part];
            // Cross-frame and cross-holder conflicts are handled by the Runner.
            let mut decoder = crate::tools::Tools::with_versions(self.tools.0, self.tools.1);
            let record = decoder.decode(&single).ok()?.pop()?;
            let mut part = serde_json::to_value(&single.parts[0]).ok()?;
            if !self.tools.1 { part["data"] = record["data"].clone(); }
            let digest = sha2::Sha256::digest(part.to_string().as_bytes());
            if self.last_tool.replace(digest).as_ref() == Some(&digest) { return None; }
            let mut message = template.clone();
            message["parts"] = json!([part]);
            Some(Payload::Inline(json!({"message":message})))
        }).collect()
    }

    pub fn map(&mut self, response: StreamResponse) -> Vec<RemoteEvent> {
        let (remote, tools, mut event) = match response {
            StreamResponse::Task(mut task) => {
                let had_message = task.status.message.is_some();
                let mut tools = self.take_tools(&mut task.status.message);
                let (kind, mut payload) = task_event(&task);
                if had_message && task.status.message.is_none() && kind == AgentEventKind::Snapshot {
                    payload["observationOnly"] = json!(true);
                }
                if let Some(timestamp) = &task.status.timestamp {
                    for tool in &mut tools {
                        if let Payload::Inline(v) = tool { v["timestamp"] = json!(timestamp); }
                    }
                }
                (remote_of(&task.id, &task.context_id), tools, Some((kind, payload)))
            }
            StreamResponse::ArtifactUpdate(update) => {
                let mut payload = json!({
                    "artifact": update.artifact, "append": update.append.unwrap_or(false),
                    "last_chunk": update.last_chunk.unwrap_or(false),
                });
                if let Some(meta) = update.metadata { payload["metadata"] = json!(meta); }
                (remote_of(&update.task_id, &update.context_id), Vec::new(), Some((AgentEventKind::Delta, payload)))
            }
            StreamResponse::StatusUpdate(mut update) => {
                let remote = remote_of(&update.task_id, &update.context_id);
                let had_message = update.status.message.is_some();
                let mut tools = self.take_tools(&mut update.status.message);
                let mut event = state_event(&update.status.state, message_of(&update.status), None);
                if matches!(update.status.state, TaskState::Submitted | TaskState::Working)
                    && (!had_message || update.status.message.is_some())
                {
                    let mut payload = json!({"state": if matches!(update.status.state, TaskState::Submitted) {"submitted"} else {"working"}});
                    let thinking = update.status.message.as_ref().and_then(|m|m.extensions.as_ref())
                        .is_some_and(|uris| uris.iter().any(|e| e == bcs_dist_model::THINKING_V1));
                    if let Some(msg) = message_of(&update.status) { payload["message"] = msg; }
                    event = Some((if thinking { AgentEventKind::Thinking } else { AgentEventKind::Progress }, payload));
                }
                for payload in tools.iter_mut().filter_map(|p| match p { Payload::Inline(v) => Some(v), _ => None })
                    .chain(event.iter_mut().map(|(_, v)| v)) {
                    if let Some(ts) = &update.status.timestamp { payload["timestamp"] = json!(ts); }
                    if let Some(meta) = &update.metadata { payload["metadata"] = json!(meta); }
                }
                (remote, tools, event)
            }
            StreamResponse::Message(message) => {
                let remote = RemoteTaskRef {
                    hitl: false,
                    task_id: message.task_id.clone().unwrap_or_default(), context_id: message.context_id.clone(),
                };
                let mut message = Some(message);
                let tools = self.take_tools(&mut message);
                let event = message.as_ref().and_then(message_payload).map(|msg|
                    (AgentEventKind::Final, json!({"state":"completed", "directMessage":true, "message":msg})));
                (remote, tools, event)
            }
        };
        if let Some(id) = &remote.context_id && self.context_id.as_ref() != Some(id) {
            self.context_id = Some(id.clone());
            if event.is_none() && tools.is_empty() {
                event = Some((AgentEventKind::ContextBound { context_id: id.clone() }, Value::Null));
            }
        }
        tools.into_iter()
            .map(|payload| (AgentEventKind::Tool, payload))
            .chain(event.map(|(kind, value)| (kind, Payload::Inline(value))))
            .map(|(kind, payload)| RemoteEvent {
                remote: remote.clone(), event_id: None, cursor: None, kind, payload,
            })
            .collect()
    }
}

/// A stream-local bound on encoded status payloads. Global token buckets can
/// drop a middle fragment or end, and let one caller exhaust another's budget.
pub(super) struct ThinkingBudget {
    remaining: usize,
    open: Option<String>,
}

impl ThinkingBudget {
    pub fn new(bytes: usize) -> Self { Self { remaining: bytes, open: None } }

    pub fn admit(&mut self, mut event: RemoteEvent) -> Option<RemoteEvent> {
        if event.kind != AgentEventKind::Thinking {
            self.open = None;
            return Some(event);
        }
        if self.remaining == 0 && self.open.is_none() { return None; }
        let Payload::Inline(body) = &mut event.payload else { return None };
        let data = body.pointer("/message/parts/0/data")?;
        let id = data["thinkingId"].as_str()?;
        let end = match data["phase"].as_str()? {
            "end" if self.open.as_deref() == Some(id) => true,
            "delta" => false,
            _ => return None,
        };
        let bytes = serde_json::to_vec(body).ok()?.len();
        if let Some(remaining) = self.remaining.checked_sub(bytes) {
            self.remaining = remaining;
            self.open = (!end).then(|| id.to_owned());
        } else {
            self.remaining = 0;
            let previous = self.open.take()?;
            let part = json!({"data":{"phase":"end","thinkingId":previous},"metadata":{"truncated":true}});
            body["message"]["parts"] = json!([part]);
        }
        Some(event)
    }
}

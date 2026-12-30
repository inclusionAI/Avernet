use a2a::{Artifact, Message, Part, PartContent, Role, StreamResponse, Task, TaskState, TaskStatus};
use bcs_a2a_binding_api::tools;
use bcs_service_api::types::a2a_bot::A2aUpdateMode;
use serde_json::Value;
use std::collections::HashMap;
use std::future::Future;
use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
use std::time::Instant;

/// Optional guard held until the wire call (including its stream) closes.
pub type OutboundStart = fn(bool) -> Option<Box<dyn Send + Sync>>;

pub type OutboundObserver = Arc<dyn Fn(Instant, Instant, Option<u64>, Option<u64>) + Send + Sync>;

pub fn diagnostic_id(value: &str) -> Option<&str> {
    ((1..=256).contains(&value.len()) && value.bytes().all(|byte| {
        byte.is_ascii_alphanumeric() || b"._:-".contains(&byte)
    })).then_some(value)
}

tokio::task_local! {
    static CURRENT: Arc<OutboundContext>;
}

pub struct OutboundContext {
    pub required_extensions: Vec<String>,
    pub agent_id: Option<String>,
    pub request_id: Option<String>,
    pub update_mode: A2aUpdateMode,
    pub trace_id: Option<String>,
    pub dispatch: Option<bcs_observability::DispatchContext>,
    pub observer: Option<OutboundObserver>,
    pub on_start: Option<OutboundStart>,
    first_event_timeout: AtomicBool,
}

impl OutboundContext {
    pub fn new(agent_id: &str, request_id: Option<&str>, update_mode: A2aUpdateMode) -> Self {
        Self {
            required_extensions: Vec::new(),
            agent_id: diagnostic_id(agent_id).map(str::to_owned),
            request_id: request_id.and_then(diagnostic_id).map(str::to_owned),
            update_mode,
            trace_id: bcs_observability::current_trace_id(),
            dispatch: bcs_observability::DispatchContext::current(),
            observer: None,
            on_start: None,
            first_event_timeout: AtomicBool::new(false),
        }
    }

    pub async fn scope<T>(self, operation: impl Future<Output = T>) -> T {
        CURRENT.scope(Arc::new(self), operation).await
    }

    pub fn current() -> Option<Arc<Self>> {
        CURRENT.try_with(Arc::clone).ok()
    }

    pub fn mark_first_event_timeout() {
        let _ = CURRENT.try_with(|context| context.first_event_timeout.store(true, Ordering::Relaxed));
    }

    pub fn first_event_timed_out(&self) -> bool {
        self.first_event_timeout.load(Ordering::Relaxed)
    }
}

fn has_content(parts: &[Part]) -> bool {
    parts.iter().any(|part| match &part.content {
        PartContent::Text(text) | PartContent::Url(text) => !text.trim().is_empty(),
        PartContent::Raw(bytes) => !bytes.is_empty(),
        PartContent::Data(data) => match data {
            Value::Null => false,
            Value::String(text) => !text.trim().is_empty(),
            Value::Array(items) => !items.is_empty(),
            Value::Object(fields) => !fields.is_empty() && !fields.contains_key("toolCallId"),
            Value::Bool(_) | Value::Number(_) => true,
        },
    })
}

fn is_tool(extensions: &Option<Vec<String>>, metadata: &Option<HashMap<String, Value>>) -> bool {
    extensions.as_ref().is_some_and(|items| items.iter().any(|uri| tools::is_extension(uri)))
        || metadata.as_ref().is_some_and(|fields| fields.contains_key(tools::EXTENSION) || fields.contains_key(tools::EXTENSION_V2))
}

fn message_content(message: &Message) -> bool {
    message.role == Role::Agent && !is_tool(&message.extensions, &message.metadata) && has_content(&message.parts)
}

fn artifact_content(artifact: &Artifact) -> bool {
    !is_tool(&artifact.extensions, &artifact.metadata) && has_content(&artifact.parts)
}

#[derive(Default)]
pub struct ResponseProgress {
    pub content: bool,
    pub terminal: bool,
}

impl ResponseProgress {
    fn status(status: &TaskStatus) -> Self {
        Self {
            content: status.state == TaskState::Completed && status.message.as_ref().is_some_and(message_content),
            terminal: status.state.is_terminal(),
        }
    }

    pub fn task(task: &Task) -> Self {
        let mut progress = Self::status(&task.status);
        progress.content |= task.artifacts.as_ref().is_some_and(|artifacts| artifacts.iter().any(artifact_content));
        progress
    }

    pub fn reply(reply: &a2a::SendMessageResponse) -> Self {
        match reply {
            a2a::SendMessageResponse::Message(message) => Self { content: message_content(message), terminal: true },
            a2a::SendMessageResponse::Task(task) => Self::task(task),
        }
    }

    pub fn event(event: &StreamResponse, direct_reply: bool) -> Self {
        match event {
            StreamResponse::Message(message) => Self {
                content: direct_reply && message_content(message),
                terminal: direct_reply,
            },
            StreamResponse::Task(task) => Self::task(task),
            StreamResponse::StatusUpdate(update) => Self::status(&update.status),
            StreamResponse::ArtifactUpdate(update) => Self { content: artifact_content(&update.artifact), terminal: false },
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn content_excludes_empty_parts_tools_and_thinking() -> Result<(), serde_json::Error> {
        for (parts, expected) in [
            (json!([]), false),
            (json!([{"text":"  "}]), false),
            (json!([{"data":{}}]), false),
            (json!([{"data":{"toolCallId":"call"}}]), false),
            (json!([{"text":"answer"}]), true),
            (json!([{"data":{"value":0}}]), true),
        ] {
            let frame = serde_json::from_value(json!({"artifactUpdate":{
                "taskId":"task", "contextId":"ctx", "artifact":{"artifactId":"part", "parts":parts}
            }}))?;
            assert_eq!(ResponseProgress::event(&frame, false).content, expected, "{parts}");
        }
        let mut message = json!({"messageId":"reply","role":"ROLE_AGENT","parts":[{"text":"reply"}]});
        let reply = serde_json::from_value(json!({"message":message}))?;
        assert!(ResponseProgress::event(&reply, true).content);
        assert!(!ResponseProgress::event(&reply, false).content);
        message["extensions"] = json!([tools::EXTENSION_V2]);
        let tool = serde_json::from_value(json!({"message":message}))?;
        assert!(!ResponseProgress::event(&tool, true).content);
        Ok(())
    }
}

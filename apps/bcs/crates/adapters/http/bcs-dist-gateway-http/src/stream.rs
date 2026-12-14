//! Task subscriptions as Server-Sent Events.
//!
//! Every frame's `data:` is a JSON-RPC response whose result is one A2A
//! stream response; its `id:` is the encoded cursor of that event, which the
//! client sends back as `Last-Event-ID` to resume. A snapshot is sent as the
//! A2A `Task`; a resume acknowledgement sends nothing. An error ends the
//! stream with one JSON-RPC error frame.

use crate::error::rpc_error;
use crate::mapping::{self, TaskShape};
use crate::{GatewayEvent, GatewayHttpConfig, GatewayObserver, cursor};
use a2a::{Artifact, JsonRpcId, JsonRpcResponse, Message, Part, PartContent, Role, StreamResponse};
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use bcs_dist_model::TaskCursor;
use bcs_service_api::application::dist_gateway::{GatewayError, TaskStreamItem, TaskSubscription};
use futures::StreamExt;
use std::convert::Infallible;

type Item = Result<TaskStreamItem, GatewayError>;

fn has_content(parts: &[Part]) -> bool {
    parts.iter().any(|part| match &part.content {
        PartContent::Text(text) | PartContent::Url(text) => !text.trim().is_empty(),
        PartContent::Raw(bytes) => !bytes.is_empty(),
        PartContent::Data(value) => !value.is_null() && value.get("tool").is_none(),
    })
}

fn is_reply(artifact: &Artifact) -> bool {
    let class = artifact.metadata.as_ref().and_then(|meta| meta.get("class")).and_then(|value| value.as_str());
    !matches!(class, Some("thinking" | "tool")) && has_content(&artifact.parts)
}

fn agent_message(message: &Message) -> bool {
    let class = message.metadata.as_ref().and_then(|meta| meta.get("class")).and_then(|value| value.as_str());
    message.role == Role::Agent && !matches!(class, Some("thinking" | "tool")) && has_content(&message.parts)
}

fn reply(result: &StreamResponse) -> bool {
    match result {
        StreamResponse::Task(task) => {
            task.artifacts.iter().flatten().any(is_reply) || task.history.iter().flatten().any(agent_message)
        }
        StreamResponse::Message(message) => agent_message(message),
        StreamResponse::ArtifactUpdate(update) => is_reply(&update.artifact),
        StreamResponse::StatusUpdate(_) => false,
    }
}

fn frame(
    id: &JsonRpcId,
    at: Option<&TaskCursor>,
    result: &StreamResponse,
    observer: &GatewayObserver,
) -> Option<(Event, Option<bool>)> {
    let value = serde_json::to_value(result).ok()?;
    let body = serde_json::to_string(&JsonRpcResponse::success(id.clone(), value)).ok()?;
    let event = Event::default().data(body);
    let event = match at.and_then(cursor::encode) {
        Some(encoded) => event.id(encoded),
        None => event,
    };
    Some((event, observer.enabled().then(|| reply(result))))
}

fn frames(id: &JsonRpcId, item: Item, observer: &GatewayObserver) -> Vec<(Event, Option<bool>)> {
    match item {
        Ok(TaskStreamItem::Snapshot { view, cursor }) => {
            observer.identity(Some(&view.sid.0), Some(&view.tid.0));
            let task = StreamResponse::Task(mapping::task(&view, TaskShape::FULL));
            frame(id, cursor.as_ref(), &task, observer).into_iter().collect()
        }
        Ok(TaskStreamItem::ResumeAccepted { .. }) => Vec::new(),
        Ok(TaskStreamItem::Events { events, cursor }) => {
            observer.identity(Some(&cursor.sid.0), Some(&cursor.tid.0));
            // The store-backed feed positions each delivered event separately.
            // An alternate reader may provide only a batch-tail cursor: never
            // attach that cursor to an earlier frame and skip unread events.
            let last = events.len().saturating_sub(1);
            events
                .iter()
                .enumerate()
                .filter_map(|(n, event)| {
                    observer.output(event);
                    let result = mapping::event(&cursor.sid, event)?;
                    frame(id, (n == last).then_some(&cursor), &result, observer)
                })
                .collect()
        }
        Err(error) => {
            observer.emit(GatewayEvent::ServiceError(&error));
            let body = JsonRpcResponse::error(id.clone(), rpc_error(&error));
            serde_json::to_string(&body)
                .ok()
                .map(|body| (Event::default().data(body), None))
                .into_iter()
                .collect()
        }
    }
}

/// The SSE response of a subscription. `first` holds items already taken from
/// `rest` (to inspect them before answering).
pub(crate) fn response(
    id: JsonRpcId,
    first: Vec<Item>,
    rest: TaskSubscription,
    config: &GatewayHttpConfig,
    observer: GatewayObserver,
) -> Response {
    observer.emit(GatewayEvent::StreamOpened);
    let output = observer.clone();
    let events = futures::stream::iter(first)
        .chain(rest)
        .flat_map(move |item| futures::stream::iter(frames(&id, item, &observer)))
        .map(move |(event, content)| {
            if let Some(content) = content {
                output.emit(GatewayEvent::Frame { content });
            }
            Ok::<_, Infallible>(event)
        });
    Sse::new(events)
        .keep_alive(KeepAlive::new().interval(config.keep_alive))
        .into_response()
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, reason = "test assertions")]

    use super::*;
    use std::sync::{Arc, Mutex};

    #[tokio::test]
    async fn stream_error_is_not_a_business_frame() {
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let observer = GatewayObserver::new(move |item| {
            sink.lock().unwrap().push(match item {
                GatewayEvent::StreamOpened => "opened",
                GatewayEvent::ServiceError(GatewayError::Quarantined) => "error",
                _ => "unexpected",
            });
        });
        let response = response(
            JsonRpcId::Null,
            vec![Err(GatewayError::Quarantined)],
            futures::stream::empty().boxed(),
            &GatewayHttpConfig::new("http://localhost"),
            observer,
        );
        assert_eq!(*events.lock().unwrap(), ["opened"]);
        let bytes = axum::body::to_bytes(response.into_body(), 4096).await.unwrap();
        assert!(std::str::from_utf8(&bytes).unwrap().contains("-32603"));
        assert_eq!(*events.lock().unwrap(), ["opened", "error"]);
    }
}

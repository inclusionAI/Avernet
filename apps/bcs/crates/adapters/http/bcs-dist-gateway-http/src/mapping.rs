//! Application results as A2A objects.

use crate::content;
use a2a::{StreamResponse, Task, TaskArtifactUpdateEvent, TaskState, TaskStatusUpdateEvent};
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::{FormattedOutputBody, FormattedOutputEvent, GatewayError};
use serde::Deserialize;

pub(crate) fn state(status: TaskStatus) -> TaskState {
    match status {
        TaskStatus::Submitted => TaskState::Submitted,
        TaskStatus::Working => TaskState::Working,
        TaskStatus::InputRequired => TaskState::InputRequired,
        TaskStatus::AuthRequired => TaskState::AuthRequired,
        TaskStatus::Completed => TaskState::Completed,
        TaskStatus::Failed => TaskState::Failed,
        TaskStatus::Canceled => TaskState::Canceled,
        TaskStatus::Rejected => TaskState::Rejected,
    }
}

fn terminal(status: TerminalStatus) -> TaskState {
    match status {
        TerminalStatus::Completed => TaskState::Completed,
        TerminalStatus::Failed => TaskState::Failed,
        TerminalStatus::Canceled => TaskState::Canceled,
        TerminalStatus::Rejected => TaskState::Rejected,
    }
}

/// What a returned task includes besides its status.
#[derive(Debug, Clone, Copy)]
pub(crate) struct TaskShape {
    /// `Some(n)`: at most the last `n` messages of the history.
    pub history_length: Option<usize>,
}

impl TaskShape {
    pub(crate) const FULL: Self = Self {
        history_length: None,
    };

    pub(crate) fn history(length: Option<i32>) -> Self {
        Self {
            history_length: length.map(|n| usize::try_from(n).unwrap_or(0)),
        }
    }
}

pub(crate) fn task(view: &TaskView, context_id: &str, shape: TaskShape) -> Task {
    let mut display = content::display(&view.content.snapshot);
    let mut history = display.history.map(|mut messages| {
        if let Some(keep) = shape.history_length {
            let drop = messages.len().saturating_sub(keep);
            messages.drain(..drop);
        }
        messages
    });
    for message in history.iter_mut().flatten().chain(&mut display.status_message) {
        if let Some(id) = &mut message.context_id {
            context_id.clone_into(id);
        }
    }
    let update = status_detail(context_id, &view.tid, state(view.content.status), &view.content.detail);
    Task {
        id: view.tid.0.clone(),
        context_id: context_id.to_owned(),
        status: a2a::TaskStatus {
            state: state(view.content.status),
            message: update.status.message.or(display.status_message),
            timestamp: update.status.timestamp,
        },
        artifacts: display.artifacts,
        history,
        metadata: match &view.content.detail.task_metadata {
            Some(Payload::Inline(v)) => serde_json::from_value(v.clone()).ok(),
            _ => None,
        },
    }
}

fn status_detail(ctx: &str, tid: &Tid, state: TaskState, detail: &StatusDetail) -> TaskStatusUpdateEvent {
    let mut status = a2a::TaskStatus { state, message: None, timestamp: None };
    let mut metadata = None;
    if let Some(Payload::Inline(v)) = &detail.update {
        if let Some(msg) = v.get("message") {
            let mut msg = msg.clone();
            msg["contextId"] = ctx.into();
            msg["taskId"] = tid.0.clone().into();
            // This standalone adapter has no HITL negotiation. Only the SDK
            // server may return actionable structured prompts.
            if detail.waiting.as_ref().is_none_or(|w| w.mode != WaitingMode::StructuredHitl) {
                status.message = serde_json::from_value(msg).ok();
            }
        }
        status.timestamp = serde_json::from_value(v["timestamp"].clone()).ok();
        metadata = serde_json::from_value(v["metadata"].clone()).ok();
    }
    TaskStatusUpdateEvent { task_id: tid.0.clone(), context_id: ctx.to_owned(), status, metadata }
}

pub(crate) fn event(context_id: &str, event: &FormattedOutputEvent) -> Result<StreamResponse, GatewayError> {
    match &event.body {
        FormattedOutputBody::Status { status, detail } => Ok(StreamResponse::StatusUpdate(status_detail(context_id, &event.tid, state(*status), detail))),
        FormattedOutputBody::Terminal { status, detail, .. } => Ok(StreamResponse::StatusUpdate(status_detail(context_id, &event.tid, terminal(*status), detail))),
        FormattedOutputBody::Observation { .. } => Err(GatewayError::AccessDenied),
        FormattedOutputBody::Artifact { content } => {
            let update = content::ArtifactUpdate::deserialize(content).map_err(|_| {
                tracing::warn!(id = ?event.id, "invalid formatted artifact update");
                GatewayError::Unavailable { code: "invalid_artifact_update".into() }
            })?;
            Ok(StreamResponse::ArtifactUpdate(TaskArtifactUpdateEvent {
                task_id: event.tid.0.clone(),
                context_id: context_id.to_owned(),
                artifact: update.artifact,
                append: Some(update.append),
                last_chunk: Some(update.last_chunk),
                metadata: update.metadata,
            }))
        }
    }
}

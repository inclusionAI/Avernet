use std::error::Error;

use a2a::{A2AError, Artifact, GetTaskRequest, PartContent, StreamResponse, Task, TaskState};
use futures::{stream::BoxStream, TryStreamExt};

fn has_text(artifact: &Artifact) -> bool {
    artifact.parts.iter().any(|part| matches!(&part.content, PartContent::Text(text) if !text.is_empty()))
}

/// Check that the Harness streamed text and completed the task. GetTask supplies the full answer.
pub async fn completed_answer(
    mut stream: BoxStream<'_, Result<StreamResponse, A2AError>>,
    get_task: impl AsyncFnOnce(&GetTaskRequest) -> Result<Task, A2AError>,
) -> Result<(usize, String), Box<dyn Error>> {
    let Some(StreamResponse::Task(initial)) = stream.try_next().await? else {
        return Err("Expected an initial Task".into());
    };
    if initial.id.is_empty() || initial.context_id.is_empty() {
        return Err("Missing Task identity".into());
    }
    let mut events = 1;
    let mut state = initial.status.state;
    let mut streamed_text = initial.artifacts.iter().flatten().any(has_text);
    loop {
        if state.is_terminal() && state != TaskState::Completed {
            return Err("Remote Task ended unsuccessfully".into());
        }
        let Some(event) = stream.try_next().await? else { break };
        let (id, context, status) = match event {
            StreamResponse::Task(task) => {
                streamed_text |= task.artifacts.iter().flatten().any(has_text);
                (task.id, task.context_id, Some(task.status.state))
            }
            StreamResponse::StatusUpdate(update) => (update.task_id, update.context_id, Some(update.status.state)),
            StreamResponse::ArtifactUpdate(update) => {
                streamed_text |= has_text(&update.artifact);
                (update.task_id, update.context_id, None)
            }
            StreamResponse::Message(_) => return Err("Unexpected Message in Task stream".into()),
        };
        if id != initial.id || context != initial.context_id {
            return Err("Task identity changed in stream".into());
        }
        if state.is_terminal() && status.as_ref() != Some(&state) {
            return Err("Unexpected event after terminal Task".into());
        }
        if let Some(next) = status {
            state = next;
        }
        events += 1;
    }
    if state != TaskState::Completed || !streamed_text {
        return Err("Stream ended without a completed text answer".into());
    }
    let query = GetTaskRequest { id: initial.id, history_length: None, tenant: None };
    let task = get_task(&query).await?;
    if task.id != query.id || task.context_id != initial.context_id || task.status.state != TaskState::Completed {
        return Err("GetTask did not return the completed Task".into());
    }
    let mut answer = String::new();
    for part in task.artifacts.into_iter().flatten().flat_map(|artifact| artifact.parts) {
        let PartContent::Text(text) = part.content else {
            return Err("Expected a text artifact".into());
        };
        answer.push_str(&text);
    }
    if answer.is_empty() { return Err("Completed Task has no text answer".into()); }
    Ok((events, answer))
}

//! Bounded, process-local A2A projections. Engine/session ownership stays in runtime.
use std::{sync::{Arc, Mutex}, time::{Duration, Instant}};
use a2a::{A2AError, Artifact, Message, Part, Role, StreamResponse, Task, TaskState, TaskStatus,
    TaskArtifactUpdateEvent, TaskStatusUpdateEvent};
use futures::{StreamExt, stream::BoxStream};
use tokio::sync::broadcast;
use crate::run::RunHandle;

pub(super) const MAX_TEXT_BYTES: usize = 1024 * 1024;
// Even six-byte JSON escapes fit the consumer's 1 MiB SSE limit, including envelopes.
pub(super) const CHUNK_BYTES: usize = 128 * 1024;
pub(super) type TaskStream = BoxStream<'static, Result<Arc<StreamResponse>, A2AError>>;

fn chunks(mut text: &str) -> impl Iterator<Item = &str> {
    let mut first = true;
    std::iter::from_fn(move || {
        if !first && text.is_empty() { return None; }
        first = false;
        let end = text.floor_char_boundary(CHUNK_BYTES.min(text.len()));
        let (chunk, tail) = text.split_at(end);
        text = tail;
        Some(chunk)
    })
}

pub(super) const TASK_TTL: Duration = Duration::from_secs(300);

pub(super) struct TaskEntry {
    pub bot: String,
    pub id: String,
    pub context: String,
    admitted: TaskStatus,
    inner: Mutex<Projection>,
    tools_events: broadcast::Sender<Arc<StreamResponse>>,
    events: broadcast::Sender<Arc<StreamResponse>>,
}

struct Projection {
    task: Task,
    handle: Option<RunHandle>,
    finished: Option<Instant>,
    progress_bytes: usize,
    pending_answer: Option<String>,
}

fn status(state: TaskState, message: Option<&str>, id: &str, context: &str) -> TaskStatus {
    TaskStatus {
        state,
        timestamp: Some(chrono::Utc::now()),
        message: message.map(|text| {
            let mut message = Message::new(Role::Agent, vec![Part::text(text)]);
            message.task_id = Some(id.into());
            message.context_id = Some(context.into());
            message
        }),
    }
}

impl TaskEntry {
    pub fn new(bot: String, context: String, mut input: Message, handle: RunHandle) -> Self {
        let id = handle.run_id.clone();
        input.task_id = Some(id.clone());
        input.context_id = Some(context.clone());
        let task = Task {
            id: id.clone(), context_id: context.clone(),
            status: status(TaskState::Working, None, &id, &context),
            artifacts: None, history: Some(vec![input]), metadata: None,
        };
        Self { bot, id, context, admitted: task.status.clone(),
            inner: Mutex::new(Projection { task, handle: Some(handle), finished: None, progress_bytes: 0, pending_answer: None }),
            events: broadcast::channel(64).0, tools_events: broadcast::channel(64).0 }
    }

    pub fn expired(&self) -> bool {
        self.inner.lock().unwrap_or_else(|p| p.into_inner()).finished
            .is_some_and(|finished| finished.elapsed() >= TASK_TTL)
    }

    pub fn snapshot(&self, history: Option<i32>) -> Task {
        Self::snapshot_locked(&self.inner.lock().unwrap_or_else(|p| p.into_inner()), history)
    }

    fn snapshot_locked(projection: &Projection, history: Option<i32>) -> Task {
        let mut task = projection.task.clone();
        let length = history.unwrap_or(0).max(0) as usize;
        if length == 0 { task.history = None; }
        else if let Some(messages) = &mut task.history {
            if messages.len() > length { messages.drain(..messages.len() - length); }
        }
        task
    }

    pub fn filtered_timestamp(&self, request: &a2a::ListTasksRequest) -> Option<chrono::DateTime<chrono::Utc>> {
        let projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        let matched = request.context_id.as_ref().is_none_or(|id| id == &self.context)
            && request.status.as_ref().is_none_or(|state| state == &projection.task.status.state)
            && request.status_timestamp_after.is_none_or(|after| projection.task.status.timestamp.is_some_and(|at| at > after));
        projection.task.status.timestamp.filter(|_| matched)
    }

    /// Progress chunks are transient status messages, not append-only answers.
    /// Retain only the latest chunk for snapshots; bound total progress per Task.
    pub fn progress(&self, text: &str) -> Result<(), ()> {
        let mut projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if projection.finished.is_some() || projection.pending_answer.is_some() || text.is_empty() { return Ok(()); }
        let size = projection.progress_bytes.saturating_add(text.len());
        if size > MAX_TEXT_BYTES { return Err(()); }
        projection.progress_bytes = size;
        for chunk in chunks(text) {
            projection.task.status = status(TaskState::Working, Some(chunk), &self.id, &self.context);
            self.publish(self.status_update(projection.task.status.clone()));
        }
        Ok(())
    }

    /// Stage the authoritative answer until cleanup. This keeps every live
    /// subscription snapshot truthful without putting an oversized artifact in it.
    pub fn answer(&self, text: &str) -> Result<(), ()> {
        let mut projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if projection.finished.is_some() { return Ok(()); }
        if text.len() > MAX_TEXT_BYTES { return Err(()); }
        projection.pending_answer = Some(text.to_owned());
        projection.task.status.message = None;
        Ok(())
    }

    /// Publish terminal only after runtime has released the engine/session slot.
    pub fn finish(&self, state: TaskState, message: Option<&str>) {
        let mut projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if projection.finished.is_some() { return; }
        if let Some(answer) = projection.pending_answer.take().filter(|_| state == TaskState::Completed) {
            for event in self.answer_chunks(&answer) { self.publish(event); }
            projection.task.artifacts = Some(vec![answer_artifact(&answer)]);
        }
        projection.task.status = status(state, message, &self.id, &self.context);
        projection.finished = Some(Instant::now());
        projection.handle = None;
        self.publish(self.status_update(projection.task.status.clone()));
    }

    fn status_update(&self, status: TaskStatus) -> StreamResponse {
        StreamResponse::StatusUpdate(TaskStatusUpdateEvent { task_id: self.id.clone(), context_id: self.context.clone(), status, metadata: None })
    }

    fn publish(&self, event: StreamResponse) {
        let event = Arc::new(event);
        let _ = self.tools_events.send(event.clone());
        let _ = self.events.send(event);
    }

    // Live only. Never place tool payloads in Get/List/history or the plain stream.
    pub fn tool(&self, data: serde_json::Value) {
        if self.tools_events.receiver_count() == 0 { return; }
        let projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if projection.finished.is_some() || projection.pending_answer.is_some() { return; }
        let mut message = Message::new(Role::Agent, vec![Part::data(data)]);
        message.task_id = Some(self.id.clone()); message.context_id = Some(self.context.clone());
        message.extensions = Some(vec![super::tools::URI.into()]);
        let mut current = projection.task.status.clone();
        current.message = Some(message); current.timestamp = Some(chrono::Utc::now());
        let _ = self.tools_events.send(Arc::new(self.status_update(current)));
    }

    fn answer_chunks(&self, text: &str) -> Vec<StreamResponse> {
        let mut chunks = chunks(text).peekable();
        let mut events = Vec::new();
        while let Some(chunk) = chunks.next() {
            events.push(StreamResponse::ArtifactUpdate(TaskArtifactUpdateEvent {
                task_id: self.id.clone(), context_id: self.context.clone(), artifact: answer_artifact(chunk),
                append: Some(!events.is_empty()), last_chunk: Some(chunks.peek().is_none()), metadata: None,
            }));
        }
        events
    }

    pub fn cancel(&self) -> Result<(), A2AError> {
        let projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if projection.task.status.state == TaskState::Canceled { return Ok(()); }
        if projection.task.status.state.is_terminal() { return Err(A2AError::task_not_cancelable("task")); }
        if let Some(handle) = &projection.handle { handle.request_abort("user_cancelled"); }
        Ok(())
    }

    pub async fn wait(&self, history: Option<i32>) -> Task {
        let mut events = self.events.subscribe();
        loop {
            {
                let projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
                if projection.finished.is_some() { return Self::snapshot_locked(&projection, history); }
            }
            let _ = events.recv().await;
        }
    }

    pub fn stream(&self, history: Option<i32>, tools: bool, subscribe: bool) -> Result<TaskStream, A2AError> {
        // The terminal check, first snapshot and receiver are one atomic observation.
        let projection = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        let done = projection.task.status.state.is_terminal();
        if subscribe && done { return Err(A2AError::unsupported_operation("Task is terminal; use GetTask")); }
        let receiver = if tools { self.tools_events.subscribe() } else { self.events.subscribe() };
        let mut initial = Self::snapshot_locked(&projection, history);
        let mut prefix = Vec::new();
        // Re-deliver a large retained answer in artifact chunks on send retries, using
        // the original admission status before replaying terminal (never after terminal).
        if let Some(text) = initial.artifacts.as_ref().and_then(|a| a.first()).and_then(|a| a.parts[0].as_text()).filter(|t| t.len() > CHUNK_BYTES) {
            prefix = self.answer_chunks(text);
            initial.artifacts = None;
            prefix.push(self.status_update(initial.status.clone()));
            initial.status = self.admitted.clone();
        }
        // historyLength is a maximum; optional input history remains available via GetTask.
        if initial.history.is_some() && serde_json::to_vec(&initial).is_ok_and(|v| v.len() > MAX_TEXT_BYTES - 16384) { initial.history = None; }
        let prefix = std::iter::once(StreamResponse::Task(initial)).chain(prefix).map(|e| Ok(Arc::new(e)));
        let live = futures::stream::unfold((receiver, done), |(mut receiver, done)| async move {
            if done { return None; }
            match receiver.recv().await {
                Ok(event) => {
                    let done = matches!(event.as_ref(), StreamResponse::StatusUpdate(update) if update.status.state.is_terminal());
                    Some((Ok(event), (receiver, done)))
                }
                Err(broadcast::error::RecvError::Lagged(_)) => Some((Err(A2AError::internal(
                    "Stream consumer fell behind; query or subscribe to the Task again")), (receiver, true))),
                Err(broadcast::error::RecvError::Closed) => None,
            }
        });
        Ok(futures::stream::iter(prefix).chain(live).boxed())
    }
}

fn answer_artifact(text: &str) -> Artifact {
    Artifact { artifact_id: "answer".into(), name: None, description: None,
        parts: vec![Part::text(text)], metadata: None, extensions: None }
}

#[cfg(test)]
mod tests {
    use super::*;
    use futures::StreamExt;
    fn entry() -> TaskEntry {
        let (handle, _) = crate::run::RunRegistry::new().begin("task", "fp".into());
        TaskEntry::new("bot".into(), "context".into(), Message::new(Role::User, vec![Part::text("hello")]), handle)
    }
    #[tokio::test]
    async fn snapshots_keep_latest_progress_and_lag_fails_only_subscription() {
        let entry = entry();
        entry.progress("prefix").unwrap();
        let mut stream = entry.stream(None, false, true).unwrap();
        let first = stream.next().await.unwrap().unwrap();
        let StreamResponse::Task(task) = first.as_ref() else { panic!("snapshot expected") };
        assert!(task.artifacts.is_none());
        assert_eq!(task.status.message.as_ref().unwrap().parts[0].as_text(), Some("prefix"));
        entry.progress("suffix").unwrap();
        let event = stream.next().await.unwrap().unwrap();
        let StreamResponse::StatusUpdate(event) = event.as_ref() else { panic!("progress expected") };
        assert_eq!(event.status.state, TaskState::Working);
        assert_eq!(event.status.message.as_ref().unwrap().parts[0].as_text(), Some("suffix"));
        for _ in 0..100 { entry.progress("x").unwrap(); }
        assert!(stream.next().await.unwrap().is_err());
        assert!(stream.next().await.is_none());
        assert!(!entry.inner.lock().unwrap().handle.as_ref().unwrap().abort.is_cancelled());
        entry.answer("final").unwrap();
        entry.progress("late progress").unwrap();
        assert!(entry.snapshot(None).status.message.is_none());
        entry.finish(TaskState::Completed, None);
        assert_eq!(entry.wait(None).await.status.state, TaskState::Completed);
        assert_eq!(entry.snapshot(None).artifacts.unwrap()[0].parts[0].as_text(), Some("final"));
    }
    #[test]
    fn subscribe_checks_all_terminal_states_but_a_retried_send_can_read_them() {
        for state in [TaskState::Completed, TaskState::Failed, TaskState::Canceled, TaskState::Rejected] {
            let entry = entry();
            entry.finish(state, None);
            assert_eq!(entry.stream(None, true, true).err().unwrap().code, a2a::error_code::UNSUPPORTED_OPERATION);
            assert!(entry.stream(None, false, false).is_ok());
        }
    }
    #[test]
    fn terminal_immutability_size_limits_history_and_expiry() {
        let entry = entry();
        assert!(entry.progress(&"x".repeat(MAX_TEXT_BYTES + 1)).is_err());
        entry.progress("a").unwrap();
        assert!(entry.progress(&"x".repeat(MAX_TEXT_BYTES)).is_err());
        assert!(entry.snapshot(None).artifacts.is_none());
        assert_eq!(entry.snapshot(None).status.message.unwrap().parts[0].as_text(), Some("a"));
        assert!(entry.answer(&"x".repeat(MAX_TEXT_BYTES + 1)).is_err());
        assert!(entry.snapshot(None).artifacts.is_none());
        entry.answer("final").unwrap();
        assert!(entry.snapshot(None).history.is_none());
        assert_eq!(entry.snapshot(Some(100)).history.unwrap().len(), 1);
        entry.finish(TaskState::Completed, None);
        entry.finish(TaskState::Canceled, None);
        entry.progress("late").unwrap(); entry.answer("late").unwrap();
        assert_eq!(entry.snapshot(None).status.state, TaskState::Completed);
        assert_eq!(entry.snapshot(None).artifacts.unwrap()[0].parts[0].as_text(), Some("final"));
        assert!(entry.cancel().is_err());
        assert!(!entry.expired());
        entry.inner.lock().unwrap().finished = Some(Instant::now() - TASK_TTL);
        assert!(entry.expired());
    }
}

use super::*;
use crate::inbox::{Clock, SystemClock};
use futures::{StreamExt, stream::BoxStream};
use storage::bounded_bytes;

// Keep resolved batches small when possible. A single larger output is delivered
// alone; native stream pages still retain their physical byte cap.
const DELIVERY_BYTES: usize = 1024 * 1024 + 64 * 1024;
struct FollowState {
    store: StoreTaskFeed,
    scope: TaskScope,
    cursor: TaskCursor,
    task: Option<TaskSnapshot>,
    permit: Option<tokio::sync::OwnedSemaphorePermit>,
    done: bool,
}
impl StoreTaskFeed {
    pub(super) fn follow_stream(
        &self,
        scope: TaskScope,
        cursor: TaskCursor,
    ) -> BoxStream<'static, Result<FollowItem, StoreError>> {
        let state = FollowState {
            store: self.clone(),
            scope,
            cursor,
            task: None,
            permit: None,
            done: false,
        };
        let cursors = self.clone();
        futures::stream::unfold(state, |mut state| async move {
            if state.done {
                return None;
            }
            let result: Result<FollowItem, StoreError> = async {
                if state.permit.is_none() {
                    state.permit = Some(state.store.followers.acquire()?);
                }
                if state.task.is_none() {
                    let after = state.store.cursor_after(&state.cursor)?;
                    let (task, baseline) = state
                        .store
                        .task_with_baseline(&state.scope, &state.cursor.tid)
                        .await?
                        .ok_or_else(|| invalid("follow_task_missing"))?;
                    let task = task.value;
                    if task.sid != state.cursor.sid {
                        return Err(invalid("follow_scope"));
                    }
                    state
                        .store
                        .projection
                        .validate_limits(&task.output_limits)
                        .map_err(|_| invalid("follow_limits"))?;
                    bounded_bytes(&task, 256 * 1024)?;
                    state.store.validate_stream_position(&task.sid, after).await?;
                    if after.is_none() && baseline.is_some() {
                        // A cursor issued without a position (an older reader, or a
                        // point lookup) holds none of this task's events, and they
                        // are all newer than the baseline: skip the earlier turns.
                        let floor = baseline.min(state.store.stream_tail(&task.sid).await?);
                        if floor.is_some() {
                            let (_, replay_through) = state.store.cursor_position(&state.cursor)?;
                            state.cursor = state.store.cursor(&task.sid, &task.tid, floor, replay_through)?;
                        }
                    }
                    state.task = Some(task);
                }
                state
                    .store
                    .follow_next(
                        state.task.as_ref().ok_or_else(|| invalid("follow_task"))?,
                        &mut state.cursor,
                    )
                    .await
            }
            .await;
            if matches!(result, Ok(FollowItem::Gap)) {
                state.store.followers.gap();
            }
            state.done = match &result {
                Ok(FollowItem::Gap) | Err(_) => true,
                Ok(FollowItem::Events { items, .. }) => items
                    .iter()
                    .any(|event| matches!(event.body, OutputBody::Terminal { .. })),
            };
            if state.done {
                state.permit = None;
                state.task = None;
            }
            Some((result, state))
        })
        .flat_map(move |page| match page {
            Ok(FollowItem::Events { items, next, read_at_ms, replay_through }) if items.len() > 1 => {
                // The store owns opaque replay tokens. A consumer can disconnect
                // after *any* event in a bounded read, not just the last one.
                let last = items.len() - 1;
                let cursors = cursors.clone();
                futures::stream::iter(items.into_iter().enumerate().map(move |(i, event)| {
                    let after = if i == last {
                        // Preserve scan progress past unrelated tasks in this page.
                        next.clone()
                    } else {
                        cursors.cursor(&next.sid, &next.tid, Some(event.id), replay_through)?
                    };
                    Ok(FollowItem::Events {
                        items: vec![event],
                        next: after,
                        read_at_ms,
                        replay_through,
                    })
                }))
                .left_stream()
            }
            single => futures::stream::once(std::future::ready(single)).right_stream(),
        })
        .boxed()
    }

    async fn follow_next(
        &self,
        task: &TaskSnapshot,
        cursor: &mut TaskCursor,
    ) -> Result<FollowItem, StoreError> {
        let (position, replay_through) = self.cursor_position(cursor)?;
        let key = self.layout.ev(&cursor.sid)?;
        let mut backoff = crate::blocking_read::EmptyReadBackoff::default();
        loop {
            let started = tokio::time::Instant::now();
            let events = self.followers.observe_page(self.follow_page(&key, position)).await?;
            if events.is_empty() {
                if let Some(delay) = backoff.observe(true, started.elapsed(), self.config.follow_block) {
                    tokio::time::sleep(delay).await;
                }
                continue;
            }
            let read_at_ms = Some(SystemClock.now().0);
            let mut scanned = position;
            let mut bytes = 0usize;
            let mut items = Vec::new();
            for mut event in events {
                let id = event.id;
                if event.tid == cursor.tid {
                    self.resolve_follow_event(task, &mut event).await?;
                    let size = bounded_bytes(&event, DELIVERY_BYTES - 4096)
                        .ok()
                        .map(|encoded| encoded.len());
                    if !items.is_empty()
                        && size.is_none_or(|size| size > (DELIVERY_BYTES - 4096).saturating_sub(bytes))
                    {
                        break;
                    }
                    bytes = bytes.saturating_add(size.unwrap_or(DELIVERY_BYTES));
                    items.push(event);
                }
                scanned = Some(id);
            }
            let next = self.cursor(&cursor.sid, &cursor.tid, scanned, replay_through)?;
            *cursor = next.clone();
            return Ok(FollowItem::Events { items, next, read_at_ms, replay_through });
        }
    }
    async fn resolve_follow_event(
        &self,
        task: &TaskSnapshot,
        event: &mut OutputEvent,
    ) -> Result<(), StoreError> {
        match &mut event.body {
            OutputBody::Artifact { update, .. } => {
                let payload = match update {
                    ArtifactUpdate::Document { content, .. } | ArtifactUpdate::Upsert { content } | ArtifactUpdate::UpsertParts { content } => content,
                    ArtifactUpdate::AppendText { delta } | ArtifactUpdate::AppendParts { delta } => delta,
                };
                let value = self
                    .payload(payload)
                    .await?;
                *payload = Payload::Inline(value);
            }
            OutputBody::Observation { content } => {
                *content = Payload::Inline(self.payload(content).await?);
            }
            OutputBody::Status { .. } => {}
            OutputBody::Terminal { status, result_ref, .. } => {
                self.final_record(task, result_ref, *status).await?;
            }
        }
        Ok(())
    }
}

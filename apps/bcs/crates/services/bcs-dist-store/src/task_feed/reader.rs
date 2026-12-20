use super::*;
use futures::stream::BoxStream;
use publish::{task_status, terminal_status};
use storage::bounded_bytes;

#[derive(Serialize, Deserialize)]
struct Cursor {
    tid: Tid,
    after: Option<EventId>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    replay_through: Option<EventId>,
}

impl StoreTaskFeed {
    pub(super) fn cursor(
        &self,
        sid: &Sid,
        tid: &Tid,
        after: Option<EventId>,
        replay_through: Option<EventId>,
    ) -> Result<TaskCursor, StoreError> {
        Ok(TaskCursor {
            sid: sid.clone(),
            tid: tid.clone(),
            token: ReplayToken {
                backend: BackendId("bcs-task-feed-v1".into()),
                generation: LogGeneration(
                    hex_of(&digest_fields(&[self
                        .layout
                        .namespace_identity()
                        .as_bytes()]))
                    .into(),
                ),
                value: serde_json::to_string(&Cursor {
                    tid: tid.clone(),
                    after,
                    replay_through: replay_through.filter(|end| Some(*end) > after),
                })
                .map_err(|_| invalid("output_cursor"))?,
            },
        })
    }
    pub(super) fn cursor_after(&self, cursor: &TaskCursor) -> Result<Option<EventId>, StoreError> {
        Ok(self.cursor_position(cursor)?.0)
    }
    pub(super) fn cursor_position(&self, cursor: &TaskCursor) -> Result<(Option<EventId>, Option<EventId>), StoreError> {
        let expected = self.cursor(&cursor.sid, &cursor.tid, None, None)?;
        if cursor.token.backend != expected.token.backend
            || cursor.token.generation != expected.token.generation
            || cursor.token.value.len() > 1024
        {
            return Err(invalid("output_cursor"));
        }
        let value: Cursor =
            serde_json::from_str(&cursor.token.value).map_err(|_| invalid("output_cursor"))?;
        if value.tid != cursor.tid {
            return Err(invalid("output_cursor_task"));
        }
        Ok((value.after, value.replay_through))
    }
    pub(super) async fn stream_tail(&self, sid: &Sid) -> Result<Option<EventId>, StoreError> {
        let key = self.layout.ev(sid)?;
        let page = self
            .io(async {
                self.stores
                    .streams
                    .range(
                        &key,
                        Bound::Unbounded,
                        Bound::Unbounded,
                        NonZeroU32::MIN,
                        true,
                    )
                    .await
                    .map_err(|error| crate::error::from_read(&error))
            })
            .await?;
        if !page.entries.is_empty() {
            self.ensure_output_expiry(sid, &key).await?;
        }
        page.entries
            .first()
            .map(|entry| event_id(entry.id))
            .transpose()
    }

    pub(super) async fn validate_stream_position(
        &self,
        sid: &Sid,
        after: Option<EventId>,
    ) -> Result<(), StoreError> {
        if after.is_some() && after > self.stream_tail(sid).await? {
            return Err(invalid("output_cursor_future"));
        }
        Ok(())
    }

    pub(super) async fn has_gap(
        &self,
        task: &TaskSnapshot,
        after: Option<EventId>,
    ) -> Result<bool, StoreError> {
        let retention = self
            .read::<TaskRetention>(&self.layout.task_retention(&task.tid)?)
            .await?;
        if let Some(retention) = retention {
            if retention.value.scope != task.scope || retention.value.sid != task.sid {
                return Err(invalid("output_retention_scope"));
            }
            return Ok(after.is_none_or(|id| id < retention.value.removed_through));
        }
        Ok(false)
    }
    async fn fold(
        &self,
        task: &TaskSnapshot,
        content: &mut TaskContent,
        display: &mut DisplaySnapshot,
        event: OutputEvent,
    ) -> Result<(), StoreError> {
        match event.body {
            OutputBody::Artifact {
                source,
                artifact_id,
                class,
                completion,
                update,
            } => {
                if class == OutputClass::Thinking {
                    return Ok(());
                }
                let update = match update {
                    ArtifactUpdate::Upsert { content } => ArtifactUpdate::Upsert {
                        content: Payload::Inline(
                            self.payload(&content)
                                .await?,
                        ),
                    },
                    ArtifactUpdate::AppendText { delta } => ArtifactUpdate::AppendText {
                        delta: Payload::Inline(
                            self.payload(&delta)
                                .await?,
                        ),
                    },
                    ArtifactUpdate::UpsertParts { content } => ArtifactUpdate::UpsertParts {
                        content: Payload::Inline(
                            self.payload(&content)
                                .await?,
                        ),
                    },
                    ArtifactUpdate::AppendParts { delta } => ArtifactUpdate::AppendParts {
                        delta: Payload::Inline(
                            self.payload(&delta)
                                .await?,
                        ),
                    },
                };
                *display = self
                    .projection
                    .fold_committed(
                        display,
                        &[ArtifactChange {
                            source,
                            artifact_id,
                            class,
                            completion,
                            update,
                        }],
                        &task.output_limits,
                    )
                    .map_err(|_| invalid("output_projection"))?;
            }
            OutputBody::Status {
                status,
                interactions,
            } => {
                if terminal_status(status).is_some() {
                    return Err(invalid("unarchived_terminal_event"));
                }
                content.status = status;
                content.interactions = interactions;
            }
            OutputBody::Terminal { status, result_ref } => {
                content.status = task_status(status);
                content.result_ref = Some(result_ref);
                content.interactions.clear();
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum RestoreMode {
    PointLookup,
    Snapshot,
    AtStreamTail,
}

impl StoreTaskFeed {
    async fn restore_task(
        &self,
        scope: &TaskScope,
        tid: &Tid,
        mode: RestoreMode,
    ) -> Result<Option<RestoredTask>, StoreError> {
        'restore: for _ in 0..3 {
            let Some((stored, baseline)) = self.task_with_baseline(scope, tid).await? else {
                return Ok(None);
            };
            let task = stored.value;
            self.projection
                .validate_limits(&task.output_limits)
                .map_err(|_| invalid("task_limits"))?;
            let mut display = self
                .display(&task.content.snapshot, &task.output_limits)
                .await?;
            let mut content = task.content.clone();
            if mode == RestoreMode::PointLookup && content.status == TaskStatus::Submitted
                && task.source_commit == CommitSeq(0) && task.snapshot_event_id.is_none()
            {
                content.snapshot = Payload::Inline(encode_json(&display)?);
                let view = TaskView { scope: scope.clone(), sid: task.sid.clone(), tid: tid.clone(),
                    content, covered_through: None };
                return Ok(Some(RestoredTask::Live { view, cursor: self.cursor(&task.sid, tid, None, None)? }));
            }
            let stream_key = self.layout.ev(&task.sid)?;
            let final_snapshot = terminal_status(content.status).is_some();
            let stream_tail = if final_snapshot { None } else { self.stream_tail(&task.sid).await? };
            let through = stream_tail.max(task.snapshot_event_id);
            // Before the first covered event, start after the session rows that
            // admission saw: they all belong to earlier turns. Only a stale
            // document can still lack coverage once this task has output, and
            // that output is newer than the baseline. A baseline beyond the
            // tail means the stream was emptied; scan what is left.
            let floor = if task.snapshot_event_id.is_none() { baseline.min(stream_tail) } else { None };
            if !final_snapshot && self.has_gap(&task, task.snapshot_event_id).await? {
                continue;
            }
            let mut covered = task.snapshot_event_id;
            let mut after = task.snapshot_event_id.or(floor);
            let started = Instant::now();
            if let Some(through) = through {
                let mut finished = after.is_some_and(|position| position >= through);
                for _ in 0..self.config.scan_pages {
                    if finished {
                        break;
                    }
                    if started.elapsed() > self.config.scan_duration {
                        return Err(unavailable("restore_budget"));
                    }
                    let events = self
                        .page(&stream_key, after, through)
                        .await?;
                    if events.is_empty() {
                        // Trim can remove another task's rows up to the observed tail
                        // without advancing this task's retention marker.
                        continue 'restore;
                    }
                    for event in events {
                        after = Some(event.id);
                        if event.tid != *tid || !storage::display_event(&event) {
                            continue;
                        }
                        covered = after;
                        self.fold(&task, &mut content, &mut display, event).await?;
                    }
                    finished = after == Some(through);
                }
                if !finished {
                    if self.has_gap(&task, task.snapshot_event_id).await? {
                        continue;
                    }
                    return Err(unavailable("restore_page_budget"));
                }
            }
            // A concurrent logical trim invalidates the old snapshot cut even
            // if native data is still physically present.
            if !final_snapshot && self.has_gap(&task, task.snapshot_event_id).await? {
                continue;
            }
            // Follow must still deliver trailing Thinking for this task. The last
            // scanned session row can be newer than this task's rendered view.
            content.snapshot = Payload::Inline(encode_json(&display)?);
            let view = TaskView {
                scope: scope.clone(),
                sid: task.sid.clone(),
                tid: tid.clone(),
                content,
                covered_through: covered,
            };
            if let Some(status) = terminal_status(view.content.status) {
                let reference = view
                    .content
                    .result_ref
                    .as_ref()
                    .ok_or_else(|| invalid("terminal_result_ref"))?;
                let record = self.final_record(&task, reference, status).await?;
                if self.display(&record.snapshot, &task.output_limits).await? != display {
                    return Err(invalid("terminal_output_incomplete"));
                }
                return Ok(Some(RestoredTask::Final(view)));
            }
            // Follow resumes after the baseline too; a cursor without a position
            // would reread every earlier turn of the session.
            let position = if mode == RestoreMode::AtStreamTail { stream_tail } else { covered.or(floor) };
            return Ok(Some(RestoredTask::Live {
                cursor: self.cursor(&task.sid, tid, position, stream_tail)?,
                view,
            }));
        }
        Err(unavailable("restore_cut_changed"))
    }

    async fn check_resume(
        &self,
        scope: &TaskScope,
        cursor: &TaskCursor,
    ) -> Result<ResumeCheck, StoreError> {
        let after = self.cursor_after(cursor)?;
        let Some(task) = self.task(scope, &cursor.tid).await? else {
            return Ok(ResumeCheck::InvalidScope);
        };
        if task.value.sid != cursor.sid {
            return Ok(ResumeCheck::InvalidScope);
        }
        if self.has_gap(&task.value, after).await? {
            return Ok(ResumeCheck::Gap);
        }
        self.validate_stream_position(&cursor.sid, after).await?;
        Ok(ResumeCheck::Valid)
    }
}

// All reads, reference resolution and cut retries share the same monotonic
// deadline. A page-boundary check alone cannot stop a slow final read.
#[async_trait]
impl TaskReaderPort for StoreTaskFeed {
    fn locally_published_snapshot(
        &self, scope: &TaskScope, tid: &Tid, owner: &SessionOwnership, source_commit: CommitSeq,
    ) -> Option<TaskSnapshot> {
        self.cached_publication(&owner.owner, &owner.sid, tid, |task| {
            task.scope == *scope && task.source_commit == source_commit
        }).map(|row| row.value.snapshot)
    }
    async fn load_snapshot(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<TaskSnapshot>, StoreError> {
        let stored = self.io(self.scoped_stored_task(scope, tid)).await?;
        if let Some(stored) = &stored {
            let task = &stored.value.snapshot;
            bounded_bytes(task, 256 * 1024)?;
            self.projection
                .validate_task_limits(task, &task.output_limits)
                .map_err(|_| invalid("task_snapshot_limits"))?;
            self.remember_submitted(stored);
        }
        Ok(stored.map(|stored| stored.value.snapshot))
    }
    async fn get_view(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<TaskView>, StoreError> {
        let cut = tokio::time::timeout(self.config.scan_duration, self.restore_task(scope, tid, RestoreMode::PointLookup))
            .await.map_err(|_| unavailable("restore_budget"))??;
        Ok(cut.map(RestoredTask::into_view))
    }
    async fn restore(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<RestoredTask>, StoreError> {
        tokio::time::timeout(self.config.scan_duration, self.restore_task(scope, tid, RestoreMode::Snapshot))
            .await
            .map_err(|_| unavailable("restore_budget"))?
    }
    async fn restore_at_stream_tail(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<RestoredTask>, StoreError> {
        tokio::time::timeout(self.config.scan_duration, self.restore_task(scope, tid, RestoreMode::AtStreamTail))
            .await
            .map_err(|_| unavailable("restore_budget"))?
    }
    async fn validate_resume(
        &self,
        scope: &TaskScope,
        cursor: &TaskCursor,
    ) -> Result<ResumeCheck, StoreError> {
        tokio::time::timeout(self.config.scan_duration, self.check_resume(scope, cursor))
            .await
            .map_err(|_| unavailable("resume_budget"))?
    }
    fn follow(
        &self,
        scope: TaskScope,
        after: TaskCursor,
    ) -> BoxStream<'static, Result<FollowItem, StoreError>> {
        self.follow_stream(scope, after)
    }
}

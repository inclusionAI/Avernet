//! Storage-only metadata. The public task snapshot (including its effect digest)
//! stays the same when the first Working receipt is carried to later snapshots.
use super::*;

#[derive(Clone, Serialize, Deserialize)]
pub(super) struct StoredTask {
    #[serde(flatten)]
    pub(super) snapshot: TaskSnapshot,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) first_working_receipt: Option<StoredEffectReceipt>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) terminal_publication: Option<StoredEffectReceipt>,
    /// Newest `ev(sid)` entry observed before admission created this task; see
    /// [`AdmittedTask`]. Absent in records written before the field existed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) output_baseline: Option<EventId>,
}

/// The initial task document written by admission. A session's turns share one
/// `ev(sid)` stream, so a new task records where that stream ended before any
/// Worker could publish for it. The document is created before the Start input
/// is appended to the Inbox, hence every event of this task is strictly newer
/// than `output_baseline` and readers never rescan earlier turns.
#[derive(Serialize)]
pub(crate) struct AdmittedTask<'a> {
    #[serde(flatten)]
    pub(crate) snapshot: &'a TaskSnapshot,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) output_baseline: Option<EventId>,
}

#[derive(Clone, Serialize, Deserialize)]
pub(super) struct StoredEffectReceipt {
    pub(super) effect: EffectId,
    pub(super) completion: Completion,
}

impl StoredTask {
    pub(super) fn completion_for(&self, effect: &EffectId) -> Option<&Completion> {
        self.first_working_receipt
            .as_ref()
            .filter(|receipt| &receipt.effect == effect)
            .map(|receipt| &receipt.completion)
    }
}

impl StoreTaskFeed {
    async fn stored_task(&self, tid: &Tid) -> Result<Option<Versioned<StoredTask>>, StoreError> {
        let stored = self.read::<StoredTask>(&self.layout.task(tid)?).await?;
        if let Some(row) = &stored {
            let task = &row.value.snapshot;
            if task.tid != *tid {
                return Err(invalid("task_scope"));
            }
            if let Some(receipt) = &row.value.first_working_receipt {
                let CompletedOperation::Working { event, tid } = &receipt.completion.operation
                else {
                    return Err(invalid("first_working_receipt"));
                };
                let identity: serde_json::Value =
                    serde_json::from_str(&receipt.completion.identity)
                        .map_err(|_| invalid("first_working_receipt"))?;
                if identity["effect_id"] != encode_json(&receipt.effect)?
                    || identity["effect_digest"] != encode_json(&receipt.completion.digest)?
                    || identity["sequence"] != encode_json(&receipt.effect.commit)?
                    || receipt.completion.schema_version != 1
                    || *tid != task.tid
                    || receipt.effect.sid != task.sid
                    || receipt.effect.commit != event.commit
                    || event.index != NonZeroU32::MIN
                    || Some(*event) > task.snapshot_event_id
                {
                    return Err(invalid("first_working_receipt"));
                }
            }
        }
        Ok(stored)
    }

    pub(super) async fn scoped_stored_task(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<Versioned<StoredTask>>, StoreError> {
        let row = self.stored_task(tid).await?;
        if row
            .as_ref()
            .is_some_and(|r| r.value.snapshot.scope != *scope)
        {
            return Err(invalid("task_scope"));
        }
        Ok(row)
    }

    pub(super) async fn working_completion_for(
        &self,
        tid: &Tid,
        effect: &EffectId,
    ) -> Result<Option<Completion>, StoreError> {
        Ok(self
            .stored_task(tid)
            .await?
            .and_then(|r| r.value.completion_for(effect).cloned()))
    }

    pub(super) fn cached_publication(
        &self, owner: &ShardOwner, sid: &Sid, tid: &Tid, accept: impl FnOnce(&TaskSnapshot) -> bool,
    ) -> Option<Versioned<StoredTask>> {
        let cache = self.published_task.lock().ok()?;
        let (publisher, row) = cache.as_ref()?;
        let task = &row.value.snapshot;
        (publisher == owner && &task.sid == sid && &task.tid == tid && accept(task)).then(|| row.clone())
    }

    /// Append needs only immutable limits and identity. A snapshot update also uses the
    /// version, and can only take this hint on the path that performs a real CAS.
    pub(super) fn prior_published_task(
        &self, source: &EffectSource, tid: &Tid,
    ) -> Option<Versioned<StoredTask>> {
        if !source.require_current_owner { return None; }
        self.cached_publication(&source.commit.owner, &source.commit.sid, tid, |task| {
            task.source_commit < source.commit.sequence
        })
    }

    /// Invalidate before the await: a cancelled future or lost reply cannot leave a
    /// reusable old version. Only the version returned by a successful CAS seeds the hint.
    pub(super) async fn write_task(
        &self, key: &str, expected: Version, task: StoredTask, source: &EffectSource,
    ) -> Result<bool, StoreError> {
        if let Ok(mut cache) = self.published_task.lock() {
            cache.take_if(|(_, row)| row.value.snapshot.tid == task.snapshot.tid && row.version <= expected);
        }
        let Some(version) = self.write_version(&task.snapshot.sid, key, Some(expected), &task, key).await? else {
            return Ok(false);
        };
        if let Ok(mut cache) = self.published_task.lock()
            && !cache.as_ref().is_some_and(|(_, row)| {
                row.value.snapshot.tid == task.snapshot.tid && row.version >= version
            })
        {
            *cache = Some((source.commit.owner.clone(), Versioned { value: task, version }));
        }
        Ok(true)
    }

    /// Keep one previously loaded Submitted snapshot. Missing/evicted guesses
    /// only cost a read; permission to update is decided by the document CAS.
    pub(super) fn remember_submitted(&self, row: &Versioned<StoredTask>) {
        if row.value.snapshot.content.status == TaskStatus::Submitted
            && row.value.snapshot.source_commit == CommitSeq(0)
            && row.value.first_working_receipt.is_none()
        {
            *self
                .submitted_task
                .lock()
                .unwrap_or_else(|e| e.into_inner()) = Some(row.clone());
        }
    }

    pub(super) async fn submitted_or_read(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Versioned<StoredTask>, StoreError> {
        let cached = self
            .submitted_task
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take_if(|row| row.value.snapshot.scope == *scope && row.value.snapshot.tid == *tid);
        if let Some(row) = cached {
            return Ok(row);
        }
        self.scoped_stored_task(scope, tid)
            .await?
            .ok_or_else(|| unavailable("snapshot_task_missing"))
    }
}

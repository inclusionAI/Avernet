//! One effect and one immutable receipt, not a transaction across output keys.
use super::*;
use storage::{MAX_EVENT_BYTES, bounded_bytes};

impl StoreTaskFeed {
    pub(super) async fn first_working(
        &self,
        request: PublishCommittedWorking,
    ) -> Result<IdempotentWrite, StoreError> {
        let PublishCommittedWorking {
            source,
            previous,
            event,
            snapshot,
        } = &request;
        let identity = completion_identity(source)?;
        let mut kind = EffectKind::PublishWorking {
            previous: *previous,
            event: event.clone(),
            snapshot: snapshot.clone(),
        };
        bounded_bytes(&kind, 256 * 1024)?;
        let completion = Completion {
            schema_version: 1,
            identity,
            digest: effect_digest(encode_json(&kind)?),
            operation: CompletedOperation::Working {
                event: event.id,
                tid: event.tid.clone(),
            },
        };
        if source.content_digest != completion.digest {
            return Ok(IdempotentWrite::ContentConflict);
        }
        let classify = |stored: Completion| {
            if stored == completion {
                IdempotentWrite::AlreadyApplied
            } else {
                IdempotentWrite::ContentConflict
            }
        };
        let verified = source.control_revision.is_some();
        if verified && !self.working_commits.as_ref().is_some_and(|sessions| {
            sessions.has_local_output_commit(source, &kind)
        }) {
            self.io(self.verifier.verified_checkpoint(source, &mut kind)).await?;
        }
        let stored = self.submitted_or_read(&snapshot.scope, &snapshot.tid).await?;
        if let Some(receipt) = &stored.value.first_working_receipt {
            return Ok(if receipt.effect == source.effect_id {
                classify(receipt.completion.clone())
            } else {
                IdempotentWrite::ContentConflict
            });
        }
        let baseline = stored.value.output_baseline;
        let current = Versioned { value: stored.value.snapshot, version: stored.version };
        let result = async {
            if !verified {
                self.io(self.verifier.verified_checkpoint(source, &mut kind)).await?;
            }
            if !matches!(&event.body, OutputBody::Status { status: TaskStatus::Working, interactions }
                if interactions == &snapshot.content.interactions)
                || snapshot.content.status != TaskStatus::Working || snapshot.content.result_ref.is_some()
                || event.id.commit != source.commit.sequence || event.id.index != NonZeroU32::MIN
                || previous.is_some_and(|id| id >= event.id)
                || snapshot.source_commit != event.id.commit || snapshot.snapshot_event_id != Some(event.id)
                || event.tid != snapshot.tid || snapshot.sid != source.commit.sid
                || !event.tid.0.starts_with(&format!("{}.", snapshot.sid.0))
            {
                return Err(invalid("first_working_coverage"));
            }
            self.validate_event(event, snapshot).await?;
            let display = self.display(&snapshot.content.snapshot, &snapshot.output_limits).await?;
            self.projection.validate_task_limits(snapshot, &current.value.output_limits)
                .map_err(|_| invalid("snapshot_frozen_limits"))?;
            if current.value != *snapshot && (current.value.source_commit != CommitSeq(0)
                || current.value.snapshot_event_id.is_some() || current.value.content.status != TaskStatus::Submitted
                || current.value.sid != snapshot.sid || current.value.created_at != snapshot.created_at
                || current.value.deadline != snapshot.deadline
                || current.value.output_usage.cumulative_bytes > snapshot.output_usage.cumulative_bytes)
            {
                return Err(invalid("first_working_initial_snapshot"));
            }
            // A status-only first event cannot introduce display artifacts. A
            // content-addressed Ref and an inline encoding may be equivalent.
            if current.value.content.snapshot != snapshot.content.snapshot
                && self.display(&current.value.content.snapshot, &snapshot.output_limits).await? != display
            {
                return Err(invalid("first_working_display_conflict"));
            }
            if current.value == *snapshot {
                return Err(invalid("first_working_receipt_missing"));
            }
            let EffectKind::PublishWorking { event: committed, .. } = &kind else {
                return Err(invalid("first_working_kind"));
            };
            self.stream_working(&request, committed, &completion, current.version, baseline).await?;
            Ok(IdempotentWrite::Applied)
        }.await;
        match result {
            Ok(applied) => Ok(applied),
            Err(error) => {
                // Another worker may have completed the same publication.
                let receipt = self.working_completion_for(&snapshot.tid, &source.effect_id).await;
                match receipt.map_err(|e| after_write(e, &source.commit.commit_id.0))? {
                    Some(stored) => Ok(classify(stored)),
                    None => Err(after_write(error, &source.commit.commit_id.0)),
                }
            }
        }
    }

    async fn stream_working(
        &self,
        request: &PublishCommittedWorking,
        event: &OutputEvent,
        completion: &Completion,
        task_version: Version,
        output_baseline: Option<EventId>,
    ) -> Result<(), StoreError> {
        let PublishCommittedWorking { source, previous, snapshot, .. } = request;
        if !self.stream_predecessor(&snapshot.sid, *previous, event.id).await? {
            return Err(invalid("first_working_predecessor"));
        }
        let bytes = bounded_bytes(event, MAX_EVENT_BYTES)?;
        let session_key = self.layout.ev(&snapshot.sid)?;
        self.append_one(&session_key, event.id, &source.effect_id, bytes).await?;
        let key = self.layout.task(&snapshot.tid)?;
        let stored = StoredTask {
            snapshot: snapshot.clone(),
            terminal_publication: None,
            output_baseline,
            first_working_receipt: Some(StoredEffectReceipt {
                effect: source.effect_id.clone(), completion: completion.clone(),
            }),
        };
        if !self.write_task(&key, task_version, stored, source).await? {
            // The stream entry is durable. The losing version alone cannot
            // tell whether another worker completed the CAS or just advanced it.
            return Err(unknown(&key));
        }
        self.remember_stream_output(&snapshot.sid, event.id, None);
        Ok(())
    }

}

//! One effect and one immutable receipt, not a transaction across output keys.
use super::*;
use storage::{MAX_EVENT_BYTES, bounded_bytes};

impl StoreTaskFeed {
    pub(super) async fn first_working(
        &self,
        request: PublishCommittedWorkingV2,
    ) -> Result<IdempotentWrite, StoreError> {
        let PublishCommittedWorkingV2 {
            source,
            previous,
            event,
            snapshot,
        } = &request;
        let identity = completion_identity(source)?;
        let kind = EffectKind::PublishWorkingV2 {
            previous: *previous,
            event: event.clone(),
            snapshot: snapshot.clone(),
        };
        bounded_bytes(&kind, 256 * 1024)?;
        let completion = Completion {
            schema_version: 1,
            identity,
            digest: digest_json(&encode_json(&kind)?),
            operation: CompletedOperation::WorkingV2 {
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
            self.io(self.verifier.verify(source, &kind)).await?;
        }
        let initial = if self.config.stream_output {
            let stored = self.submitted_or_read(&snapshot.scope, &snapshot.tid).await?;
            if let Some(receipt) = &stored.value.first_working_receipt {
                return Ok(if receipt.effect == source.effect_id {
                    classify(receipt.completion.clone())
                } else {
                    IdempotentWrite::ContentConflict
                });
            }
            Some(Versioned { value: stored.value.snapshot, version: stored.version })
        } else {
            if let Some(stored) = self.completion(&source.effect_id).await? {
                return Ok(classify(stored));
            }
            None
        };
        let result = async {
            if !verified {
                self.io(self.verifier.verify(source, &kind)).await?;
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
            let current = match initial {
                Some(stored) => stored,
                None => self.task(&snapshot.scope, &snapshot.tid).await?
                    .ok_or_else(|| unavailable("snapshot_task_missing"))?,
            };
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
            if self.config.stream_output {
                if current.value == *snapshot {
                    return Err(invalid("first_working_receipt_missing"));
                }
                self.stream_working(&request, &completion, current.version).await?;
                return Ok(IdempotentWrite::Applied);
            }
            self.working_append(source, *previous, event, &completion, current.value == *snapshot).await?;
            if current.value != *snapshot {
                let key = self.layout.task(&snapshot.tid)?;
                if !self.write(&key, Some(current.version), snapshot, &key).await?
                    && !self.task(&snapshot.scope, &snapshot.tid).await?.is_some_and(|v| v.value == *snapshot)
                {
                    return Err(invalid("first_working_snapshot_conflict"));
                }
            }
            self.complete(&source.effect_id, &completion).await?;
            Ok(IdempotentWrite::Applied)
        }.await;
        match result {
            Ok(applied) => Ok(applied),
            Err(error) => {
                // Another replay can complete (and advance the checkpoint) at
                // any boundary. A newer head by itself is never proof.
                let receipt = if self.config.stream_output {
                    self.working_completion_for(&snapshot.tid, &source.effect_id).await
                } else {
                    self.completion(&source.effect_id).await
                };
                match receipt.map_err(|e| after_write(e, &source.commit.commit_id.0))? {
                    Some(stored) => Ok(classify(stored)),
                    None => Err(after_write(error, &source.commit.commit_id.0)),
                }
            }
        }
    }

    async fn stream_working(
        &self,
        request: &PublishCommittedWorkingV2,
        completion: &Completion,
        task_version: Version,
    ) -> Result<(), StoreError> {
        let PublishCommittedWorkingV2 { source, previous, event, snapshot } = request;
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
            first_working_receipt: Some(StoredEffectReceipt {
                effect: source.effect_id.clone(), completion: completion.clone(),
            }),
        };
        if !self.write_task(&key, task_version, stored, source).await? {
            // Both stream entries are durable. The losing version alone cannot
            // tell whether another worker completed the CAS or just advanced it.
            return Err(unknown(&key));
        }
        self.remember_stream_output(&snapshot.sid, event.id, None);
        Ok(())
    }

    async fn working_append(
        &self,
        source: &EffectSource,
        previous: Option<EventId>,
        event: &OutputEvent,
        completion: &Completion,
        snapshot_already_published: bool,
    ) -> Result<(), StoreError> {
        let reservation = AppendReservation {
            identity: completion.identity.clone(),
            digest: completion.digest.clone(),
            effect: source.effect_id.clone(),
            previous,
            first: event.id,
            last: event.id,
            visible_on_completion: false,
        };
        let proof = digest_fields(&[b"first-working-append:v2", completion.identity.as_bytes()]);
        let sid = &source.commit.sid;
        let key = self.layout.output_head(sid)?;
        let streams = [
            self.layout.ev(sid)?,
            self.layout.task_display_ev(&event.tid)?,
        ];
        let bytes = bounded_bytes(event, MAX_EVENT_BYTES)?;
        let (mut version, mut head) = self.head(sid).await?;
        if version.is_none() && previous.is_none() && !snapshot_already_published {
            let mut empty = true;
            for stream in &streams {
                let page = self
                    .io(async {
                        self.stores
                            .streams
                            .range(
                                stream,
                                Bound::Unbounded,
                                Bound::Unbounded,
                                NonZeroU32::MIN,
                                true,
                            )
                            .await
                            .map_err(|e| crate::error::from_read(&e))
                    })
                    .await?;
                if !page.entries.is_empty() {
                    empty = false;
                    break;
                }
            }
            if empty {
                head.pending = Some(reservation.clone());
                version = self.write_version(&key, None, &head, &key).await?;
            }
            if version.is_none() {
                // The successful creator may have appended while we inspected
                // the streams. Never initialize a head over existing entries.
                (version, head) = self.head(sid).await?;
            }
        }
        if previous.is_some() && head.completed_head == previous
            && head.pending.is_none() && !snapshot_already_published
            && let Some(expected) = version
        {
            head.first_working = None;
            head.pending = Some(reservation.clone());
            if let Some(written) = self.write_version(&key, Some(expected), &head, &key).await? {
                version = Some(written);
            } else {
                (version, head) = self.head(sid).await?;
            }
        }
        let appended = |head: &OutputHead| {
            head.completed_head == Some(event.id) && head.first_working.as_ref() == Some(&proof)
        };
        if appended(&head) {
            return Ok(());
        }
        let Some(version) = version else {
            return Err(invalid("output_head_missing"));
        };
        if snapshot_already_published
            || head.pending.as_ref() != Some(&reservation)
            || head.completed_head != previous
        {
            return Err(invalid("first_working_head_conflict"));
        }
        for stream in &streams {
            self.append_one(stream, event.id, &source.effect_id, bytes.clone())
                .await?;
        }
        head.completed_head = Some(event.id);
        head.pending = None;
        head.first_working = Some(proof.clone());
        if self.write(&key, Some(version), &head, &key).await? || appended(&self.head(sid).await?.1)
        {
            Ok(())
        } else {
            Err(invalid("first_working_head_conflict"))
        }
    }
}

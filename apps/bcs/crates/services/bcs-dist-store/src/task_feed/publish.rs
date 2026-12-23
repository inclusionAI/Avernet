use super::*;
use storage::bounded_bytes;

impl StoreTaskFeed {
    pub(super) async fn validate_event(
        &self,
        event: &OutputEvent,
        task: &TaskSnapshot,
    ) -> Result<(), StoreError> {
        match &event.body {
            OutputBody::Artifact {
                source,
                artifact_id,
                update,
                ..
            } => {
                if source.0.is_empty()
                    || artifact_id.0.is_empty()
                    || source.0.len() > 256
                    || artifact_id.0.len() > 256
                {
                    return Err(invalid("artifact_identity"));
                }
                let (payload, text) = match update {
                    ArtifactUpdate::Document { content, .. } | ArtifactUpdate::Upsert { content } | ArtifactUpdate::UpsertParts { content } => (content, false),
                    ArtifactUpdate::AppendText { delta } => (delta, true),
                    ArtifactUpdate::AppendParts { delta } => (delta, false),
                };
                let value = self
                    .payload(payload)
                    .await?;
                if text && !value.is_string() {
                    return Err(invalid("append_text_type"));
                }
                if matches!(update, ArtifactUpdate::UpsertParts { .. } | ArtifactUpdate::AppendParts { .. })
                    && !value.as_array().is_some_and(|parts| parts.iter().all(serde_json::Value::is_object)) {
                    return Err(invalid("parts_require_objects"));
                }
                if let Payload::Inline(_) = payload {
                    bounded_bytes(&value, task.output_limits.inline_threshold_bytes as usize)?;
                }
            }
            OutputBody::Observation { content } => { self.payload(content).await?; }
            OutputBody::Update { status, detail } => {
                if terminal_status(*status).is_some() { return Err(invalid("terminal_requires_archive")); }
                for value in detail.update.iter().chain(&detail.task_metadata) { self.payload(value).await?; }
            }
            OutputBody::Status {
                status,
                interactions,
            } => {
                if terminal_status(*status).is_some() {
                    return Err(invalid("terminal_requires_archive"));
                }
                if interactions.len() > 64 || bounded_bytes(interactions, MAX_INTERACTION_METADATA_BYTES).is_err() {
                    return Err(invalid("interaction_bound"));
                }
            }
            OutputBody::Terminal { status, result_ref, detail } => {
                if self.final_record(task, result_ref, *status).await?.detail != *detail {
                    return Err(invalid("terminal_status_content"));
                }
            }
        }
        Ok(())
    }

    pub(super) async fn final_record(
        &self,
        task: &TaskSnapshot,
        reference: &BlobRef,
        status: TerminalStatus,
    ) -> Result<FinalTaskRecord, StoreError> {
        let record = self
            .io(self.stores.results.get_final(&task.scope, &task.tid))
            .await?
            .ok_or_else(|| unavailable("terminal_archive_missing"))?;
        let bytes = self
            .io(self.stores.blobs.get(reference))
            .await?
            .ok_or_else(|| unavailable("terminal_archive_blob_missing"))?;
        if crate::archive::blob_reference(&reference.key, &bytes).digest != reference.digest {
            return Err(invalid("terminal_archive_digest"));
        }
        let referenced: FinalTaskRecord =
            serde_json::from_slice(&bytes).map_err(|_| invalid("terminal_archive_format"))?;
        if record != referenced
            || record.scope != task.scope
            || record.sid != task.sid
            || record.tid != task.tid
            || record.status != status
        {
            return Err(invalid("terminal_archive_identity"));
        }
        Ok(record)
    }

    pub(super) async fn publish_snapshot(
        &self,
        request: PublishCommittedSnapshot,
    ) -> Result<PublishOutcome, StoreError> {
        let snapshot = &request.snapshot;
        let source = &request.source;
        if snapshot.sid != source.commit.sid || snapshot.source_commit != source.commit.sequence {
            return Err(invalid("snapshot_source"));
        }
        bounded_bytes(snapshot, 256 * 1024)?;
        if snapshot.content.interactions.len() > 64 {
            return Err(invalid("snapshot_interactions"));
        }
        bounded_bytes(&snapshot.content.interactions, 64 * 1024)?;
        let kind = EffectKind::PublishSnapshot {
            snapshot: snapshot.clone(),
        };
        bounded_bytes(&kind, 256 * 1024)?;
        let completion = Completion {
            schema_version: 1,
            identity: completion_identity(source)?,
            digest: digest_json(&encode_json(&kind)?),
            operation: CompletedOperation::Publish {
                tid: snapshot.tid.clone(),
                source_commit: snapshot.source_commit,
            },
        };
        let terminal = terminal_status(snapshot.content.status).is_some();
        let verified = source.require_current_owner;
        if verified {
            self.io(self.verifier.verify(source, &kind)).await?;
        }
        let first_terminal = terminal && self.take_first_output_attempt(source);
        if !first_terminal && terminal
            && let Some(outcome) = self.replay_terminal_publication(source, snapshot, &kind, &completion).await?
        {
            return Ok(outcome);
        }
        if !terminal && let Some(existing) = self.completion(&source.effect_id).await? {
            return Ok(Self::compare_publication(&existing, &completion));
        }
        if source.content_digest != completion.digest {
            return Err(invalid("snapshot_effect_digest"));
        }
        if !verified && let Err(error) = self.io(self.verifier.verify(source, &kind)).await {
            if terminal && let Some(outcome) = self.replay_terminal_publication(source, snapshot, &kind, &completion).await? {
                return Ok(outcome);
            }
            if !terminal && let Some(existing) = self.completion(&source.effect_id).await? {
                return Ok(Self::compare_publication(&existing, &completion));
            }
            return Err(error);
        }
        let key = self.layout.task(&snapshot.tid)?;
        let resolved = self
            .display(&snapshot.content.snapshot, &snapshot.output_limits)
            .await?;
        if let Some(status) = terminal_status(snapshot.content.status) {
            let reference = snapshot
                .content
                .result_ref
                .as_ref()
                .ok_or_else(|| invalid("terminal_result_ref"))?;
            let record = self.final_record(snapshot, reference, status).await?;
            let archived = self
                .display(&record.snapshot, &snapshot.output_limits)
                .await?;
            if record.detail != snapshot.content.detail || archived != resolved || !snapshot.content.interactions.is_empty() {
                return Err(invalid("terminal_snapshot_content"));
            }
        } else if snapshot.content.result_ref.is_some() {
            return Err(invalid("nonterminal_result_ref"));
        }
        let covered = if let Some(status) = terminal_status(snapshot.content.status) {
            self.stream_terminal_covers(snapshot, status).await?
        } else {
            self.stream_covers(&snapshot.sid, snapshot.snapshot_event_id).await?
        };
        if !covered {
            return Err(unavailable("snapshot_append_incomplete"));
        }
        let mut budget = CasBudget::new();
        let mut cached = self.prior_published_task(source, &snapshot.tid)
            .filter(|row| row.value.snapshot.scope == snapshot.scope);
        loop {
            budget.attempt(&key).await?;
            let current = match cached.take() {
                Some(row) => row,
                None => budget.io(&key, self.scoped_stored_task(&snapshot.scope, &snapshot.tid))
                    .await?.ok_or_else(|| unavailable("snapshot_task_missing"))?,
            };
            self.projection
                .validate_task_limits(snapshot, &current.value.snapshot.output_limits)
                .map_err(|_| invalid("snapshot_frozen_limits"))?;
            if snapshot.sid != current.value.snapshot.sid || snapshot.created_at != current.value.snapshot.created_at
            {
                return Err(invalid("snapshot_frozen_identity"));
            }
            if current.value.snapshot.source_commit > snapshot.source_commit {
                // Supersession is sufficient for a diagnostic snapshot, never
                // for terminal publication: cleanup requires this exact proof.
                if terminal_status(snapshot.content.status).is_some() {
                    return Ok(PublishOutcome::ContentConflict);
                }
                self.complete(&source.effect_id, &completion).await?;
                return Ok(PublishOutcome::Superseded {
                    source_commit: current.value.snapshot.source_commit,
                });
            }
            if current.value.snapshot.source_commit == snapshot.source_commit {
                if current.value.snapshot != *snapshot {
                    return Ok(PublishOutcome::ContentConflict);
                }
                if terminal {
                    let marker = terminal::TerminalMarker::publication(&current.value)
                        .ok_or_else(|| invalid("terminal_publication_missing"))?;
                    self.verify_marker(&marker).await?;
                    return Ok(if marker.effect == source.effect_id && marker.completion == completion {
                        PublishOutcome::AlreadyApplied
                    } else {
                        PublishOutcome::ContentConflict
                    });
                }
                self.complete(&source.effect_id, &completion).await?;
                return Ok(PublishOutcome::AlreadyApplied);
            }
            if snapshot.snapshot_event_id < current.value.snapshot.snapshot_event_id
                || snapshot.output_usage.cumulative_bytes
                    < current.value.snapshot.output_usage.cumulative_bytes
                || terminal_status(current.value.snapshot.content.status).is_some()
            {
                return Err(invalid("snapshot_regression"));
            }
            let updated = StoredTask {
                snapshot: snapshot.clone(),
                first_working_receipt: current.value.first_working_receipt,
                output_baseline: current.value.output_baseline,
                terminal_publication: terminal.then(|| StoredEffectReceipt {
                    effect: source.effect_id.clone(), completion: completion.clone(),
                }),
            };
            if budget
                .io(
                    &key,
                    self.write_task(&key, current.version, updated, source),
                )
                .await?
            {
                if !terminal {
                    self.complete(&source.effect_id, &completion).await?;
                }
                return Ok(PublishOutcome::Published);
            }
        }
    }

    async fn replay_terminal_publication(
        &self,
        source: &EffectSource,
        snapshot: &TaskSnapshot,
        kind: &EffectKind,
        completion: &Completion,
    ) -> Result<Option<PublishOutcome>, StoreError> {
        if let Some(task) = self.scoped_stored_task(&snapshot.scope, &snapshot.tid).await?
            && let Some(marker) = terminal::TerminalMarker::publication(&task.value)
        {
            self.verify_marker(&marker).await?;
            return Ok(Some(if marker.effect == source.effect_id && marker.kind == *kind
                && marker.completion == *completion
            {
                PublishOutcome::AlreadyApplied
            } else {
                PublishOutcome::ContentConflict
            }));
        }
        Ok(None)
    }

    fn compare_publication(existing: &Completion, requested: &Completion) -> PublishOutcome {
        if existing == requested { PublishOutcome::AlreadyApplied } else { PublishOutcome::ContentConflict }
    }

}

pub(super) fn terminal_status(status: TaskStatus) -> Option<TerminalStatus> {
    match status {
        TaskStatus::Completed => Some(TerminalStatus::Completed),
        TaskStatus::Failed => Some(TerminalStatus::Failed),
        TaskStatus::Canceled => Some(TerminalStatus::Canceled),
        TaskStatus::Rejected => Some(TerminalStatus::Rejected),
        _ => None,
    }
}
pub(super) fn task_status(status: TerminalStatus) -> TaskStatus {
    match status {
        TerminalStatus::Completed => TaskStatus::Completed,
        TerminalStatus::Failed => TaskStatus::Failed,
        TerminalStatus::Canceled => TaskStatus::Canceled,
        TerminalStatus::Rejected => TaskStatus::Rejected,
    }
}

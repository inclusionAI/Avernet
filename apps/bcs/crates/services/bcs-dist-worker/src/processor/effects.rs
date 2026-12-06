use super::encoding::encoded_size;
use bcs_dist_encoding::digest_json;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{
    common::*, dispatch::*, result::*, session::*, task_feed::*,
};
use std::{collections::BTreeMap, sync::Arc, time::Duration};

pub(super) struct EffectPorts {
    pub output: Arc<dyn TaskPublisherPort>,
    pub results: Arc<dyn ResultStorePort>,
    pub dispatch: Arc<dyn DispatchControlPort>,
}
#[derive(Clone)]
pub(super) struct CompletedEffects {
    pub commit_id: CommitId,
    pub sequence: CommitSeq,
    pub digest: Digest,
    pub saved: BTreeMap<Tid, BlobRef>,
}

impl CompletedEffects {
    pub(super) fn matches(&self, batch: &CommittedBatch) -> bool {
        self.commit_id == batch.commit_id && self.sequence == batch.source_commit
            && self.digest == batch.content_digest
    }
}

pub(super) struct ReplayProgress {
    pub(super) next: usize,
    completion: CompletedEffects,
}

#[derive(Debug)]
pub(super) enum EffectFailure {
    Store(StoreError),
    Blocked(&'static str),
    Stopped,
}
impl From<StoreError> for EffectFailure {
    fn from(error: StoreError) -> Self {
        Self::Store(error)
    }
}

/// Reject malformed persisted batches before issuing even their first effect.
/// The repository still verifies durable source authority on each operation.
pub(super) fn validate_batch(
    batch: &CommittedBatch,
    receipt: &CommitReceipt,
) -> Result<(), EffectFailure> {
    if batch.commit_id != receipt.commit_id
        || batch.content_digest != receipt.content_digest
        || batch.source_commit != receipt.sequence
        || batch.effects.len() > 128
        || encoded_size(batch, 256 * 1024).is_none()
    {
        return Err(EffectFailure::Blocked("outbox_commit_identity"));
    }
    let mut published = false;
    let mut appended = false;
    for (index, effect) in batch.effects.iter().enumerate() {
        if effect.id.sid != receipt.sid
            || effect.id.commit != receipt.sequence
            || effect.id.index.get() as usize != index + 1
            || digest_json(
                &serde_json::to_value(&effect.kind)
                    .map_err(|_| EffectFailure::Blocked("outbox_encoding"))?,
            ) != effect.content_digest
        {
            return Err(EffectFailure::Blocked("outbox_effect_identity"));
        }
        match &effect.kind {
            EffectKind::PublishWorking { .. } if appended || published => {
                return Err(EffectFailure::Blocked("outbox_output_order"));
            }
            EffectKind::PublishWorking { .. } | EffectKind::PublishSnapshot { .. } => published = true,
            EffectKind::AppendEvents { .. } if published => {
                return Err(EffectFailure::Blocked("outbox_output_order"));
            }
            EffectKind::AppendEvents { .. } => appended = true,
            _ => {}
        }
    }
    Ok(())
}

pub(super) fn committed_dispatch_prefix(batch: &CommittedBatch) -> usize {
    batch.effects.iter()
        .take_while(|effect| matches!(effect.kind, EffectKind::CreateDispatch { .. }))
        .count()
}

impl EffectPorts {
    pub(super) fn can_verify_control(&self, effect: &Effect) -> bool {
        match effect.kind {
            EffectKind::AppendEvents { .. } | EffectKind::PublishSnapshot { .. }
            | EffectKind::PublishWorking { .. } => self.output.verifies_live_control(),
            EffectKind::CreateDispatch { .. } | EffectKind::RequestCancel { .. }
            | EffectKind::PushInput { .. } => self.dispatch.verifies_live_control(),
            EffectKind::SaveResult { .. } => self.results.verifies_live_control(),
        }
    }

    /// One effect per visit bounds slow-session occupancy. This local cursor is
    /// only an optimization; takeover replays the durable batch with original IDs.
    pub(super) async fn replay(
        &self,
        batch: &CommittedBatch,
        receipt: &CommitReceipt,
        timeout: Duration,
        progress: &mut Option<ReplayProgress>,
        dispatch_specs: &mut BTreeMap<Did, DispatchSpec>,
        last_publication: &mut Option<(Tid, CommitSeq)>,
        control_revision: Option<u64>,
        delta_tid: Option<&Tid>,
        may_continue: impl Fn() -> bool,
    ) -> Result<Option<CompletedEffects>, EffectFailure> {
        validate_batch(batch, receipt)?;
        let progress = progress.get_or_insert_with(|| ReplayProgress {
            next: 0,
            completion: CompletedEffects {
                commit_id: receipt.commit_id.clone(),
                sequence: receipt.sequence,
                digest: receipt.content_digest.clone(),
                saved: BTreeMap::new(),
            },
        });
        if progress.completion.commit_id != receipt.commit_id
            || progress.completion.digest != receipt.content_digest
        {
            return Err(EffectFailure::Blocked("effect_progress_identity"));
        }
        if let Some(effect) = batch.effects.get(progress.next) {
            if !may_continue() {
                return Err(EffectFailure::Stopped);
            }
            let source = EffectSource {
                // The initial dispatches need no preceding effect to run.
                // A creation later in the batch can depend on a cancel or input.
                control_revision: if progress.next < committed_dispatch_prefix(batch) {
                    None
                } else {
                    control_revision
                },
                commit: receipt.clone(),
                effect_id: effect.id.clone(),
                content_digest: effect.content_digest.clone(),
            };
            let operation_id = format!(
                "effect:{}:{}:{}",
                effect.id.sid.0, effect.id.commit.0, effect.id.index
            );
            let deadline = tokio::time::Instant::now() + timeout;
            let archive = tokio::time::timeout_at(deadline, self.apply(source, &effect.kind, last_publication, delta_tid))
                .await
                .map_err(|_| EffectFailure::Store(StoreError::OutcomeUnknown { operation_id }))??;
            if let Some((tid, reference)) = archive {
                progress.completion.saved.insert(tid, reference);
            }
            progress.next += 1;
            if let EffectKind::CreateDispatch { spec } = &effect.kind {
                dispatch_specs.insert(spec.did.clone(), spec.clone());
                // Durable creation is already confirmed. Dropping this bounded
                // hint cannot revoke success; independent supervision retries it.
                // Use the remaining operation budget: a fixed 50ms cap can
                // cancel native storage before even its first read completes.
                match tokio::time::timeout_at(
                    deadline,
                    self.dispatch.notify_after_create(&spec.pool, &spec.did),
                )
                .await
                {
                    Ok(Ok(())) => {}
                    Ok(Err(error)) => tracing::warn!(did = %spec.did.0, pool = %spec.pool.0, ?error,
                        "Worker dispatch notification did not complete"),
                    Err(_) => tracing::warn!(did = %spec.did.0, pool = %spec.pool.0,
                        code = "effect_deadline", "Worker dispatch notification did not complete"),
                }
            }
        }
        Ok((progress.next == batch.effects.len()).then(|| progress.completion.clone()))
    }

    async fn apply(
        &self,
        source: EffectSource,
        kind: &EffectKind,
        last_publication: &mut Option<(Tid, CommitSeq)>,
        delta_tid: Option<&Tid>,
    ) -> Result<Option<(Tid, BlobRef)>, EffectFailure> {
        match kind {
            EffectKind::PublishWorking { previous, event, snapshot } => {
                // Only a fresh live publication proves the version written on this path.
                // Recovery, duplicate receipts and superseded snapshots use current storage.
                *last_publication = None;
                let live = source.control_revision.is_some();
                let outcome = self.output.publish_working(PublishCommittedWorking {
                    source, previous: *previous, event: event.clone(), snapshot: snapshot.clone(),
                }).await?;
                if outcome == IdempotentWrite::ContentConflict {
                    return Err(EffectFailure::Blocked("output_publication_conflict"));
                }
                if live && outcome == IdempotentWrite::Applied {
                    *last_publication = Some((snapshot.tid.clone(), snapshot.source_commit));
                }
            }
            EffectKind::AppendEvents { previous, events } => {
                let request = AppendCommittedEvents {
                    source: source.clone(), previous: *previous, events: events.clone(),
                };
                let outcome = if matches!(events.as_slice(), [event] if Some(&event.tid) == delta_tid) {
                    self.output.append_delta(request).await?
                } else {
                    self.output.append(request).await?
                };
                match outcome {
                    AppendOutcome::Appended | AppendOutcome::AlreadyApplied => {}
                    AppendOutcome::Compacted(proof)
                        if proof.sid == source.commit.sid
                            && proof.covered_commit >= source.commit.sequence => {}
                    _ => return Err(EffectFailure::Blocked("output_append_conflict")),
                }
            }
            EffectKind::PublishSnapshot { snapshot } => {
                *last_publication = None;
                let live = source.control_revision.is_some();
                let outcome = self.output.publish(PublishCommittedSnapshot {
                    source,
                    snapshot: snapshot.clone(),
                }).await?;
                if live && outcome == PublishOutcome::Published {
                    *last_publication = Some((snapshot.tid.clone(), snapshot.source_commit));
                }
                if matches!(outcome, PublishOutcome::ContentConflict)
                    || (snapshot.content.result_ref.is_some() && matches!(outcome, PublishOutcome::Superseded { .. }))
                {
                    return Err(EffectFailure::Blocked("output_publication_conflict"));
                }
            }
            EffectKind::CreateDispatch { spec } => {
                let outcome = self
                    .dispatch
                    .create(CreateCommittedDispatch {
                        source,
                        spec: spec.clone(),
                    })
                    .await
                    .inspect_err(|error| {
                        tracing::warn!(did = %spec.did.0, tid = %spec.tid.0, pool = %spec.pool.0,
                            ?error, "Worker dispatch creation failed");
                    })?;
                if outcome == IdempotentWrite::ContentConflict {
                    tracing::warn!(did = %spec.did.0, tid = %spec.tid.0, pool = %spec.pool.0,
                        "Worker dispatch creation conflict");
                    return Err(EffectFailure::Blocked("dispatch_creation_conflict"));
                }
                tracing::info!(did = %spec.did.0, tid = %spec.tid.0, sid = %spec.sid.0,
                    pool = %spec.pool.0, attempt = spec.attempt, ?outcome, "Worker dispatch creation confirmed");
                // Creation includes durable discovery. Notification is a hint;
                // the independent Supervisor repairs its absence.
                // Keep hint I/O out of this mandatory persistence completion.
            }
            EffectKind::RequestCancel { did, intent } => {
                control(
                    self.dispatch
                        .request_cancel(CommittedCancelIntent {
                            source,
                            did: did.clone(),
                            intent: intent.clone(),
                        })
                        .await?,
                )?;
            }
            EffectKind::PushInput { did, input } => {
                control(
                    self.dispatch
                        .push_input(CommittedDispatchInput {
                            source,
                            did: did.clone(),
                            input: input.clone(),
                        })
                        .await?,
                )?;
            }
            EffectKind::SaveResult { record } => {
                let reference = match self.results.save_final(source, record.clone()).await? {
                    SavedResult::Saved(reference) | SavedResult::AlreadySaved(reference) => {
                        reference
                    }
                    SavedResult::ContentConflict => {
                        return Err(EffectFailure::Blocked("archive_content_conflict"));
                    }
                };
                return Ok(Some((record.tid.clone(), reference)));
            }
        }
        Ok(None)
    }
}
fn control(outcome: ControlOutcome) -> Result<(), EffectFailure> {
    match outcome {
        ControlOutcome::ContentConflict => Err(EffectFailure::Blocked("dispatch_control_conflict")),
        _ => Ok(()),
    }
}

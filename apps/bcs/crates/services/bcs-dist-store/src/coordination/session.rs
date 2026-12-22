use super::*;
use bcs_service_api::port::repo::distributed::control::ControlSnapshot;
use async_trait::async_trait;

// Dropping an acquire future during the provider write is also an unknown
// result. Preserve its reservation without changing the public port contract.
pub(super) struct AcquisitionWriteGuard<'a> {
    pub(super) store: &'a CoordinationStore,
    pub(super) sid: &'a Sid,
    pub(super) holder: &'a ShardOwner,
    pub(super) definite: bool,
}
impl Drop for AcquisitionWriteGuard<'_> {
    fn drop(&mut self) {
        if !self.definite
            && let Ok(mut cache) = self.store.cache.lock()
            && let Some(entry) = cache.get_mut(&self.sid.0)
            && entry.holder == *self.holder
        {
            entry.uncertain_acquisition = true;
        }
    }
}
// The CAS authorizing an outbox also fixes its predecessor. Competing owners
// cannot authorize different successors to the same stream position.
fn validate_output_sequence(before: &Checkpoint, after: &Checkpoint) -> Result<(), StoreError> {
    let mut tip = before.last_event_id;
    let batch = after.outbox.as_ref().ok_or_else(|| invalid("commit_batch"))?;
    for effect in &batch.effects {
        let (previous, events) = match &effect.kind {
            EffectKind::AppendEvents { previous, events } => (previous, events.as_slice()),
            EffectKind::PublishWorking { previous, event, .. } => (previous, std::slice::from_ref(event)),
            _ => continue,
        };
        if *previous != tip || events.is_empty() {
            return Err(invalid("commit_output_predecessor"));
        }
        for event in events {
            if event.id.commit != after.commit_seq || tip.is_some_and(|id| id >= event.id) {
                return Err(invalid("commit_output_sequence"));
            }
            tip = Some(event.id);
        }
    }
    if tip != after.last_event_id {
        return Err(invalid("commit_output_position"));
    }
    Ok(())
}

fn owner_valid(owner: &SessionOwnership) -> Result<(), StoreError> {
    if KeyLayout::shard_of(&owner.sid)? != owner.shard {
        return Err(invalid("session_shard"));
    }
    Ok(())
}
fn receipt(sid: &Sid, envelope: &CheckpointEnvelope) -> Option<CommitReceipt> {
    envelope
        .checkpoint
        .outbox
        .as_ref()
        .map(|batch| CommitReceipt {
            sid: sid.clone(),
            owner: envelope.owner.clone(),
            commit_id: batch.commit_id.clone(),
            content_digest: batch.content_digest.clone(),
            sequence: batch.source_commit,
            consumed: envelope.checkpoint.consumed.clone(),
            proof: format!(
                "document:{}:{}:{}",
                sid.0, batch.source_commit.0, batch.commit_id.0
            ),
        })
}
fn acquired(sid: &Sid, claim: &ShardClaim, envelope: StoredCheckpoint) -> AcquiredSession {
    AcquiredSession {
        ownership: SessionOwnership {
            sid: sid.clone(),
            shard: claim.shard,
            owner: claim.owner.clone(),
        },
        last_commit: receipt(sid, &envelope),
        envelope: envelope.envelope,
    }
}
#[async_trait]
impl SessionStorePort for CoordinationStore {
    fn checkpoint_capacity(&self) -> Option<SessionCheckpointCapacity> {
        Some(self.config.checkpoint_capacity)
    }

    fn local_session_capacity(&self) -> Option<usize> {
        Some(self.config.max_cached_sessions)
    }

    async fn release_local(&self, owner: &SessionOwnership) -> Result<(), StoreError> {
        owner_valid(owner)?;
        let mut cache = self
            .cache
            .lock()
            .map_err(|_| not_applied("cache_poisoned"))?;
        if cache
            .get(&owner.sid.0)
            .is_some_and(|entry| entry.holder == owner.owner)
        {
            cache.remove(&owner.sid.0);
        }
        Ok(())
    }
    async fn get_spec(&self, sid: &Sid) -> Result<Option<SessionSpec>, StoreError> {
        let Some(record) = self.read::<SessionSpec>(&self.layout.spec(sid)?).await? else {
            return Ok(None);
        };
        if record.value.sid != *sid { return Err(invalid("session_spec_identity")); }
        if crate::expiry::expired(self.documents.as_ref(), record.value.expires_at_ms)? { return Ok(None); }
        self.deadlines.remember(&record.value);
        Ok(Some(record.value))
    }
    async fn acquire(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        initial: Checkpoint,
    ) -> Result<AcquireOutcome, StoreError> {
        let result = self.acquire_inner(sid, claim, initial).await;
        // Definite non-acquisitions release observation slots. Unknown writes
        // and confirmed existence survive errors, especially a missing known
        // checkpoint: forgetting it would make a retry initialize lost state.
        let uncertain = {
            let mut cache = self
                .cache
                .lock()
                .map_err(|_| not_applied("cache_poisoned"))?;
            if let Some(entry) = cache.get_mut(&sid.0) {
                if entry.holder == claim.owner && matches!(&result, Ok(AcquireOutcome::Acquired(_)))
                {
                    entry.uncertain_acquisition = false;
                }
                entry.uncertain_acquisition
            } else {
                false
            }
        };
        let release = match &result {
            Ok(AcquireOutcome::Acquired(_)) | Err(StoreError::OutcomeUnknown { .. }) => false,
            Ok(AcquireOutcome::Fenced) => true,
            Ok(AcquireOutcome::Deferred { .. }) => !uncertain,
            Err(_) => !uncertain && !self.known_checkpoint(sid)?,
        };
        if release {
            self.release_local(&SessionOwnership {
                sid: sid.clone(),
                shard: claim.shard,
                owner: claim.owner.clone(),
            })
            .await?;
        }
        result
    }
    async fn handoff_session(
        &self,
        source: &SessionOwnership,
        target: &ShardClaim,
        id: &RequestId,
    ) -> Result<SessionTransferOutcome, StoreError> {
        owner_valid(source)?;
        if source.shard != target.shard || target.owner.epoch <= source.owner.epoch {
            return Err(invalid("session_handoff_input"));
        }
        let key = self.layout.ckpt(&source.sid)?;
        for _ in 0..RETRIES {
            let Some(record) = self.current(target.shard).await? else {
                return Ok(SessionTransferOutcome::Fenced);
            };
            if record.claim != *target
                || !self.confirmed_alive(&target.owner.instance, &id.0).await?
            {
                return Ok(SessionTransferOutcome::Fenced);
            }
            let Some(old) = self.checkpoint(&source.sid).await? else {
                return Err(not_applied("handoff_checkpoint_missing"));
            };
            if old.value.owner == target.owner {
                return Ok(SessionTransferOutcome::AlreadyTransferred);
            }
            if old.value.owner != source.owner {
                return Ok(SessionTransferOutcome::Fenced);
            }
            if !record.handoff.as_ref().is_some_and(|h| {
                h.request_id == *id
                    && h.from.owner == source.owner
                    && h.from.shard == source.shard
                    && !h.source_done
            }) {
                return Ok(SessionTransferOutcome::Fenced);
            }
            let mut value = old.value;
            value.owner = target.owner.clone();
            if let Some(version) = self.write(&key, Some(old.version), &value, &id.0).await? {
                self.remember(&source.sid, Versioned { version, value })?;
                if !self.valid_claim(target).await.map_err(|_| unknown(&id.0))? {
                    return Ok(SessionTransferOutcome::Fenced);
                }
                let confirmed = self
                    .checkpoint(&source.sid)
                    .await
                    .map_err(|_| unknown(&id.0))?
                    .ok_or_else(|| unknown(&id.0))?;
                return Ok(if confirmed.value.owner == target.owner {
                    SessionTransferOutcome::Transferred
                } else {
                    SessionTransferOutcome::Fenced
                });
            }
        }
        Err(not_applied("session_handoff_contention"))
    }
    async fn load(&self, sid: &Sid) -> Result<Option<CheckpointEnvelope>, StoreError> {
        Ok(self.checkpoint(sid).await?.map(|x| x.value.envelope))
    }
    async fn load_for_recovery(&self, sid: &Sid) -> Result<Option<RecoveryRead>, StoreError> {
        Ok(self.checkpoint(sid).await?.map(|row| RecoveryRead { envelope: row.value.envelope, control_mode: Some(row.value.control.mode) }))
    }
    async fn commit(&self, mut request: CommitRequest) -> Result<CommitOutcome, StoreError> {
        owner_valid(&request.owner)?;
        if request.expected_commit_seq.0.checked_add(1) != Some(request.candidate.commit_seq.0)
            || request.candidate.format_version != Checkpoint::FORMAT_VERSION
        {
            return Err(invalid("commit_sequence_or_format"));
        }
        if !request.candidate.outbox.as_ref().is_some_and(|b| {
            b.commit_id == request.commit_id
                && b.content_digest == request.content_digest
                && b.source_commit == request.candidate.commit_seq
        }) {
            return Err(invalid("commit_batch"));
        }
        if request
            .candidate
            .consumed
            .as_ref()
            .is_some_and(|p| p.sid != request.owner.sid)
        {
            return Err(invalid("commit_position"));
        }
        let sid = &request.owner.sid;
        let key = self.layout.ckpt(sid)?;
        let cached = self.cached(sid)?;
        let mut from_cache = cached.is_some();
        let mut old = match cached {
            Some(v) => Some(v),
            None => self.checkpoint(sid).await?,
        };
        // A cached receipt cannot authorize an idempotent success after an
        // external seal. Only a new business sequence uses the one-write path.
        if old
            .as_ref()
            .is_some_and(|v| v.value.checkpoint.commit_seq >= request.candidate.commit_seq)
        {
            old = self.checkpoint(sid).await?;
            from_cache = false;
        }
        for _ in 0..RETRIES {
            let Some(current) = old else {
                return Err(not_applied("commit_checkpoint_missing"));
            };
            if current.value.owner != request.owner.owner {
                return Ok(CommitOutcome::Fenced);
            }
            if let Some(previous) = receipt(sid, &current.value)
                && previous.commit_id == request.commit_id
            {
                let stored = &current.value.checkpoint;
                for (task, original) in request.candidate.tasks.iter_mut().zip(&stored.tasks) {
                    task.trace_id.clone_from(&original.trace_id);
                }
                if let (Some(batch), Some(saved)) = (&mut request.candidate.outbox, &stored.outbox) {
                    for (effect, original) in batch.effects.iter_mut().zip(&saved.effects) {
                        crate::evidence::restore_hops(&mut effect.kind, &original.kind);
                    }
                }
                return Ok(
                    if previous.content_digest == request.content_digest
                        && current.value.checkpoint == request.candidate
                    {
                        CommitOutcome::AlreadyCommitted(previous)
                    } else {
                        CommitOutcome::ContentConflict
                    },
                );
            }
            if current.value.checkpoint.commit_seq != request.expected_commit_seq {
                return Ok(CommitOutcome::CommitSeqConflict);
            }
            let allowed = match (&current.value.control.mode, &request.purpose) {
                (
                    bcs_service_api::port::repo::distributed::control::ControlMode::Normal,
                    CommitPurpose::Ordinary { control_revision },
                ) => current.value.control.revision == *control_revision,
                (
                    bcs_service_api::port::repo::distributed::control::ControlMode::Quarantined {
                        isolation,
                    },
                    CommitPurpose::Isolation { operation_id },
                ) => isolation.operation_id == *operation_id,
                _ => false,
            };
            if !allowed {
                // A control facade may use another provider instance. Cached
                // disagreement is not authoritative proof that this guard lost.
                if from_cache {
                    old = self.checkpoint(sid).await?;
                    from_cache = false;
                    continue;
                }
                return Err(not_applied("session_control_paused"));
            }
            validate_output_sequence(&current.value.checkpoint, &request.candidate)?;
            preserve_frozen_results(&current.value.checkpoint, &request.candidate)?;
            let progress = business_progress(&current.value.checkpoint, &request.candidate);
            let mut value = current.value;
            value.checkpoint = request.candidate.clone();
            if progress {
                value.recovery_attempts.clear();
                value.recovery.takeover_streak = 0;
                value.recovery.last_attempt = None;
                value.control.last_business_progress = request.candidate.commit_seq;
            }
            value.recovery.last_active_at = now();
            if let Some(version) = self
                .write(&key, Some(current.version), &value, &request.commit_id.0)
                .await?
            {
                let proof = receipt(sid, &value).ok_or_else(|| invalid("commit_receipt"))?;
                let ordinary = matches!(request.purpose, CommitPurpose::Ordinary { .. });
                self.remember_checkpoint(sid, Versioned { value, version }, ordinary)?;
                return Ok(CommitOutcome::Committed(proof));
            }
            old = self.checkpoint(sid).await?;
            from_cache = false;
        }
        Err(not_applied("commit_contention"))
    }
    fn committed_control(&self, proof: &CommitReceipt) -> Option<ControlSnapshot> {
        let stored = self.cached(&proof.sid).ok()??.value;
        if receipt(&proof.sid, &stored).as_ref() != Some(proof) { return None; }
        Some(ControlSnapshot {
            owner: SessionOwnership { sid: proof.sid.clone(), shard: KeyLayout::shard_of(&proof.sid).ok()?, owner: stored.owner.clone() },
            head: stored.checkpoint.commit_seq,
            checkpoint_digest: crate::identity::digest_json(&serde_json::to_value(&stored.checkpoint).ok()?),
            control: stored.control,
        })
    }
    async fn resolve_commit(
        &self,
        owner: &SessionOwnership,
        id: &CommitId,
        digest: &Digest,
    ) -> Result<CommitResolution, StoreError> {
        owner_valid(owner)?;
        let Some(current) = self.checkpoint(&owner.sid).await? else {
            return Ok(CommitResolution::OutcomeUnknown);
        };
        if current.value.owner != owner.owner {
            return Ok(CommitResolution::Fenced);
        }
        if let Some(receipt) = receipt(&owner.sid, &current.value)
            && receipt.commit_id == *id
        {
            return Ok(if receipt.content_digest == *digest {
                CommitResolution::Committed(receipt)
            } else {
                CommitResolution::ContentConflict
            });
        }
        // An earlier timed-out write may still arrive. A read alone cannot cancel it.
        Ok(CommitResolution::OutcomeUnknown)
    }
    async fn record_recovery_attempt(
        &self,
        owner: &SessionOwnership,
        expected: CommitSeq,
        attempt: RequestId,
    ) -> Result<RecoveryUpdate, StoreError> {
        owner_valid(owner)?;
        if attempt.0.is_empty() || capacity::encoded_bytes(&attempt)? > capacity::MAX_RECOVERY_ID_BYTES {
            return Err(invalid("recovery_attempt_identity"));
        }
        let key = self.layout.ckpt(&owner.sid)?;
        for _ in 0..RETRIES {
            let Some(old) = self.checkpoint(&owner.sid).await? else {
                return Err(not_applied("recovery_checkpoint_missing"));
            };
            let mut value = old.value;
            if value.owner != owner.owner {
                return Ok(RecoveryUpdate::Fenced);
            }
            if value.checkpoint.commit_seq != expected {
                return Ok(RecoveryUpdate::Conflict);
            }
            if value.recovery_attempts.contains(&attempt) {
                return Ok(RecoveryUpdate::Recorded {
                    metadata: value.recovery.clone(),
                });
            }
            if value.recovery_attempts.len() >= 64 {
                return Err(not_applied("recovery_attempt_limit"));
            }
            value.recovery_attempts.push(attempt.clone());
            if capacity::encoded_bytes(&value.recovery_attempts)? > capacity::MAX_RECOVERY_ATTEMPTS_BYTES {
                return Err(not_applied("recovery_attempt_byte_budget"));
            }
            value.recovery.takeover_streak = value
                .recovery
                .takeover_streak
                .checked_add(1)
                .ok_or_else(|| invalid("recovery_exhausted"))?;
            value.recovery.last_attempt = Some(attempt.clone());
            if let Some(version) = self
                .write(&key, Some(old.version), &value, &attempt.0)
                .await?
            {
                let metadata = value.recovery.clone();
                self.remember(&owner.sid, Versioned { value, version })?;
                return Ok(RecoveryUpdate::Recorded { metadata });
            }
        }
        Err(not_applied("recovery_contention"))
    }
}

impl CoordinationStore {
    pub(crate) fn shares_document_backend(&self, layout: &KeyLayout, documents: &dyn DocumentStorePlugin) -> bool {
        self.partitions.is_none() && self.layout == *layout
            && std::ptr::addr_eq(Arc::as_ptr(&self.documents), documents)
    }

    pub(crate) fn has_commit_receipt(&self, expected: &CommitReceipt) -> bool {
        let Ok(cache) = self.cache.lock() else { return false };
        cache.get(&expected.sid.0)
            .and_then(|entry| entry.checkpoint.as_ref())
            .and_then(|cached| receipt(&expected.sid, &cached.value))
            .as_ref() == Some(expected)
    }

    /// The initial Working status and a freshly committed text Delta may use
    /// this receipt. Acquire and commit resolution do not seed it.
    pub(crate) fn has_local_output_commit(&self, source: &EffectSource, kind: &EffectKind) -> bool {
        let Some(revision) = source.control_revision else { return false };
        let Ok(cache) = self.cache.lock() else { return false };
        cache.get(&source.commit.sid.0)
            .filter(|entry| entry.locally_committed && entry.holder == source.commit.owner)
            .and_then(|entry| entry.checkpoint.as_ref())
            .is_some_and(|cached| {
                let saved = &cached.value;
                saved.control.revision == revision
                    && matches!(saved.control.mode, bcs_service_api::port::repo::distributed::control::ControlMode::Normal)
                    && saved.control.active_attempt.is_none()
                    && receipt(&source.commit.sid, saved).as_ref() == Some(&source.commit)
                    && crate::evidence::verify_outbox(source, kind, &saved.checkpoint).is_ok()
            })
    }

    /// Only a successful local checkpoint CAS arms this hint. Claim it before
    /// output I/O so a retry (including cancellation or a lost reply) probes
    /// durable evidence. The publisher separately checks the committed effect.
    pub(crate) fn take_first_output_attempt(&self, source: &EffectSource) -> bool {
        let Ok(mut cache) = self.cache.lock() else { return false };
        let Some(entry) = cache.get_mut(&source.commit.sid.0) else { return false };
        let index = source.effect_id.index.get();
        if !entry.locally_committed || entry.holder != source.commit.owner
            || index <= entry.last_output_attempt {
            return false;
        }
        let Some(checkpoint) = &entry.checkpoint else { return false };
        if source.control_revision != Some(checkpoint.value.control.revision)
            || receipt(&source.commit.sid, &checkpoint.value).as_ref() != Some(&source.commit) {
            return false;
        }
        entry.last_output_attempt = index;
        true
    }

    /// Reuse proven outbox content only. A control or owner change may follow
    /// the observation without revoking a committed CreateDispatch.
    pub(crate) fn has_committed_dispatch(&self, source: &EffectSource, kind: &EffectKind) -> bool {
        let Ok(cache) = self.cache.lock() else { return false };
        cache.get(&source.commit.sid.0)
            .and_then(|entry| entry.checkpoint.as_ref())
            .is_some_and(|cached| crate::evidence::verify_outbox(source, kind, &cached.value.checkpoint).is_ok())
    }

    async fn acquire_inner(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        initial: Checkpoint,
    ) -> Result<AcquireOutcome, StoreError> {
        if KeyLayout::shard_of(sid)? != claim.shard
            || initial.commit_seq != CommitSeq(0)
            || initial.outbox.is_some()
            || initial.format_version != Checkpoint::FORMAT_VERSION
            || initial.consumed.as_ref().is_some_and(|p| p.sid != *sid)
        {
            return Err(invalid("acquire_input"));
        }
        if !self.reserve_session(sid, &claim.owner)? {
            return Ok(AcquireOutcome::Fenced);
        }
        let key = self.layout.ckpt(sid)?;
        for _ in 0..RETRIES {
            if !self.valid_claim(claim).await? {
                return Ok(AcquireOutcome::Fenced);
            }
            let Some(record) = self.current(claim.shard).await? else {
                return Ok(AcquireOutcome::Fenced);
            };
            if record.claim != *claim {
                return Ok(AcquireOutcome::Fenced);
            }
            let old = self.checkpoint(sid).await?;
            let mut envelope = if let Some(old) = &old {
                if old.value.owner.epoch > claim.owner.epoch
                    || (old.value.owner.epoch == claim.owner.epoch
                        && old.value.owner != claim.owner)
                {
                    return Ok(AcquireOutcome::Fenced);
                }
                if self.protected(&record, &old.value.owner).await? {
                    return Ok(AcquireOutcome::Deferred {
                        check_after: Duration::from_millis(500),
                    });
                }
                old.value.clone()
            } else {
                StoredCheckpoint {
                    envelope: CheckpointEnvelope {
                        owner: claim.owner.clone(),
                        checkpoint: initial.clone(),
                        recovery: RecoveryMetadata {
                            takeover_streak: 0,
                            last_attempt: None,
                            quarantined: false,
                            last_active_at: now(),
                        },
                    },
                    recovery_attempts: vec![],
                    control: Default::default(),
                }
            };
            if old
                .as_ref()
                .is_some_and(|old| old.value.owner == claim.owner)
            {
                if self.valid_claim(claim).await? {
                    return Ok(AcquireOutcome::Acquired(acquired(sid, claim, envelope)));
                }
                return Ok(AcquireOutcome::Fenced);
            }
            envelope.owner = claim.owner.clone();
            let mut attempt = AcquisitionWriteGuard {
                store: self,
                sid,
                holder: &claim.owner,
                definite: false,
            };
            let outcome = self
                .write_session(sid, &key, old.map(|x| x.version), &envelope, &sid.0)
                .await;
            attempt.definite = !matches!(&outcome, Err(StoreError::OutcomeUnknown { .. }));
            drop(attempt);
            if let Some(version) = outcome? {
                self.remember(
                    sid,
                    Versioned {
                        value: envelope,
                        version,
                    },
                )?;
                if !self.valid_claim(claim).await.map_err(|_| unknown(&sid.0))? {
                    return Ok(AcquireOutcome::Fenced);
                }
                let confirmed = self
                    .checkpoint(sid)
                    .await
                    .map_err(|_| unknown(&sid.0))?
                    .ok_or_else(|| unknown(&sid.0))?;
                if confirmed.value.owner != claim.owner {
                    return Ok(AcquireOutcome::Fenced);
                }
                return Ok(AcquireOutcome::Acquired(acquired(
                    sid,
                    claim,
                    confirmed.value,
                )));
            }
        }
        Err(not_applied("acquire_contention"))
    }
}

fn business_progress(before: &Checkpoint, after: &Checkpoint) -> bool {
    before.tasks != after.tasks
        || before.runner_state != after.runner_state
        || before.dispatch_seq != after.dispatch_seq
        || before.deadlines != after.deadlines
        || before.deadline_history != after.deadline_history
        || before.view_drafts != after.view_drafts
        || before.last_event_id != after.last_event_id
        || after.outbox.as_ref().is_some_and(|batch| {
            batch.effects.iter().any(|effect| match &effect.kind {
                EffectKind::AppendEvents { events, .. } => !events.is_empty(),
                _ => true,
            })
        })
}

// Both ordinary execution and independent isolation finalization must preserve
// the first committed result. Done tasks may retire after effect confirmation;
// a still-present task can never acquire a different immutable result.
fn preserve_frozen_results(before: &Checkpoint, after: &Checkpoint) -> Result<(), StoreError> {
    for prior in &before.tasks {
        if !matches!(
            prior.phase,
            TaskPhase::AwaitingResult { .. } | TaskPhase::Done
        ) {
            continue;
        }
        let Some(next) = after.tasks.iter().find(|task| task.tid == prior.tid) else {
            if prior.phase == TaskPhase::Done {
                continue;
            }
            return Err(invalid("frozen_task_removed"));
        };
        let Some(frozen) = prior.finalization.as_ref() else {
            return Err(invalid("frozen_result_missing"));
        };
        let Some(candidate) = next.finalization.as_ref() else {
            return Err(invalid("frozen_result_missing"));
        };
        if frozen.operation_id != candidate.operation_id
            || frozen.record != candidate.record
            || (prior.phase == TaskPhase::Done
                && (next.phase != TaskPhase::Done
                    || prior.result_ref != next.result_ref
                    || frozen.terminal_event_id != candidate.terminal_event_id))
            || (matches!(prior.phase, TaskPhase::AwaitingResult { .. })
                && next.phase != prior.phase
                && next.phase != TaskPhase::Done)
        {
            return Err(invalid("frozen_result_changed"));
        }
    }
    Ok(())
}

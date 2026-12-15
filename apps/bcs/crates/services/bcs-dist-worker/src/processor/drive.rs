use super::{commit::*, effects::*, engine::*};
use crate::runtime::{err, store_error};
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::{control::ControlMode, inbox::*, session::*},
    types::dist_runtime::RuntimeError,
};

impl WorkerProcessor {
    pub(super) async fn step(&self, slot: &mut Slot) -> Result<(), RuntimeError> {
        let owner = slot.acquired.ownership.clone();
        if !self.runtime.may_continue_round(&owner)? {
            return Err(err("worker_not_ready"));
        }
        if slot.releasing {
            self.runtime.release_session(&owner).await?;
            return Ok(());
        }
        if slot.parking_replay {
            return self.park_replay(slot).await;
        }
        if let Some(request) = slot.pending.clone() {
            let resolution = self
                .io(self.runtime.sessions.resolve_commit(
                    &owner,
                    &request.commit_id,
                    &request.content_digest,
                ))
                .await?;
            match resolution {
                CommitResolution::Committed(receipt) => self.confirm(slot, &request, receipt)?,
                CommitResolution::DefinitelyNotCommitted | CommitResolution::OutcomeUnknown => {
                    self.issue(slot, request).await?
                }
                CommitResolution::Fenced => {
                    self.runtime.forget_fenced(&owner).await?;
                    return Err(err("commit_fenced"));
                }
                CommitResolution::ContentConflict => return Err(err("commit_content_conflict")),
            }
            return Ok(());
        }
        // Reuse control for local work under the next checkpoint CAS. The
        // provider applies the authorization rule for each committed effect.
        let combined_control = if Self::has_normal_control(slot) && !slot.recovering
            && slot.effects_pending
            && let Some(batch) = &slot.acquired.envelope.checkpoint.outbox
            && let Some(effect) = batch.effects.get(slot.replay.as_ref().map_or(0, |p| p.next))
            && self.effects.can_verify_control(effect)
        {
            slot.control.as_ref().map(|snapshot| snapshot.control.revision)
        } else {
            None
        };
        if !Self::has_normal_control(slot) || (slot.effects_pending && combined_control.is_none()) || slot.recovering
            || slot.risk_outcome.is_some() || slot.settlement.is_some()
        {
            self.refresh_control(slot).await?;
        }
        self.reconcile_control_fence(slot)?;
        if slot.risk_outcome.is_some() {
            self.finish_risk(slot).await?;
            return Ok(());
        }
        if slot.control.as_ref().is_some_and(|c|matches!(c.control.mode,ControlMode::Blocked { .. }|ControlMode::Recovering { .. })) {
            self.drive_control(slot).await?;
            return Ok(());
        }
        if slot.effects_pending || slot.recovering {
            if let Some(batch) = &slot.acquired.envelope.checkpoint.outbox {
                let receipt = slot
                    .acquired
                    .last_commit
                    .as_ref()
                    .ok_or_else(|| err("checkpoint_proof_missing"))?;
                verify_checkpoint(&slot.acquired.envelope.checkpoint, receipt)
                    .map_err(store_error)?;
                let batch = batch.clone();
                let receipt = receipt.clone();
                let completed = self.replay_risk(slot, &batch, &receipt, combined_control).await?;
                let Some(completed) = completed else {
                    return Ok(());
                };
                slot.completed = Some(completed);
                slot.replay = None;
            } else if slot.acquired.envelope.checkpoint.commit_seq != CommitSeq(0) {
                return Err(err("checkpoint_proof_missing"));
            }
            if slot.recovering {
                let proof = slot.acquired.last_commit.as_ref().filter(|_| {
                    Self::has_normal_control(slot) && slot.ack_pending && slot.input.is_none()
                });
                if self.runtime.complete_recovery(&owner, proof).await? {
                    slot.ack_pending = false;
                }
                slot.reader_paused = false;
            } else {
                self.runtime.effects_completed(&owner)?;
            }
            slot.recovering = false;
            slot.effects_pending = false;
            return Ok(());
        }
        if slot
            .prepared
            .as_ref()
            .is_some_and(|p| !Self::purpose_allowed(slot, &p.purpose))
        {
            self.discard_control_fenced(slot)?;
            return Ok(());
        }
        if slot.prepared.is_some() {
            // Preserve this frozen candidate and ID before the first Blob write.
            // Failed externalization retries this value, never re-enters Runner.
            let prepared = slot
                .prepared
                .as_mut()
                .ok_or_else(|| err("prepared_missing"))?;
            if prepared.finalizing && slot.spec.as_ref().is_some_and(|s| self.ports.runner.shares_session_downstream_context(s)) {
                super::cancel_fence::arm(&mut prepared.candidate, self.config.cancel_grace)?;
            }
            if let Some(batch) = prepared.candidate.outbox.as_mut() {
                batch.created_at.get_or_insert_with(|| (self.ports.now)());
            }
            if !self
                .references
                .externalize_candidate(&owner.sid, &mut prepared.candidate, prepared.finalizing)
                .await
                .map_err(store_error)?
            {
                return Ok(());
            }
            let mut request = seal_candidate(
                owner.clone(),
                slot.acquired.envelope.checkpoint.commit_seq,
                prepared.id.clone(),
                prepared.candidate.clone(),
                prepared.finalizing,
                self.config.envelope_reserve_bytes,
            )
            .map_err(store_error)?;
            request.purpose = prepared.purpose.clone();
            slot.pending = Some(request.clone());
            slot.pending_since = Some(tokio::time::Instant::now());
            slot.prepared = None;
            self.runtime.round_unknown(&owner)?;
            self.issue(slot, request).await?;
            return Ok(());
        }
        if slot.ack_pending {
            let receipt = slot
                .acquired
                .last_commit
                .as_ref()
                .ok_or_else(|| err("checkpoint_proof_missing"))?;
            let consumed_input = slot
                .input
                .as_ref()
                .is_some_and(|input| receipt.consumed.as_ref() == Some(&input.read_through));
            let delivery = slot.input.as_ref()
                .filter(|_| consumed_input && slot.delivery_valid)
                .map(|input| &input.delivery);
            let resumed = Self::has_normal_control(slot)
                && self.runtime.try_resume_committed(&owner, receipt, delivery).await?;
            if !resumed {
                if let Some(delivery) = delivery {
                    self.io(self.runtime.inbox.confirm_committed(delivery, receipt)).await?;
                    slot.delivery_valid = false;
                }
                self.io(self.runtime.inbox.trim_committed(receipt)).await?;
                self.runtime.rewatch_inputs(&owner).await?;
            }
            slot.reader_paused = false;
            if consumed_input {
                slot.delivery_valid = false;
                slot.input = None;
            }
            slot.ack_pending = false;
            return Ok(());
        }
        if slot.settlement.is_some() {
            return self.settle(slot).await;
        }
        if slot.commits_since_yield >= self.config.max_commits_per_turn && slot.input.is_none() {
            // Only this quiescent cut is eligible: unknown commits, committed
            // effects and acknowledgements were handled above. Durable pending
            // work stays due while a hot Session yields capacity to siblings.
            if self.runtime.inbox.supports_sid_wakes() {
                slot.commits_since_yield = 0;
                return Ok(());
            }
            return self.settle(slot).await;
        }
        if slot.reader_paused && slot.input.is_none() {
            self.runtime.rewatch_inputs(&owner).await?;
            slot.reader_paused = false;
        }
        if slot.spec.is_none() {
            let started = tokio::time::Instant::now();
            slot.spec = Some(
                self.io(self.runtime.sessions.get_spec(&owner.sid))
                    .await?
                    .ok_or_else(|| err("session_spec_missing"))?,
            );
            slot.timing.session_load = Some(started.elapsed());
        }
        if self.drive_control(slot).await? {
            return Ok(());
        }
        if !slot.round_started {
            let acquired = self.runtime.begin_round(&owner.sid)?;
            if acquired != slot.acquired {
                return Err(err("processor_head_mismatch"));
            }
            slot.round_started = true;
        }
        match self.prepare(slot).await {
            Ok(Some((candidate, finalizing))) => {
                slot.prepared = Some(Prepared {
                    candidate,
                    finalizing,
                    id: CommitId(uuid::Uuid::new_v4().to_string()),
                    purpose: self.ordinary_purpose(slot)?,
                });
                Ok(())
            }
            Err(error) if error.code == "processor_preparing" => Ok(()),
            result => {
                self.runtime.round_aborted(&owner)?;
                slot.round_started = false;
                result?;
                if self.runtime.inbox.supports_sid_wakes() && slot.input.is_none()
                    && !slot.acquired.envelope.checkpoint.deadlines.is_empty() {
                    self.refresh_control(slot).await?;
                    self.reconcile_control_fence(slot)?;
                    if !self.drive_control(slot).await? {
                        slot.waiting = true;
                    }
                    return Ok(());
                }
                self.settle(slot).await
            }
        }
    }
    pub(super) fn has_normal_control(slot: &Slot) -> bool {
        slot.control.as_ref().is_some_and(|control| {
            control.owner == slot.acquired.ownership
                && control.head == slot.acquired.envelope.checkpoint.commit_seq
                && matches!(control.control.mode, ControlMode::Normal)
                && control.control.active_attempt.is_none()
        })
    }
    async fn issue(&self, slot: &mut Slot, request: CommitRequest) -> Result<(), RuntimeError> {
        if slot.timing.read.is_some() && slot.input.as_ref().is_some_and(|batch|
            Some(&batch.read_through) == request.candidate.consumed.as_ref())
        {
            slot.timing.attempts = slot.timing.attempts.saturating_add(1);
        }
        // Slot.pending was installed before calling. Timeout/cancellation keep it.
        let outcome = match self.io(self.runtime.sessions.commit(request.clone())).await {
            Ok(outcome) => outcome,
            Err(error) if error.code == "session_control_paused" => {
                self.refresh_control(slot).await?;
                if !Self::purpose_allowed(slot, &request.purpose) {
                    self.discard_control_fenced(slot)?;
                    return Ok(());
                }
                return Err(error);
            }
            Err(error) => return Err(error),
        };
        match outcome {
            CommitOutcome::Committed(receipt) => {
                let control = if matches!(request.purpose, CommitPurpose::Ordinary { .. }) {
                    self.runtime.sessions.committed_control(&receipt)
                } else {
                    None
                };
                self.confirm(slot, &request, receipt)?;
                if let Some(control) = control
                    && control.owner == request.owner
                    && control.head == request.candidate.commit_seq
                    && matches!(request.purpose, CommitPurpose::Ordinary { control_revision }
                        if control.control.revision == control_revision)
                    && matches!(control.control.mode, ControlMode::Normal)
                    && control.control.active_attempt.is_none()
                    && serde_json::to_value(&request.candidate).is_ok_and(|value|
                        bcs_dist_encoding::digest_json(&value) == control.checkpoint_digest)
                {
                    slot.control = Some(control);
                }
                Ok(())
            }
            CommitOutcome::AlreadyCommitted(receipt) => self.confirm(slot, &request, receipt),
            CommitOutcome::Fenced => {
                self.runtime.forget_fenced(&request.owner).await?;
                Err(err("commit_fenced"))
            }
            CommitOutcome::CommitSeqConflict => Err(err("commit_head_conflict")),
            CommitOutcome::ContentConflict => Err(err("commit_content_conflict")),
        }
    }
    fn confirm(
        &self,
        slot: &mut Slot,
        request: &CommitRequest,
        receipt: bcs_service_api::port::repo::distributed::common::CommitReceipt,
    ) -> Result<(), RuntimeError> {
        verify_checkpoint(&request.candidate, &receipt).map_err(store_error)?;
        let mut envelope = slot.acquired.envelope.clone();
        envelope.checkpoint = request.candidate.clone();
        let effects = request
            .candidate
            .outbox
            .as_ref()
            .map_or(0, |b| b.effects.len() as u64);
        self.runtime.checkpoint_confirmed(
            &request.owner,
            envelope.clone(),
            receipt.clone(),
            effects,
        )?;
        self.observe_commit(slot, &envelope.checkpoint);
        super::diagnostics::log_terminal_commit(&envelope.checkpoint, receipt.sequence);
        slot.dispatch_specs
            .retain(|did, _| envelope.checkpoint.dispatch_seq.contains_key(did));
        slot.acquired.envelope = envelope;
        slot.commits_since_yield = slot.commits_since_yield.saturating_add(1);
        slot.acquired.last_commit = Some(receipt.clone());
        slot.blocked_dispatch_next = 0;
        slot.pending = None;
        slot.pending_since = None;
        slot.completed = if effects == 0 {
            Some(CompletedEffects {
                commit_id: receipt.commit_id,
                sequence: receipt.sequence,
                digest: receipt.content_digest,
                saved: Default::default(),
            })
        } else {
            None
        };
        slot.effects_pending = effects != 0;
        slot.round_started = false;
        slot.ack_pending = true;
        Ok(())
    }
    pub(super) async fn settle(&self, slot: &mut Slot) -> Result<(), RuntimeError> {
        let owned = slot.acquired.ownership.clone();
        let owner = &owned;
        if slot.settlement.is_none() {
            self.refresh_control(slot).await?;
            self.reconcile_control_fence(slot)?;
            if self.drive_control(slot).await? {
                return Ok(());
            }
            let observation = self.io(self.runtime.scheduling.observe(owner)).await?;
            let ScheduleObservation::Observed(observed) = observation else {
                return Err(err("schedule_fenced"));
            };
            let unconsumed = self
                .io(self.runtime.inbox.has_unconsumed(
                    &owner.sid,
                    slot.acquired.envelope.checkpoint.consumed.as_ref(),
                ))
                .await?;
            let next_check = if unconsumed {
                Some((self.ports.now)())
            } else {
                slot.acquired
                    .envelope
                    .checkpoint
                    .deadlines
                    .iter()
                    .map(|d| d.at)
                    .min()
            };
            self.runtime.scheduling_started(owner)?;
            slot.settlement = Some(SettleSession {
                owner: owner.clone(),
                observed,
                next_check,
            });
        }
        let request = slot
            .settlement
            .as_ref()
            .ok_or_else(|| err("settlement_missing"))?
            .clone();
        let release = slot.input.is_none()
            && (slot.commits_since_yield >= self.config.max_commits_per_turn
                || request.next_check.is_none_or(|at| at > (self.ports.now)()));
        let has_pending_work = request.next_check.is_some();
        match self.io(self.runtime.scheduling.settle(request)).await? {
            SettleOutcome::Applied => {
                self.runtime.scheduling_completed(owner)?;
                slot.settlement = None;
                // Durable activation/deadlines, rather than a resident idle slot,
                // preserve future work and make room for other Sessions.
                if release {
                    slot.releasing = true;
                    self.runtime.release_session(owner).await?;
                    // A fully settled Session has no local retry obligation.
                    // Later input publishes a new durable activation for discovery.
                    if has_pending_work && !self.runtime.inbox.supports_sid_wakes() {
                        self.runtime.defer_local_reacquire(owner)?;
                    }
                }
                Ok(())
            }
            SettleOutcome::NeedsRecheck => {
                self.runtime.scheduling_completed(owner)?;
                slot.settlement = None;
                Ok(())
            }
            SettleOutcome::Fenced => {
                self.runtime.forget_fenced(owner).await?;
                Err(err("schedule_fenced"))
            }
        }
    }
}

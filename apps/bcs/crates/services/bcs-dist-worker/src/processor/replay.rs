//! One proven committed effect per visit. Only legacy isolation needs attempt records.
use super::{commit::verify_checkpoint, effects::*, engine::*};
use crate::runtime::{err, store_error};
use bcs_dist_model::{AgentEventKind, InputBody};
use bcs_dist_encoding::digest_json;
use bcs_service_api::{
    port::repo::distributed::{common::*, control::*, dispatch::CreateCommittedDispatch, session::{CommittedBatch, EffectKind}},
    types::dist_runtime::RuntimeError,
};
impl WorkerProcessor {
    pub(super) async fn replay_risk(
        &self,
        slot: &mut Slot,
        batch: &CommittedBatch,
        receipt: &CommitReceipt,
        combined_control: Option<u64>,
    ) -> Result<Option<CompletedEffects>, RuntimeError> {
        let owner = slot.acquired.ownership.clone();
        let control = slot.control.as_ref().ok_or_else(|| err("control_missing"))?;
        if control.owner != owner || control.head != receipt.sequence {
            return Err(err("control_head_conflict"));
        }
        // The driver verified the current owner/head and checkpoint receipt.
        // EffectPorts verifies every committed body and its provider completion.
        let legacy = match &control.control.mode {
            ControlMode::Normal => None,
            ControlMode::Quarantined { .. } => {
                if let Some(effect) = batch.effects.first() {
                    let digest = digest_json(&serde_json::json!({"batch":batch}));
                    let attempt = self.begin_legacy_replay(slot, digest.clone(),
                        &effect.id, &effect.content_digest).await?;
                    Some((attempt, digest))
                } else { None }
            }
            _ => return Err(err("session_control_paused")),
        };
        let delta_tid = slot.input.as_ref().and_then(|input| {
            if combined_control.is_none() || receipt.consumed.as_ref() != Some(&input.read_through) {
                return None;
            }
            match input.entries.as_slice() {
                [entry] if matches!(&entry.body, InputBody::Agent { event }
                    if event.kind == AgentEventKind::Delta) => Some(&entry.tid),
                _ => None,
            }
        });
        let next = slot.replay.as_ref().map_or(0, |progress| progress.next);
        let result = self
            .effects
            .replay(
                batch,
                receipt,
                self.config.request_timeout,
                &mut slot.replay,
                &mut slot.dispatch_specs,
                &mut slot.last_publication,
                combined_control,
                delta_tid,
                || self.runtime.may_continue_round(&owner).unwrap_or(false),
            )
            .await;
        match result {
            Ok((completed, publication)) => {
                if self.runtime.observer.get().is_some()
                    && let Some(publication) = publication
                    && let Some(effect) = batch.effects.get(next)
                {
                    self.observe_effect(slot, &effect.kind, publication);
                }
                if completed.is_some()
                    && let Some((attempt, digest)) = legacy
                {
                    slot.risk_outcome = Some((
                        attempt,
                        AttemptOutcome::Succeeded {
                            decision_digest: digest,
                        },
                    ));
                    self.finish_risk(slot).await?;
                }
                Ok(completed)
            }
            Err(EffectFailure::Store(StoreError::NotApplied { code }))
                if combined_control.is_some() && code == "effect_control_changed" =>
            {
                // Refresh before retrying so isolation or takeover is handled
                // by the normal Worker path.
                slot.control = None;
                Ok(None)
            }
            Err(EffectFailure::Store(
                error @ (StoreError::OutcomeUnknown { .. } | StoreError::NotApplied { .. }),
            )) => {
                // Only the confirmed outbox is reconstructible. Never evict an
                // unknown commit or a frozen, not-yet-committed decision.
                slot.parking_replay = slot.pending.is_none()
                    && slot.prepared.is_none()
                    && slot.evaluation.is_none()
                    && slot.settlement.is_none()
                    && !slot.round_started;
                if let Some((attempt, _)) = legacy {
                    slot.risk_outcome = Some((
                        attempt,
                        AttemptOutcome::Transient {
                            code: "effect_storage_retry".into(),
                        },
                    ));
                }
                if slot.parking_replay {
                    self.park_replay(slot).await?;
                } else {
                    self.finish_risk(slot).await?;
                }
                Err(store_error(error))
            }
            Err(EffectFailure::Store(error)) => Err(store_error(error)),
            Err(EffectFailure::Blocked(code)) => Err(err(code)),
            Err(EffectFailure::Stopped) => Err(err("worker_not_ready")),
        }
    }

    /// After closing admission, only finish creating Dispatch records proven by
    /// the already-committed outbox. Leave every other effect for recovery.
    pub(super) async fn replay_blocked_dispatch(&self, slot: &mut Slot) -> Result<bool, RuntimeError> {
        let checkpoint = &slot.acquired.envelope.checkpoint;
        let Some(batch) = &checkpoint.outbox else { return Ok(false) };
        let index = slot.blocked_dispatch_next;
        if index >= committed_dispatch_prefix(batch) {
            return Ok(false);
        }
        let effect = &batch.effects[index];
        let EffectKind::CreateDispatch { spec } = &effect.kind else {
            return Err(err("outbox_blocked_invalid"));
        };
        let receipt = slot.acquired.last_commit.as_ref().ok_or_else(|| err("checkpoint_proof_missing"))?;
        if slot.blocked_dispatch_next == 0 {
            verify_checkpoint(checkpoint, receipt).map_err(store_error)?;
            validate_batch(batch, receipt).map_err(|_| err("outbox_blocked_invalid"))?;
        }
        let request = CreateCommittedDispatch {
            source: EffectSource {
                control_revision: None,
                commit: receipt.clone(),
                effect_id: effect.id.clone(),
                content_digest: effect.content_digest.clone(),
            },
            spec: spec.clone(),
        };
        if self.io(self.ports.dispatch.create(request)).await? == IdempotentWrite::ContentConflict {
            return Err(err("dispatch_creation_conflict"));
        }
        slot.blocked_dispatch_next = index + 1;
        let _ = self.io(self.ports.dispatch.notify_after_replay(&spec.pool, &spec.did)).await;
        Ok(true)
    }

    pub(super) async fn park_replay(&self, slot: &mut Slot) -> Result<(), RuntimeError> {
        if slot.pending.is_some()
            || slot.prepared.is_some()
            || slot.evaluation.is_some()
            || slot.settlement.is_some()
            || slot.round_started
        {
            return Err(err("replay_park_pending_commit"));
        }
        let receipt = slot
            .acquired
            .last_commit
            .as_ref()
            .ok_or_else(|| err("checkpoint_proof_missing"))?;
        verify_checkpoint(&slot.acquired.envelope.checkpoint, receipt).map_err(store_error)?;
        // The flag survives cancellation of either diagnostic persistence or
        // local cleanup. A later visit resumes cleanup before issuing effects.
        // External isolation can replace the replay attempt during either await.
        // Observe that fence before retrying an outcome against its old guard.
        self.refresh_control(slot).await?;
        self.reconcile_control_fence(slot)?;
        if let Err(error) = self.finish_risk(slot).await {
            if error.code != "control_content_conflict" {
                return Err(error);
            }
            self.refresh_control(slot).await?;
            self.reconcile_control_fence(slot)?;
            if slot.risk_outcome.is_some() {
                return Err(error);
            }
        }
        self.runtime.park_committed_replay(&slot.acquired).await?;
        // Same-owner reacquisition is a new lifecycle even if the parked slot
        // was itself recovering. tick must replace this slot with the new head.
        slot.recovering = false;
        Ok(())
    }
}

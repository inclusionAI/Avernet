//! One proven committed effect per visit.
use super::{commit::verify_checkpoint, effects::*, engine::*};
use crate::runtime::{err, store_error};
use bcs_dist_model::{AgentEventKind, InputBody};
use bcs_service_api::{
    port::repo::distributed::{common::*, session::{CommittedBatch, EffectKind}},
    types::dist_runtime::RuntimeError,
};
impl WorkerProcessor {
    pub(super) async fn replay_committed(
        &self,
        slot: &mut Slot,
        batch: &CommittedBatch,
        receipt: &CommitReceipt,
        verify_at_provider: bool,
    ) -> Result<Option<CompletedEffects>, RuntimeError> {
        let owner = slot.acquired.ownership.clone();
        let delta_tid = slot.input.as_ref().and_then(|input| {
            if !verify_at_provider || receipt.consumed.as_ref() != Some(&input.read_through) {
                return None;
            }
            match input.entries.as_slice() {
                [entry] if matches!(&entry.body, InputBody::Agent { event }
                    if event.kind == AgentEventKind::ArtifactDelta) => Some(&entry.tid),
                _ => None,
            }
        });
        let next = slot.replay.as_ref().map_or(0, |progress| progress.next);
        let archive = match batch.effects.get(next).map(|effect| &effect.kind) {
            Some(EffectKind::SaveResult { record }) =>
                self.runtime.measure("archive", Some(&owner.sid), Some(&record.tid), slot.recovering),
            _ => None,
        };
        let result = self
            .effects
            .replay(
                batch,
                receipt,
                self.config.request_timeout,
                &mut slot.replay,
                &mut slot.dispatch_specs,
                &mut slot.last_publication,
                verify_at_provider,
                delta_tid,
                || self.runtime.may_continue_round(&owner).unwrap_or(false),
            )
            .await;
        if let Some(span) = archive {
            span.finish(result.as_ref().map(|_| ()).map_err(|_| "archive_error"));
        }
        match result {
            Ok((completed, publication)) => {
                if let Some(EffectKind::CreateDispatch { spec }) =
                    batch.effects.get(next).map(|effect| &effect.kind)
                {
                    self.runtime.signal(crate::activity::Activity::Dispatch { sid: &spec.sid, tid: &spec.tid, did: &spec.did });
                }
                // Success for a terminal snapshot proves Published or AlreadyApplied.
                // A later effect may retry even when the host has no step observer.
                if let Some(EffectKind::PublishSnapshot { snapshot }) = batch.effects.get(next).map(|e| &e.kind)
                    && snapshot.content.result_ref.is_some()
                {
                    slot.confirm_publication(&snapshot.tid);
                    self.runtime.signal(crate::activity::Activity::Task {
                        sid: &owner.sid, tid: &snapshot.tid, phase: "terminal_published",
                        created_at_ms: Some(snapshot.created_at.0),
                    });
                }
                if self.runtime.observer.get().is_some()
                    && let Some(publication) = publication
                    && let Some(effect) = batch.effects.get(next)
                {
                    self.observe_effect(slot, &effect.kind, publication);
                }
                Ok(completed)
            }
            Err(EffectFailure::Store(StoreError::NotApplied { code }))
                if verify_at_provider && code == "effect_owner_changed" =>
            {
                slot.head_verified = false;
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
                if slot.parking_replay {
                    self.park_replay(slot).await?;
                }
                Err(store_error(error))
            }
            Err(EffectFailure::Store(error)) => Err(store_error(error)),
            Err(EffectFailure::Blocked(code)) => Err(err(code)),
            Err(EffectFailure::Stopped) => Err(err("worker_not_ready")),
        }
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
        // The flag survives cancellation of verification or local cleanup.
        self.verify_head(slot).await?;
        self.runtime.park_committed_replay(&slot.acquired).await?;
        // Same-owner reacquisition is a new lifecycle even if the parked slot
        // was itself recovering. tick must replace this slot with the new head.
        slot.recovering = false;
        Ok(())
    }
}

//! Compatibility for outboxes belonging to legacy quarantined Sessions.
use super::engine::*;
use crate::runtime::err;
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::control::*,
    types::dist_runtime::RuntimeError,
};

impl WorkerProcessor {
    /// Preserve the original replay episode rules for already-isolated Sessions.
    pub(super) async fn begin_legacy_replay(
        &self, slot: &mut Slot, input_digest: Digest, effect: &EffectId, digest: &Digest,
    ) -> Result<AttemptIdentity, RuntimeError> {
        let now = (self.ports.now)();
        let context_digest = Digest("outbox-replay:v1".into());
        let control = slot
            .control
            .as_ref()
            .ok_or_else(|| err("control_missing"))?;
        let binding = ReplayIdentity {
            effect: effect.clone(),
            content_digest: digest.clone(),
        };
        let mut revision = control.control.revision;
        let attempt = if let Some((pending, prior_binding, original_revision)) = &slot.risk_begin {
            revision = *original_revision;
            if pending.head != control.head || *prior_binding != binding {
                return Err(err("risk_begin_conflict"));
            }
            pending.clone()
        } else if let Some(active) = control.control.active_attempt.as_ref().filter(|a| {
            a.outcome.is_none()
                && a.replay.as_ref() == Some(&binding)
                && a.identity.head == control.head
                && a.identity.state_digest == control.checkpoint_digest
                && a.identity.input_digest == input_digest
                && a.identity.context_digest == context_digest
        }) {
            active.identity.clone()
        } else {
            AttemptIdentity { id: RequestId(format!("effect-{}", uuid::Uuid::new_v4())), head: control.head,
                state_digest: control.checkpoint_digest.clone(), input_digest, context_digest, frozen_now: now }
        };
        // Retain before the first await; canceled or unknown begin retries
        // exactly this episode. A restarted process reads the pending one.
        slot.risk_begin = Some((attempt.clone(), binding, revision));
        let outcome = self.io(self.ports.control.begin_replay_attempt(
            Self::guard(control), attempt.clone(), effect.clone(), digest.clone(),
        )).await?;
        self.accept_control(slot, outcome).await?;
        slot.risk_begin = None;
        let mode = &slot
            .control
            .as_ref()
            .ok_or_else(|| err("control_missing"))?
            .control
            .mode;
        if !matches!(mode, ControlMode::Quarantined { .. }) {
            return Err(err("session_control_paused"));
        }
        Ok(attempt)
    }
    pub(super) async fn finish_risk(&self, slot: &mut Slot) -> Result<(), RuntimeError> {
        let Some((attempt, outcome)) = slot.risk_outcome.clone() else {
            return Ok(());
        };
        let control = slot
            .control
            .as_ref()
            .ok_or_else(|| err("control_missing"))?;
        let result = self
            .io(self
                .ports
                .control
                .finish_attempt(Self::guard(control), attempt.id, outcome))
            .await?;
        self.accept_control(slot, result).await?;
        slot.risk_outcome = None;
        Ok(())
    }
}

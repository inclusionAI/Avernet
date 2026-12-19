//! A reliable binding is consumed with the checkpoint, without Runner or TaskFeed work.
use super::{encoding::encoded_size, engine::WorkerProcessor};
use crate::runtime::err;
use bcs_dist_encoding::connector::{KeyEvent, key_digest, key_input_id};
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::session::{Checkpoint, MAX_DOWNSTREAM_CONTEXTS, TaskPhase},
    types::dist_runtime::RuntimeError,
};
use std::sync::atomic::Ordering;

fn authorized_agent(spec: &SessionSpec, agent: &AgentId) -> bool {
    !agent.0.is_empty()
        && encoded_size(agent, PHASE_ONE_OUTPUT_LIMITS.max_identity_bytes as usize).is_some()
        && spec.authorized_agents.iter().any(|binding| binding.agent == *agent)
        && !matches!(&spec.target, SessionTarget::DirectAgent { agent: target } if agent != target)
}

/// Check the restored map against the frozen Session before any outbox replay.
pub(super) fn validate_bindings(spec: &SessionSpec, head: &Checkpoint) -> Result<(), RuntimeError> {
    if !spec.valid_binding()
        || head.downstream_contexts.len() > MAX_DOWNSTREAM_CONTEXTS
        || head.downstream_contexts.iter().any(|(agent, id)| {
            spec.context_mode != ContextMode::DownstreamAssigned
                || !valid_context_id(id)
                || !authorized_agent(spec, agent)
        })
    {
        return Err(err("checkpoint_context_invalid"));
    }
    Ok(())
}

/// Check the cursor and reliable identity before prioritizing a binding or reading evidence.
pub(super) fn eligible_binding(
    base: &Checkpoint,
    spec: &SessionSpec,
    input: &InputEnvelope,
    event: &AgentEvent,
    context_id: &str,
) -> bool {
    let Some(sequence) = base.dispatch_seq.get(&event.did) else {
        return false;
    };
    spec.context_mode == ContextMode::DownstreamAssigned
        && sequence.tid == input.tid
        && !sequence.terminal_seen
        && (base.pending_cancel_did.as_ref() == Some(&event.did)
            || base.tasks.iter().any(|t| t.tid == input.tid && t.phase == TaskPhase::Running))
        && event.holder_epoch.0 != 0 && event.seq.0 != 0
        && (event.holder_epoch, event.seq) > (sequence.holder_epoch, sequence.sequence)
        && valid_context_id(context_id)
        && input.input_id == key_input_id(&event.did, KeyEvent::ContextBound)
        && input.business_digest == key_digest(&event.did, KeyEvent::ContextBound, context_id)
}

impl WorkerProcessor {
    pub(super) async fn bind_context(
        &self,
        base: &mut Checkpoint,
        spec: &SessionSpec,
        input: &InputEnvelope,
        event: &AgentEvent,
        context_id: &str,
    ) -> Result<(), RuntimeError> {
        if !eligible_binding(base, spec, input, event, context_id) {
            return Ok(());
        }

        // The immutable spec cache has no acceptance evidence. One live read
        // also covers an already-ended dispatch whose Final is still in Inbox.
        let record = self.io(self.ports.dispatch.get(&event.did)).await?
            .ok_or_else(|| err("dispatch_missing"))?;
        let dispatch = record.view.spec;
        let execution = record.view.execution;
        let remote = execution.remote.as_ref().and_then(|task| task.context_id.as_deref());
        let message = execution.direct_message.as_ref().and_then(|reply| reply.context_id.as_deref());
        // The stable key deduplicates across holders. A pre-takeover admission
        // remains valid only for the same durable assignment and a fresh cursor.
        if dispatch.sid != spec.sid || dispatch.tid != input.tid || dispatch.did != event.did
            || dispatch.downstream_context.is_some()
            || !authorized_agent(spec, &dispatch.agent)
            || !matches!(execution.phase, DispatchPhase::Accepted | DispatchPhase::Ended)
            || execution.holder.as_ref().is_none_or(|holder| holder.epoch < event.holder_epoch)
            || remote.or(message) != Some(context_id)
            || message.is_some_and(|id| id != context_id)
        {
            return Ok(());
        }
        if let Some(previous) = base.downstream_contexts.get(&dispatch.agent) {
            if previous != context_id {
                self.context_conflicts.fetch_add(1, Ordering::Relaxed);
                tracing::warn!(sid = %spec.sid.0, did = %event.did.0,
                    "Ignoring conflicting downstream context assignment");
                return Ok(());
            }
        } else {
            if base.downstream_contexts.len() >= MAX_DOWNSTREAM_CONTEXTS {
                return Err(err("session_capacity_profile"));
            }
            base.downstream_contexts.insert(dispatch.agent, context_id.to_owned());
        }
        let sequence = base.dispatch_seq.get_mut(&event.did).ok_or_else(|| err("dispatch_missing"))?;
        sequence.holder_epoch = event.holder_epoch;
        sequence.sequence = event.seq;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restored_bindings_require_valid_contexts_for_authorized_agents() {
        let mut spec = super::super::tests::spec();
        let mut cp = Checkpoint::empty();
        let agent = AgentId("assigned".into());
        cp.downstream_contexts.insert(agent.clone(), "downstream".into());
        assert!(validate_bindings(&spec, &cp).is_err());
        spec.authorized_agents.push(AuthorizedAgent { agent: agent.clone() });
        assert!(validate_bindings(&spec, &cp).is_ok());
        cp.downstream_contexts.insert(agent.clone(), "\\".repeat(128));
        assert!(validate_bindings(&spec, &cp).is_err());
        cp.downstream_contexts.insert(agent.clone(), "downstream".into());
        spec.mode_envelope.mode = CollaborationMode::DirectA2a;
        spec.target = SessionTarget::DirectAgent { agent: AgentId("other".into()) };
        assert!(validate_bindings(&spec, &cp).is_err());
        spec.target = SessionTarget::DirectAgent { agent };
        assert!(validate_bindings(&spec, &cp).is_ok());
        spec.context_mode = ContextMode::CallerProvided;
        spec.external_context_id = Some("external".into());
        assert!(validate_bindings(&spec, &cp).is_err());
        cp.downstream_contexts.clear();
        assert!(validate_bindings(&spec, &cp).is_ok());
        spec.external_context_id = None;
        assert!(validate_bindings(&spec, &cp).is_err());
    }
}

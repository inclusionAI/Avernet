//! A diagnostic never writes control, acknowledges delivery or executes an effect.
use super::engine::*;
use crate::runtime::err;
use bcs_service_api::types::dist_runtime::RuntimeError;

pub(super) fn requires_block(code: &str) -> bool {
    matches!(
        code,
        "store_invalid"
            | "store_format"
            | "runner_corrupt_state"
            | "runner_unsupported_format"
            | "runner_invalid_workflow"
            | "runner_task_phase"
            | "persisted_output_invalid"
            | "runner_panicked"
            | "checkpoint_proof_missing"
            | "checkpoint_content_changed"
            | "risk_begin_conflict"
            | "commit_content_conflict"
            | "control_content_conflict"
            | "workflow_invalid_revision"
            | "task_snapshot_missing"
            | "task_snapshot_identity"
            | "frozen_task_limits"
            | "task_deadline_conflict"
            | "task_deadline_missing"
            | "session_capacity_profile"
            | "thinking_projection"
            | "display_format"
            | "dispatch_missing"
            | "dispatch_task_identity"
            | "processor_input_scope"
            | "processor_input_kind"
    ) || code.starts_with("outbox_")
        || code.starts_with("effect_progress_")
        || matches!(
            code,
            "output_append_conflict"
                | "output_publication_conflict"
                | "dispatch_creation_conflict"
                | "archive_content_conflict"
                | "dispatch_control_conflict"
        )
}
impl WorkerProcessor {
    pub(super) async fn block(&self, slot: &mut Slot, code: &str) -> Result<(), RuntimeError> {
        let owner = &slot.acquired.ownership;
        tracing::warn!(sid=%owner.sid.0, head=slot.acquired.envelope.checkpoint.commit_seq.0, code,
            "Worker deferred Session; admission, checkpoint and outbox are unchanged");
        // A still-unknown write/settlement must keep its identity for readback.
        // Everything else is either pure preparation or replayable from the head.
        if slot.pending.is_none() && slot.settlement.is_none() && slot.risk_begin.is_none() && slot.risk_outcome.is_none() {
            self.runtime.park_diagnostic(owner).await?;
        }
        Err(err(code))
    }
}

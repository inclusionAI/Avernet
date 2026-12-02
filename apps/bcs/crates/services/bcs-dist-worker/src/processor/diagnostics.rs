//! A diagnostic never writes control, acknowledges delivery or executes an effect.
use super::engine::*;
use crate::runtime::err;
use bcs_dist_model::{CommitSeq, Payload, TerminalStatus};
use bcs_service_api::port::repo::distributed::session::{Checkpoint, TaskPhase};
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

/// Observe the newly confirmed terminal checkpoint, not an uncommitted evaluation
/// or a later replay of its outbox. The archived result can contain Agent content.
pub(super) fn log_terminal_commit(checkpoint: &Checkpoint, sequence: CommitSeq) {
    for task in &checkpoint.tasks {
        if task.phase == TaskPhase::Done
            && let Some(finalization) = &task.finalization
            && finalization.terminal_event_id.is_some_and(|id| id.commit == sequence)
        {
            let record = &finalization.record;
            tracing::info!(tid = %task.tid.0, sid = %record.sid.0, status = ?record.status,
                reason = terminal_reason(record.status, &record.result), steps = task.steps,
                "Worker task terminal checkpoint confirmed");
        }
    }
}

fn terminal_reason(status: TerminalStatus, result: &Payload) -> &'static str {
    if status == TerminalStatus::Completed {
        return "none";
    }
    // Log only fixed codes, never a dynamic code, message, payload or Blob reference.
    if let Payload::Inline(value) = result {
        match value.get("code").and_then(serde_json::Value::as_str) {
            // A terminal result frozen before an upgrade can still carry this code.
            Some("TaskStepLimitExceeded") => return "TaskStepLimitExceeded",
            Some("TaskDeadlineExceeded") => return "TaskDeadlineExceeded",
            Some("DispatchDeadlineExceeded") => return "DispatchDeadlineExceeded",
            Some("QueueCapacityExceeded") => return "QueueCapacityExceeded",
            Some("OutputQuotaExceeded") => return "OutputQuotaExceeded",
            Some("RunnerInvalidWorkflow") => return "RunnerInvalidWorkflow",
            Some("RunnerInvalidDecision") => return "RunnerInvalidDecision",
            Some("SessionQuarantined") => return "SessionQuarantined",
            Some("CanceledByUser") => return "CanceledByUser",
            _ => {}
        }
    }
    match status {
        TerminalStatus::Completed => "none",
        TerminalStatus::Failed => "RunnerFailed",
        TerminalStatus::Canceled => "RunnerCanceled",
        TerminalStatus::Rejected => "RunnerRejected",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn classifies_failures_without_logging_the_result() {
        let known = Payload::Inline(json!({"code": "TaskStepLimitExceeded"}));
        assert_eq!(terminal_reason(TerminalStatus::Failed, &known), "TaskStepLimitExceeded");
        let arbitrary = Payload::Inline(json!({"code": "secret", "message": "business result"}));
        assert_eq!(terminal_reason(TerminalStatus::Failed, &arbitrary), "RunnerFailed");
        assert_eq!(terminal_reason(TerminalStatus::Completed, &arbitrary), "none");
    }
}

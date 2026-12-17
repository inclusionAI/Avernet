use super::*;
use bcs_service_api::StateMachineMissingStartupFact as Missing;

impl CollaborationRuntime {
    pub(super) async fn converge_missing_startup(&self, run: &StateMachineRun, missing: Missing,
        preparation_error: Option<String>) -> Result<bool, CollaborationRuntimeError> {
        let now = bcs_protocol::now_ms();
        let startup_grace_required = preparation_error.is_none();
        let failure = bcs_service_api::state_machine_startup_failure(
            run, missing, now, preparation_error,
        )
        .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?;
        let session = self
            .sessions
            .get(&run.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?;
        let info = self
            .collect_terminal_run_info(run, StateMachineRunResultStatus::Failed)
            .await?;
        let result = self.build_run_result_payload(
            run,
            session.as_ref(),
            StateMachineRunResultStatus::Failed,
            StateMachineRunResultReason::StartupFailed,
            &info,
            now,
        );
        let event = self.prepare_run_terminal_event(
            run,
            StateMachineRunResultStatus::Failed,
            StateMachineRunResultReason::StartupFailed,
            &info,
            now,
        )?;
        let committed = self
            .runs
            .commit_eventful_transition(StateMachineEventfulTransition::FailRun {
                run_id: run.run_id.clone(),
                status: StateMachineRunStatus::Failed,
                error: Some(failure.error.clone()),
                completed_at_ms: now,
                event,
                result,
                startup_failure: Some(failure),
                startup_grace_required,
            })
            .await?;
        if !committed { return Ok(false); }
        self.runs.supersede_inactive_node_dispatches(&run.run_id).await?;
        // Run and its typed failure fact are committed. Session completion is
        // independent, recoverable by the existing Running Session page.
        if let Some(session) = session {
            self.recover_terminal_run_session(&session).await?;
        }
        if let Err(error) = self.deliver_run_result(&run.run_id).await {
            warn!(
                run_id = %run.run_id,
                error = %error,
                "state_machine: run result delivery deferred to recovery"
            );
        }
        warn!(run_id = %run.run_id, session_id = %run.session_id, missing = ?missing,
            "state_machine: missing original startup facts converged to Failed");
        Ok(true)
    }

    pub(super) async fn complete_missing_snapshot_session(&self, run: &StateMachineRun) -> Result<bool, CollaborationRuntimeError> {
        let saved = self.runs.get_startup_failure(&run.run_id).await?.ok_or_else(||
            CollaborationRuntimeError::InvalidRequest("Session recovery requires an immutable Run snapshot or committed startup failure".into()))?;
        if run.status != StateMachineRunStatus::Failed || saved.missing != Missing::Snapshot
            || saved.run_id != run.run_id || saved.group_id != run.group_id || saved.session_id != run.session_id
            || saved.session_activation_count != run.session_activation_count || saved.run_created_at_ms != run.created_at
            || Some(saved.failed_at_ms) != run.completed_at || run.error.as_ref() != Some(&saved.error) {
            return Err(CollaborationRuntimeError::InvalidRequest("startup failure does not match terminal Run".into()));
        }
        let Some(_) = self.complete_service_session_for_run(run, None, Some(saved.error)).await
            .map_err(|e| CollaborationRuntimeError::Internal(ServiceError::InternalError(e.to_string())))? else { return Ok(false); };
        // No original workflow snapshot exists, so do not invent terminal IM
        // content or execute/recompile today's definition during recovery.
        Ok(true)
    }
}

use super::*;
use bcs_service_api::{
    StateMachineRunResultCheckpointStatus as CheckpointStatus, StateMachineRunResultClaim,
    StateMachineRunResultOutcome as Outcome, StateMachineRunResultPayload,
    StateMachineRunResultPublishCommand, StateMachineRunResultReason,
    StateMachineRunResultStatus, STATE_MACHINE_RUN_RESULT_DEADLINE_MS,
};

/// Metadata-only facts shared by the public terminal Event and the bot-only
/// Run result notice. No artifact or raw error text enters this structure.
pub(super) struct TerminalRunInfo {
    pub workflow_name: String,
    pub failed_node_id: Option<String>,
    pub failed_attempt: Option<i32>,
    pub completed_node_ids: Vec<String>,
}

impl CollaborationRuntime {
    pub(super) async fn collect_terminal_run_info(
        &self,
        run: &StateMachineRun,
        status: StateMachineRunResultStatus,
    ) -> Result<TerminalRunInfo, CollaborationRuntimeError> {
        let nodes = self.runs.list_node_runs(&run.run_id).await?;
        let workflow_name = match self.definitions.get_run_snapshot(&run.run_id).await? {
            Some(snapshot) => snapshot.definition.name,
            None => run.definition_id.clone(),
        };
        let completed_node_ids = nodes
            .iter()
            .filter(|node| node.status == StateMachineNodeStatus::Completed)
            .map(|node| node.node_id.clone())
            .collect();
        let (failed_node_id, failed_attempt) = match status {
            StateMachineRunResultStatus::Failed => nodes
                .iter()
                .filter(|node| node.status == StateMachineNodeStatus::Failed)
                .max_by_key(|node| node.completed_at.unwrap_or(0))
                .map(|node| (Some(node.node_id.clone()), Some(node.attempt)))
                .unwrap_or((None, None)),
            StateMachineRunResultStatus::Aborted => (None, None),
        };
        Ok(TerminalRunInfo {
            workflow_name,
            failed_node_id,
            failed_attempt,
            completed_node_ids,
        })
    }

    pub(super) fn build_run_result_payload(
        &self,
        run: &StateMachineRun,
        session: Option<&Session>,
        status: StateMachineRunResultStatus,
        reason: StateMachineRunResultReason,
        info: &TerminalRunInfo,
        now: u64,
    ) -> Option<StateMachineRunResultPayload> {
        let session = session.filter(|session| session.session_kind == SessionKind::Chat)?;
        let recipient_bot_id = run.created_by.clone().filter(|id| !id.is_empty())?;
        // Keep the payload bound to the exact Session that received the Run;
        // delivery re-checks that this Bot is still a Chat participant.
        if session.group_id != run.group_id || session.id != run.session_id {
            return None;
        }
        Some(StateMachineRunResultPayload {
            run_id: run.run_id.clone(),
            group_id: run.group_id.clone(),
            session_id: run.session_id.clone(),
            recipient_bot_id,
            workflow_name: info.workflow_name.clone(),
            status,
            reason,
            failed_node_id: info.failed_node_id.clone(),
            failed_attempt: info.failed_attempt,
            completed_node_ids: info.completed_node_ids.clone(),
            created_at_ms: now,
            deadline_ms: now.saturating_add(STATE_MACHINE_RUN_RESULT_DEADLINE_MS),
        })
    }

    pub(super) fn prepare_run_terminal_event(
        &self,
        run: &StateMachineRun,
        status: StateMachineRunResultStatus,
        reason: StateMachineRunResultReason,
        info: &TerminalRunInfo,
        now: u64,
    ) -> Result<Option<bcs_service_api::port::repo::AppendEventRecord>, CollaborationRuntimeError> {
        let (event_type, suffix, time_field) = match status {
            StateMachineRunResultStatus::Failed => {
                ("state_machine.run.failed", "failed", "failed_at")
            }
            StateMachineRunResultStatus::Aborted => {
                ("state_machine.run.aborted", "aborted", "aborted_at")
            }
        };
        let mut data = BTreeMap::from([
            (
                time_field.to_string(),
                serde_json::json!(event_timestamp(now)?),
            ),
            (
                "duration_ms".to_string(),
                serde_json::json!(now.saturating_sub(run.created_at)),
            ),
            (
                "reason".to_string(),
                serde_json::json!(reason.as_str()),
            ),
            (
                "completed_node_ids".to_string(),
                serde_json::json!(info.completed_node_ids.clone()),
            ),
        ]);
        if let Some(node_id) = info.failed_node_id.as_ref() {
            data.insert("failed_node_id".to_string(), serde_json::json!(node_id));
        }
        if let Some(attempt) = info.failed_attempt {
            data.insert("failed_attempt".to_string(), serde_json::json!(attempt));
        }
        self.prepare_public_event(
            event_type,
            run,
            "state_machine.run",
            &run.run_id,
            suffix,
            None,
            None,
            now,
            data,
        )
    }

    async fn run_result_boundary_allows(
        &self,
        payload: &StateMachineRunResultPayload,
    ) -> Result<bool, CollaborationRuntimeError> {
        let Some(group) = self.groups.get(&payload.group_id).await else {
            return Ok(false);
        };
        if group.status != GroupStatus::Active {
            return Ok(false);
        }
        let session = self
            .sessions
            .get(&payload.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?;
        let Some(session) = session else {
            return Ok(false);
        };
        if session.group_id != payload.group_id
            || session.status != SessionStatus::Running
            || session.session_kind != SessionKind::Chat
        {
            return Ok(false);
        }
        Ok(session
            .participants
            .iter()
            .any(|participant| participant.is_bot() && participant.bot_uuid == payload.recipient_bot_id))
    }

    /// Deliver one Pending terminal Run result checkpoint through the shared
    /// result-publisher port (which owns Send queue admission and message
    /// identity). At most one lease owner publishes; retries are idempotent.
    pub(super) async fn deliver_run_result(
        &self,
        run_id: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let Some(checkpoint) = self.runs.get_run_result(run_id).await? else {
            return Ok(());
        };
        if checkpoint.status != CheckpointStatus::Pending {
            return Ok(());
        }
        let now = bcs_protocol::now_ms();
        let Some(claim): Option<StateMachineRunResultClaim> = self
            .runs
            .claim_run_result(
                run_id,
                Uuid::new_v4().to_string(),
                now,
                now.saturating_add(30_000),
            )
            .await?
        else {
            return Ok(());
        };
        let payload = &claim.payload;
        if !self.run_result_boundary_allows(payload).await? {
            self.runs
                .finish_run_result(&claim, Outcome::Skipped, bcs_protocol::now_ms())
                .await?;
            return Ok(());
        }
        let Some(publisher) = self.result_publisher.as_ref() else {
            // Without the composed publisher no delivery can be attempted;
            // release the lease so a configured recovery can retry later.
            self.runs.release_run_result(&claim).await?;
            return Ok(());
        };
        let command = StateMachineRunResultPublishCommand {
            run_id: payload.run_id.clone(),
            group_id: payload.group_id.clone(),
            session_id: payload.session_id.clone(),
            recipient_bot_id: payload.recipient_bot_id.clone(),
            content: payload.render_bot_message(),
            created_at_ms: payload.created_at_ms,
        };
        let remaining = claim
            .lease_until_ms
            .saturating_sub(bcs_protocol::now_ms())
            .max(1);
        let result = tokio::time::timeout(
            Duration::from_millis(remaining),
            publisher.publish_state_machine_run_result(command),
        )
        .await;
        let outcome = match result {
            Ok(Ok(bcs_service_api::StateMachineRunResultPublishOutcome::Accepted)) => {
                Outcome::Delivered
            }
            Ok(Ok(bcs_service_api::StateMachineRunResultPublishOutcome::Skipped)) => {
                Outcome::Skipped
            }
            Ok(Err(error)) => {
                self.runs.release_run_result(&claim).await?;
                return Err(CollaborationRuntimeError::InvalidRequest(format!(
                    "state-machine run result delivery failed: {error}"
                )));
            }
            Err(_) => {
                self.runs.release_run_result(&claim).await?;
                return Err(CollaborationRuntimeError::InvalidRequest(
                    "state-machine run result delivery timed out; delivery is unknown".to_string(),
                ));
            }
        };
        self.runs
            .finish_run_result(&claim, outcome, bcs_protocol::now_ms())
            .await?;
        Ok(())
    }

    pub(super) async fn recover_run_results_impl(
        &self,
        after_run_id: Option<&str>,
        limit: usize,
    ) -> Result<bcs_service_api::StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        if limit == 0 {
            return Ok(Default::default());
        }
        let ids = self
            .runs
            .list_run_results_pending(after_run_id, limit)
            .await?;
        let next_run_id = if ids.len() == limit {
            ids.last().cloned()
        } else {
            None
        };
        let mut page = bcs_service_api::StateMachineProgressionRecoveryPage {
            scanned: ids.len(),
            next_run_id,
            ..Default::default()
        };
        for run_id in ids {
            match self.deliver_run_result(&run_id).await {
                Ok(()) => page.reconciled += 1,
                Err(error) => page
                    .failures
                    .push(bcs_service_api::StateMachineProgressionRecoveryFailure {
                        run_id,
                        error: error.to_string(),
                    }),
            }
        }
        Ok(page)
    }
}

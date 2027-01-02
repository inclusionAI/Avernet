use super::*;
impl MySqlCollaborationStore {

    pub(super) async fn sql_commit_eventful_transition(
        &self,
        transition: StateMachineEventfulTransition,
    ) -> ServiceResult<bool> {
        let mut steps = Vec::new();
        let mut guarded_update = false;
        let events = state_machine_transition_events(&transition);
        match &transition {
            StateMachineEventfulTransition::AcceptHistory(command) => { steps.extend(history::accept_sql(self, command)?); }
            StateMachineEventfulTransition::FinishJudge(command) => {
                steps.extend(judge::finish_sql(self, command)?);
            }
            StateMachineEventfulTransition::StartRun {
                run_id,
                started_at_ms,
                ..
            } => {
                guarded_update = true;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_runs SET status = 'running', \
                             updated_at_ms = ?, {} WHERE env = ? AND run_id = ? \
                             AND status = 'pending' AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbValue::from(*started_at_ms),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                        ],
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
            }
            StateMachineEventfulTransition::StartBotNode {
                run_id,
                node_id,
                attempt,
                delivery_request_id,
                started_at_ms,
                ..
            } => {
                guarded_update = true;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'running', runtime_phase = 'dispatch_pending', \
                             delivery_request_id = ?, bot_delivery_run_id = NULL, outcome = NULL, \
                             responded_by = NULL, artifact_text = NULL, error_message = NULL, \
                             started_at_ms = ?, completed_at_ms = NULL, \
                             timeout_deadline_ms = CASE WHEN node_timeout_ms IS NULL THEN NULL \
                               ELSE ? + node_timeout_ms END, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status IN ('pending', 'ready', 'retry_scheduled') \
                               AND record_status = 'active' AND EXISTS ( \
                                 SELECT 1 FROM bcs_state_machine_runs r \
                                 WHERE r.env = ? AND r.run_id = ? \
                                   AND r.status = 'running' AND r.record_status = 'active' \
                               )",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbValue::from(delivery_request_id.as_str()),
                            DbValue::from(*started_at_ms),
                            DbValue::from(*started_at_ms),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                            DbValue::from(node_id.as_str()),
                            DbValue::from(*attempt),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                        ],
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
            }
            StateMachineEventfulTransition::StartHumanNode { command, .. } => {
                guarded_update = true;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'running', \
                             delivery_request_id = NULL, bot_delivery_run_id = NULL, outcome = NULL, \
                             responded_by = NULL, artifact_text = NULL, error_message = NULL, \
                             started_at_ms = ?, completed_at_ms = NULL, timeout_deadline_ms = ?, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status IN ('pending', 'ready') AND assignee_bot_id = '' \
                               AND record_status = 'active' AND EXISTS ( \
                                 SELECT 1 FROM bcs_state_machine_runs r \
                                 WHERE r.env = ? AND r.run_id = ? \
                                   AND r.status = 'running' AND r.record_status = 'active' \
                               )",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbValue::from(command.started_at_ms),
                            DbValue::from(command.timeout_deadline_ms),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(command.run_id.as_str()),
                            DbValue::from(command.node_id.as_str()),
                            DbValue::from(command.attempt),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(command.run_id.as_str()),
                        ],
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
            }
            StateMachineEventfulTransition::CompleteNode {
                run_id,
                node_id,
                attempt,
                outcome,
                artifact_text,
                responded_by,
                completed_at_ms,
                ..
            } => {
                guarded_update = true;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'completed', runtime_phase = NULL, \
                             outcome = ?, responded_by = ?, artifact_text = ?, error_message = NULL, \
                             completed_at_ms = ?, timeout_deadline_ms = NULL, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status = 'running' \
                               AND (runtime_phase IS NULL OR runtime_phase IN ('dispatch_pending', 'waiting_provider')) \
                               AND record_status = 'active' AND EXISTS ( \
                                 SELECT 1 FROM bcs_state_machine_runs r \
                                 WHERE r.env = ? AND r.run_id = ? \
                                   AND r.status = 'running' AND r.record_status = 'active' \
                               )",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbValue::from(outcome.as_str()),
                            DbValue::from(responded_by.as_deref()),
                            DbValue::from(artifact_text.as_str()),
                            DbValue::from(*completed_at_ms),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                            DbValue::from(node_id.as_str()),
                            DbValue::from(*attempt),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                        ],
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
            }
            StateMachineEventfulTransition::ScheduleNodeRetry {
                run_id,
                node_id,
                failed_attempt,
                next_attempt,
                ..
            } => {
                guarded_update = true;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'retry_scheduled', \
                             attempt = ?, delivery_request_id = NULL, bot_delivery_run_id = NULL, \
                             artifact_text = NULL, error_message = NULL, failure_action = NULL, runtime_phase = NULL, recovery_lease_owner = NULL, recovery_lease_until_ms = NULL, started_at_ms = NULL, \
                             completed_at_ms = NULL, timeout_deadline_ms = NULL, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status = 'failed' AND (failure_action IS NULL OR failure_action = 'retry') \
                               AND record_status = 'active' AND EXISTS ( \
                                 SELECT 1 FROM bcs_state_machine_runs r \
                                 WHERE r.env = ? AND r.run_id = ? \
                                   AND r.status = 'running' AND r.record_status = 'active' \
                               )",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbValue::from(*next_attempt),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                            DbValue::from(node_id.as_str()),
                            DbValue::from(*failed_attempt),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                        ],
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
            }
            StateMachineEventfulTransition::CompleteRun {
                run_id,
                output,
                completed_at_ms,
                ..
            } => {
                guarded_update = true;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_runs SET status = 'completed', output_text = ?, \
                             error_message = NULL, updated_at_ms = ?, completed_at_ms = ?, {} \
                             WHERE env = ? AND run_id = ? AND status = 'running' \
                               AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbValue::from(output.as_deref()),
                            DbValue::from(*completed_at_ms),
                            DbValue::from(*completed_at_ms),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                        ],
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
            }
        }
        for event in &events {
            let event_plan = EventAppendTransactionPlan::build(event, self.flavor, steps.len())
                .map_err(|error| {
                    ServiceError::InternalError(format!(
                        "prepare state-machine transition Event: {error}"
                    ))
                })?;
            steps.extend(event_plan.steps);
        }
        let results = self.db.transaction(steps).await.map_err(|error| {
            ServiceError::Conflict(format!(
                "state-machine transition changed concurrently: {error}"
            ))
        })?;
        if guarded_update
            && matches!(
                results.first(),
                Some(DbTransactionStepResult::Executed(executed)) if executed.affected_rows == 0
            )
        {
            return Ok(false);
        }
        Ok(true)
    }
}

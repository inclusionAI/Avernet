use super::*;

#[async_trait]
impl StateMachineRunRepoPort for MySqlCollaborationStore {
    fn run_results(&self) -> Option<&dyn bcs_service_api::port::repo::RunResultRepoPort> { Some(self) }

    async fn active_creator_node(&self, run_id: &str, creator: &str) -> ServiceResult<Option<(String, i32)>> {
        if creator.trim().is_empty() { return Ok(None); }
        // Compare identities byte-for-byte even on case-insensitive MySQL
        // schemas. Leave the indexed columns on the left unwrapped.
        let binary = match self.flavor { DbSqlFlavor::Mysql => "BINARY ", DbSqlFlavor::Sqlite => "" };
        let sql = format!(
            "SELECT n.node_id, n.attempt FROM bcs_state_machine_runs r \
             JOIN bcs_state_machine_node_runs n ON n.env = {binary}r.env AND n.run_id = {binary}r.run_id \
             WHERE r.env = {binary}? AND r.run_id = {binary}? AND r.created_by = {binary}? \
               AND r.record_status = 'active' AND r.status = 'running' \
               AND r.session_activation_count IS NULL AND r.rerun_of IS NULL \
               AND n.record_status = 'active' AND n.status = 'running' AND n.runtime_phase = 'waiting_provider' \
               AND n.assignee_bot_id = {binary}? AND TRIM(n.delivery_request_id) <> '' \
               AND n.artifact_text IS NULL LIMIT 2"
        );
        let rows = self.db.query(DbStatement::with_params(sql, vec![
            self.env.as_str().into(), run_id.into(), creator.into(), creator.into(),
        ])).await.map_err(|error| ServiceError::InternalError(format!("active creator node lookup: {error}")))?;
        let [row] = rows.as_slice() else { return Ok(None); };
        Ok(Some((db_string(row, "node_id")?, db_i32(row, "attempt")?)))
    }

    async fn completed_node_ids(&self, run_id: &str) -> ServiceResult<Vec<String>> {
        self.completed_summary(run_id).await
    }

    async fn get_node_statuses(&self, run: &str, nodes: &[String]) -> ServiceResult<BTreeMap<String, StateMachineNodeStatus>> {
        self.branch_node_statuses(run, nodes).await
    }
    async fn skip_nodes(&self, run: &str, nodes: &[String], at: u64) -> ServiceResult<bool> {
        self.skip_branch_nodes(run, nodes, at).await
    }
    async fn accept_history_message(&self, command: AcceptStateMachineHistory) -> ServiceResult<Option<StateMachineHistoryCheckpoint>> {
        let checkpoint = history::checkpoint(&self.env, command.payload.clone())?;
        Ok(self.commit_eventful_transition(StateMachineEventfulTransition::AcceptHistory(command)).await?.then_some(checkpoint))
    }
    async fn get_history_message(&self, id: &StateMachineHistoryIdentity) -> ServiceResult<Option<StateMachineHistoryCheckpoint>> { self.history_get(id).await }
    async fn list_history_messages_pending(&self, after: Option<&StateMachineHistoryCursor>, limit: usize) -> ServiceResult<StateMachineHistoryPage> { self.history_page(after, limit).await }
    async fn confirm_history_message(&self, checkpoint: &StateMachineHistoryCheckpoint, at: u64) -> ServiceResult<()> { self.history_confirm(checkpoint, at).await }

    async fn list_unrepaired_history_runs(&self, runs: &[String]) -> ServiceResult<Vec<String>> { self.unrepaired_history_runs(runs).await }
    async fn confirm_terminal_history_repair(&self, run: &str, at: u64) -> ServiceResult<()> { self.confirm_history_repair(run, at).await }
    async fn list_terminal_runs_for_cleanup(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.terminal_cleanup_candidates(after, limit).await }
    async fn cleanup_terminal_run_checkpoints(&self, run: &str, limit: usize) -> ServiceResult<usize> { self.cleanup_terminal_work(run, limit).await }
    async fn fail_missing_startup(&self, command: bcs_service_api::FailStateMachineStartup) -> ServiceResult<bool> {
        self.commit_terminal(&terminal::missing_startup(command)).await
    }
    async fn get_startup_failure(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineStartupFailure>> { self.startup_failure(run).await }
    async fn fail_missing_dispatch(&self, run: &str, node: &str, attempt: i32, now: u64) -> ServiceResult<bool> { self.fail_dispatch_gap(run, node, attempt, now).await }

    async fn save_terminal_im(&self, payload: bcs_service_api::StateMachineTerminalImPayload) -> ServiceResult<bool> { self.save_terminal_notification(payload).await }
    async fn get_terminal_im(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineTerminalImCheckpoint>> { self.get_terminal_notification(run).await }
    async fn list_terminal_im_pending(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.list_terminal_notifications(after, limit).await }
    async fn claim_terminal_im(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineTerminalImClaim>> { self.claim_terminal_notification(run, owner, now, until).await }
    async fn update_terminal_im_progress(&self, claim: &bcs_service_api::StateMachineTerminalImClaim, expected: bcs_service_api::StateMachineTerminalImProgress, next: bcs_service_api::StateMachineTerminalImProgress, now: u64) -> ServiceResult<bool> { self.update_terminal_notification(claim, expected, next, now).await }
    async fn release_terminal_im(&self, claim: &bcs_service_api::StateMachineTerminalImClaim) -> ServiceResult<bool> { self.release_terminal_notification(claim).await }
    async fn supersede_terminal_im(&self, run: &str) -> ServiceResult<bool> { self.supersede_terminal_notification(run).await }

    async fn save_chat_result(&self, payload: bcs_service_api::StateMachineChatResultPayload) -> ServiceResult<bool> { self.save_publication(payload).await }
    async fn get_chat_result(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineChatResultCheckpoint>> { self.get_publication(run).await }
    async fn claim_chat_result(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineChatResultClaim>> { self.claim_publication(run, owner, now, until).await }
    async fn begin_chat_result_send(&self, claim: &bcs_service_api::StateMachineChatResultClaim, now: u64) -> ServiceResult<bool> { self.begin_publication(claim, now).await }
    async fn finish_chat_result(&self, claim: &bcs_service_api::StateMachineChatResultClaim, outcome: bcs_service_api::StateMachineChatResultOutcome, now: u64) -> ServiceResult<bool> { self.finish_publication(claim, outcome, now).await }
    async fn expire_chat_result(&self, run: &str, now: u64) -> ServiceResult<bool> { self.expire_publication(run, now).await }
    async fn release_chat_result(&self, claim: &bcs_service_api::StateMachineChatResultClaim) -> ServiceResult<bool> { self.release_publication(claim).await }

    async fn save_node_dispatch(&self, payload: StateMachineDispatchPayload) -> ServiceResult<bool> { self.save_dispatch(payload).await }
    async fn get_node_dispatch(&self, run: &str, node: &str, attempt: i32) -> ServiceResult<Option<StateMachineDispatchCheckpoint>> { self.get_dispatch(run, node, attempt).await }
    async fn claim_node_dispatch(&self, run: &str, node: &str, attempt: i32, owner: String, now: u64, until: u64) -> ServiceResult<Option<StateMachineDispatchClaim>> { self.claim_dispatch(run, node, attempt, owner, now, until).await }
    async fn begin_node_dispatch_send(&self, claim: &StateMachineDispatchClaim, now: u64) -> ServiceResult<bool> { self.begin_dispatch_send(claim, now).await }
    async fn finish_node_dispatch(&self, claim: &StateMachineDispatchClaim, result: StateMachineDispatchResult, now: u64) -> ServiceResult<bool> { self.finish_dispatch(claim, result, now).await }
    async fn expire_node_dispatch(&self, command: FailStateMachineNodeAttempt) -> ServiceResult<bool> { self.expire_dispatch(command).await }
    async fn release_node_dispatch(&self, claim: &StateMachineDispatchClaim) -> ServiceResult<bool> { self.release_dispatch(claim).await }
    async fn supersede_inactive_node_dispatches(&self, run: &str) -> ServiceResult<()> { self.supersede_dispatches(run).await }

    async fn save_run_opening(&self, payload: bcs_service_api::StateMachineOpeningPayload) -> ServiceResult<bool> {
        self.save_opening(payload).await
    }
    async fn get_run_opening(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineOpeningCheckpoint>> {
        self.get_opening(run).await
    }
    async fn mark_run_opening_delivered(&self, run: &str, at: u64) -> ServiceResult<bool> {
        self.deliver_opening(run, at).await
    }

    async fn begin_node_judging(&self, run: &str, node: &str, attempt: i32, artifact: String, responder: Option<String>) -> ServiceResult<bool> {
        self.begin_judging(run, node, attempt, artifact, responder).await
    }
    async fn claim_node_judging(&self, run: &str, node: &str, attempt: i32, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineJudgeClaim>> {
        self.claim_judging(run, node, attempt, owner, now, until).await
    }
    async fn release_node_judging(&self, claim: &bcs_service_api::StateMachineJudgeClaim) -> ServiceResult<bool> {
        self.release_judging(claim).await
    }

    async fn commit_eventful_transition(
        &self,
        transition: StateMachineEventfulTransition,
    ) -> ServiceResult<bool> {
        self.commit_transition(transition).await
    }

    async fn create_run(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<()> {
        self.insert_run(run, nodes).await
    }

    async fn create_run_if_session_idle(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<bool> {
        self.insert_idle_run(run, nodes).await
    }

    async fn create_rerun_if_session_idle(
        &self,
        command: CreateStateMachineRerun,
    ) -> ServiceResult<CreateStateMachineRerunOutcome> {
        self.insert_idle_rerun(command).await
    }

    async fn get_direct_rerun(
        &self,
        source_run_id: &str,
    ) -> ServiceResult<Option<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} FROM bcs_state_machine_runs \
             WHERE env = ? AND rerun_of = ? AND record_status = 'active' LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(source_run_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine direct rerun get: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_run)
            .transpose()
    }

    async fn get_run(&self, run_id: &str) -> ServiceResult<Option<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} \
             FROM bcs_state_machine_runs \
             WHERE env = ? AND run_id = ? AND record_status = 'active' \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine run get: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_run)
            .transpose()
    }

    async fn list_running_runs(&self, after_run_id: Option<&str>, limit: usize) -> ServiceResult<Vec<StateMachineRun>> {
        if limit == 0 { return Ok(Vec::new()); }
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} FROM bcs_state_machine_runs \
             WHERE env = ? AND status = 'running' AND record_status = 'active' \
               AND run_id > ? ORDER BY run_id ASC LIMIT ?"
        );
        self.db.query(DbStatement::with_params(sql, vec![
            DbValue::from(self.env.as_str()), DbValue::from(after_run_id.unwrap_or("")),
            DbValue::from(limit as u64),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine progression candidates: {error}")))?
            .into_iter().map(row_to_state_machine_run).collect()
    }

    async fn list_pending_runs(&self, after_run_id: Option<&str>, limit: usize) -> ServiceResult<Vec<StateMachineRun>> {
        if limit == 0 { return Ok(Vec::new()); }
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} FROM bcs_state_machine_runs \
             WHERE env = ? AND status = 'pending' AND record_status = 'active' \
               AND run_id > ? ORDER BY run_id ASC LIMIT ?"
        );
        self.db.query(DbStatement::with_params(sql, vec![
            DbValue::from(self.env.as_str()), DbValue::from(after_run_id.unwrap_or("")),
            DbValue::from(limit as u64),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine progression candidates: {error}")))?
            .into_iter().map(row_to_state_machine_run).collect()
    }

    async fn get_run_by_session_id(
        &self,
        session_id: &str,
    ) -> ServiceResult<Option<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} \
             FROM bcs_state_machine_runs \
             WHERE env = ? AND session_id = ? AND record_status = 'active' \
             ORDER BY created_at_ms DESC, id DESC \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(session_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine run get by session: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_run)
            .transpose()
    }

    async fn list_runs_by_session_id(
        &self,
        session_id: &str,
    ) -> ServiceResult<Vec<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} \
             FROM bcs_state_machine_runs \
             WHERE env = ? AND session_id = ? AND record_status = 'active' \
             ORDER BY created_at_ms DESC, id DESC"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(session_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine runs list by session: {error}"))
            })?;
        rows.into_iter().map(row_to_state_machine_run).collect()
    }

    async fn list_node_runs(&self, run_id: &str) -> ServiceResult<Vec<StateMachineNodeRun>> {
        let sql = format!(
            "SELECT {SM_NODE_SELECT_COLS} \
             FROM bcs_state_machine_node_runs \
             WHERE env = ? AND run_id = ? AND record_status = 'active' \
             ORDER BY node_id ASC"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node list: {error}"))
            })?;
        rows.into_iter()
            .map(row_to_state_machine_node_run)
            .collect()
    }

    async fn get_node_run(
        &self,
        run_id: &str,
        node_id: &str,
    ) -> ServiceResult<Option<StateMachineNodeRun>> {
        let sql = format!(
            "SELECT {SM_NODE_SELECT_COLS} \
             FROM bcs_state_machine_node_runs \
             WHERE env = ? AND run_id = ? AND node_id = ? AND record_status = 'active' \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node get: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_node_run)
            .transpose()
    }

    async fn mark_node_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        delivery_request_id: String,
        started_at: u64,
    ) -> ServiceResult<()> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'running', attempt = ?, delivery_request_id = ?, \
                 bot_delivery_run_id = NULL, outcome = NULL, responded_by = NULL, \
                 artifact_text = NULL, \
                 error_message = NULL, failure_action = NULL, runtime_phase = NULL, started_at_ms = ?, completed_at_ms = NULL, \
                 timeout_deadline_ms = CASE \
                   WHEN node_timeout_ms IS NULL THEN NULL \
                   ELSE ? + node_timeout_ms \
                 END, \
                 {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND record_status = 'active'",
            self.flavor.set_modified_now()
        );
        self.db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(attempt),
                    DbValue::from(delivery_request_id.as_str()),
                    DbValue::from(started_at),
                    DbValue::from(started_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node mark running: {error}"))
            })?;
        Ok(())
    }

    async fn mark_node_running_if_run_active(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        delivery_request_id: String,
        started_at: u64,
    ) -> ServiceResult<bool> {
        let sql = match self.flavor {
            DbSqlFlavor::Mysql => format!(
                "UPDATE bcs_state_machine_node_runs n \
                 SET n.status = 'running', n.runtime_phase = 'dispatch_pending', n.delivery_request_id = ?, \
                     n.bot_delivery_run_id = NULL, n.outcome = NULL, \
                     n.responded_by = NULL, n.artifact_text = NULL, \
                     n.error_message = NULL, n.started_at_ms = ?, n.completed_at_ms = NULL, \
                     n.timeout_deadline_ms = CASE \
                       WHEN n.node_timeout_ms IS NULL THEN NULL \
                       ELSE ? + n.node_timeout_ms \
                     END, \
                     {} \
                 WHERE n.env = ? AND n.run_id = ? AND n.node_id = ? \
                   AND n.attempt = ? AND n.status IN ('pending', 'ready', 'retry_scheduled') \
                   AND n.record_status = 'active' \
                   AND EXISTS ( \
                     SELECT 1 FROM bcs_state_machine_runs r \
                     WHERE r.env = n.env AND r.run_id = n.run_id \
                       AND r.status = 'running' AND r.record_status = 'active' \
                   )",
                "n.gmt_modified = NOW()",
            ),
            DbSqlFlavor::Sqlite => format!(
                "UPDATE bcs_state_machine_node_runs \
                 SET status = 'running', runtime_phase = 'dispatch_pending', delivery_request_id = ?, \
                     bot_delivery_run_id = NULL, outcome = NULL, responded_by = NULL, \
                     artifact_text = NULL, \
                     error_message = NULL, started_at_ms = ?, completed_at_ms = NULL, \
                     timeout_deadline_ms = CASE \
                       WHEN node_timeout_ms IS NULL THEN NULL \
                       ELSE ? + node_timeout_ms \
                     END, \
                     {} \
                 WHERE env = ? AND run_id = ? AND node_id = ? \
                   AND attempt = ? AND status IN ('pending', 'ready', 'retry_scheduled') \
                   AND record_status = 'active' \
                   AND EXISTS ( \
                     SELECT 1 FROM bcs_state_machine_runs r \
                     WHERE r.env = bcs_state_machine_node_runs.env \
                       AND r.run_id = bcs_state_machine_node_runs.run_id \
                       AND r.status = 'running' AND r.record_status = 'active' \
                   )",
                self.flavor.set_modified_now(),
            ),
        };
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(delivery_request_id.as_str()),
                    DbValue::from(started_at),
                    DbValue::from(started_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node mark running CAS: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn complete_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        outcome: String,
        artifact_text: String,
        responded_by: Option<String>,
        completed_at: u64,
    ) -> ServiceResult<bool> {
        let statement = self.completion_statement(
            run_id, node_id, attempt, &outcome, &artifact_text, responded_by.as_deref(), completed_at,
        );
        self.update_run_child(run_id, statement).await
            .map_err(|e| ServiceError::InternalError(format!("complete Node: {e}")))
    }

    async fn mark_human_node_running_if_run_active(
        &self,
        command: MarkHumanNodeRunningCommand,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'running', delivery_request_id = NULL, \
                 bot_delivery_run_id = NULL, outcome = NULL, responded_by = NULL, \
                 artifact_text = NULL, error_message = NULL, started_at_ms = ?, \
                 completed_at_ms = NULL, timeout_deadline_ms = ?, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
               AND status IN ('pending', 'ready') AND assignee_bot_id = '' \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(command.started_at_ms),
                    DbValue::from(command.timeout_deadline_ms),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run_id),
                    DbValue::from(command.node_id),
                    DbValue::from(command.attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!(
                    "state machine human node mark running: {error}"
                ))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn record_node_artifact_if_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        artifact_text: String,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET artifact_text = ?, error_message = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' AND (runtime_phase IS NULL OR runtime_phase IN ('dispatch_pending', 'waiting_provider')) \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(artifact_text),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node record artifact: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn record_human_response_if_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        artifact_text: String,
        responded_by: String,
    ) -> ServiceResult<bool> {
        let expected_artifact = artifact_text.clone();
        let expected_responder = responded_by.clone();
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET artifact_text = ?, responded_by = ?, error_message = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' AND runtime_phase IS NULL AND artifact_text IS NULL \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(artifact_text),
                    DbValue::from(responded_by),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine human response record: {error}"))
            })?;
        if result.affected_rows > 0 {
            return Ok(true);
        }
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT {SM_NODE_SELECT_COLS} FROM bcs_state_machine_node_runs WHERE env = ? AND run_id = ? AND node_id = ? AND runtime_phase IS NULL AND record_status = 'active' \
             AND EXISTS (SELECT 1 FROM bcs_state_machine_runs r WHERE r.env = bcs_state_machine_node_runs.env AND r.run_id = bcs_state_machine_node_runs.run_id AND r.status = 'running' AND r.record_status = 'active')"),
            vec![DbValue::from(self.env.as_str()), DbValue::from(run_id), DbValue::from(node_id)],
        )).await.map_err(|error| ServiceError::InternalError(format!("human response replay: {error}")))?;
        let Some(node) = rows.into_iter().next().map(row_to_state_machine_node_run).transpose()? else {
            return Ok(false);
        };
        Ok(node.status == StateMachineNodeStatus::Running
            && node.attempt == attempt
            && node.artifact_text.as_deref() == Some(expected_artifact.as_str())
            && node.responded_by.as_deref() == Some(expected_responder.as_str()))
    }

    async fn fail_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        error: String,
        completed_at: u64,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'failed', error_message = ?, completed_at_ms = ?, \
                 timeout_deadline_ms = NULL, failure_action = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(error),
                    DbValue::from(completed_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node fail: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn fail_node_attempt_with_action(&self, command: FailStateMachineNodeAttempt) -> ServiceResult<bool> {
        let action = failure_action_name(command.action);
        // Response acceptance (including Judge input) and a disconnect must
        // compete on the same Node row, even if it still says Running.
        let human_timeout = matches!(command.guard, StateMachineFailureGuard::HumanTimeout);
        let mut params = vec![
            DbValue::from(command.error), DbValue::from(command.completed_at_ms), DbValue::from(action),
            DbValue::from(human_timeout.then_some("human_timeout")),
            DbValue::from(self.env.as_str()), DbValue::from(command.run_id.as_str()), DbValue::from(command.node_id.as_str()),
            DbValue::from(command.attempt), DbValue::from(action),
        ];
        let guard = match command.guard {
            StateMachineFailureGuard::Attempt => String::new(),
            StateMachineFailureGuard::HumanTimeout => {
                params.push(command.completed_at_ms.into());
                " AND assignee_bot_id = '' AND artifact_text IS NULL AND timeout_deadline_ms <= ?".into()
            }
            StateMachineFailureGuard::Disconnected { assignee_bot_id, delivery_request_id, dispatch_token } => {
                let operation = dispatch::key(&command.run_id, &command.node_id, command.attempt);
                params.extend([assignee_bot_id.into(), delivery_request_id.into(), operation.into(), dispatch_token.into()]);
                let (binary, target) = match self.flavor {
                    DbSqlFlavor::Mysql => ("BINARY ", "JSON_UNQUOTE(JSON_EXTRACT(c.payload_json, '$.target.kind'))"),
                    DbSqlFlavor::Sqlite => ("", "json_extract(c.payload_json, '$.target.kind')"),
                };
                format!(" AND runtime_phase = 'waiting_provider' AND artifact_text IS NULL \
                    AND {binary}assignee_bot_id = ? AND {binary}delivery_request_id = ? \
                    AND EXISTS (SELECT 1 FROM bcs_collaboration_delivery_checkpoints c \
                        WHERE c.env = bcs_state_machine_node_runs.env AND c.operation_key = ? \
                          AND c.operation_kind = 'bot_dispatch' AND c.status = 'delivered' AND c.lease_token = ? \
                          AND c.aggregate_id = bcs_state_machine_node_runs.run_id AND c.node_id = bcs_state_machine_node_runs.node_id \
                          AND c.aggregate_attempt = bcs_state_machine_node_runs.attempt AND {target} = 'web_socket')")
            }
        };
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs SET status = 'failed', error_message = ?, \
             completed_at_ms = ?, failure_action = ?, runtime_phase = ?, timeout_deadline_ms = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? AND status = 'running' \
               AND record_status = 'active' \
               AND (? = 'fail_run' OR (attempt >= 0 AND attempt < CASE WHEN max_attempts > 0 THEN max_attempts ELSE 1 END - 1)) \
               AND EXISTS (SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active'){guard}",
            self.flavor.set_modified_now(),
        );
        self.update_run_child(&command.run_id, DbStatement::with_params(sql, params)).await
            .map_err(|error| ServiceError::InternalError(format!("state machine node failure action: {error}")))
    }

    async fn get_node_attempt_failure(&self, run_id: &str, node_id: &str, attempt: i32) -> ServiceResult<Option<StateMachineNodeAttemptFailure>> {
        let sql = format!("SELECT {SM_NODE_SELECT_COLS}, failure_action, runtime_phase FROM bcs_state_machine_node_runs \
            WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? AND status = 'failed' AND record_status = 'active' LIMIT 1");
        let rows = self.db.query(DbStatement::with_params(sql, vec![DbValue::from(self.env.as_str()),
            DbValue::from(run_id), DbValue::from(node_id), DbValue::from(attempt),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine node failure read: {error}")))?;
        rows.into_iter().next().map(|row| {
            let action = match db_get_column_opt::<String>(&row, "failure_action")
                .map_err(|error| ServiceError::InternalError(error.to_string()))?.as_deref()
            {
                None => None,
                Some("retry") => Some(StateMachineFailureAction::Retry),
                Some("fail_run") => Some(StateMachineFailureAction::FailRun),
                Some(_) => return Err(ServiceError::InternalError("unknown persisted node failure action".into())),
            };
            let human_timeout = db_optional_string(&row, "runtime_phase")?.as_deref() == Some("human_timeout");
            Ok(StateMachineNodeAttemptFailure { node: row_to_state_machine_node_run(row)?, action, human_timeout })
        }).transpose()
    }

    async fn schedule_node_retry(
        &self,
        run_id: &str,
        node_id: &str,
        failed_attempt: i32,
        next_attempt: i32,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'retry_scheduled', attempt = ?, \
                 delivery_request_id = NULL, bot_delivery_run_id = NULL, \
                 artifact_text = NULL, error_message = NULL, failure_action = NULL, runtime_phase = NULL, recovery_lease_owner = NULL, recovery_lease_until_ms = NULL, started_at_ms = NULL, \
                 completed_at_ms = NULL, timeout_deadline_ms = NULL, \
                 {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'failed' AND (failure_action IS NULL OR failure_action = 'retry') \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(next_attempt),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(failed_attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node retry: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn skip_node(&self, run_id: &str, node_id: &str, skipped_at: u64) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'skipped', completed_at_ms = ?, \
                 timeout_deadline_ms = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND status IN ('pending', 'ready', 'retry_scheduled') AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(skipped_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node skip: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn update_run_status(
        &self,
        run_id: &str,
        status: StateMachineRunStatus,
        output: Option<String>,
        error: Option<String>,
        updated_at: u64,
        completed_at: Option<u64>,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_runs \
             SET status = ?, output_text = ?, error_message = ?, \
                 updated_at_ms = ?, completed_at_ms = ?, {} \
             WHERE env = ? AND run_id = ? AND record_status = 'active' \
               AND status NOT IN ('completed', 'failed', 'aborted')",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(run_status_to_str(status)),
                    DbValue::from(output.as_deref()),
                    DbValue::from(error.as_deref()),
                    DbValue::from(updated_at),
                    optional_u64_value(completed_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine run status update: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn upsert_delivery_correlation(
        &self,
        correlation: StateMachineDeliveryCorrelation,
    ) -> ServiceResult<()> {
        self.upsert_correlation(correlation).await
    }

    async fn register_delivery_alias(
        &self,
        delivery_request_id: &str,
        bot_delivery_run_id: String,
    ) -> ServiceResult<()> {
        self.register_alias(delivery_request_id, bot_delivery_run_id).await
    }

    async fn lookup_delivery_correlation(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineDeliveryCorrelation>> {
        self.lookup_correlation(run_id).await
    }

    async fn list_expired_running_node_runs(
        &self,
        now_ms: u64,
        timeout_grace_ms: u64,
        limit: usize,
    ) -> ServiceResult<Vec<StateMachineNodeRun>> {
        let sql = "SELECT n.run_id, n.node_id, n.status, n.attempt, n.node_timeout_ms, \
                          n.timeout_deadline_ms, n.max_attempts, n.assignee_bot_id, \
                          n.delivery_request_id, n.bot_delivery_run_id, n.artifact_text, \
                          n.error_message, n.started_at_ms, n.completed_at_ms \
                   FROM bcs_state_machine_node_runs n \
                   INNER JOIN bcs_state_machine_runs r \
                     ON r.env = n.env AND r.run_id = n.run_id \
                   WHERE n.env = ? AND n.status = 'running' \
                     AND n.timeout_deadline_ms IS NOT NULL \
                     AND n.timeout_deadline_ms + ? <= ? \
                     AND n.record_status = 'active' \
                     AND r.status = 'running' AND r.record_status = 'active' \
                   ORDER BY n.timeout_deadline_ms ASC, n.run_id ASC, n.node_id ASC \
                   LIMIT ?";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(timeout_grace_ms),
                    DbValue::from(now_ms),
                    DbValue::from(limit as u64),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("expired state machine node list: {error}"))
            })?;
        rows.into_iter()
            .map(row_to_state_machine_node_run)
            .collect()
    }
}

use super::*;
use bcs_service_api::application::{SessionRunStartError, SessionStateMachinePermissionSnapshot};

#[async_trait]
impl CollaborationRuntimeService for CollaborationRuntime {
    async fn validate_definition_yaml(
        &self,
        cmd: ValidateCollaborationDefinitionYamlCommand,
    ) -> Result<CollaborationDefinitionValidationOutcome, CollaborationRuntimeError> {
        Ok(validate_authoring_definition_yaml_with_instrumentation(
            cmd, &self.fixed_loop_limits, self.loop_instrumentation.as_deref(),
            self.loop_execution_enabled, self.nested_loop_execution_enabled,
        ))
    }

    async fn get_session_state_machine_permission(
        &self,
        cmd: SessionStateMachinePermissionCommand,
    ) -> Result<SessionStateMachinePermissionView, CollaborationRuntimeError> {
        self.execute_get_session_state_machine_permission(cmd).await
    }

    async fn get_session_state_machine_permission_snapshot(
        &self,
        cmd: SessionStateMachinePermissionCommand,
    ) -> Result<SessionStateMachinePermissionSnapshot, CollaborationRuntimeError> {
        let permission = self.get_session_state_machine_permission(cmd).await?;
        let active_creator_node = self.active_creator_node_for_permission(&permission).await?;
        Ok(SessionStateMachinePermissionSnapshot { permission, active_creator_node })
    }

    async fn start_session_state_machine_run(
        &self,
        cmd: StartSessionStateMachineRunCommand,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError> {
        self.start_session_state_machine_run_with_receipt(cmd).await.map_err(|failure| match failure {
            SessionRunStartError::Rejected(error) | SessionRunStartError::Unconfirmed(error) => error,
        })
    }

    async fn start_session_state_machine_run_with_receipt(
        &self,
        cmd: StartSessionStateMachineRunCommand,
    ) -> Result<StartStateMachineRunOutcome, SessionRunStartError> {
        let mut may_have_created = false;
        self.execute_start_session_state_machine_run(cmd, &mut may_have_created).await
            .map_err(|error| if may_have_created {
                SessionRunStartError::Unconfirmed(error)
            } else {
                SessionRunStartError::Rejected(error)
            })
    }

    async fn start_state_machine_run(
        &self,
        cmd: StartStateMachineRunCommand,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError> {
        self.execute_start_state_machine_run(cmd, &mut false).await
    }

    async fn get_state_machine_run(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        self.run_view(run_id).await
    }

    async fn get_creator_run_result(
        &self,
        access: CreatorRunAccess,
    ) -> Result<CreatorRunResult, CollaborationRuntimeError> {
        self.creator_result(access).await
    }

    async fn verify_creator_submission(
        &self,
        access: CreatorRunAccess,
        submission_id: &str,
    ) -> Result<CreatorSubmission, CollaborationRuntimeError> {
        self.creator_submission(access, submission_id).await
    }

    async fn rerun_state_machine_run(
        &self,
        command: RerunStateMachineCommand,
    ) -> Result<RerunStateMachineOutcome, CollaborationRuntimeError> {
        self.execute_rerun_state_machine_run(command).await
    }

    async fn get_state_machine_run_by_session_id(
        &self,
        session_id: &str,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run_by_session_id(session_id).await? else {
            return Ok(None);
        };
        self.run_view(&run.run_id).await
    }

    async fn handle_session_human_input(
        &self,
        cmd: HandleSessionHumanInputCommand,
    ) -> Result<HandleSessionHumanInputOutcome, CollaborationRuntimeError> {
        self.execute_handle_session_human_input(cmd).await
    }

    async fn respond_human_node(
        &self,
        cmd: RespondHumanNodeCommand,
    ) -> Result<RespondHumanNodeOutcome, CollaborationRuntimeError> {
        self.execute_respond_human_node(cmd).await
    }

    async fn human_input_notification_is_current(
        &self, run_id: &str, session_id: &str, node_id: &str, deadline_ms: u64,
    ) -> Result<bool, CollaborationRuntimeError> {
        if deadline_ms <= bcs_protocol::now_ms() { return Ok(false); }
        let Some(run) = self.runs.get_run(run_id).await? else { return Ok(false); };
        if run.status != StateMachineRunStatus::Running || run.session_id != session_id { return Ok(false); }
        let Some(node) = self.runs.get_node_run(run_id, node_id).await? else { return Ok(false); };
        if node.status != StateMachineNodeStatus::Running || node.artifact_text.is_some()
            || node.assignee_bot_id.is_some() || node.timeout_deadline_ms != Some(deadline_ms) { return Ok(false); }
        let session = self.sessions.get(session_id).await
            .map_err(|e| CollaborationRuntimeError::InvalidRequest(e.to_string()))?;
        Ok(session.is_some_and(|s| s.group_id == run.group_id && s.status == SessionStatus::Running
            && (s.session_kind != SessionKind::ServiceInvocation || run.session_activation_count == Some(s.activation_count))))
    }

    async fn list_pending_human_nodes(
        &self,
        cmd: ListPendingHumanNodesCommand,
    ) -> Result<Vec<PendingHumanNodeView>, CollaborationRuntimeError> {
        self.execute_list_pending_human_nodes(cmd).await
    }

    async fn get_state_machine_run_for_human(
        &self,
        cmd: HumanRunAccessCommand,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&cmd.run_id).await? else {
            return Ok(None);
        };
        self.authorize_human_for_run(&run, &cmd.caller_actor_id)
            .await?;
        self.run_view(&cmd.run_id).await
    }

    async fn get_state_machine_run_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&cmd.run_id).await? else {
            return Ok(None);
        };
        self.authorize_run_access(&run, cmd.authenticated_human.as_ref())
            .await?;
        self.run_view(&cmd.run_id).await
    }

    async fn get_state_machine_node_run_for_human(
        &self,
        cmd: HumanRunAccessCommand,
        node_id: &str,
    ) -> Result<Option<StateMachineNodeRunView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&cmd.run_id).await? else {
            return Ok(None);
        };
        self.authorize_human_for_run(&run, &cmd.caller_actor_id)
            .await?;
        self.get_state_machine_node_run(&cmd.run_id, node_id).await
    }

    async fn get_state_machine_node_run_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
        node_id: &str,
    ) -> Result<Option<StateMachineNodeRunView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&cmd.run_id).await? else {
            return Ok(None);
        };
        self.authorize_run_access(&run, cmd.authenticated_human.as_ref())
            .await?;
        self.get_state_machine_node_run(&cmd.run_id, node_id).await
    }

    async fn get_state_machine_run_graph_for_human(
        &self,
        cmd: HumanRunAccessCommand,
    ) -> Result<Option<StateMachineRunGraphView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&cmd.run_id).await? else {
            return Ok(None);
        };
        self.authorize_human_for_run(&run, &cmd.caller_actor_id)
            .await?;
        self.get_state_machine_run_graph(&cmd.run_id).await
    }

    async fn get_state_machine_run_graph_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
    ) -> Result<Option<StateMachineRunGraphView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&cmd.run_id).await? else {
            return Ok(None);
        };
        self.authorize_run_access(&run, cmd.authenticated_human.as_ref())
            .await?;
        self.get_state_machine_run_graph(&cmd.run_id).await
    }

    async fn cancel_state_machine_run_for_human(
        &self,
        cmd: HumanRunAccessCommand,
        reason: Option<String>,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        let run = self
            .runs
            .get_run(&cmd.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(cmd.run_id.clone()))?;
        self.authorize_human_for_run(&run, &cmd.caller_actor_id)
            .await?;
        if run.created_by.as_deref() != Some(cmd.caller_actor_id.as_str()) {
            return Err(CollaborationRuntimeError::Forbidden(
                "only the Human who started the run can cancel it".to_string(),
            ));
        }
        self.cancel_state_machine_run(CancelStateMachineRunCommand {
            run_id: cmd.run_id,
            reason,
        })
        .await
    }

    async fn cancel_state_machine_run_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
        reason: Option<String>,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        let run = self
            .runs
            .get_run(&cmd.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(cmd.run_id.clone()))?;
        let human_access_required = self
            .authorize_run_access(&run, cmd.authenticated_human.as_ref())
            .await?;
        if human_access_required
            && let Some(human) = cmd.authenticated_human.as_ref()
            && run.created_by.as_deref() != Some(human.actor_id.as_str())
        {
            return Err(CollaborationRuntimeError::Forbidden(
                "only the Human who started the run can cancel it".to_string(),
            ));
        }
        self.cancel_state_machine_run(CancelStateMachineRunCommand {
            run_id: cmd.run_id,
            reason,
        })
        .await
    }

    async fn get_state_machine_node_run(
        &self,
        run_id: &str,
        node_id: &str,
    ) -> Result<Option<StateMachineNodeRunView>, CollaborationRuntimeError> {
        let Some(node) = self.runs.get_node_run(run_id, node_id).await? else {
            return Ok(None);
        };
        let judge_outputs = self.judge_outputs_for_node(run_id, node_id).await?;
        let sub_status = node_sub_status(&node);
        let execution = match self.run_plan_for_view(run_id).await? {
            Some(plan) => {
                let meta = plan.node_metadata.get(node_id).ok_or_else(|| CollaborationRuntimeError::InvalidDefinition(
                    "Node is absent from its saved execution plan".into()))?;
                crate::definition::node_execution_metadata(meta)
            }
            None => None,
        };
        Ok(Some(StateMachineNodeRunView {
            node,
            execution,
            sub_status,
            judge_outputs,
        }))
    }

    async fn get_state_machine_run_graph(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineRunGraphView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(run_id).await? else {
            return Ok(None);
        };
        let loaded = self.load_run_definition_for_view(&run).await?;
        let nodes = self.runs.list_node_runs(run_id).await?;
        Ok(Some(run_graph_view(run, nodes, &loaded.execution, &loaded.definition)?))
    }

    async fn get_state_machine_session_history(
        &self,
        session_id: &str,
        limit: u64,
        before: Option<u64>,
    ) -> Result<Option<SessionHistoryResult>, CollaborationRuntimeError> {
        if limit == 0 {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "history limit must be greater than 0".to_string(),
            ));
        }
        if self.history_persistence_enabled {
            let Some(session) = self.sessions.get(session_id).await.map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string()))
            })? else { return Ok(None); };
            if session.created_at >= self.history_cutoff_timestamp {
                return self.message_store_history(&session, limit, before, None).await;
            }
        }
        let runs = self.runs.list_runs_by_session_id(session_id).await?;
        let Some(latest_run) = runs.first() else {
            return Ok(None);
        };
        let group = self.groups.get(&latest_run.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!(
                "group not found: {}",
                latest_run.group_id
            ))
        })?;
        let mut messages = Vec::new();
        for run in runs {
            messages.extend(
                self.state_machine_messages_from_snapshot(&group, &run, None)
                    .await?,
            );
        }
        let persisted = self.persisted_history_attempts(&group.id, session_id, limit, before, None).await?;
        messages = merge_state_machine_history(persisted, messages, u64::MAX);
        let messages = apply_message_window(messages, limit, before);
        let next_before = messages.iter().map(|message| message.timestamp).min();
        Ok(Some(SessionHistoryResult {
            session_id: session_id.to_string(),
            messages,
            limit,
            before,
            next_before,
        }))
    }

    async fn get_state_machine_session_history_for_view(
        &self,
        session_id: &str,
        limit: u64,
        before: Option<u64>,
        human_view: HumanMessageView,
    ) -> Result<Option<SessionHistoryResult>, CollaborationRuntimeError> {
        if human_view.scope == bcs_domain::MessageViewScope::Full {
            return self
                .get_state_machine_session_history(session_id, limit, before)
                .await;
        }
        if limit == 0 {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "history limit must be greater than 0".to_string(),
            ));
        }
        if self.history_persistence_enabled {
            let Some(session) = self.sessions.get(session_id).await.map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string()))
            })? else { return Ok(None); };
            if session.created_at >= self.history_cutoff_timestamp {
                return self.message_store_history(&session, limit, before, Some(human_view)).await;
            }
        }
        let runs = self.runs.list_runs_by_session_id(session_id).await?;
        let Some(latest_run) = runs.first() else {
            return Ok(None);
        };
        let group = self.groups.get(&latest_run.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!(
                "group not found: {}",
                latest_run.group_id
            ))
        })?;
        let mut messages = Vec::new();
        for run in runs {
            messages.extend(
                self.state_machine_messages_from_snapshot(&group, &run, Some(&human_view))
                    .await?,
            );
        }
        let persisted = self.persisted_history_attempts(&group.id, session_id, limit, before, Some(human_view)).await?;
        messages = merge_state_machine_history(persisted, messages, u64::MAX);
        let messages = apply_message_window(messages, limit, before);
        let next_before = messages.iter().map(|message| message.timestamp).min();
        Ok(Some(SessionHistoryResult {
            session_id: session_id.to_string(),
            messages,
            limit,
            before,
            next_before,
        }))
    }

    async fn cancel_state_machine_run(
        &self,
        cmd: CancelStateMachineRunCommand,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        self.abort_run(cmd, Termination::UserAborted).await
    }

    async fn lookup_delivery_correlation(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineDeliveryCorrelation>, CollaborationRuntimeError> {
        Ok(self.runs.lookup_delivery_correlation(run_id).await?)
    }

    async fn register_delivery_alias(
        &self,
        delivery_request_id: &str,
        bot_delivery_run_id: String,
    ) -> Result<(), CollaborationRuntimeError> {
        self.runs
            .register_delivery_alias(delivery_request_id, bot_delivery_run_id)
            .await?;
        Ok(())
    }

    async fn handle_bot_disconnect(
        &self,
        bot_id: &str,
        connection_id: &str,
        leadership_lost: &(dyn Fn() -> bool + Sync),
    ) -> Result<(), CollaborationRuntimeError> {
        self.reconcile_disconnected_attempts(bot_id, connection_id, leadership_lost).await
    }

    async fn handle_bot_terminal_event(
        &self,
        cmd: HandleBotTerminalEventCommand,
    ) -> Result<HandleBotTerminalEventOutcome, CollaborationRuntimeError> {
        self.execute_handle_bot_terminal_event(cmd).await
    }

    async fn process_expired_node_timeouts(
        &self,
        limit: usize,
        timeout_grace_ms: u64,
    ) -> Result<usize, CollaborationRuntimeError> {
        if limit == 0 {
            return Ok(0);
        }
        let now = bcs_protocol::now_ms();
        let expired_nodes = self
            .runs
            .list_expired_running_node_runs(now, timeout_grace_ms, limit)
            .await?;
        let mut processed = 0usize;
        let mut skipped = 0usize;
        let mut first_skipped = None;
        for node in expired_nodes {
            match self
                .process_expired_node_timeout_candidate(&node, now, timeout_grace_ms)
                .await
            {
                Ok(true) => processed += 1,
                Ok(false) => {}
                Err(error) => {
                    skipped += 1;
                    if first_skipped.is_none() {
                        first_skipped = Some((node.run_id, node.node_id, error.to_string()));
                    }
                }
            }
        }
        if let Some((run_id, node_id, error)) = first_skipped {
            warn!(
                target: "state_machine_timeout_scanner",
                event = "scanner.candidates_skipped",
                skipped,
                first_run_id = %run_id,
                first_node_id = %node_id,
                first_error = %error,
                "state-machine timeout scanner skipped unprocessable candidates"
            );
            if processed == 0 {
                // An entirely failed batch is not an idle scan. Let the
                // scheduler back off, while partial progress stays available.
                return Err(CollaborationRuntimeError::Internal(ServiceError::InternalError(
                    format!("timeout recovery made no progress; {skipped} candidates failed: {error}"),
                )));
            }
        }
        Ok(processed)
    }

    async fn recover_state_machine_history(&self, cursor: Option<String>, limit: usize)
        -> Result<bcs_service_api::StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        self.recover_history_page(cursor, limit).await
    }

    async fn recover_state_machine_progression(
        &self,
        after_run_id: Option<String>,
        limit: usize,
    ) -> Result<bcs_service_api::StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        if limit == 0 { return Ok(Default::default()); }
        let (running, pending) = tokio::try_join!(
            self.runs.list_running_runs(after_run_id.as_deref(), limit),
            self.runs.list_pending_runs(after_run_id.as_deref(), limit),
        )?;
        let mut candidates = running;
        candidates.extend(pending);
        candidates.sort_by(|left, right| left.run_id.cmp(&right.run_id));
        candidates.dedup_by(|left, right| left.run_id == right.run_id);
        candidates.truncate(limit);
        let next_run_id = if candidates.len() == limit { candidates.last().map(|run| run.run_id.clone()) } else { None };
        let mut page = bcs_service_api::StateMachineProgressionRecoveryPage {
            scanned: candidates.len(), next_run_id, ..Default::default()
        };
        for run in candidates {
            match self.recover_run_progression(&run.run_id).await {
                Ok(()) => page.reconciled += 1,
                Err(error) => page.failures.push(bcs_service_api::StateMachineProgressionRecoveryFailure {
                    run_id: run.run_id, error: error.to_string(),
                }),
            }
        }
        Ok(page)
    }

    async fn cleanup_state_machine_terminal_work(&self, after_run_id: Option<String>, limit: usize)
        -> Result<bcs_service_api::StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        // Bound both candidate history and per-Run writes, including direct callers.
        let limit = limit.min(32);
        if limit == 0 { return Ok(Default::default()); }
        let ids = self.runs.list_terminal_runs_for_cleanup(after_run_id.as_deref(), limit).await?;
        let history_repairs = if self.history_persistence_enabled {
            self.runs.list_unrepaired_history_runs(&ids).await?
        } else { Vec::new() };
        let mut page = bcs_service_api::StateMachineProgressionRecoveryPage { scanned: ids.len(),
            next_run_id: if ids.len() == limit { ids.last().cloned() } else { None }, ..Default::default() };
        for run_id in ids {
            let result = async {
                self.runs.cleanup_terminal_run_checkpoints(&run_id, 32).await?;
                if history_repairs.contains(&run_id) {
                    if let Some(run) = self.runs.get_run(&run_id).await? {
                        self.repair_existing_history(&run).await?;
                        self.runs.confirm_terminal_history_repair(&run_id, bcs_protocol::now_ms()).await?;
                    }
                }
                Ok::<_, CollaborationRuntimeError>(())
            }.await;
            match result {
                Ok(()) => page.reconciled += 1,
                Err(error) => page.failures.push(bcs_service_api::StateMachineProgressionRecoveryFailure { run_id, error: error.to_string() }),
            }
        }
        Ok(page)
    }

    async fn recover_state_machine_run_results(&self, after_run_id: Option<String>, limit: usize)
        -> Result<bcs_service_api::StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        self.recover_result_page(after_run_id, limit).await
    }

    async fn recover_state_machine_terminal_im(&self, after_run_id: Option<String>, limit: usize)
        -> Result<bcs_service_api::StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        if limit == 0 { return Ok(Default::default()); }
        let ids = self.runs.list_terminal_im_pending(after_run_id.as_deref(), limit).await?;
        let mut page = bcs_service_api::StateMachineProgressionRecoveryPage { scanned: ids.len(),
            next_run_id: if ids.len() == limit { ids.last().cloned() } else { None }, ..Default::default() };
        for run_id in ids {
            match self.resume_terminal_im(&run_id).await {
                Ok(()) => page.reconciled += 1,
                Err(error) => page.failures.push(bcs_service_api::StateMachineProgressionRecoveryFailure { run_id, error: error.to_string() }),
            }
        }
        Ok(page)
    }

    async fn recover_state_machine_sessions(
        &self,
        after_session_id: Option<String>,
        limit: usize,
    ) -> Result<bcs_service_api::StateMachineSessionRecoveryPage, CollaborationRuntimeError> {
        if limit == 0 { return Ok(Default::default()); }
        let candidates = self.sessions.list_running_service_after(after_session_id.as_deref(), limit as u64).await
            .map_err(|error| CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string())))?;
        let next_session_id = if candidates.len() == limit { candidates.last().map(|session| session.id.clone()) } else { None };
        let mut page = bcs_service_api::StateMachineSessionRecoveryPage {
            scanned: candidates.len(), next_session_id, ..Default::default()
        };
        for session in candidates {
            match self.recover_terminal_run_session(&session).await {
                Ok(true) => page.completed += 1,
                Ok(false) => {},
                Err(error) => page.failures.push(bcs_service_api::StateMachineSessionRecoveryFailure {
                    session_id: session.id, error: error.to_string(),
                }),
            }
        }
        Ok(page)
    }

    async fn upsert_definition(
        &self,
        definition: CollaborationDefinition,
    ) -> Result<(), CollaborationRuntimeError> {
        reject_explicit_participant_roles(&definition)?;
        let compiled = self.compile_for_execution(definition)?;
        self.definitions.upsert(compiled.definition).await?;
        Ok(())
    }

    async fn upsert_definition_with_source_yaml(
        &self,
        definition: CollaborationDefinition,
        source_yaml: String,
    ) -> Result<(), CollaborationRuntimeError> {
        reject_authoring_yaml_identity(&source_yaml)?;
        validate_v2_definition_input(serde_yaml::from_str(&source_yaml)
            .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?)?;
        reject_explicit_participant_roles(&definition)?;
        let compiled = self.compile_for_execution(definition)?;
        self.definitions
            .upsert_with_source_yaml(compiled.definition, source_yaml)
            .await?;
        Ok(())
    }

    async fn get_group_collaboration_definition(
        &self,
        group_id: &str,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        self.group_collaboration_definition_view(group_id).await
    }

    async fn cancel_session_runs(
        &self,
        session_id: &str,
        reason: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let mut first_error = None;
        for run in self.runs.list_runs_by_session_id(session_id).await? {
            if !matches!(
                run.status,
                StateMachineRunStatus::Pending | StateMachineRunStatus::Running
            ) {
                continue;
            }
            if let Err(error) = self
                .abort_run(CancelStateMachineRunCommand {
                    run_id: run.run_id,
                    reason: Some(reason.to_string()),
                }, Termination::SessionClosed)
                .await
            {
                if first_error.is_none() {
                    first_error = Some(error);
                }
            }
        }
        first_error.map_or(Ok(()), Err)
    }

    async fn cancel_group_runs(
        &self,
        group_id: &str,
        reason: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let sessions = self
            .sessions
            .list_by_group(group_id, None, 0, RUNTIME_CLEANUP_SESSION_LIMIT, None, None)
            .await
            .map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string()))
            })?;
        let mut first_error = None;
        for session in sessions {
            if let Err(error) = self.cancel_session_runs(&session.id, reason).await {
                if first_error.is_none() {
                    first_error = Some(error);
                }
            }
        }
        first_error.map_or(Ok(()), Err)
    }

    async fn delete_group_runtime_state(
        &self,
        group_id: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let sessions = self
            .sessions
            .list_by_group(group_id, None, 0, RUNTIME_CLEANUP_SESSION_LIMIT, None, None)
            .await
            .map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string()))
            })?;
        for session in sessions {
            self.sessions.delete(&session.id).await.map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string()))
            })?;
        }
        self.bindings.delete(group_id).await?;
        Ok(())
    }

    async fn patch_group_collaboration_definition(
        &self,
        cmd: PatchGroupCollaborationDefinitionCommand,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        self.execute_patch_group_collaboration_definition(cmd).await
    }

    async fn upgrade_group_collaboration_definition(
        &self,
        cmd: UpgradeGroupCollaborationDefinitionCommand,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        self.execute_upgrade_group_collaboration_definition(cmd).await
    }

    async fn configure_group_runtime(
        &self,
        cmd: ConfigureGroupRuntimeCommand,
    ) -> Result<ConfigureGroupRuntimeOutcome, CollaborationRuntimeError> {
        self.execute_configure_group_runtime(cmd).await
    }

}

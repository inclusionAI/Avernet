use super::*;

impl CollaborationRuntime {
    pub(super) async fn fail_run(
        &self,
        run: &StateMachineRun,
        error: String,
        cause: Termination<'_>,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        if !self.terminate_run(run, cause, Some(error.clone()), None).await? {
            return self.run_view(&run.run_id).await;
        }
        self.runs.supersede_inactive_node_dispatches(&run.run_id).await?;
        let is_chat_session = self.is_chat_session(&run.session_id).await?;
        if !is_chat_session && self.session_channel_outbound.is_some() {
            let snapshot = self.definitions.get_run_snapshot(&run.run_id).await?.ok_or_else(||
                CollaborationRuntimeError::InvalidRequest("terminal IM requires original Run snapshot".into()))?;
            self.prepare_terminal_im(run, snapshot.definition.name, StateMachineTerminalStatus::Failed, None).await?;
        }
        let (session_complete_result, _session_transitioned) =
            if is_chat_session {
                ("chat_preserved", false)
            } else {
                match self
                    .complete_service_session_for_run(run, None, Some(error.clone()))
                    .await
                {
                    Ok(Some(_)) => ("completed", true),
                    Ok(None) => ("not_running", false),
                    Err(error) => {
                        warn!(
                            run_id = %run.run_id,
                            group_id = %run.group_id,
                            session_id = %run.session_id,
                            error = %error,
                            "state_machine: failed to complete session for failed run"
                        );
                        return Err(CollaborationRuntimeError::Internal(ServiceError::InternalError(
                            format!("failed to complete Session for failed Run: {error}"),
                        )));
                    }
                }
            };
        if !is_chat_session && self.session_channel_outbound.is_some() { self.resume_terminal_im(&run.run_id).await?; }
        warn!(
            run_id = %run.run_id,
            group_id = %run.group_id,
            session_id = %run.session_id,
            definition_id = %run.definition_id,
            definition_version = run.definition_version,
            reason = cause.reason(),
            session_complete_result = %session_complete_result,
            "state_machine: run failed"
        );
        log_state_machine_run_failed(run, cause.reason(), session_complete_result);
        self.run_view(&run.run_id).await
    }

    pub(super) async fn fail_retryable_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        error: String,
        completed_at_ms: u64,
        human_timeout: bool,
    ) -> Result<bool, CollaborationRuntimeError> {
        let node = self.runs.get_node_run(run_id, node_id).await?.ok_or_else(|| {
            CollaborationRuntimeError::NodeNotFound { run_id: run_id.into(), node_id: node_id.into() }
        })?;
        if node.status != StateMachineNodeStatus::Running || node.attempt != attempt { return Ok(false); }
        let retry = attempt >= 0 && attempt.checked_add(1).is_some_and(|next| next < node.max_attempts.max(1));
        self.runs.fail_node_attempt_with_action(FailStateMachineNodeAttempt {
            run_id: run_id.into(), node_id: node_id.into(), attempt, error, completed_at_ms,
            guard: if human_timeout { StateMachineFailureGuard::HumanTimeout } else { StateMachineFailureGuard::Attempt },
            action: if retry { StateMachineFailureAction::Retry } else { StateMachineFailureAction::FailRun },
        }).await.map_err(Into::into)
    }

    pub(super) async fn resume_failed_node(
        &self,
        compiled: &CompiledStateMachine,
        group: &Group,
        run: &StateMachineRun,
        node_id: &str,
        attempt: i32,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let Some(failure) = self.runs.get_node_attempt_failure(&run.run_id, node_id, attempt).await? else {
            if self.runs.get_node_run(&run.run_id, node_id).await?.is_none() {
                return Err(CollaborationRuntimeError::NodeNotFound { run_id: run.run_id.clone(), node_id: node_id.into() });
            }
            // Another worker already retried/completed this attempt.
            return self.run_view(&run.run_id).await;
        };
        let action = failure.action.ok_or_else(|| CollaborationRuntimeError::InvalidRequest(
            "failed attempt has no saved failure action; legacy failures cannot be recovered".into(),
        ))?;
        let node = failure.node;
        self.pinned_dispatches.retire_attempt(&run.run_id, node_id, attempt);
        self.preserve_node_history(compiled, group, run, &node).await?;
        let error = node.error.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest("failed attempt has no saved error".into())
        })?;
        if node.completed_at.is_none() {
            return Err(CollaborationRuntimeError::InvalidRequest("failed attempt has no completion timestamp".into()));
        }
        let max_attempts = node.max_attempts.max(1);
        if action == StateMachineFailureAction::Retry {
            let next_attempt = attempt.checked_add(1).filter(|next| attempt >= 0 && *next < max_attempts)
                .ok_or_else(|| CollaborationRuntimeError::InvalidRequest("saved retry exceeds attempt limit".into()))?;
            let retry_at = bcs_protocol::now_ms();
            let event = self.prepare_node_event(&compiled,
                "state_machine.node.retry_scheduled",
                run,
                "state_machine.node",
                node_id,
                &format!("{node_id}:{attempt}:retry:{next_attempt}"),
                None,
                None,
                retry_at,
                BTreeMap::from([
                    ("run_id".to_string(), serde_json::json!(run.run_id.clone())),
                    ("node_id".to_string(), serde_json::json!(node_id)),
                    ("attempt".to_string(), serde_json::json!(attempt)),
                    ("next_attempt".to_string(), serde_json::json!(next_attempt)),
                    ("max_attempts".to_string(), serde_json::json!(max_attempts)),
                    (
                        "retry_at".to_string(),
                        serde_json::json!(event_timestamp(retry_at)?),
                    ),
                    ("reason".to_string(), serde_json::json!(if failure.human_timeout { "human_timeout" } else { "node_failed" })),
                ]),
            )?;
            let scheduled = match event {
                Some(event) => {
                    self.runs
                        .commit_eventful_transition(
                            StateMachineEventfulTransition::ScheduleNodeRetry {
                                run_id: run.run_id.clone(),
                                node_id: node_id.to_string(),
                                failed_attempt: attempt,
                                next_attempt,
                                event,
                            },
                        )
                        .await?
                }
                None => {
                    self.runs
                        .schedule_node_retry(&run.run_id, node_id, attempt, next_attempt)
                        .await?
                }
            };
            if scheduled {
                self.observe_loop_node(compiled, run, node_id, next_attempt, "retry_scheduled", None);
                self.events
                    .append_event(
                        &run.run_id,
                        Some(node_id),
                        Some(next_attempt),
                        "state_machine.node.retry_scheduled",
                        serde_json::json!({
                            "run_id": run.run_id.clone(),
                            "node_id": node_id,
                            "failed_attempt": attempt,
                            "next_attempt": next_attempt,
                            "max_attempts": max_attempts,
                            "reason": error,
                        }),
                        retry_at,
                    )
                    .await?;
                info!(
                    run_id = %run.run_id,
                    group_id = %run.group_id,
                    session_id = %run.session_id,
                    node_id = %node_id,
                    attempt = attempt,
                    next_attempt = next_attempt,
                    "state_machine: node retry scheduled"
                );
                self.dispatch_node(compiled, group, run, node_id).await?;
            }
            return self.run_view(&run.run_id).await;
        }
        self.fail_run(run, error, Termination::Node { id: node_id, attempt, human_timeout: failure.human_timeout }).await
    }
}

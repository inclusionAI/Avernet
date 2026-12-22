use super::*;

impl CollaborationRuntime {
    pub(super) async fn execute_handle_session_human_input(
        &self,
        cmd: HandleSessionHumanInputCommand,
    ) -> Result<HandleSessionHumanInputOutcome, CollaborationRuntimeError> {
        let group = self.groups.get(&cmd.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {}", cmd.group_id))
        })?;
        let state_machine_group = group.group_strategy == GroupStrategy::StateMachine;
        let Some(session_id) = cmd.session_id.as_deref() else {
            if state_machine_group {
                return Err(CollaborationRuntimeError::Conflict(
                    "state-machine messages require a session id".to_string(),
                ));
            }
            return Ok(HandleSessionHumanInputOutcome::NotStateMachine);
        };
        let Some(run) = self.runs.get_run_by_session_id(session_id).await? else {
            if state_machine_group {
                return Err(CollaborationRuntimeError::Conflict(
                    "state-machine session has no active run".to_string(),
                ));
            }
            return Ok(HandleSessionHumanInputOutcome::NotStateMachine);
        };
        if run.group_id != cmd.group_id {
            return Err(CollaborationRuntimeError::Conflict(
                "state-machine session does not belong to the target group".to_string(),
            ));
        }

        let pending = self
            .list_pending_human_nodes(ListPendingHumanNodesCommand {
                run_id: run.run_id.clone(),
                caller_actor_id: cmd.caller_actor_id.clone(),
            })
            .await?;
        let node = match pending.as_slice() {
            [node] => node,
            [] => {
                if !state_machine_group {
                    return Ok(HandleSessionHumanInputOutcome::NotStateMachine);
                }
                return Err(CollaborationRuntimeError::Conflict(
                    "state machine is not waiting for Human input".to_string(),
                ));
            }
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "multiple pending human_input nodes are not supported".to_string(),
                ));
            }
        };
        let response = self
            .respond_human_node(RespondHumanNodeCommand {
                run_id: run.run_id,
                node_id: node.node_id.clone(),
                caller_actor_id: cmd.caller_actor_id,
                content: cmd.content,
                source: cmd.source,
            })
            .await?;
        Ok(HandleSessionHumanInputOutcome::Consumed { response })
    }

    pub(super) async fn execute_respond_human_node(
        &self,
        cmd: RespondHumanNodeCommand,
    ) -> Result<RespondHumanNodeOutcome, CollaborationRuntimeError> {
        let content = cmd.content.trim().to_string();
        if content.is_empty() {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "human response must not be empty".to_string(),
            ));
        }
        if content.len() > MAX_HUMAN_RESPONSE_BYTES {
            return Err(CollaborationRuntimeError::InvalidRequest(format!(
                "human response exceeds {MAX_HUMAN_RESPONSE_BYTES} UTF-8 bytes"
            )));
        }

        let run = self
            .runs
            .get_run(&cmd.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(cmd.run_id.clone()))?;
        self.authorize_human_for_run(&run, &cmd.caller_actor_id)
            .await?;
        if run.status != StateMachineRunStatus::Running {
            return Err(CollaborationRuntimeError::Conflict(
                "human node is no longer accepting responses".to_string(),
            ));
        }

        let compiled = self.load_run_compiled(&run).await?;
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "runtime.kind must be state_machine".to_string(),
                ));
            }
        };
        let node_definition = state_machine.nodes.get(&cmd.node_id).ok_or_else(|| {
            CollaborationRuntimeError::NodeNotFound {
                run_id: cmd.run_id.clone(),
                node_id: cmd.node_id.clone(),
            }
        })?;
        if node_definition.kind != StateMachineNodeKind::HumanInput {
            return Err(CollaborationRuntimeError::InvalidRequest(format!(
                "node {} is not a human_input node",
                cmd.node_id
            )));
        }
        // COSEC: IM-targeted input is restricted to its frozen assignee. A
        // frontend-only node has no assignee and retains the existing rule
        // that any Present Human participant in the run session may respond.
        let caller_matches_node = match &node_definition.assignee {
            None => true,
            Some(StateMachineAssignee::RuntimeActor { actor }) => actor == &cmd.caller_actor_id,
            Some(StateMachineAssignee::BotBinding { .. }) => false,
        };
        if !caller_matches_node {
            return Err(CollaborationRuntimeError::Forbidden(
                "caller is not the HumanInput node assignee".to_string(),
            ));
        }

        let node = self
            .runs
            .get_node_run(&cmd.run_id, &cmd.node_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::NodeNotFound {
                run_id: cmd.run_id.clone(),
                node_id: cmd.node_id.clone(),
            })?;
        let now = bcs_protocol::now_ms();
        if node.status != StateMachineNodeStatus::Running
            || node
                .timeout_deadline_ms
                .is_none_or(|deadline| deadline <= now)
        {
            return Err(CollaborationRuntimeError::Conflict(
                "human node is no longer accepting responses".to_string(),
            ));
        }

        let group = self.groups.get(&run.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {}", run.group_id))
        })?;
        self.preserve_node_history(&compiled, &group, &run, &node).await?;
        if node_definition.judge.is_some() {
            let accepted = if self.history_persistence_enabled || self.has_history_output(&run, &node).await? {
                self.accept_output_history(&compiled, &group, &run, &node, &content, Some(&cmd.caller_actor_id), true).await?
            } else {
                self.runs.begin_node_judging(&run.run_id, &cmd.node_id, node.attempt,
                    content, Some(cmd.caller_actor_id)).await?
            };
            if !accepted {
                return Err(CollaborationRuntimeError::Conflict("human Judge input is already fixed".into()));
            }
            match self.resume_judging(&compiled, &group, &run, &cmd.node_id, node.attempt).await? {
                JudgingProgress::Unclaimed => return Err(CollaborationRuntimeError::Conflict("human Judge is already claimed or no longer active".into())),
                JudgingProgress::Failed(error) => return Err(CollaborationRuntimeError::JudgeUnavailable(error)),
                JudgingProgress::Completed => {}
            }
            let node = self.runs.get_node_run(&run.run_id, &cmd.node_id).await?
                .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))?;
            let run = self.runs.get_run(&run.run_id).await?
                .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))?;
            return Ok(RespondHumanNodeOutcome { node, run });
        }
        let accepted = if self.history_persistence_enabled || self.has_history_output(&run, &node).await? {
            self.accept_output_history(&compiled, &group, &run, &node, &content, Some(&cmd.caller_actor_id), false).await?
        } else { self.runs.record_human_response_if_running(
                &run.run_id,
                &cmd.node_id,
                node.attempt,
                content.clone(),
                cmd.caller_actor_id.clone(),
            )
            .await? };
        if !accepted {
            return Err(CollaborationRuntimeError::Conflict(
                "human node is no longer accepting responses".to_string(),
            ));
        }
        match self
            .evaluate_node_outcome(&compiled, &run, &cmd.node_id, node.attempt, &content)
            .await?
        {
            JudgeEvaluationResult::Outcome(outcome, _) => {
                let completed_at = bcs_protocol::now_ms();
                let completed_content = content.clone();
                let responded_by = cmd.caller_actor_id.clone();
                let event = self.prepare_node_event(&compiled,
                    "state_machine.node.completed",
                    &run,
                    "state_machine.node",
                    &cmd.node_id,
                    &format!("{}:{}:completed", cmd.node_id, node.attempt),
                    Some(&responded_by),
                    Some(EventActorType::Human),
                    completed_at,
                    BTreeMap::from([
                        ("run_id".to_string(), serde_json::json!(run.run_id.clone())),
                        (
                            "node_id".to_string(),
                            serde_json::json!(cmd.node_id.clone()),
                        ),
                        ("attempt".to_string(), serde_json::json!(node.attempt)),
                        ("outcome".to_string(), serde_json::json!(outcome.clone())),
                        (
                            "output".to_string(),
                            content_value(Value::String(completed_content.clone()))?,
                        ),
                        (
                            "completed_at".to_string(),
                            serde_json::json!(event_timestamp(completed_at)?),
                        ),
                        (
                            "duration_ms".to_string(),
                            serde_json::json!(
                                completed_at
                                    .saturating_sub(node.started_at.unwrap_or(completed_at),)
                            ),
                        ),
                    ]),
                )?;
                let completed = match event {
                    Some(event) => {
                        self.runs
                            .commit_eventful_transition(
                                StateMachineEventfulTransition::CompleteNode {
                                    run_id: run.run_id.clone(),
                                    node_id: cmd.node_id.clone(),
                                    attempt: node.attempt,
                                    outcome: outcome.clone(),
                                    artifact_text: completed_content.clone(),
                                    responded_by: Some(responded_by.clone()),
                                    completed_at_ms: completed_at,
                                    event,
                                },
                            )
                            .await?
                    }
                    None => {
                        self.runs
                            .complete_node_attempt(
                                &run.run_id,
                                &cmd.node_id,
                                node.attempt,
                                outcome.clone(),
                                content,
                                Some(cmd.caller_actor_id),
                                completed_at,
                            )
                            .await?
                    }
                };
                if !completed {
                    return Err(CollaborationRuntimeError::Conflict(
                        "human response lost the completion race".to_string(),
                    ));
                }
                self.observe_loop_node(&compiled, &run, &cmd.node_id, node.attempt, "completed", Some(&outcome));
                let view = self
                    .apply_completed_node_progression(
                        &compiled,
                        &group,
                        &run,
                        &cmd.node_id,
                        &outcome,
                        completed_at,
                    )
                    .await?;
                let node = self
                    .runs
                    .get_node_run(&run.run_id, &cmd.node_id)
                    .await?
                    .ok_or_else(|| CollaborationRuntimeError::NodeNotFound {
                        run_id: run.run_id.clone(),
                        node_id: cmd.node_id.clone(),
                    })?;
                Ok(RespondHumanNodeOutcome {
                    node,
                    run: view.run,
                })
            }
            JudgeEvaluationResult::Failed(error, _) => {
                let failed_at = bcs_protocol::now_ms();
                let failed = self
                    .fail_retryable_node_attempt(
                        &run.run_id,
                        &cmd.node_id,
                        node.attempt,
                        error.clone(),
                        failed_at,
                        false,
                    )
                    .await?;
                if !failed {
                    return Err(CollaborationRuntimeError::Conflict(
                        "human response lost the completion race".to_string(),
                    ));
                }
                self.resume_failed_node(
                    &compiled,
                    &group,
                    &run,
                    &cmd.node_id,
                    node.attempt,
                )
                .await?;
                Err(CollaborationRuntimeError::JudgeUnavailable(error))
            }
        }
    }
    pub(super) async fn execute_list_pending_human_nodes(
        &self,
        cmd: ListPendingHumanNodesCommand,
    ) -> Result<Vec<PendingHumanNodeView>, CollaborationRuntimeError> {
        let run = self
            .runs
            .get_run(&cmd.run_id)
            .await?
            .ok_or(CollaborationRuntimeError::RunNotFound(cmd.run_id.clone()))?;
        self.authorize_human_for_run(&run, &cmd.caller_actor_id)
            .await?;
        if run.status != StateMachineRunStatus::Running {
            return Ok(Vec::new());
        }
        let compiled = self.load_run_definition_for_view(&run).await?.execution;
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => return Ok(Vec::new()),
        };
        let mut pending = Vec::new();
        for node_run in self.runs.list_node_runs(&run.run_id).await? {
            if node_run.status != StateMachineNodeStatus::Running
                || node_run.artifact_text.is_some()
            {
                continue;
            }
            if !state_machine
                .nodes
                .get(&node_run.node_id)
                .is_some_and(|node| {
                    node.kind == StateMachineNodeKind::HumanInput
                        && match &node.assignee {
                            None => true,
                            Some(StateMachineAssignee::RuntimeActor { actor }) => {
                                actor == &cmd.caller_actor_id
                            }
                            Some(StateMachineAssignee::BotBinding { .. }) => false,
                        }
                })
            {
                continue;
            }
            pending.push(
                self.pending_human_node_view(&compiled, &run, &node_run)
                    .await?,
            );
        }
        pending.sort_by(|left, right| left.node_id.cmp(&right.node_id));
        Ok(pending)
    }
}

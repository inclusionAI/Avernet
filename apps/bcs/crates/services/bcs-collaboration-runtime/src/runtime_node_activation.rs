use super::*;

impl CollaborationRuntime {
    pub(super) async fn authorize_human_for_run(
        &self,
        run: &StateMachineRun,
        actor_id: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let belongs = self
            .sessions
            .belongs_to_group(&run.session_id, &run.group_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?;
        if !belongs {
            return Err(CollaborationRuntimeError::Forbidden(
                "run session does not belong to the run group".to_string(),
            ));
        }
        let session = self
            .sessions
            .get(&run.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
            .ok_or_else(|| {
                CollaborationRuntimeError::Forbidden("run session is unavailable".to_string())
            })?;
        self.sessions.authorize_collaboration(&run.session_id, actor_id).await
            .map_err(|error| match error {
                SessionUseCaseError::Internal(ServiceError::Forbidden(message)) => CollaborationRuntimeError::Forbidden(message),
                other => CollaborationRuntimeError::Internal(ServiceError::InternalError(other.to_string())),
            })?;
        let authorized = session.participants.iter().any(|participant| {
            participant.bot_uuid == actor_id
                && participant.is_human()
                && participant.effective_mode() == ParticipantMode::Present
        });
        if !authorized {
            return Err(CollaborationRuntimeError::Forbidden(
                "caller is not a present Human participant in the run session".to_string(),
            ));
        }
        Ok(())
    }

    pub(super) async fn authorize_run_access(
        &self,
        run: &StateMachineRun,
        authenticated_human: Option<&AuthenticatedHumanCaller>,
    ) -> Result<bool, CollaborationRuntimeError> {
        let compiled = self.load_run_definition_for_view(run).await?.execution;
        // COSEC: unauthenticated legacy access is retained only for Bot-only
        // runs; any run containing HumanInput remains identity-protected.
        if !compiled_has_human_input(&compiled) {
            return Ok(false);
        }
        let human = authenticated_human.ok_or(CollaborationRuntimeError::Unauthenticated)?;
        self.authorize_human_for_run(run, &human.actor_id).await?;
        Ok(true)
    }

    pub(super) async fn pending_human_node_view(
        &self,
        compiled: &CompiledStateMachine,
        run: &StateMachineRun,
        node_run: &StateMachineNodeRun,
    ) -> Result<PendingHumanNodeView, CollaborationRuntimeError> {
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "runtime.kind must be state_machine".to_string(),
                ));
            }
        };
        let node = state_machine.nodes.get(&node_run.node_id).ok_or_else(|| {
            CollaborationRuntimeError::NodeNotFound {
                run_id: run.run_id.clone(),
                node_id: node_run.node_id.clone(),
            }
        })?;
        let mut upstream_artifacts = self
            .judge_upstream_outputs(compiled, &run.run_id, &node_run.node_id)
            .await?;
        upstream_artifacts.sort_by(|left, right| left.node_id.cmp(&right.node_id));
        Ok(PendingHumanNodeView {
            node_id: node_run.node_id.clone(),
            execution: crate::definition::execution_metadata_for_node(compiled, &node_run.node_id)?,
            display_name: node.display_name.clone(),
            instruction: node.instruction.clone().unwrap_or_default(),
            response_ref: format!("{}/{}", run.run_id, node_run.node_id),
            judge_outcomes: node
                .judge
                .as_ref()
                .map(|judge| judge.outcomes.clone())
                .unwrap_or_default(),
            timeout_deadline_ms: node_run.timeout_deadline_ms,
            upstream_artifacts,
            loop_context: self.loop_context_for_node(compiled, &run.run_id, &node_run.node_id).await?,
        })
    }

    pub(super) async fn activate_human_input(
        &self,
        compiled: &CompiledStateMachine,
        group: &Group,
        run: &StateMachineRun,
        node_id: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        self.loop_context_for_node(compiled, &run.run_id, node_id).await?;
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "runtime.kind must be state_machine".to_string(),
                ));
            }
        };
        let node = state_machine.nodes.get(node_id).ok_or_else(|| {
            CollaborationRuntimeError::InvalidDefinition(format!("node not found: {node_id}"))
        })?;
        let node_run = self
            .runs
            .get_node_run(&run.run_id, node_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::NodeNotFound {
                run_id: run.run_id.clone(),
                node_id: node_id.to_string(),
            })?;
        let now = bcs_protocol::now_ms();
        let timeout_ms = node.node_timeout_ms.ok_or_else(|| {
            CollaborationRuntimeError::InvalidDefinition(format!(
                "human_input node {node_id} requires node_timeout_ms"
            ))
        })?;
        let deadline = now.saturating_add(timeout_ms);
        let assignee_id = match &node.assignee {
            Some(StateMachineAssignee::RuntimeActor { actor }) => Some(actor.as_str()),
            _ => None,
        };
        let mut data = BTreeMap::from([
            ("run_id".to_string(), serde_json::json!(run.run_id.clone())),
            ("node_id".to_string(), serde_json::json!(node_id)),
            ("attempt".to_string(), serde_json::json!(node_run.attempt)),
            (
                "predecessor_node_ids".to_string(),
                serde_json::json!(predecessor_node_ids(compiled, node_id)),
            ),
            (
                "started_at".to_string(),
                serde_json::json!(event_timestamp(now)?),
            ),
        ]);
        if let Some(assignee_id) = assignee_id {
            data.insert("assignee_id".to_string(), serde_json::json!(assignee_id));
        }
        let event = self.prepare_node_event(&compiled,
            "state_machine.node.started",
            run,
            "state_machine.node",
            node_id,
            &format!("{node_id}:{}:started", node_run.attempt),
            None,
            None,
            now,
            data,
        )?;
        let command = MarkHumanNodeRunningCommand {
            run_id: run.run_id.clone(),
            node_id: node_id.to_string(),
            attempt: node_run.attempt,
            started_at_ms: now,
            timeout_deadline_ms: deadline,
        };
        let marked = if self.history_persistence_enabled {
            self.activate_human_with_history(compiled, run, &node_run, command, event).await?
        } else { match event {
            Some(event) => {
                self.runs
                    .commit_eventful_transition(StateMachineEventfulTransition::StartHumanNode {
                        command,
                        event,
                    })
                    .await?
            }
            None => {
                self.runs
                    .mark_human_node_running_if_run_active(command)
                    .await?
            }
        }
        };
        if !marked {
            return Ok(());
        }
        self.observe_loop_node(compiled, run, node_id, node_run.attempt, "started", None);
        match self.opening_message_for_existing_run(run).await {
            Ok(opening_message) => {
                self.publish_state_machine_panel_event(group, run, &opening_message)
                    .await;
            }
            Err(error) => {
                warn!(
                    run_id = %run.run_id,
                    session_id = %run.session_id,
                    error = %error,
                    "state_machine: failed to reload opening message for frontend publication"
                );
            }
        }
        if let Err(error) = self.resume_human_ready(compiled, run, node_id).await {
            warn!(run_id = %run.run_id, node_id = %node_id, error = %error, "state_machine: human-ready channel delivery failed");
        }
        Ok(())
    }

    pub(super) async fn resume_human_ready(&self, compiled: &CompiledStateMachine, run: &StateMachineRun, node_id: &str) -> Result<(), CollaborationRuntimeError> {
        let CollaborationRuntimeDefinition::StateMachine(state_machine) = &compiled.definition.runtime else { return Ok(()); };
        let node = state_machine.nodes.get(node_id).ok_or_else(|| CollaborationRuntimeError::InvalidDefinition("missing human node".into()))?;
        if node.notification.is_none() { return Ok(()); }
        let running_node = self
            .runs
            .get_node_run(&run.run_id, node_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::NodeNotFound {
                run_id: run.run_id.clone(),
                node_id: node_id.to_string(),
            })?;
        let pending = self
            .pending_human_node_view(compiled, run, &running_node)
            .await?;

        let Some(notification) = node.notification.as_ref() else {
            return Ok(());
        };
        let assignee_actor_id = match &node.assignee {
            Some(StateMachineAssignee::RuntimeActor { actor }) => actor.clone(),
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(format!(
                    "human_input node {node_id} with notification requires runtime_actor assignee"
                )));
            }
        };
        let human_input_channel = state_machine.human_input_channel.as_ref().ok_or_else(|| {
            CollaborationRuntimeError::InvalidDefinition(format!(
                "human_input node {node_id} with notification requires state_machine.human_input_channel"
            ))
        })?;
        let Some(outbound) = self.session_channel_outbound.as_ref() else {
            return Ok(());
        };
        let event = HumanInputReadyEvent {
            event_id: format!("human-ready:{}:{}", run.run_id, node_id),
            group_id: run.group_id.clone(),
            session_id: run.session_id.clone(),
            run_id: run.run_id.clone(),
            node_id: node_id.to_string(),
            execution: pending.execution.clone(),
            display_name: pending.display_name,
            instruction: pending.instruction,
            assignee_actor_id,
            channel_type: human_input_channel.channel_type.clone(),
            notification_mode: notification.mode,
            fixed_group_conversation_id: human_input_channel
                .fixed_group
                .as_ref()
                .map(|group| group.conversation_id.clone()),
            response_ref: pending.response_ref,
            upstream_artifacts: pending.upstream_artifacts,
            judge_outcomes: pending.judge_outcomes,
            timeout_deadline_ms: pending.timeout_deadline_ms,
            loop_context: pending.loop_context,
        };
        if !self.human_input_notification_is_current(&run.run_id, &run.session_id, node_id,
            running_node.timeout_deadline_ms.ok_or_else(|| CollaborationRuntimeError::InvalidRequest("human node has no original deadline".into()))?).await? { return Ok(()); }
        outbound.publish_human_input_ready(event).await?;
        Ok(())
    }

    pub(super) async fn dispatch_node(
        &self,
        compiled: &CompiledStateMachine,
        group: &Group,
        run: &StateMachineRun,
        node_id: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "runtime.kind must be state_machine".to_string(),
                ));
            }
        };
        let node_definition = state_machine.nodes.get(node_id).ok_or_else(|| {
            CollaborationRuntimeError::InvalidDefinition(format!("node not found: {node_id}"))
        })?;
        match node_definition.kind {
            StateMachineNodeKind::HumanInput => {
                return self
                    .activate_human_input(compiled, group, run, node_id)
                    .await;
            }
            StateMachineNodeKind::BotTask => {}
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(format!(
                    "node {node_id} kind is not supported"
                )));
            }
        }
        let node_run = self
            .runs
            .get_node_run(&run.run_id, node_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))?;
        let attempt = node_run.attempt;
        let prompt = self.build_node_prompt(compiled, run, node_id).await?;
        let assignee_bot_id = node_run
            .assignee_bot_id
            .clone()
            .filter(|bot_id| !bot_id.trim().is_empty())
            .ok_or_else(|| {
                CollaborationRuntimeError::InvalidDefinition(format!(
                    "bot task node {node_id} has no assignee_bot_id"
                ))
            })?;
        let delivery_request_id = format!("smnode-{}-{}-{}", run.run_id, node_id, attempt);
        let started_at = bcs_protocol::now_ms();
        let event = self.prepare_node_event(&compiled,
            "state_machine.node.started",
            run,
            "state_machine.node",
            node_id,
            &format!("{node_id}:{attempt}:started"),
            Some(&assignee_bot_id),
            Some(EventActorType::Bot),
            started_at,
            BTreeMap::from([
                ("run_id".to_string(), serde_json::json!(run.run_id.clone())),
                ("node_id".to_string(), serde_json::json!(node_id)),
                ("attempt".to_string(), serde_json::json!(attempt)),
                (
                    "predecessor_node_ids".to_string(),
                    serde_json::json!(predecessor_node_ids(compiled, node_id)),
                ),
                (
                    "assignee_id".to_string(),
                    serde_json::json!(assignee_bot_id.clone()),
                ),
                (
                    "started_at".to_string(),
                    serde_json::json!(event_timestamp(started_at)?),
                ),
            ]),
        )?;
        let marked = match event {
            Some(event) => {
                self.runs
                    .commit_eventful_transition(StateMachineEventfulTransition::StartBotNode {
                        run_id: run.run_id.clone(),
                        node_id: node_id.to_string(),
                        attempt,
                        delivery_request_id: delivery_request_id.clone(),
                        started_at_ms: started_at,
                        event,
                    })
                    .await?
            }
            None => {
                self.runs
                    .mark_node_running_if_run_active(
                        &run.run_id,
                        node_id,
                        attempt,
                        delivery_request_id.clone(),
                        started_at,
                    )
                    .await?
            }
        };
        if !marked {
            return Ok(());
        }
        self.observe_loop_node(compiled, run, node_id, attempt, "started", None);
        let payload = match self.prepare_node_dispatch(group, run, &node_run, prompt, started_at).await {
            Ok(payload) => payload,
            Err(error) => {
                self.fail_dispatched_node(compiled, group, run, node_id, attempt, error.to_string()).await?;
                return Err(error);
            }
        };
        if !self.runs.save_node_dispatch(payload).await? {
            if !self.progression_run_is_active(&run.run_id).await? { return Ok(()); }
            return Err(CollaborationRuntimeError::Conflict("Node no longer accepts a dispatch checkpoint".into()));
        }
        self.resume_node_dispatch(compiled, group, run, node_id, attempt).await
    }

    pub(super) async fn fail_dispatched_node(
        &self,
        _compiled: &CompiledStateMachine,
        _group: &Group,
        run: &StateMachineRun,
        node_id: &str,
        attempt: i32,
        error: String,
    ) -> Result<(), CollaborationRuntimeError> {
        let now = bcs_protocol::now_ms();
        if self.runs.fail_node_attempt_with_action(FailStateMachineNodeAttempt {
            run_id: run.run_id.clone(), node_id: node_id.to_string(), attempt, guard: StateMachineFailureGuard::Attempt,
            error: error.clone(), completed_at_ms: now, action: StateMachineFailureAction::FailRun,
        }).await? {
            self.fail_run(run, error, Termination::Node { id: node_id, attempt, human_timeout: false }).await?;
        }
        Ok(())
    }

    pub(super) async fn loop_context_for_node(
        &self,
        compiled: &CompiledStateMachine,
        run_id: &str,
        node_id: &str,
    ) -> Result<Option<bcs_domain::LoopContext>, CollaborationRuntimeError> {
        let Some(plan) = &compiled.execution_plan else { return Ok(None); };
        let meta = plan.node_metadata.get(node_id).ok_or_else(|| {
            CollaborationRuntimeError::Internal(ServiceError::InternalError("missing execution node mapping".into()))
        })?;
        let previous = match &meta.previous_result_node_id {
            Some(id) => self.runs.get_node_run(run_id, id).await?,
            None => None,
        };
        crate::loop_context::build_loop_context(plan, run_id, node_id, previous.as_ref())
    }

    pub(super) async fn build_node_prompt(
        &self,
        compiled: &CompiledStateMachine,
        run: &StateMachineRun,
        node_id: &str,
    ) -> Result<String, CollaborationRuntimeError> {
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "runtime.kind must be state_machine".to_string(),
                ));
            }
        };
        let node = state_machine.nodes.get(node_id).ok_or_else(|| {
            CollaborationRuntimeError::InvalidDefinition(format!("node not found: {node_id}"))
        })?;
        let upstream_ids = compiled
            .upstreams
            .get(node_id)
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        let mut upstream_text = String::new();
        for upstream_id in upstream_ids {
            if let Some(upstream_run) = self.runs.get_node_run(&run.run_id, upstream_id).await? {
                if !crate::loop_context::projects_upstream_artifact(compiled.execution_plan.as_ref(), node_id, &upstream_run) {
                    continue;
                }
                if let Some(text) = upstream_run.artifact_text {
                    upstream_text.push_str(&format!("\n[{upstream_id}]\n{text}\n"));
                }
            }
        }
        let input =
            serde_json::to_string_pretty(&run.input).unwrap_or_else(|_| run.input.to_string());
        let loop_block = self.loop_context_for_node(compiled, &run.run_id, node_id).await?
            .map(|context| format!("{}\n\n", crate::loop_context::render_loop_context(&context)))
            .unwrap_or_default();
        Ok(format!(
            "[State Machine Task]\nnode_id: {node_id}\ndisplay_name: {}\n\n[Input]\n{input}\n\n{loop_block}[Upstream Outputs]{}\n\n[Instruction]\n{}",
            node.display_name,
            if upstream_text.is_empty() {
                "\n(none)\n".to_string()
            } else {
                upstream_text
            },
            node.instruction.as_deref().unwrap_or("")
        ))
    }
}

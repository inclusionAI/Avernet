use super::*;

impl CollaborationRuntime {
    pub(super) async fn publish_state_machine_panel_event(
        &self,
        group: &Group,
        run: &StateMachineRun,
        opening_message: &RenderedOpeningMessage,
    ) {
        let Some(frontend_delivery) = self.frontend_delivery.as_ref() else {
            return;
        };
        let content = opening_message.content.clone();
        let metadata = state_machine_panel_metadata(run, opening_message.component.as_deref());
        let payload = serde_json::json!({
            "run_id": run.run_id.clone(),
            "bcs_group_id": group.id.clone(),
            "bcs_session_id": run.session_id.clone(),
            "state": "final",
            "role": "assistant",
            "sender": BCS_STATE_MACHINE_MESSAGE_SENDER,
            "content": content.clone(),
            "message_type": "bot",
            "bot_name": BCS_STATE_MACHINE_MESSAGE_SENDER_NAME,
            "metadata": metadata,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": content}],
                "timestamp": run.created_at,
            },
        });
        let frame = serde_json::json!({
            "type": "event",
            "event": "chat",
            "payload": payload.clone(),
            "group_id": group.id.clone(),
            "bot_uuid": BCS_STATE_MACHINE_MESSAGE_SENDER,
        });
        let fallback = BcsFrame::Event(EventFrame::new("chat", Some(payload), None));
        let publish_result = tokio::time::timeout(
            Duration::from_millis(500),
            frontend_delivery.publish(FrontendDeliveryCommand {
                target: FrontendDeliveryTarget::Session {
                    session_id: run.session_id.clone(),
                },
                event_json: frame.to_string(),
                delivery_kind: FrontendDeliveryKind::WorkbenchEvent,
                run_fallback: Some(RunFallbackDelivery {
                    run_id: run.run_id.clone(),
                    session_id: run.session_id.clone(),
                    event_json: serde_json::to_string(&fallback)
                        .unwrap_or_else(|_| frame.to_string()),
                }),
                exclude_conn_id: None,
                visibility_domain: MessageVisibilityDomain::StateMachine,
                audience: Some(MessageAudience::Public),
                // State-machine panel events authorize per event
                // against current facts (v1 boundary: SM runs are
                // not yet bound into operation permits).
                operation_id: None,
                terminal: false,
                run_id: None,
            }),
        )
        .await;
        match publish_result {
            Ok(Ok(_)) => {}
            Ok(Err(error)) => {
                warn!(
                    run_id = %run.run_id,
                    session_id = %run.session_id,
                    error = %error,
                    "state_machine: failed to publish panel event to frontend"
                );
            }
            Err(_) => {
                warn!(
                    run_id = %run.run_id,
                    session_id = %run.session_id,
                    "state_machine: timed out publishing panel event to frontend"
                );
            }
        }
    }

    pub(super) async fn persist_state_machine_panel_message(
        &self,
        run: &StateMachineRun,
        opening_message: &RenderedOpeningMessage,
    ) -> Result<(), CollaborationRuntimeError> {
        let Some(message_repo) = self.message_repo.as_ref() else {
            return Err(CollaborationRuntimeError::Internal(
                ServiceError::InvalidOperation {
                    message: "state-machine panel message repository is not configured".to_string(),
                    request_id: None,
                },
            ));
        };
        let message_id = format!("{}:000-panel", run.run_id);
        let expected_content = serde_json::json!({
                    "text": opening_message.content,
                    "bot_name": BCS_STATE_MACHINE_MESSAGE_SENDER_NAME,
                    "metadata": state_machine_panel_metadata(
                        run,
                        opening_message.component.as_deref(),
                    ),
                });
        let saved = message_repo
            .append_message_with_id(message_id.clone(), NewMessage {
                group_id: run.group_id.clone(),
                session_id: run.session_id.clone(),
                sender_id: BCS_STATE_MACHINE_MESSAGE_SENDER.to_string(),
                sender_type: SenderType::Bot,
                message_type: STATE_MACHINE_PANEL_MESSAGE_TYPE.to_string(),
                content: expected_content.clone(),
                client_msg_id: Some(message_id.clone()),
                owner_bot_id: None,
                created_at: run.created_at,
                run_id: run.run_id.clone(),
                visibility_domain: MessageVisibilityDomain::StateMachine,
                audience: Some(MessageAudience::Public),
            })
            .await
            .map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(format!(
                    "state-machine panel history persistence failed: {error}"
                )))
            })?;
        if saved.group_id != run.group_id || saved.session_id != run.session_id || saved.run_id != run.run_id
            || saved.sender_id != BCS_STATE_MACHINE_MESSAGE_SENDER || saved.message_type != STATE_MACHINE_PANEL_MESSAGE_TYPE
            || saved.client_msg_id.as_deref() != Some(message_id.as_str()) || saved.content != expected_content
            || saved.visibility_domain != Some(MessageVisibilityDomain::StateMachine) || saved.audience != Some(MessageAudience::Public)
            || saved.sender_type != SenderType::Bot || saved.created_at != run.created_at {
            return Err(CollaborationRuntimeError::Conflict("opening history does not match its immutable checkpoint".into()));
        }
        Ok(())
    }

    pub(super) async fn persisted_state_machine_opening_message(
        &self,
        run: &StateMachineRun,
    ) -> Result<Option<RenderedOpeningMessage>, CollaborationRuntimeError> {
        let Some(message_repo) = self.message_repo.as_ref() else {
            return Ok(None);
        };
        let page = message_repo
            .query_messages(MessageQuery {
                group_id: run.group_id.clone(),
                session_id: run.session_id.clone(),
                cursor: None,
                limit: 1_000,
                keyword: None,
                sender_id: Some(BCS_STATE_MACHINE_MESSAGE_SENDER.to_string()),
                message_type: Some(STATE_MACHINE_PANEL_MESSAGE_TYPE.to_string()),
                owner_filter: MessageOwnerFilter::Any,
                time_range: Some((run.created_at, run.created_at)),
                visible_from_seq: None,
                human_view: None,
            })
            .await
            .map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(format!(
                    "state-machine opening message load failed: {error}"
                )))
            })?;
        let expected_client_msg_id = format!("{}:000-panel", run.run_id);
        Ok(page
            .messages
            .into_iter()
            .find(|message| {
                message.run_id == run.run_id
                    || message.client_msg_id.as_deref() == Some(expected_client_msg_id.as_str())
            })
            .map(|message| {
                let content = message
                    .content
                    .get("text")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string();
                let component = message
                    .content
                    .pointer("/metadata/state_machine/component")
                    .and_then(Value::as_str)
                    .map(str::to_string);
                RenderedOpeningMessage { content, component }
            }))
    }

    pub(super) async fn opening_message_for_existing_run(
        &self,
        run: &StateMachineRun,
    ) -> Result<RenderedOpeningMessage, CollaborationRuntimeError> {
        if let Some(saved) = self.runs.get_run_opening(&run.run_id).await? {
            return self.opening_from_payload(run, &saved.payload);
        }
        if let Some(message) = self.persisted_state_machine_opening_message(run).await? {
            return Ok(message);
        }
        Err(CollaborationRuntimeError::InvalidRequest("Run has no persisted opening payload or history".into()))
    }

    pub(super) async fn resume_materialized_rerun(
        &self,
        compiled: &CompiledStateMachine,
        group: &Group,
        mut run: StateMachineRun,
        opening_message: &RenderedOpeningMessage,
        created: bool,
    ) -> Result<RerunStateMachineOutcome, CollaborationRuntimeError> {
        if !matches!(run.status, StateMachineRunStatus::Pending | StateMachineRunStatus::Running) {
            let view = self.run_view(&run.run_id).await?.ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))?;
            return Ok(RerunStateMachineOutcome { view, created });
        }
        if let Err(error) = self.save_opening_payload(&run, opening_message).await {
            self.fail_run(&run, error.to_string(), Termination::Startup).await?;
            return Err(error);
        }
        self.ensure_materialized_run_started(&mut run).await?;

        if run.status != StateMachineRunStatus::Running {
            let view = self
                .run_view(&run.run_id)
                .await?
                .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))?;
            return Ok(RerunStateMachineOutcome { view, created });
        }

        if let Err(error) = self
            .persist_saved_opening(&run)
            .await
        {
            self.fail_run(&run, error.to_string(), Termination::Startup).await?;
            return Err(error);
        }
        self.publish_state_machine_panel_event(group, &run, opening_message)
            .await;
        for node_id in &compiled.initial_nodes {
            self.dispatch_node(compiled, group, &run, node_id).await?;
        }
        let view = self
            .run_view(&run.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))?;
        Ok(RerunStateMachineOutcome { view, created })
    }

    pub(super) async fn publish_state_machine_bot_event(
        &self,
        run: &StateMachineRun,
        bot_id: &str,
        delivery_run_id: &str,
        event_type: &str,
        event_payload: &Value,
        state: &ChatEventState,
    ) {
        let Some(frontend_delivery) = self.frontend_delivery.as_ref() else {
            return;
        };
        let frontend_event = workbench_event_name(event_type, state);
        let payload = normalize_state_machine_event_payload(
            event_payload,
            &run.group_id,
            &run.session_id,
            delivery_run_id,
            state,
        );
        let frame = serde_json::json!({
            "type": "event",
            "event": frontend_event,
            "payload": payload.clone(),
            "group_id": run.group_id.clone(),
            "bot_uuid": bot_id,
        });
        let fallback =
            BcsFrame::Event(EventFrame::new(event_type.to_string(), Some(payload), None));
        if let Err(error) = frontend_delivery
            .publish(FrontendDeliveryCommand {
                target: FrontendDeliveryTarget::Session {
                    session_id: run.session_id.clone(),
                },
                event_json: frame.to_string(),
                delivery_kind: FrontendDeliveryKind::WorkbenchEvent,
                run_fallback: Some(RunFallbackDelivery {
                    run_id: delivery_run_id.to_string(),
                    session_id: run.session_id.clone(),
                    event_json: serde_json::to_string(&fallback)
                        .unwrap_or_else(|_| frame.to_string()),
                }),
                exclude_conn_id: None,
                visibility_domain: MessageVisibilityDomain::StateMachine,
                audience: Some(MessageAudience::FullOnly),
                // State-machine bot events authorize per event
                // against current facts (v1 boundary: SM runs are
                // not yet bound into operation permits).
                operation_id: None,
                terminal: false,
                run_id: None,
            })
            .await
        {
            warn!(
                run_id = %run.run_id,
                bot_delivery_run_id = %delivery_run_id,
                session_id = %run.session_id,
                bot_id = %bot_id,
                error = %error,
                "state_machine: failed to publish bot event to frontend"
            );
        }
    }

    pub(super) async fn group_collaboration_definition_view(
        &self,
        group_id: &str,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        self.groups.get(group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {group_id}"))
        })?;
        let binding = self.bindings.get(group_id).await?;
        let participant_bindings = binding
            .as_ref()
            .map(|binding| binding.participant_bindings.clone())
            .unwrap_or_default();
        let default_definition = binding
            .as_ref()
            .and_then(|binding| binding.default_definition.clone());
        let Some(definition_ref) = default_definition.clone() else {
            return Ok(GroupCollaborationDefinitionView {
                group_id: group_id.to_string(),
                default_definition: None,
                definition: None,
                definition_yaml: None,
                yaml_source: DefinitionYamlSource::NoDefinition,
                participant_bindings,
            });
        };
        let record = self
            .definitions
            .get_record(&definition_ref.id, definition_ref.version)
            .await?
            .ok_or_else(|| {
                CollaborationRuntimeError::DefinitionNotFound(
                    definition_ref.id.clone(),
                    definition_ref.version,
                )
            })?;
        let (definition_yaml, yaml_source) = definition_yaml_for_record(&record);
        Ok(GroupCollaborationDefinitionView {
            group_id: group_id.to_string(),
            default_definition,
            definition: Some(record.definition),
            definition_yaml,
            yaml_source,
            participant_bindings,
        })
    }

    pub(super) async fn load_run_compiled(
        &self,
        run: &StateMachineRun,
    ) -> Result<CompiledStateMachine, CollaborationRuntimeError> {
        let loaded = self.load_run_definition_for_view(run).await?;
        if loaded.plan.is_some() && !self.loop_execution_enabled {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "v2 execution is disabled until runtime and recovery support is enabled".into(),
            ));
        }
        Ok(loaded.execution)
    }

    /// Read-only projections do not enable execution or depend on current limits.
    pub(super) async fn load_run_definition_for_view(
        &self,
        run: &StateMachineRun,
    ) -> Result<crate::fixed_loop::CompiledAuthoringDefinition, CollaborationRuntimeError> {
        match self.definitions.get_run_snapshot(&run.run_id).await? {
            Some(snapshot) => crate::snapshot::load_state_machine_snapshot(snapshot),
            None => {
                let definition = self
                    .definitions
                    .get(&run.definition_id, run.definition_version)
                    .await?
                    .ok_or_else(|| {
                        CollaborationRuntimeError::DefinitionNotFound(
                            run.definition_id.clone(),
                            run.definition_version,
                        )
                    })?;
                if matches!(&definition.runtime,
                    CollaborationRuntimeDefinition::StateMachine(machine) if machine.version == 2)
                {
                    return Err(CollaborationRuntimeError::Internal(ServiceError::InternalError(
                        "v2 Run has no immutable snapshot; recompilation is forbidden".into(),
                    )));
                }
                let execution = validate_definition(definition)?;
                Ok(crate::fixed_loop::CompiledAuthoringDefinition {
                    definition: execution.definition.clone(), execution, plan: None,
                })
            }
        }
    }

    pub(super) async fn run_plan_for_view(&self, run_id: &str) -> Result<Option<bcs_domain::StateMachineExecutionPlan>, CollaborationRuntimeError> {
        let Some(snapshot) = self.definitions.get_run_snapshot(run_id).await? else {
            // Legacy Run/Node queries were available before snapshots existed.
            return Ok(None);
        };
        if snapshot.execution_plan.is_none() && matches!(&snapshot.definition.runtime,
            CollaborationRuntimeDefinition::StateMachine(machine) if machine.version == 1)
        {
            return Ok(None);
        }
        Ok(crate::snapshot::load_state_machine_snapshot(snapshot)?.plan)
    }

    pub(super) async fn state_machine_panel_message(
        &self,
        run: &StateMachineRun,
    ) -> Result<GroupMessage, CollaborationRuntimeError> {
        let opening_message = self.opening_message_for_existing_run(run).await?;
        let RenderedOpeningMessage { content, component } = opening_message;
        Ok(GroupMessage {
            id: format!("{}:000-panel", run.run_id),
            timestamp: run.created_at,
            sender: BCS_STATE_MACHINE_MESSAGE_SENDER.to_string(),
            content,
            message_type: GroupMessageType::Bot,
            bot_name: Some(BCS_STATE_MACHINE_MESSAGE_SENDER_NAME.to_string()),
            role: MessageRole::Assistant,
            history_meta: None,
            metadata: Some(state_machine_panel_metadata(run, component.as_deref())),
            run_id: String::new(),
            attachments: None,
        })
    }

    pub(super) async fn state_machine_messages_from_snapshot(
        &self,
        group: &Group,
        run: &StateMachineRun,
        human_view: Option<&HumanMessageView>,
    ) -> Result<Vec<GroupMessage>, CollaborationRuntimeError> {
        let nodes = self.runs.list_node_runs(&run.run_id).await?;
        let compiled = self.load_run_definition_for_view(run).await?.execution;
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(
                    "runtime.kind must be state_machine".to_string(),
                ));
            }
        };
        let session = match self.sessions.get(&run.session_id).await {
            Ok(session) => session,
            Err(error) => {
                warn!(
                    session_id = %run.session_id,
                    error = %error,
                    "state_machine: failed to load session participant names"
                );
                None
            }
        };
        let panel_key = format!("{}:000-panel", run.run_id);
        let saved_messages = if let Some(repo) = self.message_repo.as_ref() {
            let mut keys = BTreeSet::from([panel_key.clone(), physical_message_id(&panel_key)]);
            for node in &nodes {
                if node.artifact_text.is_some() {
                    keys.extend([output_message_id(node), output_message_key(node)]);
                }
                if node.started_at.is_some() && state_machine.nodes.get(&node.node_id)
                    .is_some_and(|definition| definition.kind == StateMachineNodeKind::HumanInput) {
                    let prompt = format!("{}:{}:{}:human-input-prompt", run.run_id, node.node_id, node.attempt);
                    keys.extend([physical_message_id(&prompt), prompt]);
                }
            }
            let saved = repo.get_state_machine_messages_by_keys(&run.session_id, &keys.into_iter().collect::<Vec<_>>())
                .await.map_err(message_history_error)?;
            let mut by_key = BTreeMap::new();
            for message in saved {
                if message.group_id != run.group_id || message.run_id != run.run_id {
                    return Err(CollaborationRuntimeError::Conflict("history identity mismatch".into()));
                }
                if let Some(key) = &message.client_msg_id {
                    by_key.entry(key.clone()).or_insert_with(|| message.clone());
                }
                by_key.entry(message.message_id.clone()).or_insert(message);
            }
            by_key
        } else { BTreeMap::new() };
        let mut messages = Vec::new();
        if let Some(saved) = saved_messages.get(&panel_key).or_else(|| saved_messages.get(&physical_message_id(&panel_key))) {
            if human_view.is_none_or(|view| view.allows(saved)) {
                messages.extend(project_state_machine_message(saved));
            }
        } else {
            messages.push(self.state_machine_panel_message(run).await?);
        }
        for node in nodes {
            let node_definition = state_machine.nodes.get(&node.node_id).ok_or_else(|| {
                CollaborationRuntimeError::NodeNotFound {
                    run_id: run.run_id.clone(),
                    node_id: node.node_id.clone(),
                }
            })?;
            let prompt_key = format!("{}:{}:{}:human-input-prompt", run.run_id, node.node_id, node.attempt);
            if let Some(saved) = saved_messages.get(&prompt_key).or_else(|| saved_messages.get(&physical_message_id(&prompt_key))) {
                if human_view.is_some_and(|view| view.scope == bcs_domain::MessageViewScope::Participant && view.allows(saved)) {
                    messages.extend(project_state_machine_message(saved));
                }
            } else if node_definition.kind == StateMachineNodeKind::HumanInput
                && node.started_at.is_some()
                && human_view
                    .is_some_and(|view| view.scope == bcs_domain::MessageViewScope::Participant)
            {
                let session = session.as_ref().ok_or_else(|| {
                    CollaborationRuntimeError::InvalidRequest(format!(
                        "session not found: {}",
                        run.session_id
                    ))
                })?;
                let prompt_actor_ids = human_input_prompt_actor_ids(node_definition, session)?;
                let audience = MessageAudience::directed(prompt_actor_ids.iter().cloned())
                    .map_err(|error| {
                        CollaborationRuntimeError::InvalidDefinition(format!(
                            "HumanInput prompt audience is invalid: {error}"
                        ))
                    })?;
                let prompt_is_visible = human_view.is_none_or(|view| {
                    view.allows_artifact(MessageVisibilityDomain::StateMachine, Some(&audience))
                });
                if prompt_is_visible {
                    let pending = self.pending_human_node_view(&compiled, run, &node).await?;
                    messages.push(GroupMessage {
                        id: format!(
                            "{}:{}:{}:human-input-prompt",
                            run.run_id, node.node_id, node.attempt
                        ),
                        timestamp: node.started_at.unwrap_or(run.updated_at),
                        sender: BCS_STATE_MACHINE_MESSAGE_SENDER.to_string(),
                        content: pending.instruction.clone(),
                        message_type: GroupMessageType::Bot,
                        bot_name: Some(BCS_STATE_MACHINE_MESSAGE_SENDER_NAME.to_string()),
                        role: MessageRole::Assistant,
                        history_meta: None,
                        metadata: Some(state_machine_human_input_prompt_metadata(
                            run,
                            &node,
                            &pending,
                            &prompt_actor_ids,
                        )),
                        run_id: String::new(),
                        attachments: None,
                    });
                }
            }
            if let Some(saved) = saved_messages.get(&output_message_id(&node))
                .or_else(|| saved_messages.get(&output_message_key(&node))) {
                if human_view.is_none_or(|view| view.allows(saved)) {
                    messages.push(stored_output_message(saved)?);
                }
                continue;
            }
            if let Some(view) = human_view
                && view.scope == bcs_domain::MessageViewScope::Participant
                && node.responded_by.as_deref() != Some(view.actor_id.as_str())
            {
                continue;
            }
            if let Some(artifact_text) = node.artifact_text.as_ref() {
                let is_human = node.responded_by.is_some();
                let Some(sender) = node
                    .responded_by
                    .clone()
                    .or_else(|| node.assignee_bot_id.clone())
                else {
                    continue;
                };
                messages.push(GroupMessage {
                    id: if compiled.execution_plan.is_some() { output_message_id(&node) } else { output_message_key(&node) },
                    timestamp: node.completed_at.unwrap_or(run.updated_at),
                    sender: sender.clone(),
                    content: artifact_text.clone(),
                    // Keep the existing group-history wire shape: user messages
                    // are identified by role, while message_type remains `bot`.
                    // This lets the current Workbench render HumanInput responses
                    // without requiring a frontend protocol change.
                    message_type: GroupMessageType::Bot,
                    bot_name: if is_human {
                        session
                            .as_ref()
                            .and_then(|session| {
                                session
                                    .participants
                                    .iter()
                                    .find(|participant| participant.bot_uuid == sender)
                            })
                            .and_then(|participant| participant.bot_name.clone())
                    } else {
                        bot_display_name(group, &sender)
                    },
                    role: if is_human {
                        MessageRole::User
                    } else {
                        MessageRole::Assistant
                    },
                    history_meta: None,
                    metadata: Some(state_machine_message_metadata(run, &node, "output", crate::definition::execution_metadata_for_node(&compiled, &node.node_id)?.as_ref())),
                    run_id: String::new(),
                    attachments: None,
                });
            }
        }
        Ok(messages)
    }
}

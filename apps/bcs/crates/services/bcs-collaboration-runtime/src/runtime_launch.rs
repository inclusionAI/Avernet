use super::*;

impl CollaborationRuntime {
    pub(super) async fn execute_get_session_state_machine_permission(
        &self,
        cmd: SessionStateMachinePermissionCommand,
    ) -> Result<SessionStateMachinePermissionView, CollaborationRuntimeError> {
        let session = self
            .sessions
            .get(&cmd.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
            .ok_or_else(|| {
                CollaborationRuntimeError::InvalidRequest(format!(
                    "session not found: {}",
                    cmd.session_id
                ))
            })?;
        let group = self.groups.get(&session.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!(
                "group not found: {}",
                session.group_id
            ))
        })?;
        let active_run_id = self
            .runs
            .get_run_by_session_id(&session.id)
            .await?
            .filter(|run| {
                matches!(
                    run.status,
                    StateMachineRunStatus::Pending | StateMachineRunStatus::Running
                )
            })
            .map(|run| run.run_id);
        let denied = |reason_code: &str, message: &str| {
            session_state_machine_permission_view(
                &session.id,
                &group,
                &cmd.caller_bot_id,
                false,
                reason_code,
                message,
                active_run_id.clone(),
            )
        };

        if group.group_kind != GroupKind::Normal {
            return Ok(denied(
                "unsupported_group_kind",
                "state-machine runs are currently available only in normal groups",
            ));
        }
        if !matches!(
            group.group_strategy,
            GroupStrategy::Chat | GroupStrategy::ManagerWorker
        ) {
            return Ok(denied(
                "unsupported_group_strategy",
                "state-machine runs are currently available only in chat and manager_worker groups",
            ));
        }
        if group.status != GroupStatus::Active {
            return Ok(denied(
                "group_not_active",
                "the group must be active to start a state-machine run",
            ));
        }
        if session.session_kind != SessionKind::Chat {
            return Ok(denied(
                "unsupported_session_kind",
                "one-shot state-machine runs require a chat session",
            ));
        }
        if session.status != SessionStatus::Running {
            return Ok(denied(
                "session_not_running",
                "the session must be running to start a state-machine run",
            ));
        }
        if !session
            .participants
            .iter()
            .any(|participant| participant.is_bot() && participant.bot_uuid == cmd.caller_bot_id)
        {
            return Ok(denied(
                "caller_not_session_member",
                "the caller bot must be a member of the current session",
            ));
        }
        if cmd.caller_bot_id != group.driver_bot {
            return Ok(denied(
                "caller_not_group_owner",
                "only the current group owner bot may start a state-machine run",
            ));
        }
        if active_run_id.is_some() {
            return Ok(denied(
                "state_machine_run_active",
                "the current session already has an active state-machine run",
            ));
        }

        Ok(session_state_machine_permission_view(
            &session.id,
            &group,
            &cmd.caller_bot_id,
            true,
            "allowed",
            "the caller may start a one-shot state-machine run in this session",
            None,
        ))
    }

    pub(super) async fn execute_start_session_state_machine_run(
        &self,
        cmd: StartSessionStateMachineRunCommand,
        may_have_created: &mut bool,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError> {
        let permission = self
            .get_session_state_machine_permission(SessionStateMachinePermissionCommand {
                session_id: cmd.session_id.clone(),
                caller_bot_id: cmd.caller_bot_id.clone(),
            })
            .await?;
        if !permission.allowed {
            return Err(CollaborationRuntimeError::Forbidden(format!(
                "{}: {}",
                permission.reason_code, permission.message
            )));
        }

        let validation =
            validate_authoring_definition_yaml_with_instrumentation(ValidateCollaborationDefinitionYamlCommand {
                definition_yaml: cmd.definition_yaml.clone(),
                judge_available: cmd.judge_available,
            }, &self.fixed_loop_limits, self.loop_instrumentation.as_deref(),
                self.loop_execution_enabled, self.nested_loop_execution_enabled);
        if !validation.valid {
            let details = validation
                .errors
                .iter()
                .map(|error| format!("{} {}: {}", error.code, error.path, error.message))
                .collect::<Vec<_>>()
                .join("; ");
            return Err(CollaborationRuntimeError::InvalidDefinition(details));
        }

        self.execute_start_state_machine_run(StartStateMachineRunCommand {
            group_id: permission.group_id,
            session_id: Some(cmd.session_id),
            definition_yaml: Some(cmd.definition_yaml),
            definition: None,
            definition_ref: None,
            participant_bindings: Some(cmd.participant_bindings),
            opening_message_override: cmd.opening_message,
            input: cmd.input,
            caller_id: Some(cmd.caller_bot_id),
            authenticated_human: None,
        }, may_have_created)
        .await
    }

    pub(super) async fn execute_start_state_machine_run(
        &self,
        cmd: StartStateMachineRunCommand,
        may_have_created: &mut bool,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError> {
        // Session one-shot launches are the only path that supplies transient
        // participant bindings. Keep their persistence and concurrency rules
        // separate from configured group state-machine runs.
        let is_one_shot_session_run =
            cmd.session_id.is_some() && cmd.participant_bindings.is_some();
        let mut group = self.groups.get(&cmd.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {}", cmd.group_id))
        })?;
        if cmd.opening_message_override.is_some()
            && (!is_one_shot_session_run
                || !matches!(
                    group.group_strategy,
                    GroupStrategy::Chat | GroupStrategy::ManagerWorker
                ))
        {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "opening_message override is supported only for one-shot session Runs".to_string(),
            ));
        }
        if let Some(opening_message) = cmd.opening_message_override.as_ref() {
            opening_message
                .validate_for(OpeningMessageScope::StateMachineRun)
                .map_err(|error| {
                    CollaborationRuntimeError::InvalidRequest(format!(
                        "invalid_opening_message: {error}"
                    ))
                })?;
        }
        if cmd.participant_bindings.is_some() {
            if let Some(session_id) = cmd.session_id.as_deref() {
                let participant_scope = self
                    .sessions
                    .get(session_id)
                    .await
                    .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
                    .ok_or_else(|| {
                        CollaborationRuntimeError::InvalidRequest(format!(
                            "session not found: {session_id}"
                        ))
                    })?;
                if participant_scope.group_id != group.id {
                    return Err(CollaborationRuntimeError::InvalidRequest(
                        "state-machine session does not belong to the target group".to_string(),
                    ));
                }
                group.participants = participant_scope.participants;
            }
        }
        let group_binding = self.bindings.get(&cmd.group_id).await?;
        let resolved_definition = self
            .resolve_definition(&cmd, group_binding.as_ref())
            .await?;
        let should_upsert_definition = resolved_definition.source
            == ResolvedDefinitionSource::Inline
            && !is_one_shot_session_run;
        let authenticated_human = cmd.authenticated_human.clone();
        let authoring = self.compile_for_execution(resolved_definition.definition)?;
        let compiled = authoring.execution;
        let definition = &authoring.definition;
        let execution_plan_snapshot = authoring.plan
            .map(crate::snapshot::snapshot_execution_plan).transpose()?;
        let has_human_input = compiled_has_human_input(&compiled);
        self.validate_human_input_channel_for_group(&cmd.group_id, &compiled)
            .await?;
        let participant_binding_override =
            cmd.participant_bindings
                .as_ref()
                .map(|participant_bindings| GroupRuntimeBinding {
                    group_id: group.id.clone(),
                    group_version: group.version,
                    default_definition: None,
                    participant_bindings: participant_bindings.clone(),
                    auto_start_on_service_invocation: false,
                });
        let resolved_participant_bindings = resolve_participant_bindings(
            &group,
            &compiled,
            participant_binding_override
                .as_ref()
                .or(group_binding.as_ref()),
        )?;
        if should_upsert_definition {
            self.definitions.upsert(definition.clone()).await?;
        }
        let (session_id, session_title, mut session) = match cmd.session_id {
            Some(session_id) => {
                let session = self
                    .sessions
                    .get(&session_id)
                    .await
                    .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
                    .ok_or_else(|| {
                        CollaborationRuntimeError::InvalidRequest(format!(
                            "session not found: {session_id}"
                        ))
                    })?;
                (session_id, session.session_title.clone(), session)
            }
            None => {
                let mut participants = group.participants.clone();
                if let Some(human) = authenticated_human.as_ref() {
                    participants.retain(|participant| participant.bot_uuid != human.actor_id);
                    let mut participant =
                        Participant::human(human.actor_id.clone(), ParticipantRole::Observer);
                    participant.bot_name = human.display_name.clone();
                    participant.mode = Some(ParticipantMode::Present);
                    participants.push(participant);
                }
                let outcome = self
                    .sessions
                    .create_or_reactivate(CreateOrReactivateCommand {
                        group_id: group.id.clone(),
                        session_id: None,
                        params: NewSessionParams {
                            session_kind: SessionKind::ServiceInvocation,
                            participants,
                            group_version: Some(group.version),
                            caller_id: cmd.caller_id.clone(),
                            input: Some(cmd.input.clone()),
                            session_title: Some(definition.name.clone()),
                            ..Default::default()
                        },
                    })
                    .await
                    .map_err(|error| {
                        CollaborationRuntimeError::InvalidRequest(error.to_string())
                    })?;
                let session = outcome.session;
                (session.id.clone(), session.session_title.clone(), session)
            }
        };
        if session.group_id != group.id {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "state-machine session does not belong to the target group".to_string(),
            ));
        }
        if has_human_input {
            // COSEC: caller_id is not proof of Human identity. Only a Human
            // established by the server-side authentication port may be
            // materialized into the session.
            if let Some(human) = authenticated_human.as_ref() {
                self.sessions.authorize_collaboration(&session_id, &human.actor_id).await
                    .map_err(|error| match error {
                        SessionUseCaseError::Internal(ServiceError::Forbidden(message)) => CollaborationRuntimeError::Forbidden(message),
                        other => CollaborationRuntimeError::Internal(ServiceError::InternalError(other.to_string())),
                    })?;
                let existing = session
                    .participants
                    .iter()
                    .find(|participant| participant.bot_uuid == human.actor_id);
                if existing.is_some_and(|participant| !participant.is_human()) {
                    return Err(CollaborationRuntimeError::Forbidden(
                        "authenticated Human actor ID conflicts with a non-Human session participant"
                            .to_string(),
                    ));
                }
                if existing.is_none() {
                    let mut participant =
                        Participant::human(human.actor_id.clone(), ParticipantRole::Observer);
                    participant.bot_name = human.display_name.clone();
                    participant.mode = Some(ParticipantMode::Present);
                    session = self
                        .sessions
                        .add_participant(&session_id, participant)
                        .await
                        .map_err(|error| {
                            CollaborationRuntimeError::InvalidRequest(error.to_string())
                        })?;
                } else if existing.is_some_and(|participant| {
                    participant.effective_mode() != ParticipantMode::Present
                }) {
                    session = self
                        .sessions
                        .update_participant_mode(
                            &session_id,
                            &human.actor_id,
                            ParticipantMode::Present,
                        )
                        .await
                        .map_err(|error| {
                            CollaborationRuntimeError::InvalidRequest(error.to_string())
                        })?;
                }
            }
            let present_humans = session
                .participants
                .iter()
                .filter(|participant| {
                    participant.is_human()
                        && participant.effective_mode() == ParticipantMode::Present
                })
                .collect::<Vec<_>>();
            if present_humans.is_empty() {
                return Err(CollaborationRuntimeError::InvalidRequest(
                    "state-machine definitions with human_input require a Present Human session participant"
                        .to_string(),
                ));
            }
            let missing_assignees = human_input_assignees(&compiled)
                .into_iter()
                .filter(|assignee| {
                    !present_humans
                        .iter()
                        .any(|participant| participant.bot_uuid == *assignee)
                })
                .collect::<Vec<_>>();
            if !missing_assignees.is_empty() {
                return Err(CollaborationRuntimeError::InvalidRequest(format!(
                    "HumanInput assignees must be Present Human session participants: {}",
                    missing_assignees.join(", ")
                )));
            }
        }
        let run_id = format!("sm-{}", Uuid::new_v4());
        let now = bcs_protocol::now_ms();
        let mut run = StateMachineRun {
            run_id: run_id.clone(),
            root_run_id: Some(run_id.clone()),
            rerun_of: None,
            definition_id: definition.id.clone(),
            definition_version: definition.version,
            group_id: group.id.clone(),
            group_version: group.version,
            session_id,
            session_activation_count: (session.session_kind == SessionKind::ServiceInvocation)
                .then_some(session.activation_count),
            created_by: cmd.caller_id.clone(),
            status: StateMachineRunStatus::Pending,
            input: cmd.input,
            opening_message_override: cmd.opening_message_override,
            output: None,
            error: None,
            created_at: now,
            updated_at: now,
            completed_at: None,
        };
        let nodes = build_node_runs(&compiled, &run, &resolved_participant_bindings)?;
        let node_count = nodes.len();
        // A store error can follow a commit. Only an explicit idle-slot loss
        // proves that this request created nothing once we reach the write.
        *may_have_created = true;
        let created = if is_one_shot_session_run {
            self.runs
                .create_run_if_session_idle(run.clone(), nodes)
                .await?
        } else {
            self.runs.create_run(run.clone(), nodes).await?;
            true
        };
        if !created {
            *may_have_created = false;
            return Err(CollaborationRuntimeError::Conflict(
                "state_machine_run_active: the current session already has an active state-machine run"
                    .to_string(),
            ));
        }
        if let Err(error) = self
            .definitions
            .save_run_snapshot(
                &run,
                group.version,
                definition,
                Some(&resolved_participant_bindings),
                execution_plan_snapshot.as_ref(),
            )
            .await
        {
            self.converge_missing_startup(&run, bcs_service_api::StateMachineMissingStartupFact::Snapshot,
                Some(format!("state-machine run snapshot persistence failed: {error}"))).await?;
            return Err(error.into());
        }
        let opening_message =
            match render_state_machine_opening_message(&group, &run, session_title.as_deref()) {
                Ok(message) => message,
                Err(error) => {
                    self.fail_run(&run, error.to_string(), Termination::Startup).await?;
                    return Err(error);
                }
            };
        if let Err(error) = self.save_opening_payload(&run, &opening_message).await {
            self.converge_missing_startup(&run, bcs_service_api::StateMachineMissingStartupFact::Opening, Some(error.to_string())).await?;
            return Err(error);
        }
        let run_mode = if is_one_shot_session_run {
            "one_shot"
        } else {
            "configured"
        };
        let mut created_fields = BTreeMap::from([
            (
                "definition_id".to_string(),
                serde_json::json!(run.definition_id.clone()),
            ),
            (
                "definition_version".to_string(),
                serde_json::json!(run.definition_version),
            ),
            (
                "root_run_id".to_string(),
                serde_json::json!(run.root_run_id.clone()),
            ),
            ("run_mode".to_string(), serde_json::json!(run_mode)),
            ("status".to_string(), serde_json::json!("running")),
        ]);
        if let Some(activation_count) = run.session_activation_count {
            created_fields.insert(
                "session_activation_count".to_string(),
                serde_json::json!(activation_count),
            );
        }
        let created_event = self.prepare_public_event(
            "state_machine.run.created",
            &run,
            "state_machine.run",
            &run.run_id,
            "created",
            run.created_by.as_deref(),
            None,
            now,
            created_fields,
        )?;
        let started_event = self.prepare_public_event(
            "state_machine.run.started",
            &run,
            "state_machine.run",
            &run.run_id,
            "started",
            run.created_by.as_deref(),
            None,
            now,
            BTreeMap::from([
                ("run_mode".to_string(), serde_json::json!(run_mode)),
                (
                    "started_at".to_string(),
                    serde_json::json!(event_timestamp(now)?),
                ),
                ("input".to_string(), content_value(run.input.clone())?),
            ]),
        )?;
        match (created_event, started_event) {
            (Some(created_event), Some(started_event)) => {
                if !self
                    .runs
                    .commit_eventful_transition(StateMachineEventfulTransition::StartRun {
                        run_id: run.run_id.clone(),
                        started_at_ms: now,
                        events: vec![created_event, started_event],
                    })
                    .await?
                {
                    if !self.progression_run_is_active(&run.run_id).await? {
                        return Err(CollaborationRuntimeError::Conflict("state-machine run no longer active during start".into()));
                    }
                }
            }
            (None, None) => {
                if !self
                    .runs
                    .update_run_status(
                        &run.run_id,
                        StateMachineRunStatus::Running,
                        None,
                        None,
                        now,
                        None,
                    )
                    .await?
                {
                    if !self.progression_run_is_active(&run.run_id).await? {
                        return Err(CollaborationRuntimeError::Conflict("state-machine run no longer active during start".into()));
                    }
                }
            }
            _ => {
                return Err(CollaborationRuntimeError::Internal(
                    ServiceError::InternalError(
                        "state-machine run Event preparation was inconsistent".to_string(),
                    ),
                ));
            }
        }
        run.status = StateMachineRunStatus::Running;
        run.updated_at = now;
        info!(
            run_id = %run.run_id,
            group_id = %run.group_id,
            group_version = run.group_version,
            session_id = %run.session_id,
            definition_id = %run.definition_id,
            definition_version = run.definition_version,
            created_by = ?run.created_by,
            initial_nodes = ?compiled.initial_nodes,
            node_count = node_count,
            "state_machine: run started"
        );
        if let Err(error) = self
            .persist_saved_opening(&run)
            .await
        {
            self.fail_run(&run, error.to_string(), Termination::Startup).await?;
            return Err(error);
        }
        self.publish_state_machine_panel_event(&group, &run, &opening_message)
            .await;
        for node_id in &compiled.initial_nodes {
            self.dispatch_node(&compiled, &group, &run, node_id).await?;
        }
        let view = self
            .run_view(&run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run_id.clone()))?;
        Ok(StartStateMachineRunOutcome { view })
    }

    pub(super) async fn execute_rerun_state_machine_run(
        &self,
        command: RerunStateMachineCommand,
    ) -> Result<RerunStateMachineOutcome, CollaborationRuntimeError> {
        let source = self
            .runs
            .get_run(&command.source_run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(command.source_run_id.clone()))?;
        self.authorize_run_access(&source, command.authenticated_human.as_ref())
            .await?;
        if source.status != StateMachineRunStatus::Failed {
            return Err(CollaborationRuntimeError::Conflict(
                "source state-machine Run must be failed before rerun".to_string(),
            ));
        }
        let session = self
            .sessions
            .get(&source.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
            .ok_or_else(|| {
                CollaborationRuntimeError::InvalidRequest(format!(
                    "session not found: {}",
                    source.session_id
                ))
            })?;
        if session.group_id != source.group_id {
            return Err(CollaborationRuntimeError::Forbidden(
                "source Run Session no longer belongs to its Group".to_string(),
            ));
        }
        let group = self.groups.get(&source.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!(
                "group not found: {}",
                source.group_id
            ))
        })?;
        let definition = self
            .definitions
            .get_run_snapshot(&source.run_id)
            .await?
            .ok_or_else(|| {
                CollaborationRuntimeError::Conflict(
                    "source state-machine Run has no immutable snapshot".to_string(),
                )
            })?;
        let loaded = crate::snapshot::load_state_machine_snapshot(definition)?;
        if loaded.plan.is_some() && !self.loop_execution_enabled {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "v2 rerun execution is disabled until runtime and recovery support is enabled".into(),
            ));
        }
        if loaded.plan.as_ref().is_some_and(|plan|
            plan.compiler_version == crate::fixed_loop::NESTED_FIXED_LOOP_COMPILER_VERSION)
            && !self.nested_loop_execution_enabled
        {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "state_machine.loop.nesting rerun admission is not enabled".into(),
            ));
        }
        let compiled = loaded.execution;
        if let Some(existing) = self.runs.get_direct_rerun(&source.run_id).await? {
            let opening_message = self.opening_message_for_existing_run(&existing).await?;
            return self
                .resume_materialized_rerun(&compiled, &group, existing, &opening_message, false)
                .await;
        }
        let source_nodes = self.runs.list_node_runs(&source.run_id).await?;
        if let Some(plan) = &compiled.execution_plan {
            let source_ids: BTreeSet<_> = source_nodes.iter().map(|node| &node.node_id).collect();
            let plan_ids: BTreeSet<_> = plan.state_machine.nodes.keys().collect();
            if source_ids != plan_ids || source_nodes.len() != plan_ids.len() {
                return Err(CollaborationRuntimeError::Internal(ServiceError::InternalError(
                    "v2 rerun source nodes do not match the immutable execution plan".into(),
                )));
            }
        }
        let run_id = format!("sm-{}", Uuid::new_v4());
        let now = bcs_protocol::now_ms();
        let service_session = session.session_kind == SessionKind::ServiceInvocation;
        let run = StateMachineRun {
            run_id: run_id.clone(),
            root_run_id: Some(
                source
                    .root_run_id
                    .clone()
                    .unwrap_or_else(|| source.run_id.clone()),
            ),
            rerun_of: Some(source.run_id.clone()),
            definition_id: source.definition_id.clone(),
            definition_version: source.definition_version,
            group_id: source.group_id.clone(),
            group_version: source.group_version,
            session_id: source.session_id.clone(),
            session_activation_count: service_session
                .then_some(session.activation_count.saturating_add(1)),
            created_by: command
                .authenticated_human
                .as_ref()
                .map(|human| human.actor_id.clone())
                .or_else(|| source.created_by.clone()),
            status: StateMachineRunStatus::Pending,
            input: source.input.clone(),
            opening_message_override: source.opening_message_override.clone(),
            output: None,
            error: None,
            created_at: now,
            updated_at: now,
            completed_at: None,
        };
        let nodes = build_rerun_node_runs(&run, source_nodes);
        let opening_message =
            render_state_machine_opening_message(&group, &run, session.session_title.as_deref())?;
        let (run, opening_message, created) = match self
            .runs
            .create_rerun_if_session_idle(CreateStateMachineRerun {
                source_run_id: source.run_id.clone(),
                run: run.clone(),
                nodes,
                reactivate_service_session: service_session,
            })
            .await?
        {
            CreateStateMachineRerunOutcome::Existing(existing) => {
                let opening_message = self.opening_message_for_existing_run(&existing).await?;
                (existing, opening_message, false)
            }
            CreateStateMachineRerunOutcome::Conflict => {
                return Err(CollaborationRuntimeError::Conflict(
                    "state-machine Session has an active Run or cannot be reactivated".to_string(),
                ));
            }
            CreateStateMachineRerunOutcome::Created => (run, opening_message, true),
        };
        self.resume_materialized_rerun(&compiled, &group, run, &opening_message, created)
            .await
    }
}

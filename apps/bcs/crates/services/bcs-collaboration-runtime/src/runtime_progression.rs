use super::*;

impl CollaborationRuntime {
    pub(super) async fn dispatch_ready_targets(
        &self,
        compiled: &CompiledStateMachine,
        group: &Group,
        run: &StateMachineRun,
        completed_node_id: &str,
        outcome: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => return Ok(()),
        };
        let targets = state_machine
            .nodes
            .get(completed_node_id)
            .and_then(|node| node.transitions.get(outcome))
            .map(|transition| transition.targets.clone())
            .unwrap_or_default();
        log_state_machine_transition(
            run,
            completed_node_id,
            outcome,
            targets.as_slice(),
            MessageLogStatus::Routed,
        );
        for target in targets {
            if self
                .all_upstreams_completed(compiled, &run.run_id, &target)
                .await?
            {
                let Some(target_run) = self.runs.get_node_run(&run.run_id, &target).await? else {
                    continue;
                };
                if matches!(
                    target_run.status,
                    StateMachineNodeStatus::Pending
                        | StateMachineNodeStatus::Ready
                        | StateMachineNodeStatus::RetryScheduled
                ) {
                    self.dispatch_node(compiled, group, run, &target).await?;
                }
            }
        }
        Ok(())
    }

    pub(super) async fn skip_unselected_targets(
        &self,
        compiled: &CompiledStateMachine,
        run: &StateMachineRun,
        completed_node_id: &str,
        selected_outcome: &str,
        skipped_at: u64,
    ) -> Result<(), CollaborationRuntimeError> {
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => return Ok(()),
        };
        let Some(node) = state_machine.nodes.get(completed_node_id) else {
            return Ok(());
        };
        let selected_targets = node
            .transitions
            .get(selected_outcome)
            .map(|transition| transition.targets.as_slice())
            .unwrap_or(&[]);
        let mut protected_targets = HashSet::new();
        collect_reachable_targets(state_machine, selected_targets, &mut protected_targets);
        let unselected_targets = node.transitions.iter()
            .filter(|(outcome, _)| outcome.as_str() != selected_outcome)
            .flat_map(|(_, transition)| transition.targets.iter().cloned()).collect::<Vec<_>>();
        self.skip_branch_targets(state_machine, run, &unselected_targets, skipped_at, &protected_targets).await
    }

    pub(super) async fn skip_branch_targets(
        &self,
        state_machine: &bcs_domain::StateMachineDefinition,
        run: &StateMachineRun,
        initial_targets: &[String],
        skipped_at: u64,
        protected_targets: &HashSet<String>,
    ) -> Result<(), CollaborationRuntimeError> {
        use bcs_service_api::port::repo::collaboration::STATE_MACHINE_NODE_BATCH_LIMIT;
        let mut reachable = HashSet::new();
        collect_reachable_targets(state_machine, initial_targets, &mut reachable);
        let mut candidates: Vec<_> = reachable.difference(protected_targets).cloned().collect();
        candidates.sort();
        // A raced ancestor invalidates its entire write batch. Refresh scalar
        // statuses and recalculate traversal, with bounded contention retries.
        for _ in 0..3 {
            let mut statuses = BTreeMap::new();
            for ids in candidates.chunks(STATE_MACHINE_NODE_BATCH_LIMIT) {
                statuses.extend(self.runs.get_node_statuses(&run.run_id, ids).await?);
            }
            let mut visited = HashSet::new();
            let mut stack = initial_targets.to_vec();
            let mut pending = Vec::new();
            while let Some(node_id) = stack.pop() {
                if !visited.insert(node_id.clone()) || protected_targets.contains(&node_id) { continue; }
                match statuses.get(&node_id) {
                    Some(StateMachineNodeStatus::Skipped) => {},
                    Some(status) if crate::progression::is_unstarted(*status) => pending.push(node_id.clone()),
                    _ => continue, // missing, Running or terminal nodes fence their descendants
                }
                if let Some(node) = state_machine.nodes.get(&node_id) {
                    stack.extend(node.transitions.values().flat_map(|transition| transition.targets.iter().cloned()));
                }
            }
            let mut raced = false;
            // DFS pre-order places each traversed ancestor before descendants.
            // Earlier batches are permanently Skipped; within a batch, CAS is
            // all-or-nothing so a dispatch race cannot skip past a Running node.
            for ids in pending.chunks(STATE_MACHINE_NODE_BATCH_LIMIT) {
                if !self.runs.skip_nodes(&run.run_id, ids, skipped_at).await? {
                    raced = true;
                    break;
                }
                for node_id in ids {
                    log_state_machine_transition(run, node_id, "skipped", &[], MessageLogStatus::Skipped);
                }
            }
            if !raced { return Ok(()); }
            if !self.runs.get_run(&run.run_id).await?.is_some_and(|run| run.status == StateMachineRunStatus::Running) {
                return Ok(());
            }
        }
        Err(ServiceError::Conflict("branch skip raced with node progression; retry recovery".into()).into())
    }

    pub(super) async fn all_upstreams_completed(
        &self,
        compiled: &CompiledStateMachine,
        run_id: &str,
        node_id: &str,
    ) -> Result<bool, CollaborationRuntimeError> {
        let upstreams = compiled
            .upstreams
            .get(node_id)
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        for upstream_id in upstreams {
            let Some(node_run) = self.runs.get_node_run(run_id, upstream_id).await? else {
                return Ok(false);
            };
            if !matches!(
                node_run.status,
                StateMachineNodeStatus::Completed | StateMachineNodeStatus::Skipped
            ) {
                return Ok(false);
            }
        }
        Ok(true)
    }

    pub(super) async fn complete_run_if_done(
        &self,
        compiled: &CompiledStateMachine,
        run: &StateMachineRun,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let nodes = self.runs.list_node_runs(&run.run_id).await?;
        if nodes.iter().any(|node| {
            !matches!(
                node.status,
                StateMachineNodeStatus::Completed | StateMachineNodeStatus::Skipped
            )
        }) {
            return Ok(self.run_view(&run.run_id).await?);
        }
        if !self.progression_run_is_active(&run.run_id).await? {
            return self.run_view(&run.run_id).await;
        }
        let output = final_output_text(compiled, &nodes).or_else(|| {
            nodes
                .iter()
                .rev()
                .find_map(|node| node.artifact_text.clone())
        });
        let output_len = output.as_ref().map_or(0, String::len);
        let now = bcs_protocol::now_ms();
        let session = self
            .sessions
            .get(&run.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?;
        let is_chat_session = session
            .as_ref()
            .is_some_and(|session| session.session_kind == SessionKind::Chat);
        if let Some(session) = session.as_ref().filter(|_| is_chat_session) {
            let output_at = nodes.iter().filter_map(|node| node.completed_at).max().unwrap_or(run.created_at);
            if !self.ensure_chat_result(run, session, output.as_deref(), output_at).await? {
                return self.run_view(&run.run_id).await;
            }
        }
        let event = self.prepare_public_event(
            "state_machine.run.completed",
            run,
            "state_machine.run",
            &run.run_id,
            "completed",
            None,
            None,
            now,
            BTreeMap::from([
                (
                    "completed_at".to_string(),
                    serde_json::json!(event_timestamp(now)?),
                ),
                (
                    "output".to_string(),
                    content_value(output.clone().map_or(Value::Null, Value::String))?,
                ),
                (
                    "duration_ms".to_string(),
                    serde_json::json!(now.saturating_sub(run.created_at)),
                ),
            ]),
        )?;
        let completed = match event {
            Some(event) => {
                self.runs
                    .commit_eventful_transition(StateMachineEventfulTransition::CompleteRun {
                        run_id: run.run_id.clone(),
                        output: output.clone(),
                        completed_at_ms: now,
                        event,
                    })
                    .await?
            }
            None => {
                self.runs
                    .update_run_status(
                        &run.run_id,
                        StateMachineRunStatus::Completed,
                        output.clone(),
                        None,
                        now,
                        Some(now),
                    )
                    .await?
            }
        };
        self.runs.supersede_inactive_node_dispatches(&run.run_id).await?;
        if !completed {
            return Ok(self.run_view(&run.run_id).await?);
        }
        self.pinned_dispatches.retire_run(&run.run_id);
        if !is_chat_session {
            self.prepare_terminal_im(run, compiled.definition.name.clone(), StateMachineTerminalStatus::Completed, output.clone()).await?;
        }
        let (session_complete_result, _session_transitioned) = if is_chat_session {
            ("chat_preserved", false)
        } else {
            match self
                .complete_service_session_for_run(run, output.clone().map(Value::String), None)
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
                        "state_machine: failed to complete session for completed run"
                    );
                    return Err(CollaborationRuntimeError::Internal(ServiceError::InternalError(
                        format!("failed to complete Session for completed Run: {error}"),
                    )));
                }
            }
        };
        if !is_chat_session && self.session_channel_outbound.is_some() { self.resume_terminal_im(&run.run_id).await?; }
        info!(
            run_id = %run.run_id,
            group_id = %run.group_id,
            session_id = %run.session_id,
            definition_id = %run.definition_id,
            definition_version = run.definition_version,
            node_count = nodes.len(),
            output_len = output_len,
            session_complete_result = %session_complete_result,
            "state_machine: run completed"
        );
        log_state_machine_run_complete(run, nodes.len(), output_len, session_complete_result);
        self.run_view(&run.run_id).await
    }

    pub(super) async fn is_chat_session(&self, session_id: &str) -> Result<bool, CollaborationRuntimeError> {
        self.sessions
            .get(session_id)
            .await
            .map(|session| session.is_some_and(|session| session.session_kind == SessionKind::Chat))
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))
    }

    pub(super) async fn apply_completed_node_progression(
        &self,
        compiled: &CompiledStateMachine,
        group: &Group,
        run: &StateMachineRun,
        node_id: &str,
        outcome: &str,
        completed_at_ms: u64,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        self.pinned_dispatches.retire_node(&run.run_id, node_id);
        if compiled.execution_plan.is_some() {
            let node = self.runs.get_node_run(&run.run_id, node_id).await?.ok_or_else(||
                CollaborationRuntimeError::NodeNotFound { run_id: run.run_id.clone(), node_id: node_id.into() })?;
            self.persist_node_output(compiled, group, run, &node).await?;
        }
        self.skip_unselected_targets(compiled, run, node_id, outcome, completed_at_ms)
            .await?;
        self.dispatch_ready_targets(compiled, group, run, node_id, outcome)
            .await?;
        self.complete_run_if_done(compiled, run).await?;
        self.run_view(&run.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run.run_id.clone()))
    }

    pub(super) async fn recover_run_progression(&self, run_id: &str) -> Result<(), CollaborationRuntimeError> {
        let Some(mut run) = self.runs.get_run(run_id).await? else { return Ok(()); };
        if !matches!(run.status, StateMachineRunStatus::Pending | StateMachineRunStatus::Running) { return Ok(()); }
        // Recovery requires the original snapshot even for v1. The legacy
        // foreground fallback to today's Definition is not recovery evidence.
        let Some(snapshot) = self.definitions.get_run_snapshot(run_id).await? else {
            if self.converge_missing_startup(&run, bcs_service_api::StateMachineMissingStartupFact::Snapshot, None).await? { return Ok(()); }
            return Err(CollaborationRuntimeError::InvalidRequest("progression recovery requires an immutable snapshot; preparation grace has not expired or state changed".into()));
        };
        let loaded = crate::snapshot::load_state_machine_snapshot(snapshot)?;
        if loaded.plan.is_some() && !self.loop_execution_enabled {
            return Err(CollaborationRuntimeError::InvalidRequest("v2 progression recovery is disabled".into()));
        }
        let compiled = loaded.execution;
        let group = self.groups.get(&run.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest("progression recovery group is unavailable".into())
        })?;
        let session = self.sessions.get(&run.session_id).await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
            .ok_or_else(|| CollaborationRuntimeError::InvalidRequest("progression recovery Session is unavailable".into()))?;
        if session.group_id != run.group_id || session.status != SessionStatus::Running
            || (session.session_kind == SessionKind::ServiceInvocation
                && run.session_activation_count != Some(session.activation_count))
        {
            return Err(CollaborationRuntimeError::InvalidRequest("progression recovery Session activation is not active".into()));
        }
        let mut nodes = self.runs.list_node_runs(run_id).await?;
        // Validate the entire saved graph before repairing any failure.
        crate::progression::derive(&compiled, run_id, &nodes)?;
        if run.status == StateMachineRunStatus::Pending || nodes.iter().any(|node| compiled.initial_nodes.contains(&node.node_id)
            && crate::progression::is_unstarted(node.status)
            && !(node.status == StateMachineNodeStatus::RetryScheduled && node.attempt > 0))
        {
            if self.runs.get_run_opening(run_id).await?.is_none() {
                if self.converge_missing_startup(&run, bcs_service_api::StateMachineMissingStartupFact::Opening, None).await? { return Ok(()); }
                return Err(CollaborationRuntimeError::InvalidRequest("startup recovery requires a persisted opening checkpoint; preparation grace has not expired or state changed".into()));
            }
            self.ensure_materialized_run_started(&mut run).await?;
            if !self.progression_run_is_active(run_id).await? { return Ok(()); }
            self.persist_saved_opening(&run).await?;
            for node_id in &compiled.initial_nodes {
                if !self.progression_run_is_active(run_id).await? { return Ok(()); }
                if self.runs.get_node_run(run_id, node_id).await?.is_some_and(|node| crate::progression::is_unstarted(node.status)) {
                    self.dispatch_node(&compiled, &group, &run, node_id).await?;
                }
            }
            nodes = self.runs.list_node_runs(run_id).await?;
        }
        if self.history_persistence_enabled { self.repair_existing_history(&run).await?; }
        self.runs.supersede_inactive_node_dispatches(run_id).await?;
        let covered_human_nodes = if let Some(outbound) = self.session_channel_outbound.as_ref() {
            if !self.progression_run_is_active(run_id).await? { return Ok(()); }
            outbound.recover_human_input_requests(run_id, &run.session_id).await?
        } else { Vec::new() };
        for node in &nodes {
            if node.status == StateMachineNodeStatus::Running && node.assignee_bot_id.is_some() && node.artifact_text.is_none() {
                if !self.progression_run_is_active(run_id).await? { return Ok(()); }
                self.resume_node_dispatch(&compiled, &group, &run, &node.node_id, node.attempt).await?;
            }
        }
        // Running human nodes do not pass through dispatch again after a crash.
        // Channel reuses the saved text/target/deadline and its send barrier.
        for node in &nodes {
            if node.status == StateMachineNodeStatus::Running && node.assignee_bot_id.is_none() && node.artifact_text.is_none()
                && !covered_human_nodes.contains(&node.node_id) {
                self.preserve_node_history(&compiled, &group, &run, node).await?;
                self.resume_human_ready(&compiled, &run, &node.node_id).await?;
            }
        }
        if !self.progression_run_is_active(run_id).await? { return Ok(()); }
        nodes = self.runs.list_node_runs(run_id).await?;
        for node in nodes.iter().filter(|node| node.status == StateMachineNodeStatus::Running
            && node.artifact_text.is_some() && !node_uses_judge(&compiled, &node.node_id)) {
            self.resume_accepted_history_output(&compiled, &group, &run, node).await?;
        }
        nodes = self.runs.list_node_runs(run_id).await?;
        let judging = nodes.iter().filter(|node| node.status == StateMachineNodeStatus::Running
            && node.artifact_text.is_some() && node_uses_judge(&compiled, &node.node_id))
            .map(|node| (node.node_id.clone(), node.attempt)).collect::<Vec<_>>();
        if !judging.is_empty() {
            for (node_id, attempt) in judging {
                if !self.progression_run_is_active(run_id).await? { return Ok(()); }
                self.resume_judging(&compiled, &group, &run, &node_id, attempt).await?;
            }
            if !self.progression_run_is_active(run_id).await? { return Ok(()); }
            nodes = self.runs.list_node_runs(run_id).await?;
        }
        let failed = nodes.iter().filter(|node| node.status == StateMachineNodeStatus::Failed)
            .map(|node| (node.node_id.clone(), node.attempt)).collect::<Vec<_>>();
        if !failed.is_empty() {
            for (node_id, attempt) in failed {
                if !self.progression_run_is_active(run_id).await? { return Ok(()); }
                self.resume_failed_node(&compiled, &group, &run, &node_id, attempt).await?;
            }
            if !self.progression_run_is_active(run_id).await? { return Ok(()); }
            nodes = self.runs.list_node_runs(run_id).await?;
        }
        for node in nodes.iter().filter(|node| node.status == StateMachineNodeStatus::Completed) {
            self.persist_node_output(&compiled, &group, &run, node).await?;
        }
        let progression = crate::progression::derive(&compiled, run_id, &nodes)?;
        for node_ids in progression.skip.chunks(bcs_service_api::port::repo::collaboration::STATE_MACHINE_NODE_BATCH_LIMIT) {
            if !self.progression_run_is_active(run_id).await? { return Ok(()); }
            if !self.runs.skip_nodes(run_id, node_ids, bcs_protocol::now_ms()).await? {
                return Err(ServiceError::Conflict("recovery skip raced with node progression; retry next scan".into()).into());
            }
        }
        // Reload after bounded atomic skip commits so joins can observe the
        // completed barrier in this sweep, including after a partial skip.
        let progression = if progression.skip.is_empty() {
            progression
        } else {
            crate::progression::derive(&compiled, run_id, &self.runs.list_node_runs(run_id).await?)?
        };
        for node_id in &progression.ready {
            if !self.progression_run_is_active(run_id).await? { return Ok(()); }
            if self.all_upstreams_completed(&compiled, run_id, node_id).await? {
                let node = self.runs.get_node_run(run_id, node_id).await?;
                if node.is_some_and(|node| crate::progression::is_unstarted(node.status)) {
                    self.dispatch_node(&compiled, &group, &run, node_id).await?;
                }
            }
        }
        if progression.done && self.progression_run_is_active(run_id).await? {
            self.complete_run_if_done(&compiled, &run).await?;
        }
        Ok(())
    }

    pub(super) async fn complete_service_session_for_run(
        &self,
        run: &StateMachineRun,
        output: Option<Value>,
        error: Option<String>,
    ) -> Result<Option<Session>, SessionUseCaseError> {
        let activation = run.session_activation_count.ok_or_else(|| {
            SessionUseCaseError::InvalidParams("Run has no saved Session activation".into())
        })?;
        self.sessions.complete_running_service_activation(
            &run.session_id, activation, output, error,
        ).await
    }

    pub(super) async fn recover_terminal_run_session(&self, session: &Session) -> Result<bool, CollaborationRuntimeError> {
        if session.session_kind != SessionKind::ServiceInvocation || session.status != SessionStatus::Running {
            return Ok(false);
        }
        let Some(run) = self.runs.get_run_by_session_id(&session.id).await? else { return Ok(false); };
        if !matches!(run.status, StateMachineRunStatus::Completed | StateMachineRunStatus::Failed | StateMachineRunStatus::Aborted)
            || run.session_activation_count != Some(session.activation_count)
        {
            return Ok(false);
        }
        if run.session_id != session.id || run.group_id != session.group_id || run.completed_at.is_none() {
            return Err(CollaborationRuntimeError::InvalidRequest("terminal Run has invalid Session identity or completion facts".into()));
        }
        let Some(snapshot) = self.definitions.get_run_snapshot(&run.run_id).await? else {
            return self.complete_missing_snapshot_session(&run).await;
        };
        let loaded = crate::snapshot::load_state_machine_snapshot(snapshot)?;
        if loaded.plan.is_some() && !self.loop_execution_enabled {
            return Err(CollaborationRuntimeError::InvalidRequest("v2 Session recovery is disabled".into()));
        }
        let (output, error, notification_status) = match run.status {
            StateMachineRunStatus::Completed => (run.output.clone().map(Value::String), None, Some(StateMachineTerminalStatus::Completed)),
            StateMachineRunStatus::Failed => {
                let error = run.error.clone().ok_or_else(|| CollaborationRuntimeError::InvalidRequest("failed Run has no saved error".into()))?;
                (None, Some(error), Some(StateMachineTerminalStatus::Failed))
            }
            StateMachineRunStatus::Aborted => (None, Some("aborted".into()), None),
            _ => return Ok(false),
        };
        if let Some(status) = notification_status {
            self.prepare_terminal_im(&run, loaded.execution.definition.name.clone(), status, run.output.clone()).await?;
        }
        let Some(_) = self.complete_service_session_for_run(&run, output, error).await
            .map_err(|error| CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string())))?
        else { return Ok(false); };
        if notification_status.is_some() && self.session_channel_outbound.is_some() { self.resume_terminal_im(&run.run_id).await?; }
        Ok(true)
    }

    pub(super) async fn progression_run_is_active(&self, run_id: &str) -> Result<bool, CollaborationRuntimeError> {
        Ok(self.runs.get_run(run_id).await?.is_some_and(|run| run.status == StateMachineRunStatus::Running))
    }

    pub(super) async fn validate_human_input_channel_for_group(
        &self,
        group_id: &str,
        compiled: &CompiledStateMachine,
    ) -> Result<(), CollaborationRuntimeError> {
        let CollaborationRuntimeDefinition::StateMachine(state_machine) =
            &compiled.definition.runtime
        else {
            return Ok(());
        };
        let Some(channel) = state_machine.human_input_channel.as_ref() else {
            return Ok(());
        };
        if let Some(outbound) = self.session_channel_outbound.as_ref() {
            outbound
                .validate_human_input_channel(group_id, &channel.channel_type)
                .await?;
        }
        Ok(())
    }

    pub(super) async fn process_expired_node_timeout_candidate(
        &self,
        node: &StateMachineNodeRun,
        now: u64,
        timeout_grace_ms: u64,
    ) -> Result<bool, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(&node.run_id).await? else {
            return Ok(false);
        };
        if run.status != StateMachineRunStatus::Running {
            return Ok(false);
        }
        // A storage error must leave this timeout eligible for a later scan.
        // Only a confirmed missing group can suppress the creator's notice.
        let Some(group) = self.groups.try_get(&run.group_id).await? else {
            self.abort_run(CancelStateMachineRunCommand {
                run_id: run.run_id.clone(),
                reason: Some("group_not_found".to_string()),
            }, Termination::SessionClosed)
            .await?;
            warn!(
                target: "state_machine_timeout_scanner",
                event = "scanner.run_aborted_missing_group",
                run_id = %run.run_id,
                group_id = %run.group_id,
                node_id = %node.node_id,
                "state-machine run aborted because its group no longer exists"
            );
            return Ok(true);
        };
        let session_exists = self
            .sessions
            .get(&run.session_id)
            .await
            .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
            .is_some();
        if !session_exists {
            self.abort_run(CancelStateMachineRunCommand {
                run_id: run.run_id.clone(),
                reason: Some("session_not_found".to_string()),
            }, Termination::SessionClosed)
            .await?;
            warn!(
                target: "state_machine_timeout_scanner",
                event = "scanner.run_aborted_missing_session",
                run_id = %run.run_id,
                group_id = %run.group_id,
                session_id = %run.session_id,
                node_id = %node.node_id,
                "state-machine run aborted because its session no longer exists"
            );
            return Ok(true);
        }
        let compiled = self.load_run_compiled(&run).await?;
        let timeout_ms = node.node_timeout_ms.unwrap_or_default();
        let deadline_ms = node.timeout_deadline_ms;
        let error = format!(
            "state-machine node '{}' timed out after {}ms",
            node.node_id, timeout_ms
        );
        self.events
            .append_event(
                &run.run_id,
                Some(&node.node_id),
                Some(node.attempt),
                "state_machine.node.timeout",
                serde_json::json!({
                    "run_id": run.run_id.clone(),
                    "node_id": node.node_id.clone(),
                    "attempt": node.attempt,
                    "node_timeout_ms": timeout_ms,
                    "timeout_deadline_ms": deadline_ms,
                    "observed_at_ms": now,
                    "timeout_grace_ms": timeout_grace_ms,
                    "delivery_request_id": node.delivery_request_id.clone(),
                    "bot_delivery_run_id": node.bot_delivery_run_id.clone(),
                }),
                now,
            )
            .await?;
        let human_timeout = matches!(&compiled.definition.runtime, CollaborationRuntimeDefinition::StateMachine(m)
            if m.nodes.get(&node.node_id).is_some_and(|n| n.kind == StateMachineNodeKind::HumanInput));
        let failed = self
            .fail_retryable_node_attempt(&run.run_id, &node.node_id, node.attempt, error.clone(), now, human_timeout)
            .await?;
        if !failed {
            return Ok(false);
        }
        log_state_machine_timeout(&run, node, timeout_ms, deadline_ms, timeout_grace_ms);
        self.resume_failed_node(
            &compiled,
            &group,
            &run,
            &node.node_id,
            node.attempt,
        )
        .await?;
        Ok(true)
    }
}

use super::*;

pub(super) fn stale_event_reason(
    run: &StateMachineRun,
    node: Option<&StateMachineNodeRun>,
    correlation: &StateMachineDeliveryCorrelation,
    bot_id: &str,
) -> String {
    if run.status != StateMachineRunStatus::Running {
        return format!("run status is {:?}", run.status);
    }
    let Some(node) = node else {
        return "node run not found".to_string();
    };
    if node.status != StateMachineNodeStatus::Running {
        return format!("node status is {:?}", node.status);
    }
    if node.attempt != correlation.attempt {
        return format!(
            "node attempt is {}, correlation attempt is {}",
            node.attempt, correlation.attempt
        );
    }
    if node.delivery_request_id.as_deref() != Some(correlation.delivery_request_id.as_str()) {
        return "delivery_request_id no longer matches node run".to_string();
    }
    if correlation.assignee_bot_id != bot_id {
        return "bot_id does not match correlation assignee".to_string();
    }
    "event no longer matches current node run".to_string()
}

pub(super) fn compiled_has_human_input(compiled: &CompiledStateMachine) -> bool {
    match &compiled.definition.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine
            .nodes
            .values()
            .any(|node| node.kind == StateMachineNodeKind::HumanInput),
        _ => false,
    }
}

pub(super) fn human_input_assignees(compiled: &CompiledStateMachine) -> HashSet<String> {
    match &compiled.definition.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine
            .nodes
            .values()
            .filter_map(|node| {
                if node.kind != StateMachineNodeKind::HumanInput {
                    return None;
                }
                match &node.assignee {
                    Some(StateMachineAssignee::RuntimeActor { actor }) => Some(actor.clone()),
                    _ => None,
                }
            })
            .collect(),
        _ => HashSet::new(),
    }
}

pub(super) fn human_input_prompt_actor_ids(
    node: &bcs_domain::StateMachineNodeDefinition,
    session: &Session,
) -> Result<Vec<String>, CollaborationRuntimeError> {
    let actor_ids = match &node.assignee {
        Some(StateMachineAssignee::RuntimeActor { actor }) => vec![actor.clone()],
        None => session
            .participants
            .iter()
            .filter(|participant| {
                participant.is_human() && participant.effective_mode() == ParticipantMode::Present
            })
            .map(|participant| participant.bot_uuid.clone())
            .collect(),
        Some(StateMachineAssignee::BotBinding { .. }) => {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "human_input prompt cannot target a bot_binding assignee".to_string(),
            ));
        }
    };
    let audience = MessageAudience::directed(actor_ids).map_err(|error| {
        CollaborationRuntimeError::InvalidDefinition(format!(
            "HumanInput prompt audience is invalid: {error}"
        ))
    })?;
    let MessageAudience::Directed { actor_ids } = audience else {
        unreachable!("MessageAudience::directed must produce a directed audience")
    };
    Ok(actor_ids)
}

pub(super) fn build_node_runs(
    compiled: &CompiledStateMachine,
    run: &StateMachineRun,
    resolved_participant_bindings: &BTreeMap<String, ResolvedParticipantBinding>,
) -> Result<Vec<StateMachineNodeRun>, CollaborationRuntimeError> {
    let state_machine = match &compiled.definition.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
        _ => {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "runtime.kind must be state_machine".to_string(),
            ));
        }
    };
    let default_node_timeout_ms = state_machine.defaults.node_timeout_ms;
    let default_max_attempts = state_machine.defaults.max_attempts.max(1);
    let mut nodes = Vec::new();
    for (node_id, node) in &state_machine.nodes {
        let (assignee_bot_id, node_timeout_ms, max_attempts) = match node.kind {
            StateMachineNodeKind::BotTask => {
                let assignee_bot_id = match &node.assignee {
                    Some(StateMachineAssignee::BotBinding { binding }) => {
                        resolved_participant_bindings
                            .get(binding)
                            .and_then(|binding| binding.bot_ids.first().cloned())
                            .ok_or_else(|| {
                                CollaborationRuntimeError::InvalidParticipantBinding(format!(
                                    "node {node_id} assignee binding {binding} has no resolved bot_id"
                                ))
                            })?
                    }
                    _ => {
                        return Err(CollaborationRuntimeError::InvalidDefinition(format!(
                            "node {node_id} assignee is not supported"
                        )))
                    }
                };
                (
                    Some(assignee_bot_id),
                    node.node_timeout_ms
                        .or(default_node_timeout_ms)
                        .filter(|timeout_ms| *timeout_ms > 0),
                    node.max_attempts.unwrap_or(default_max_attempts).max(1),
                )
            }
            StateMachineNodeKind::HumanInput => (
                None,
                node.node_timeout_ms.filter(|timeout_ms| *timeout_ms > 0),
                1,
            ),
            _ => {
                return Err(CollaborationRuntimeError::InvalidDefinition(format!(
                    "node {node_id} kind is not supported"
                )));
            }
        };
        nodes.push(StateMachineNodeRun {
            run_id: run.run_id.clone(),
            node_id: node_id.clone(),
            status: StateMachineNodeStatus::Pending,
            attempt: 0,
            node_timeout_ms,
            timeout_deadline_ms: None,
            max_attempts,
            assignee_bot_id,
            outcome: None,
            responded_by: None,
            delivery_request_id: None,
            bot_delivery_run_id: None,
            artifact_text: None,
            error: None,
            started_at: None,
            completed_at: None,
        });
    }
    Ok(nodes)
}

pub(super) fn build_rerun_node_runs(
    run: &StateMachineRun,
    source_nodes: Vec<StateMachineNodeRun>,
) -> Vec<StateMachineNodeRun> {
    source_nodes
        .into_iter()
        .map(|source| StateMachineNodeRun {
            run_id: run.run_id.clone(),
            node_id: source.node_id,
            status: StateMachineNodeStatus::Pending,
            attempt: 0,
            node_timeout_ms: source.node_timeout_ms,
            timeout_deadline_ms: None,
            max_attempts: source.max_attempts,
            assignee_bot_id: source.assignee_bot_id,
            outcome: None,
            responded_by: None,
            delivery_request_id: None,
            bot_delivery_run_id: None,
            artifact_text: None,
            error: None,
            started_at: None,
            completed_at: None,
        })
        .collect()
}

pub(super) fn run_graph_view(
    run: StateMachineRun,
    node_runs: Vec<StateMachineNodeRun>,
    compiled: &CompiledStateMachine,
    authoring: &CollaborationDefinition,
) -> Result<StateMachineRunGraphView, CollaborationRuntimeError> {
    let state_machine = match &authoring.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
        _ => {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "runtime.kind must be state_machine".to_string(),
            ));
        }
    };
    let node_runs_by_id = node_runs
        .iter()
        .map(|node| (node.node_id.as_str(), node))
        .collect::<BTreeMap<_, _>>();
    let projection = project_definition_graph(compiled)?;
    let plan = compiled.execution_plan.as_ref();
    let edge_routes: BTreeMap<_, _> = plan.into_iter().flat_map(|plan| &plan.edge_metadata)
        .map(|edge| ((edge.source_execution_node_id.as_str(), edge.outcome.as_str(), edge.target_execution_node_id.as_str()), edge.loop_route.clone())).collect();
    let nodes = projection
        .nodes
        .into_iter()
        .map(|node| {
            let run_node = node_runs_by_id.get(node.node_id.as_str()).copied();
            StateMachineGraphNodeView {
                execution: plan.and_then(|plan| plan.node_metadata.get(&node.node_id)).and_then(crate::definition::node_execution_metadata),
                node_id: node.node_id,
                display_name: node.display_name,
                kind: node.kind,
                assignee_display_name: match &node.assignee {
                    Some(StateMachineAssignee::BotBinding { binding }) => authoring.participants.get(binding)
                        .and_then(|participant| participant.display_name.as_deref())
                        .map(str::trim).filter(|name| !name.is_empty()).map(str::to_owned),
                    _ => None,
                },
                assignee: node.assignee,
                final_output: node.final_output,
                status: run_node.map(|node| node.status),
                attempt: run_node.map(|node| node.attempt),
                outcome: run_node.and_then(|node| node.outcome.clone()),
                assignee_bot_id: run_node.and_then(|node| node.assignee_bot_id.clone()),
                started_at: run_node.and_then(|node| node.started_at),
                completed_at: run_node.and_then(|node| node.completed_at),
                sub_status: run_node.and_then(node_sub_status),
            }
        })
        .collect();
    let edges = projection
        .edges
        .into_iter()
        .map(|edge| StateMachineGraphEdgeView {
            display_name: edge.display_name,
            loop_route: edge_routes.get(&(edge.source.as_str(), edge.outcome.as_str(), edge.target.as_str())).cloned().flatten(),
            source: edge.source,
            outcome: edge.outcome,
            target: edge.target,
            guard: edge.guard,
        })
        .collect();
    Ok(StateMachineRunGraphView {
        loops: crate::loop_graph::loop_graph_descriptors(authoring),
        run,
        definition: StateMachineGraphDefinitionView {
            id: compiled.definition.id.clone(),
            version: compiled.definition.version,
            name: compiled.definition.name.clone(),
            graph_mode: state_machine.graph_mode,
            execution_graph_mode: plan.map(|plan| plan.state_machine.graph_mode),
            execution_plan_compiler_version: plan.map(|plan| plan.compiler_version.clone()),
            initial_node: state_machine.initial_node.clone(),
            initial_nodes: compiled.initial_nodes.clone(),
        },
        nodes,
        edges,
    })
}

pub(super) fn node_uses_judge(compiled: &CompiledStateMachine, node_id: &str) -> bool {
    match &compiled.definition.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine
            .nodes
            .get(node_id)
            .is_some_and(|node| node.judge.is_some()),
        _ => false,
    }
}

pub(super) fn node_sub_status(node: &StateMachineNodeRun) -> Option<StateMachineNodeSubStatus> {
    if node.status != StateMachineNodeStatus::Running {
        return None;
    }
    Some(if node.artifact_text.is_some() {
        StateMachineNodeSubStatus::Judging
    } else {
        StateMachineNodeSubStatus::AwaitingResponse
    })
}

pub(super) fn group_context_input(group: &Group, session_id: &str) -> GroupContextInput {
    GroupContextInput {
        session_id: session_id.to_string(),
        driver_bot: group.driver_bot.clone(),
        originator: group.originator().to_string(),
        participants: group
            .participants
            .iter()
            .map(|participant| GroupContextParticipant {
                id: participant.bot_uuid.clone(),
                name: participant.bot_name.clone(),
                role: Some(participant_role_slug(participant.role).to_string()),
                is_bot: participant.is_bot(),
            })
            .collect(),
        bcs_session_id: Some(session_id.to_string()),
    }
}

pub(super) fn participant_role_slug(role: ParticipantRole) -> &'static str {
    match role {
        ParticipantRole::Driver => "driver",
        ParticipantRole::Consultant => "consultant",
        ParticipantRole::Manager => "manager",
        ParticipantRole::Worker => "worker",
        ParticipantRole::Observer => "observer",
    }
}

use super::*;

pub(super) fn extract_text(payload: &Value) -> Option<String> {
    payload
        .get("message")
        .and_then(|message| message.get("content"))
        .and_then(Value::as_array)
        .and_then(|blocks| {
            blocks.iter().find_map(|block| {
                block
                    .get("text")
                    .and_then(Value::as_str)
                    .map(str::to_string)
            })
        })
        .or_else(|| {
            payload
                .get("data")
                .and_then(|data| data.get("text").or_else(|| data.get("delta")))
                .and_then(Value::as_str)
                .map(str::to_string)
        })
        .or_else(|| {
            payload
                .get("text")
                .and_then(Value::as_str)
                .map(str::to_string)
        })
        .map(|text| text.trim().to_string())
        .filter(|text| !text.is_empty())
}

pub(super) fn compact_bot_terminal_event_payload(
    correlation: &StateMachineDeliveryCorrelation,
    cmd: &HandleBotTerminalEventCommand,
) -> Option<Value> {
    if matches!(cmd.state, ChatEventState::Delta) {
        return None;
    }
    let text_len = extract_text(&cmd.event_payload).map(|text| text.chars().count());
    let payload_state = cmd
        .event_payload
        .get("state")
        .and_then(Value::as_str)
        .map(str::to_string);
    let stream = cmd
        .event_payload
        .get("stream")
        .and_then(Value::as_str)
        .map(str::to_string);
    Some(serde_json::json!({
        "run_id": correlation.state_machine_run_id.clone(),
        "node_id": correlation.node_id.clone(),
        "attempt": correlation.attempt,
        "delivery_request_id": correlation.delivery_request_id.clone(),
        "bot_delivery_run_id": cmd.run_id.clone(),
        "assignee_bot_id": correlation.assignee_bot_id.clone(),
        "bot_id": cmd.bot_id.clone(),
        "source_event_type": cmd.event_type.clone(),
        "state": chat_event_state_slug(&cmd.state),
        "payload_state": payload_state,
        "stream": stream,
        "text_len": text_len,
    }))
}

pub(super) fn collect_reachable_targets(
    state_machine: &bcs_domain::StateMachineDefinition,
    initial_targets: &[String],
    reachable: &mut HashSet<String>,
) {
    let mut stack = initial_targets.to_vec();
    while let Some(node_id) = stack.pop() {
        if !reachable.insert(node_id.clone()) {
            continue;
        }
        let Some(node) = state_machine.nodes.get(&node_id) else {
            continue;
        };
        for transition in node.transitions.values() {
            for target in &transition.targets {
                stack.push(target.clone());
            }
        }
    }
}

pub(super) fn normalize_state_machine_event_payload(
    payload: &Value,
    group_id: &str,
    session_id: &str,
    run_id: &str,
    state: &ChatEventState,
) -> Value {
    let mut payload = match state {
        ChatEventState::Error | ChatEventState::Aborted => serde_json::json!({"reason": "node_failed"}),
        _ => payload.clone(),
    };
    if let Some(object) = payload.as_object_mut() {
        object
            .entry("run_id".to_string())
            .or_insert_with(|| Value::String(run_id.to_string()));
        object
            .entry("bcs_group_id".to_string())
            .or_insert_with(|| Value::String(group_id.to_string()));
        object
            .entry("bcs_session_id".to_string())
            .or_insert_with(|| Value::String(session_id.to_string()));
        object
            .entry("state".to_string())
            .or_insert_with(|| Value::String(chat_event_state_slug(state).to_string()));
    }
    payload
}

pub(super) fn workbench_event_name<'a>(event_type: &'a str, state: &ChatEventState) -> &'a str {
    match event_type {
        "agent" => "agent",
        "chat" | "chat.event" => match state {
            ChatEventState::ToolCallStart | ChatEventState::ToolCallEnd => "agent",
            ChatEventState::Delta
            | ChatEventState::Final
            | ChatEventState::Error
            | ChatEventState::Aborted => "chat",
        },
        _ => event_type,
    }
}

pub(super) fn chat_event_state_slug(state: &ChatEventState) -> &'static str {
    match state {
        ChatEventState::Delta => "delta",
        ChatEventState::Final => "final",
        ChatEventState::Aborted => "aborted",
        ChatEventState::Error => "error",
        ChatEventState::ToolCallStart => "tool_call_start",
        ChatEventState::ToolCallEnd => "tool_call_end",
    }
}

pub(super) fn bot_display_name(group: &Group, bot_id: &str) -> Option<String> {
    group
        .participants
        .iter()
        .find(|participant| participant.bot_uuid == bot_id)
        .and_then(|participant| participant.bot_name.clone())
}

pub(super) fn state_machine_message_metadata(
    run: &StateMachineRun,
    node: &StateMachineNodeRun,
    event: &str,
    execution: Option<&bcs_domain::StateMachineNodeExecutionMetadata>,
) -> Value {
    let mut value = serde_json::json!({
        "state_machine": {
            "run_id": run.run_id.clone(),
            "definition_id": run.definition_id.clone(),
            "definition_version": run.definition_version,
            "node_id": node.node_id.clone(),
            "attempt": node.attempt,
            "event": event,
            "status": node.status,
            "assignee_bot_id": node.assignee_bot_id.clone(),
            "delivery_request_id": node.delivery_request_id.clone(),
            "bot_delivery_run_id": node.bot_delivery_run_id.clone(),
        }
    });
    if let Some(execution) = execution { value["state_machine"]["execution"] = serde_json::json!(execution); }
    value
}

pub(super) fn state_machine_human_input_prompt_metadata(
    run: &StateMachineRun,
    node: &StateMachineNodeRun,
    pending: &PendingHumanNodeView,
    assignee_actor_ids: &[String],
) -> Value {
    let mut value = serde_json::json!({
        "state_machine": {
            "run_id": run.run_id.clone(),
            "definition_id": run.definition_id.clone(),
            "definition_version": run.definition_version,
            "node_id": node.node_id.clone(),
            "attempt": node.attempt,
            "event": "human_input_prompt",
            "status": node.status,
            "assignee_actor_ids": assignee_actor_ids,
            "response_ref": pending.response_ref,
            "timeout_deadline_ms": pending.timeout_deadline_ms,
        }
    });
    if let Some(execution) = &pending.execution {
        value["state_machine"]["execution"] = serde_json::json!(execution);
    }
    value
}

pub(super) fn state_machine_panel_metadata(run: &StateMachineRun, component: Option<&str>) -> Value {
    let mut state_machine = serde_json::json!({
        "run_id": run.run_id.clone(),
        "definition_id": run.definition_id.clone(),
        "definition_version": run.definition_version,
        "event": "panel",
    });
    if let Some(component) = component {
        state_machine["component"] = Value::String(component.to_string());
    }
    serde_json::json!({ "state_machine": state_machine })
}

pub(super) fn default_state_machine_opening_message(
    run_id: &str,
    session_title: Option<&str>,
) -> RenderedOpeningMessage {
    let title_suffix = session_title
        .map(str::trim)
        .filter(|title| !title.is_empty())
        .unwrap_or("新会话");
    let title = format!("State Machine - {title_suffix}");
    let tab_json = single_quoted_json_attr(format!(
        "{{\"id\":{},\"title\":{},\"closable\":true}}",
        json_string(&format!("state-machine-run-{run_id}")),
        json_string(&title)
    ));
    let params_json = single_quoted_json_attr(format!("{{\"runId\":{}}}", json_string(run_id)));
    RenderedOpeningMessage {
        content: format!(
            "<AixUI\n  type=\"panel\"\n  component=\"bcsPanel.StateMachineRunView\"\n  tab='{tab_json}'\n  params='{params_json}'\n/>"
        ),
        component: Some("bcsPanel.StateMachineRunView".to_string()),
    }
}

pub(super) fn render_state_machine_opening_message(
    group: &Group,
    run: &StateMachineRun,
    session_title: Option<&str>,
) -> Result<RenderedOpeningMessage, CollaborationRuntimeError> {
    // Chat and Manager-Worker opening messages are Session-scoped UI content.
    // A one-shot StateMachine run inside either strategy must keep its own
    // default panel instead of interpreting that Session template as a Run
    // opening message.
    if group.group_strategy != GroupStrategy::StateMachine {
        if let Some(opening_message) = run.opening_message_override.as_ref() {
            return render_run_opening_message(opening_message, group, run, session_title);
        }
        return Ok(default_state_machine_opening_message(
            &run.run_id,
            session_title,
        ));
    }
    let Some(opening_message) = group.opening_message.as_ref() else {
        return Ok(default_state_machine_opening_message(
            &run.run_id,
            session_title,
        ));
    };
    render_run_opening_message(opening_message, group, run, session_title)
}

pub(super) fn render_run_opening_message(
    opening_message: &OpeningMessage,
    group: &Group,
    run: &StateMachineRun,
    session_title: Option<&str>,
) -> Result<RenderedOpeningMessage, CollaborationRuntimeError> {
    opening_message
        .render(OpeningMessageRenderContext::StateMachineRun {
            group_id: &group.id,
            session_id: &run.session_id,
            run_id: &run.run_id,
            group_name: group.label.as_deref(),
            session_name: session_title,
        })
        .map_err(|error| {
            CollaborationRuntimeError::InvalidRequest(format!("invalid_opening_message: {error}"))
        })
}

pub(super) fn json_string(value: &str) -> String {
    serde_json::to_string(value).unwrap_or_else(|_| "\"\"".to_string())
}

pub(super) fn single_quoted_json_attr(value: String) -> String {
    value.replace('\'', "\\u0027")
}

pub(super) fn apply_message_window(
    messages: Vec<GroupMessage>, limit: u64, before: Option<u64>,
) -> Vec<GroupMessage> {
    let messages = messages.into_iter().filter(|message| before.is_none_or(|timestamp| message.timestamp < timestamp)).collect();
    merge_state_machine_history(Vec::new(), messages, limit)
}

pub(super) fn final_output_text(
    compiled: &CompiledStateMachine,
    nodes: &[StateMachineNodeRun],
) -> Option<String> {
    let state_machine = match &compiled.definition.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
        _ => return None,
    };
    let final_node_id = state_machine.nodes.iter().find_map(|(node_id, node)| {
        if node.final_output {
            Some(node_id)
        } else {
            None
        }
    })?;
    nodes
        .iter()
        .find(|node| &node.node_id == final_node_id)
        .and_then(|node| node.artifact_text.clone())
}

pub(super) fn judge_service_error_message(error: &ServiceError) -> String {
    match error {
        ServiceError::InternalError(message) => message.clone(),
        _ => error.to_string(),
    }
}

pub(super) fn elapsed_ms(started_at: Instant) -> u64 {
    started_at
        .elapsed()
        .as_millis()
        .try_into()
        .unwrap_or(u64::MAX)
}

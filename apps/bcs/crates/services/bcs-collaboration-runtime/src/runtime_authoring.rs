use super::*;

pub(super) fn resolve_participant_bindings(
    group: &Group,
    compiled: &CompiledStateMachine,
    group_binding: Option<&GroupRuntimeBinding>,
) -> Result<BTreeMap<String, ResolvedParticipantBinding>, CollaborationRuntimeError> {
    let definition = &compiled.definition;
    let runtime_bindings = group_binding
        .map(|binding| &binding.participant_bindings)
        .filter(|bindings| !bindings.is_empty());
    if let Some(bindings) = runtime_bindings {
        for binding_key in bindings.keys() {
            if !definition.participants.contains_key(binding_key) {
                return invalid_participant_binding(format!(
                    "participant_bindings contains undeclared slot: {binding_key}"
                ));
            }
        }
    }

    let referenced_slots = referenced_participant_slots(compiled)?;
    let group_participants = group
        .participants
        .iter()
        .map(|participant| participant.bot_uuid.as_str())
        .collect::<HashSet<_>>();
    let mut resolved = BTreeMap::new();
    for (slot, definition_binding) in &definition.participants {
        let (source, binding_source, bot_ids) = if let Some(runtime_binding) =
            runtime_bindings.and_then(|bindings| bindings.get(slot))
        {
            (
                "group_runtime_binding".to_string(),
                Some(runtime_binding.source.clone()),
                runtime_binding_bot_ids(slot, runtime_binding)?,
            )
        } else if let Some(bot_id) = definition_binding
            .bot_id
            .as_deref()
            .map(str::trim)
            .filter(|bot_id| !bot_id.is_empty())
        {
            (
                "definition_legacy_bot_id".to_string(),
                None,
                vec![bot_id.to_string()],
            )
        } else if definition_binding.required || referenced_slots.contains(slot) {
            return invalid_participant_binding(format!(
                "participant slot {slot} has no runtime binding or legacy bot_id"
            ));
        } else {
            continue;
        };

        for bot_id in &bot_ids {
            if !group_participants.contains(bot_id.as_str()) {
                return invalid_participant_binding(format!(
                    "participant slot {slot} bot_id is not a group participant: {bot_id}"
                ));
            }
        }
        if referenced_slots.contains(slot) && bot_ids.len() != 1 {
            return invalid_participant_binding(format!(
                "participant slot {slot} is assigned to a node and must resolve to exactly one bot in the current runtime"
            ));
        }
        let participants = bot_ids
            .iter()
            .map(|bot_id| ResolvedParticipant {
                bot_id: bot_id.clone(),
                bcs_participant_role: inferred_participant_role(group, bot_id),
            })
            .collect();
        resolved.insert(
            slot.clone(),
            ResolvedParticipantBinding {
                source,
                binding_source,
                bot_ids,
                participants,
                extensions: Default::default(),
            },
        );
    }

    for slot in &referenced_slots {
        if !resolved.contains_key(slot) {
            return invalid_participant_binding(format!(
                "node assignee binding has no resolved participant slot: {slot}"
            ));
        }
    }
    Ok(resolved)
}

pub(super) fn validate_runtime_participant_bindings(
    definition: &CollaborationDefinition,
    group: &Group,
    participant_bindings: &BTreeMap<String, RuntimeParticipantBinding>,
) -> Result<(), CollaborationRuntimeError> {
    let group_participants = group
        .participants
        .iter()
        .map(|participant| participant.bot_uuid.as_str())
        .collect::<HashSet<_>>();
    for (slot, binding) in participant_bindings {
        if !definition.participants.contains_key(slot) {
            return invalid_participant_binding(format!(
                "participant_bindings contains undeclared slot: {slot}"
            ));
        }
        for bot_id in runtime_binding_bot_ids(slot, binding)? {
            if !group_participants.contains(bot_id.as_str()) {
                return invalid_participant_binding(format!(
                    "participant slot {slot} bot_id is not a group participant: {bot_id}"
                ));
            }
        }
    }
    Ok(())
}

pub(super) fn referenced_participant_slots(
    compiled: &CompiledStateMachine,
) -> Result<HashSet<String>, CollaborationRuntimeError> {
    let state_machine = match &compiled.definition.runtime {
        CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
        _ => {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "runtime.kind must be state_machine".to_string(),
            ));
        }
    };
    let mut slots = HashSet::new();
    for node in state_machine.nodes.values() {
        if let Some(StateMachineAssignee::BotBinding { binding }) = &node.assignee {
            slots.insert(binding.clone());
        }
    }
    Ok(slots)
}

pub(super) fn runtime_binding_bot_ids(
    slot: &str,
    binding: &RuntimeParticipantBinding,
) -> Result<Vec<String>, CollaborationRuntimeError> {
    if binding.source != "manual" {
        return invalid_participant_binding(format!(
            "participant slot {slot} binding source is unsupported: {}",
            binding.source
        ));
    }
    let mut seen = HashSet::new();
    let mut bot_ids = Vec::new();
    for raw_bot_id in &binding.bot_ids {
        let bot_id = raw_bot_id.trim();
        if bot_id.is_empty() {
            return invalid_participant_binding(format!(
                "participant slot {slot} contains empty bot_id"
            ));
        }
        if !seen.insert(bot_id.to_string()) {
            return invalid_participant_binding(format!(
                "participant slot {slot} contains duplicate bot_id: {bot_id}"
            ));
        }
        bot_ids.push(bot_id.to_string());
    }
    if bot_ids.is_empty() {
        return invalid_participant_binding(format!(
            "participant slot {slot} binding bot_ids must not be empty"
        ));
    }
    Ok(bot_ids)
}

pub(super) fn inferred_participant_role(group: &Group, bot_id: &str) -> ParticipantRole {
    if bot_id == group.driver_bot {
        ParticipantRole::Driver
    } else {
        ParticipantRole::Consultant
    }
}

pub(super) fn session_state_machine_permission_view(
    session_id: &str,
    group: &Group,
    caller_bot_id: &str,
    allowed: bool,
    reason_code: &str,
    message: &str,
    active_run_id: Option<String>,
) -> SessionStateMachinePermissionView {
    SessionStateMachinePermissionView {
        session_id: session_id.to_string(),
        group_id: group.id.clone(),
        caller_bot_id: caller_bot_id.to_string(),
        allowed,
        reason_code: reason_code.to_string(),
        message: message.to_string(),
        policy_version: SESSION_STATE_MACHINE_POLICY_VERSION.to_string(),
        group_strategy: group_strategy_slug(group.group_strategy).to_string(),
        group_owner_bot_id: group.driver_bot.clone(),
        active_run_id,
    }
}

pub(super) fn group_strategy_slug(strategy: GroupStrategy) -> &'static str {
    match strategy {
        GroupStrategy::Chat => "chat",
        GroupStrategy::ManagerWorker => "manager_worker",
        GroupStrategy::StateMachine => "state_machine",
    }
}

pub(super) fn invalid_participant_binding<T>(
    message: impl Into<String>,
) -> Result<T, CollaborationRuntimeError> {
    Err(CollaborationRuntimeError::InvalidParticipantBinding(
        message.into(),
    ))
}

pub(super) fn definition_yaml_for_record(
    record: &CollaborationDefinitionRecord,
) -> (Option<String>, DefinitionYamlSource) {
    if let Some(source_yaml) = record
        .yaml_text
        .as_deref()
        .filter(|source_yaml| !source_yaml.is_empty())
    {
        return (
            Some(source_yaml.to_string()),
            DefinitionYamlSource::Original,
        );
    }
    match generated_authoring_yaml(&record.definition) {
        Ok(generated) => (Some(generated), DefinitionYamlSource::GeneratedNormalized),
        Err(_) => (None, DefinitionYamlSource::Unavailable),
    }
}

pub(super) fn generated_authoring_yaml(
    definition: &CollaborationDefinition,
) -> Result<String, serde_yaml::Error> {
    let mut value = serde_yaml::to_value(definition)?;
    if let Some(mapping) = value.as_mapping_mut() {
        mapping.shift_remove("id");
        mapping.shift_remove("version");
        remove_string_value(mapping, "api_version", "bcs.collaboration/v1");
        mapping.shift_remove("requires");
        cleanup_metadata_authoring_yaml(mapping);
        cleanup_participants_authoring_yaml(mapping);
        cleanup_state_machine_authoring_yaml(mapping);
        remove_empty_mapping(mapping, "extensions");
    }
    serde_yaml::to_string(&value)
}

pub(super) fn cleanup_metadata_authoring_yaml(mapping: &mut serde_yaml::Mapping) {
    let remove_metadata = if let Some(metadata) = mapping
        .get_mut("metadata")
        .and_then(serde_yaml::Value::as_mapping_mut)
    {
        remove_empty_mapping(metadata, "labels");
        remove_empty_mapping(metadata, "extensions");
        metadata.is_empty()
    } else {
        false
    };
    if remove_metadata {
        mapping.shift_remove("metadata");
    }
}

pub(super) fn cleanup_participants_authoring_yaml(mapping: &mut serde_yaml::Mapping) {
    if let Some(participants) = mapping
        .get_mut("participants")
        .and_then(serde_yaml::Value::as_mapping_mut)
    {
        for participant in participants.values_mut() {
            if let Some(participant) = participant.as_mapping_mut() {
                participant.shift_remove("bcs_participant_role");
                remove_bool_value(participant, "required", false);
                remove_empty_mapping(participant, "extensions");
            }
        }
    }
    remove_empty_mapping(mapping, "participants");
}

pub(super) fn cleanup_state_machine_authoring_yaml(mapping: &mut serde_yaml::Mapping) {
    let Some(runtime) = mapping
        .get_mut("runtime")
        .and_then(serde_yaml::Value::as_mapping_mut)
    else {
        return;
    };
    let Some(state_machine) = runtime
        .get_mut("state_machine")
        .and_then(serde_yaml::Value::as_mapping_mut)
    else {
        return;
    };
    remove_i64_value(state_machine, "version", 1);
    remove_string_value(state_machine, "graph_mode", "acyclic");
    remove_default_projection(state_machine);
    remove_default_state_machine_defaults(state_machine);
    remove_empty_mapping(state_machine, "variables");
    remove_empty_mapping(state_machine, "events");
    remove_empty_mapping(state_machine, "extensions");
    cleanup_state_machine_nodes_authoring_yaml(state_machine);
}

pub(super) fn remove_default_projection(mapping: &mut serde_yaml::Mapping) {
    let Some(projection) = mapping
        .get("projection")
        .and_then(serde_yaml::Value::as_mapping)
    else {
        return;
    };
    if projection.len() == 1
        && matches!(
            projection.get("default_visibility"),
            Some(serde_yaml::Value::String(value)) if value == "private"
        )
    {
        mapping.shift_remove("projection");
    }
}

pub(super) fn remove_default_state_machine_defaults(mapping: &mut serde_yaml::Mapping) {
    let remove_defaults = if let Some(defaults) = mapping
        .get_mut("defaults")
        .and_then(serde_yaml::Value::as_mapping_mut)
    {
        remove_i64_value(defaults, "max_attempts", 1);
        defaults.is_empty()
    } else {
        false
    };
    if remove_defaults {
        mapping.shift_remove("defaults");
    }
}

pub(super) fn cleanup_state_machine_nodes_authoring_yaml(mapping: &mut serde_yaml::Mapping) {
    let Some(nodes) = mapping
        .get_mut("nodes")
        .and_then(serde_yaml::Value::as_mapping_mut)
    else {
        return;
    };
    for node in nodes.values_mut() {
        let Some(node) = node.as_mapping_mut() else {
            continue;
        };
        remove_bool_value(node, "final_output", false);
        remove_empty_mapping(node, "extensions");
        cleanup_node_transitions_authoring_yaml(node);
        cleanup_judge_authoring_yaml(node);
    }
}

pub(super) fn cleanup_node_transitions_authoring_yaml(mapping: &mut serde_yaml::Mapping) {
    let Some(transitions) = mapping
        .get_mut("transitions")
        .and_then(serde_yaml::Value::as_mapping_mut)
    else {
        return;
    };
    for transition in transitions.values_mut() {
        let Some(transition) = transition.as_mapping_mut() else {
            continue;
        };
        remove_empty_sequence(transition, "targets");
    }
    remove_empty_mapping(mapping, "transitions");
}

pub(super) fn cleanup_judge_authoring_yaml(mapping: &mut serde_yaml::Mapping) {
    let Some(judge) = mapping
        .get_mut("judge")
        .and_then(serde_yaml::Value::as_mapping_mut)
    else {
        return;
    };
    remove_empty_mapping(judge, "extensions");
}

pub(super) fn remove_empty_mapping(mapping: &mut serde_yaml::Mapping, key: &str) {
    if matches!(
        mapping.get(key),
        Some(serde_yaml::Value::Mapping(value)) if value.is_empty()
    ) {
        mapping.shift_remove(key);
    }
}

pub(super) fn remove_empty_sequence(mapping: &mut serde_yaml::Mapping, key: &str) {
    if matches!(
        mapping.get(key),
        Some(serde_yaml::Value::Sequence(value)) if value.is_empty()
    ) {
        mapping.shift_remove(key);
    }
}

pub(super) fn remove_bool_value(mapping: &mut serde_yaml::Mapping, key: &str, expected: bool) {
    if matches!(
        mapping.get(key),
        Some(serde_yaml::Value::Bool(value)) if *value == expected
    ) {
        mapping.shift_remove(key);
    }
}

pub(super) fn remove_string_value(mapping: &mut serde_yaml::Mapping, key: &str, expected: &str) {
    if matches!(
        mapping.get(key),
        Some(serde_yaml::Value::String(value)) if value == expected
    ) {
        mapping.shift_remove(key);
    }
}

pub(super) fn remove_i64_value(mapping: &mut serde_yaml::Mapping, key: &str, expected: i64) {
    if matches!(
        mapping.get(key),
        Some(serde_yaml::Value::Number(value)) if value.as_i64() == Some(expected)
    ) {
        mapping.shift_remove(key);
    }
}

pub(super) fn parse_authoring_definition_yaml(
    yaml: &str,
) -> Result<CollaborationDefinition, CollaborationRuntimeError> {
    reject_authoring_yaml_identity(yaml)?;
    validate_v2_definition_input(serde_yaml::from_str(yaml)
        .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?)?;
    serde_yaml::from_str(yaml)
        .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))
}

pub(super) fn validate_v2_definition_input(raw: serde_yaml::Value) -> Result<(), CollaborationRuntimeError> {
    crate::validation::validate_v2_runtime_input(&raw).map_err(|error| {
        CollaborationRuntimeError::InvalidDefinition(format!("{} {}: {}", error.code, error.path, error.message))
    })
}

pub(super) fn reject_authoring_yaml_identity(yaml: &str) -> Result<(), CollaborationRuntimeError> {
    if yaml.as_bytes().len() > MAX_COLLABORATION_DEFINITION_YAML_BYTES {
        return Err(CollaborationRuntimeError::InvalidDefinition(format!(
            "collaboration definition YAML exceeds {} bytes",
            MAX_COLLABORATION_DEFINITION_YAML_BYTES
        )));
    }
    let value: serde_yaml::Value = serde_yaml::from_str(yaml)
        .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?;
    let Some(mapping) = value.as_mapping() else {
        return Ok(());
    };
    for key in mapping.keys() {
        if matches!(key.as_str(), Some("id" | "version")) {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "collaboration definition YAML must not contain top-level id or version"
                    .to_string(),
            ));
        }
    }
    Ok(())
}

pub(super) async fn ensure_candidate_definition_slot_is_compatible(
    definitions: &dyn StateMachineDefinitionRepoPort,
    candidate_ref: &CollaborationDefinitionRef,
    incoming_definition: &CollaborationDefinition,
    incoming_source_yaml: &str,
) -> Result<(), CollaborationRuntimeError> {
    let Some(existing) = definitions
        .get_record(&candidate_ref.id, candidate_ref.version)
        .await?
    else {
        return Ok(());
    };
    let existing_json = normalized_definition_json(&existing.definition)?;
    let incoming_json = normalized_definition_json(incoming_definition)?;
    if existing_json != incoming_json {
        return Err(CollaborationRuntimeError::Conflict(format!(
            "CollaborationDefinition '{}@{}' already exists with different content",
            candidate_ref.id, candidate_ref.version
        )));
    }
    if let Some(existing_yaml) = existing
        .yaml_text
        .as_deref()
        .filter(|existing_yaml| !existing_yaml.is_empty())
    {
        if existing_yaml != incoming_source_yaml {
            return Err(CollaborationRuntimeError::Conflict(format!(
                "CollaborationDefinition '{}@{}' already exists with different source YAML",
                candidate_ref.id, candidate_ref.version
            )));
        }
    }
    Ok(())
}

pub(super) fn normalized_definition_json(
    definition: &CollaborationDefinition,
) -> Result<String, CollaborationRuntimeError> {
    serde_json::to_string(definition)
        .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))
}

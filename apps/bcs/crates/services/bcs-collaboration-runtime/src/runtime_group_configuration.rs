use super::*;

impl CollaborationRuntime {
    pub(super) async fn execute_patch_group_collaboration_definition(
        &self,
        cmd: PatchGroupCollaborationDefinitionCommand,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        let group = self.groups.get(&cmd.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {}", cmd.group_id))
        })?;
        let binding = self.bindings.get(&cmd.group_id).await?.ok_or_else(|| {
            CollaborationRuntimeError::Conflict(
                "group has no default collaboration definition binding".to_string(),
            )
        })?;
        if binding.default_definition.as_ref() != Some(&cmd.base_definition) {
            return Err(CollaborationRuntimeError::Conflict(
                "base_definition does not match current group default definition".to_string(),
            ));
        }
        let mut definition = parse_authoring_definition_yaml(&cmd.definition_yaml)?;
        definition.id = cmd.base_definition.id.clone();
        definition.version = cmd.base_definition.version.checked_add(1).ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(
                "base_definition.version is too large to create a next version".to_string(),
            )
        })?;
        reject_explicit_participant_roles(&definition)?;
        let compiled = self.compile_for_execution(definition)?;
        let candidate_ref = CollaborationDefinitionRef {
            id: compiled.definition.id.clone(),
            version: compiled.definition.version,
        };
        let final_participant_bindings = cmd
            .participant_bindings
            .unwrap_or_else(|| binding.participant_bindings.clone());
        validate_runtime_participant_bindings(
            &compiled.definition,
            &group,
            &final_participant_bindings,
        )?;
        resolve_participant_bindings(
            &group,
            &compiled.execution,
            Some(&GroupRuntimeBinding {
                group_id: group.id.clone(),
                group_version: group.version,
                default_definition: Some(candidate_ref.clone()),
                participant_bindings: final_participant_bindings.clone(),
                auto_start_on_service_invocation: binding.auto_start_on_service_invocation,
            }),
        )?;
        ensure_candidate_definition_slot_is_compatible(
            self.definitions.as_ref(),
            &candidate_ref,
            &compiled.definition,
            &cmd.definition_yaml,
        )
        .await?;
        self.definitions
            .upsert_with_source_yaml(compiled.definition, cmd.definition_yaml)
            .await?;
        let rebound = self
            .bindings
            .bind_default_definition_if_current(
                &cmd.group_id,
                group.version,
                Some(cmd.base_definition),
                Some(candidate_ref),
                Some(final_participant_bindings),
                binding.auto_start_on_service_invocation,
            )
            .await?;
        if !rebound {
            return Err(CollaborationRuntimeError::Conflict(
                "group default definition changed while applying patch".to_string(),
            ));
        }
        self.group_collaboration_definition_view(&cmd.group_id)
            .await
    }

    pub(super) async fn execute_upgrade_group_collaboration_definition(
        &self,
        cmd: UpgradeGroupCollaborationDefinitionCommand,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        if cmd.target_definition.id != cmd.base_definition.id {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "target_definition.id must match base_definition.id".to_string(),
            ));
        }
        if cmd.target_definition.version <= cmd.base_definition.version {
            return Err(CollaborationRuntimeError::InvalidRequest(
                "target_definition.version must be greater than base_definition.version"
                    .to_string(),
            ));
        }
        let group = self.groups.get(&cmd.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {}", cmd.group_id))
        })?;
        let binding = self.bindings.get(&cmd.group_id).await?.ok_or_else(|| {
            CollaborationRuntimeError::Conflict(
                "group has no default collaboration definition binding".to_string(),
            )
        })?;
        if binding.default_definition.as_ref() != Some(&cmd.base_definition) {
            return Err(CollaborationRuntimeError::Conflict(
                "base_definition does not match current group default definition".to_string(),
            ));
        }
        let definition = self
            .definitions
            .get(&cmd.target_definition.id, cmd.target_definition.version)
            .await?
            .ok_or_else(|| {
                CollaborationRuntimeError::DefinitionNotFound(
                    cmd.target_definition.id.clone(),
                    cmd.target_definition.version,
                )
            })?;
        let compiled = self.compile_for_execution(definition)?;
        let final_participant_bindings = cmd
            .participant_bindings
            .unwrap_or_else(|| binding.participant_bindings.clone());
        validate_runtime_participant_bindings(
            &compiled.definition,
            &group,
            &final_participant_bindings,
        )?;
        resolve_participant_bindings(
            &group,
            &compiled.execution,
            Some(&GroupRuntimeBinding {
                group_id: group.id.clone(),
                group_version: group.version,
                default_definition: Some(cmd.target_definition.clone()),
                participant_bindings: final_participant_bindings.clone(),
                auto_start_on_service_invocation: binding.auto_start_on_service_invocation,
            }),
        )?;
        let rebound = self
            .bindings
            .bind_default_definition_if_current(
                &cmd.group_id,
                group.version,
                Some(cmd.base_definition),
                Some(cmd.target_definition),
                Some(final_participant_bindings),
                binding.auto_start_on_service_invocation,
            )
            .await?;
        if !rebound {
            return Err(CollaborationRuntimeError::Conflict(
                "group default definition changed while applying upgrade".to_string(),
            ));
        }
        self.group_collaboration_definition_view(&cmd.group_id)
            .await
    }

    pub(super) async fn execute_configure_group_runtime(
        &self,
        cmd: ConfigureGroupRuntimeCommand,
    ) -> Result<ConfigureGroupRuntimeOutcome, CollaborationRuntimeError> {
        let group = self.groups.get(&cmd.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest(format!("group not found: {}", cmd.group_id))
        })?;

        let participant_bindings = cmd.participant_bindings;
        let mut definition_for_validation = None;
        let default_definition = if let Some(yaml) = cmd.definition_yaml {
            validate_v2_definition_input(serde_yaml::from_str(&yaml)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?)?;
            let definition: CollaborationDefinition = serde_yaml::from_str(&yaml)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?;
            reject_explicit_participant_roles(&definition)?;
            let compiled = self.compile_for_execution(definition)?;
            let definition_ref = CollaborationDefinitionRef {
                id: compiled.definition.id.clone(),
                version: compiled.definition.version,
            };
            definition_for_validation = Some(compiled.definition.clone());
            self.definitions
                .upsert_with_source_yaml(compiled.definition, yaml)
                .await?;
            Some(definition_ref)
        } else if let Some(value) = cmd.definition {
            validate_v2_definition_input(serde_yaml::to_value(&value)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?)?;
            let definition: CollaborationDefinition = serde_json::from_value(value)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?;
            reject_explicit_participant_roles(&definition)?;
            let compiled = self.compile_for_execution(definition)?;
            let definition_ref = CollaborationDefinitionRef {
                id: compiled.definition.id.clone(),
                version: compiled.definition.version,
            };
            definition_for_validation = Some(compiled.definition.clone());
            self.definitions.upsert(compiled.definition).await?;
            Some(definition_ref)
        } else if let Some(definition_ref) = cmd.definition_ref {
            let definition = self
                .definitions
                .get(&definition_ref.id, definition_ref.version)
                .await?
                .ok_or_else(|| {
                    CollaborationRuntimeError::DefinitionNotFound(
                        definition_ref.id.clone(),
                        definition_ref.version,
                    )
                })?;
            let compiled = self.compile_for_execution(definition)?;
            definition_for_validation = Some(compiled.definition);
            Some(definition_ref)
        } else {
            None
        };
        if !participant_bindings.is_empty() {
            let definition = definition_for_validation.as_ref().ok_or_else(|| {
                CollaborationRuntimeError::InvalidParticipantBinding(
                    "participant_bindings require a default collaboration definition".to_string(),
                )
            })?;
            validate_runtime_participant_bindings(definition, &group, &participant_bindings)?;
        }
        let requires_human_input_channel =
            definition_for_validation
                .as_ref()
                .is_some_and(|definition| {
                    matches!(
                        &definition.runtime,
                        CollaborationRuntimeDefinition::StateMachine(state_machine)
                            if state_machine.human_input_channel.is_some()
                    )
                });

        self.bindings
            .bind_default_definition(
                &cmd.group_id,
                group.version,
                default_definition.clone(),
                Some(participant_bindings),
                cmd.auto_start_on_service_invocation,
            )
            .await?;

        Ok(ConfigureGroupRuntimeOutcome {
            group_id: cmd.group_id,
            default_definition,
            auto_start_on_service_invocation: cmd.auto_start_on_service_invocation,
            requires_human_input_channel,
        })
    }
}

use super::*;

#[async_trait]
impl StateMachineDefinitionRepoPort for MemoryCollaborationStore {
    async fn upsert(&self, definition: CollaborationDefinition) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let key = (definition.id.clone(), definition.version);
        let incoming_json = definition_json(&definition)?;
        let incoming_hash = sha256_hex(incoming_json.as_bytes());
        if let Some(existing) = inner.definitions.get(&key) {
            let existing_json = definition_json(existing)?;
            let existing_hash = sha256_hex(existing_json.as_bytes());
            if existing_hash != incoming_hash {
                return Err(definition_conflict_error(
                    &definition.id,
                    definition.version,
                    &existing_hash,
                    &incoming_hash,
                ));
            }
            inner
                .definition_sources
                .entry(key)
                .or_insert(DefinitionSourceRecord {
                    source_format: "json".to_string(),
                    yaml_text: None,
                    content_hash: incoming_hash,
                });
            return Ok(());
        }
        inner.definitions.insert(key.clone(), definition);
        inner.definition_sources.insert(
            key,
            DefinitionSourceRecord {
                source_format: "json".to_string(),
                yaml_text: None,
                content_hash: incoming_hash,
            },
        );
        Ok(())
    }

    async fn upsert_with_source_yaml(
        &self,
        definition: CollaborationDefinition,
        source_yaml: String,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let key = (definition.id.clone(), definition.version);
        let incoming_json = definition_json(&definition)?;
        let incoming_hash = sha256_hex(incoming_json.as_bytes());
        if let Some(existing) = inner.definitions.get(&key) {
            let existing_json = definition_json(existing)?;
            let existing_hash = sha256_hex(existing_json.as_bytes());
            if existing_hash != incoming_hash {
                return Err(definition_conflict_error(
                    &definition.id,
                    definition.version,
                    &existing_hash,
                    &incoming_hash,
                ));
            }
            if let Some(existing_source) = inner.definition_sources.get(&key) {
                if let Some(existing_yaml) = existing_source.yaml_text.as_deref() {
                    if existing_yaml != source_yaml {
                        return Err(ServiceError::Conflict(format!(
                            "CollaborationDefinition '{}@{}' already exists with different source YAML",
                            definition.id, definition.version
                        )));
                    }
                }
            }
            inner.definition_sources.insert(
                key,
                DefinitionSourceRecord {
                    source_format: "yaml".to_string(),
                    yaml_text: Some(source_yaml),
                    content_hash: incoming_hash,
                },
            );
            return Ok(());
        }
        inner.definitions.insert(key.clone(), definition);
        inner.definition_sources.insert(
            key,
            DefinitionSourceRecord {
                source_format: "yaml".to_string(),
                yaml_text: Some(source_yaml),
                content_hash: incoming_hash,
            },
        );
        Ok(())
    }

    async fn get(&self, id: &str, version: i32) -> ServiceResult<Option<CollaborationDefinition>> {
        let inner = self.inner.read().await;
        Ok(inner.definitions.get(&(id.to_string(), version)).cloned())
    }

    async fn get_record(
        &self,
        id: &str,
        version: i32,
    ) -> ServiceResult<Option<CollaborationDefinitionRecord>> {
        let inner = self.inner.read().await;
        let key = (id.to_string(), version);
        let Some(definition) = inner.definitions.get(&key).cloned() else {
            return Ok(None);
        };
        let source = inner.definition_sources.get(&key);
        let computed_hash = if source.is_none() {
            let normalized_json = definition_json(&definition)?;
            Some(sha256_hex(normalized_json.as_bytes()))
        } else {
            None
        };
        Ok(Some(CollaborationDefinitionRecord {
            definition,
            source_format: source.map(|source| source.source_format.clone()),
            yaml_text: source.and_then(|source| source.yaml_text.clone()),
            content_hash: source
                .map(|source| source.content_hash.clone())
                .or(computed_hash),
        }))
    }

    async fn save_run_snapshot(
        &self,
        run: &StateMachineRun,
        _group_version: i32,
        definition: &CollaborationDefinition,
        resolved_participant_bindings: Option<&BTreeMap<String, ResolvedParticipantBinding>>,
        execution_plan: Option<&StateMachineExecutionPlanSnapshot>,
    ) -> ServiceResult<()> {
        validate_snapshot_envelope(definition, execution_plan)?;
        let mut inner = self.inner.write().await;
        if inner.run_snapshots.contains_key(&run.run_id) {
            return Ok(());
        }
        inner.run_snapshots.insert(run.run_id.clone(), StateMachineRunSnapshot {
            definition: definition.clone(),
            execution_plan: execution_plan.cloned(),
            resolved_participant_bindings: resolved_participant_bindings.cloned(),
        });
        if let Some(resolved) = resolved_participant_bindings {
            inner
                .run_resolved_participant_bindings
                .entry(run.run_id.clone())
                .or_insert_with(|| resolved.clone());
        }
        Ok(())
    }

    async fn get_run_snapshot(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineRunSnapshot>> {
        let inner = self.inner.read().await;
        Ok(inner.run_snapshots.get(run_id).cloned())
    }
}

#[async_trait]
impl GroupRuntimeBindingRepoPort for MemoryCollaborationStore {
    async fn upsert(&self, binding: GroupRuntimeBinding) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        inner.bindings.insert(binding.group_id.clone(), binding);
        Ok(())
    }

    async fn get(&self, group_id: &str) -> ServiceResult<Option<GroupRuntimeBinding>> {
        let inner = self.inner.read().await;
        Ok(inner.bindings.get(group_id).cloned())
    }

    async fn delete(&self, group_id: &str) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        Ok(inner.bindings.remove(group_id).is_some())
    }

    async fn bind_default_definition(
        &self,
        group_id: &str,
        group_version: i32,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        inner.bindings.insert(
            group_id.to_string(),
            GroupRuntimeBinding {
                group_id: group_id.to_string(),
                group_version,
                default_definition: definition,
                participant_bindings: participant_bindings.unwrap_or_default(),
                auto_start_on_service_invocation,
            },
        );
        Ok(())
    }

    async fn bind_default_definition_if_current(
        &self,
        group_id: &str,
        group_version: i32,
        expected_definition: Option<CollaborationDefinitionRef>,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        let current_definition = inner
            .bindings
            .get(group_id)
            .and_then(|binding| binding.default_definition.clone());
        if current_definition != expected_definition {
            return Ok(false);
        }
        inner.bindings.insert(
            group_id.to_string(),
            GroupRuntimeBinding {
                group_id: group_id.to_string(),
                group_version,
                default_definition: definition,
                participant_bindings: participant_bindings.unwrap_or_default(),
                auto_start_on_service_invocation,
            },
        );
        Ok(true)
    }
}

impl MySqlCollaborationStore {
    async fn upsert_definition_internal(
        &self,
        definition: CollaborationDefinition,
        source_yaml: Option<String>,
    ) -> ServiceResult<()> {
        let normalized_json = definition_json(&definition)?;
        let metadata_json = serde_json::to_string(&definition.metadata).map_err(|error| {
            ServiceError::InternalError(format!("definition metadata serialize: {error}"))
        })?;
        let content_hash = sha256_hex(normalized_json.as_bytes());
        let definition_ref = CollaborationDefinitionRef {
            id: definition.id.clone(),
            version: definition.version,
        };
        if let Some((existing_hash, _, existing_yaml)) = self
            .find_definition_record_metadata(&definition_ref)
            .await?
        {
            if existing_hash != content_hash {
                return Err(definition_conflict_error(
                    &definition.id,
                    definition.version,
                    &existing_hash,
                    &content_hash,
                ));
            }
            if let Some(source_yaml) = source_yaml.as_deref() {
                if let Some(existing_yaml) =
                    existing_yaml.as_deref().filter(|value| !value.is_empty())
                {
                    if existing_yaml != source_yaml {
                        return Err(ServiceError::Conflict(format!(
                            "CollaborationDefinition '{}@{}' already exists with different source YAML",
                            definition.id, definition.version
                        )));
                    }
                } else {
                    let sql = format!(
                        "UPDATE bcs_collaboration_definitions \
                         SET source_format = 'yaml', yaml_text = ?, {} \
                         WHERE env = ? AND definition_id = ? AND version = ? \
                           AND record_status = 'active'",
                        self.flavor.set_modified_now()
                    );
                    self.db
                        .execute(DbStatement::with_params(
                            sql,
                            vec![
                                DbValue::from(source_yaml),
                                DbValue::from(self.env.as_str()),
                                DbValue::from(definition.id.as_str()),
                                DbValue::from(definition.version),
                            ],
                        ))
                        .await
                        .map_err(|error| {
                            ServiceError::InternalError(format!(
                                "collaboration definition source backfill: {error}"
                            ))
                        })?;
                }
            }
            return Ok(());
        }
        let blob_id = format!(
            "collab-def:{}:{}:{}",
            definition.id,
            definition.version,
            &content_hash[..16]
        );
        let description = definition.metadata.description.as_deref();
        let source_format = if source_yaml.is_some() {
            "yaml"
        } else {
            "json"
        };
        let blob_upsert = self.flavor.on_conflict_update(
            &["env", "blob_id"],
            &[
                "content_hash",
                "content_encoding",
                "content_size",
                "content",
                "external_uri",
            ],
            &[("gmt_modified", self.flavor.now())],
        );
        let blob_sql = format!(
            "INSERT INTO bcs_collaboration_definition_blobs \
             (env, blob_id, content_hash, content_encoding, content_size, \
              content, external_uri, created_by) \
             VALUES (?, ?, ?, 'identity', ?, ?, NULL, NULL) \
             {blob_upsert}"
        );
        let insert_ignore = self.flavor.insert_or_ignore();
        let sql = format!(
            "{insert_ignore} INTO bcs_collaboration_definitions \
             (env, definition_id, version, name, description, source_format, \
              content_hash, blob_id, yaml_text, normalized_json, metadata_json, \
              record_status, created_by) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL)"
        );
        self.db
            .transaction(vec![
                DbTransactionStep::Execute(DbStatement::with_params(
                    blob_sql,
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(blob_id.as_str()),
                        DbValue::from(content_hash.as_str()),
                        DbValue::from(normalized_json.len() as u64),
                        DbValue::from(normalized_json.as_bytes().to_vec()),
                    ],
                )),
                DbTransactionStep::Execute(DbStatement::with_params(
                    sql,
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(definition.id.as_str()),
                        DbValue::from(definition.version),
                        DbValue::from(definition.name.as_str()),
                        DbValue::from(description),
                        DbValue::from(source_format),
                        DbValue::from(content_hash.as_str()),
                        DbValue::from(blob_id.as_str()),
                        DbValue::from(source_yaml.as_deref()),
                        DbValue::from(normalized_json.as_str()),
                        DbValue::from(metadata_json.as_str()),
                    ],
                )),
            ])
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration definition upsert: {error}"))
            })?;
        let Some((stored_hash, _, _)) = self
            .find_definition_record_metadata(&definition_ref)
            .await?
        else {
            return Err(ServiceError::InternalError(format!(
                "collaboration definition insert did not create row: {}@{}",
                definition.id, definition.version
            )));
        };
        if stored_hash != content_hash {
            return Err(definition_conflict_error(
                &definition.id,
                definition.version,
                &stored_hash,
                &content_hash,
            ));
        }
        Ok(())
    }

    async fn find_definition_metadata(
        &self,
        definition: &CollaborationDefinitionRef,
    ) -> ServiceResult<Option<(String, Option<String>)>> {
        Ok(self
            .find_definition_record_metadata(definition)
            .await?
            .map(|(content_hash, blob_id, _)| (content_hash, blob_id)))
    }

    async fn find_definition_record_metadata(
        &self,
        definition: &CollaborationDefinitionRef,
    ) -> ServiceResult<Option<(String, Option<String>, Option<String>)>> {
        let sql = "SELECT content_hash, blob_id, yaml_text \
                   FROM bcs_collaboration_definitions \
                   WHERE env = ? AND definition_id = ? AND version = ? \
                     AND record_status = 'active' \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(definition.id.as_str()),
                    DbValue::from(definition.version),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration definition lookup: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let content_hash: String = db_get_column(&row, "content_hash")
            .map_err(|error| ServiceError::InternalError(format!("content_hash: {error}")))?;
        let blob_id: Option<String> = db_get_column_opt(&row, "blob_id")
            .map_err(|error| ServiceError::InternalError(format!("blob_id: {error}")))?;
        let yaml_text: Option<String> = db_get_column_opt(&row, "yaml_text")
            .map_err(|error| ServiceError::InternalError(format!("yaml_text: {error}")))?;
        Ok(Some((content_hash, blob_id, yaml_text)))
    }

    async fn definition_metadata(
        &self,
        definition: &CollaborationDefinitionRef,
    ) -> ServiceResult<(String, Option<String>)> {
        self.find_definition_metadata(definition)
            .await?
            .ok_or_else(|| {
                ServiceError::InternalError(format!(
                    "collaboration definition not found for binding: {}@{}",
                    definition.id, definition.version
                ))
            })
    }
}

#[async_trait]
impl StateMachineDefinitionRepoPort for MySqlCollaborationStore {
    async fn upsert(&self, definition: CollaborationDefinition) -> ServiceResult<()> {
        self.upsert_definition_internal(definition, None).await
    }

    async fn upsert_with_source_yaml(
        &self,
        definition: CollaborationDefinition,
        source_yaml: String,
    ) -> ServiceResult<()> {
        self.upsert_definition_internal(definition, Some(source_yaml))
            .await
    }

    async fn get(&self, id: &str, version: i32) -> ServiceResult<Option<CollaborationDefinition>> {
        Ok(self
            .get_record(id, version)
            .await?
            .map(|record| record.definition))
    }

    async fn get_record(
        &self,
        id: &str,
        version: i32,
    ) -> ServiceResult<Option<CollaborationDefinitionRecord>> {
        let sql = "SELECT normalized_json, yaml_text, source_format, content_hash \
                   FROM bcs_collaboration_definitions \
                   WHERE env = ? AND definition_id = ? AND version = ? \
                     AND record_status = 'active' \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(id),
                    DbValue::from(version),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration definition get: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let source_format: Option<String> = db_get_column_opt(&row, "source_format")
            .map_err(|error| ServiceError::InternalError(format!("source_format: {error}")))?;
        let content_hash: Option<String> = db_get_column_opt(&row, "content_hash")
            .map_err(|error| ServiceError::InternalError(format!("content_hash: {error}")))?;
        let yaml_text: Option<String> = db_get_column_opt(&row, "yaml_text")
            .map_err(|error| ServiceError::InternalError(format!("yaml_text: {error}")))?;
        let normalized_json: Option<String> = db_get_column_opt(&row, "normalized_json")
            .map_err(|error| ServiceError::InternalError(format!("normalized_json: {error}")))?;
        let definition = if let Some(raw) = normalized_json.filter(|raw| !raw.is_empty()) {
            serde_json::from_str(&raw).map_err(|error| {
                ServiceError::InternalError(format!("definition json parse: {error}"))
            })?
        } else if let Some(raw) = yaml_text.as_deref().filter(|raw| !raw.is_empty()) {
            serde_yaml::from_str(raw).map_err(|error| {
                ServiceError::InternalError(format!("definition yaml parse: {error}"))
            })?
        } else {
            return Ok(None);
        };
        Ok(Some(CollaborationDefinitionRecord {
            definition,
            source_format,
            yaml_text,
            content_hash,
        }))
    }

    async fn save_run_snapshot(
        &self,
        run: &StateMachineRun,
        group_version: i32,
        definition: &CollaborationDefinition,
        resolved_participant_bindings: Option<&BTreeMap<String, ResolvedParticipantBinding>>,
        execution_plan: Option<&StateMachineExecutionPlanSnapshot>,
    ) -> ServiceResult<()> {
        validate_snapshot_envelope(definition, execution_plan)?;
        let execution_plan_json = execution_plan
            .map(|snapshot| serde_json::to_string(&snapshot.plan))
            .transpose()
            .map_err(|error| ServiceError::InternalError(format!("execution plan json: {error}")))?;
        let snapshot_json = definition_json(definition)?;
        let content_hash = sha256_hex(snapshot_json.as_bytes());
        let resolved_participant_bindings_json = match resolved_participant_bindings {
            Some(bindings) if !bindings.is_empty() => {
                Some(serde_json::to_string(bindings).map_err(|error| {
                    ServiceError::InternalError(format!(
                        "resolved participant bindings json: {error}"
                    ))
                })?)
            }
            _ => None,
        };
        let snapshot_upsert = self.flavor.on_conflict_nothing(&["env", "run_id"]);
        let sql = format!(
            "INSERT INTO bcs_state_machine_definition_snapshots \
             (env, run_id, group_id, session_id, group_version, \
              definition_id, definition_version, definition_content_hash, \
              snapshot_blob_id, snapshot_json, resolved_participant_bindings_json, source_format, \
              execution_plan_json, execution_plan_content_hash, execution_plan_compiler_version) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'json', ?, ?, ?) \
             {snapshot_upsert}"
        );
        self.db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run.run_id.as_str()),
                    DbValue::from(run.group_id.as_str()),
                    DbValue::from(run.session_id.as_str()),
                    DbValue::from(group_version),
                    DbValue::from(definition.id.as_str()),
                    DbValue::from(definition.version),
                    DbValue::from(content_hash.as_str()),
                    DbValue::from(snapshot_json.as_str()),
                    DbValue::from(resolved_participant_bindings_json.as_deref()),
                    DbValue::from(execution_plan_json.as_deref()),
                    DbValue::from(execution_plan.map(|snapshot| snapshot.content_hash.as_str())),
                    DbValue::from(execution_plan.map(|snapshot| snapshot.compiler_version.as_str())),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("definition snapshot upsert: {error}"))
            })?;
        Ok(())
    }

    async fn get_run_snapshot(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineRunSnapshot>> {
        let sql = "SELECT snapshot_json, resolved_participant_bindings_json, execution_plan_json, \
                          execution_plan_content_hash, execution_plan_compiler_version \
                   FROM bcs_state_machine_definition_snapshots \
                   WHERE env = ? AND run_id = ? \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("definition snapshot get: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let snapshot_json: Option<String> = db_get_column_opt(&row, "snapshot_json")
            .map_err(|error| ServiceError::InternalError(format!("snapshot_json: {error}")))?;
        let raw_plan: Option<String> = snapshot_column(&row, "execution_plan_json")?;
        let content_hash: Option<String> = snapshot_column(&row, "execution_plan_content_hash")?;
        let compiler_version: Option<String> = snapshot_column(&row, "execution_plan_compiler_version")?;
        let definition: CollaborationDefinition = match snapshot_json {
            Some(raw) if !raw.is_empty() => serde_json::from_str(&raw).map_err(|error| {
                ServiceError::InternalError(format!("definition snapshot parse: {error}"))
            })?,
            _ if raw_plan.is_none() && content_hash.is_none() && compiler_version.is_none() => return Ok(None),
            _ => return Err(ServiceError::InternalError("definition snapshot JSON is missing".into())),
        };
        let execution_plan = match (raw_plan, content_hash, compiler_version) {
            (None, None, None) => None,
            (Some(raw), Some(content_hash), Some(compiler_version)) => {
                let plan = serde_json::from_str(&raw).map_err(|error| {
                    ServiceError::InternalError(format!("execution plan snapshot parse: {error}"))
                })?;
                Some(StateMachineExecutionPlanSnapshot { plan, content_hash, compiler_version })
            }
            _ => return Err(ServiceError::InternalError("incomplete execution plan snapshot".into())),
        };
        validate_snapshot_envelope(&definition, execution_plan.as_ref())?;
        let bindings_json: Option<String> = snapshot_column(&row, "resolved_participant_bindings_json")?;
        let resolved_participant_bindings = bindings_json
            .map(|raw| serde_json::from_str(&raw))
            .transpose()
            .map_err(|error| ServiceError::InternalError(format!("snapshot participant bindings: {error}")))?;
        Ok(Some(StateMachineRunSnapshot { definition, execution_plan, resolved_participant_bindings }))
    }
}

#[async_trait]
impl GroupRuntimeBindingRepoPort for MySqlCollaborationStore {
    async fn upsert(&self, binding: GroupRuntimeBinding) -> ServiceResult<()> {
        self.bind_default_definition(
            &binding.group_id,
            binding.group_version,
            binding.default_definition,
            Some(binding.participant_bindings),
            binding.auto_start_on_service_invocation,
        )
        .await
    }

    async fn get(&self, group_id: &str) -> ServiceResult<Option<GroupRuntimeBinding>> {
        let sql = "SELECT group_version, default_definition_id, default_definition_version, \
                          auto_start_on_service_invocation, participant_bindings_json \
                   FROM bcs_group_runtime_bindings \
                   WHERE env = ? AND group_id = ? AND record_status = 'active' \
                     AND next_group_version = ? \
                   ORDER BY group_version DESC \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(group_id),
                    DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding get: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let group_version: i32 = db_get_column(&row, "group_version")
            .map_err(|error| ServiceError::InternalError(format!("group_version: {error}")))?;
        let definition_id: Option<String> = db_get_column_opt(&row, "default_definition_id")
            .map_err(|error| {
                ServiceError::InternalError(format!("default_definition_id: {error}"))
            })?;
        let definition_version: Option<i32> = db_get_column_opt(&row, "default_definition_version")
            .map_err(|error| {
                ServiceError::InternalError(format!("default_definition_version: {error}"))
            })?;
        let auto_start_on_service_invocation =
            db_get_column_opt::<i32>(&row, "auto_start_on_service_invocation")
                .map_err(|error| {
                    ServiceError::InternalError(format!(
                        "auto_start_on_service_invocation: {error}"
                    ))
                })?
                .map_or(false, |value| value != 0);
        let participant_bindings_json: Option<String> =
            db_get_column_opt(&row, "participant_bindings_json").map_err(|error| {
                ServiceError::InternalError(format!("participant_bindings_json: {error}"))
            })?;
        let participant_bindings = match participant_bindings_json {
            Some(raw) if !raw.is_empty() => serde_json::from_str(&raw).map_err(|error| {
                ServiceError::InternalError(format!("participant bindings parse: {error}"))
            })?,
            _ => BTreeMap::new(),
        };
        let default_definition = match (definition_id, definition_version) {
            (Some(id), Some(version)) => Some(CollaborationDefinitionRef { id, version }),
            _ => None,
        };
        Ok(Some(GroupRuntimeBinding {
            group_id: group_id.to_string(),
            group_version,
            default_definition,
            participant_bindings,
            auto_start_on_service_invocation,
        }))
    }

    async fn delete(&self, group_id: &str) -> ServiceResult<bool> {
        let result = self
            .db
            .execute(DbStatement::with_params(
                "DELETE FROM bcs_group_runtime_bindings WHERE env = ? AND group_id = ?",
                vec![DbValue::from(self.env.as_str()), DbValue::from(group_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding delete: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn bind_default_definition(
        &self,
        group_id: &str,
        group_version: i32,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<()> {
        let (definition_id, definition_version, content_hash, blob_id) = match definition.as_ref() {
            Some(definition) => {
                let (content_hash, blob_id) = self.definition_metadata(definition).await?;
                (
                    Some(definition.id.clone()),
                    Some(definition.version),
                    Some(content_hash),
                    blob_id,
                )
            }
            None => (None, None, None, None),
        };
        let participant_bindings_json = match participant_bindings {
            Some(bindings) if !bindings.is_empty() => {
                Some(serde_json::to_string(&bindings).map_err(|error| {
                    ServiceError::InternalError(format!("participant bindings json: {error}"))
                })?)
            }
            _ => None,
        };
        let close_previous = format!(
            "UPDATE bcs_group_runtime_bindings \
             SET next_group_version = ?, {} \
             WHERE env = ? AND group_id = ? AND record_status = 'active' \
               AND next_group_version = ? AND group_version < ?",
            self.flavor.set_modified_now()
        );
        let binding_upsert = self.flavor.on_conflict_update(
            &["env", "group_id", "group_version"],
            &[
                "next_group_version",
                "default_definition_id",
                "default_definition_version",
                "definition_content_hash",
                "definition_blob_id",
                "auto_start_on_service_invocation",
                "participant_bindings_json",
                "updated_by",
            ],
            &[
                ("record_status", "'active'"),
                ("gmt_modified", self.flavor.now()),
            ],
        );
        let upsert_current = format!(
            "INSERT INTO bcs_group_runtime_bindings \
             (env, group_id, group_version, next_group_version, \
              default_definition_id, default_definition_version, \
              definition_content_hash, definition_blob_id, \
              auto_start_on_service_invocation, participant_bindings_json, \
              record_status, updated_by) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL) \
             {binding_upsert}"
        );
        self.db
            .transaction(vec![
                DbTransactionStep::Execute(DbStatement::with_params(
                    close_previous,
                    vec![
                        DbValue::from(group_version),
                        DbValue::from(self.env.as_str()),
                        DbValue::from(group_id),
                        DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                        DbValue::from(group_version),
                    ],
                )),
                DbTransactionStep::Execute(DbStatement::with_params(
                    upsert_current,
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(group_id),
                        DbValue::from(group_version),
                        DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                        DbValue::from(definition_id.as_deref()),
                        definition_version
                            .map(DbValue::from)
                            .unwrap_or(DbValue::Null),
                        DbValue::from(content_hash.as_deref()),
                        DbValue::from(blob_id.as_deref()),
                        DbValue::from(auto_start_on_service_invocation),
                        DbValue::from(participant_bindings_json.as_deref()),
                    ],
                )),
            ])
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding upsert: {error}"))
            })?;
        Ok(())
    }

    async fn bind_default_definition_if_current(
        &self,
        group_id: &str,
        _group_version: i32,
        expected_definition: Option<CollaborationDefinitionRef>,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<bool> {
        let (definition_id, definition_version, content_hash, blob_id) = match definition.as_ref() {
            Some(definition) => {
                let (content_hash, blob_id) = self.definition_metadata(definition).await?;
                (
                    Some(definition.id.clone()),
                    Some(definition.version),
                    Some(content_hash),
                    blob_id,
                )
            }
            None => (None, None, None, None),
        };
        let participant_bindings_json = match participant_bindings {
            Some(bindings) if !bindings.is_empty() => {
                Some(serde_json::to_string(&bindings).map_err(|error| {
                    ServiceError::InternalError(format!("participant bindings json: {error}"))
                })?)
            }
            _ => None,
        };
        let expected_definition_id = expected_definition
            .as_ref()
            .map(|definition| definition.id.as_str());
        let expected_definition_version = expected_definition
            .as_ref()
            .map(|definition| definition.version);
        let sql = format!(
            "UPDATE bcs_group_runtime_bindings \
                   SET default_definition_id = ?, default_definition_version = ?, \
                       definition_content_hash = ?, definition_blob_id = ?, \
                       auto_start_on_service_invocation = ?, participant_bindings_json = ?, \
                       {} \
                   WHERE env = ? AND group_id = ? AND record_status = 'active' \
                     AND next_group_version = ? \
                     AND ( \
                       (? IS NULL AND default_definition_id IS NULL AND default_definition_version IS NULL) \
                       OR (default_definition_id = ? AND default_definition_version = ?) \
                     )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(definition_id.as_deref()),
                    definition_version
                        .map(DbValue::from)
                        .unwrap_or(DbValue::Null),
                    DbValue::from(content_hash.as_deref()),
                    DbValue::from(blob_id.as_deref()),
                    DbValue::from(auto_start_on_service_invocation),
                    DbValue::from(participant_bindings_json.as_deref()),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(group_id),
                    DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                    DbValue::from(expected_definition_id),
                    DbValue::from(expected_definition_id),
                    expected_definition_version
                        .map(DbValue::from)
                        .unwrap_or(DbValue::Null),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding CAS update: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }
}

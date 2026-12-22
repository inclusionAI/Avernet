use super::*;

impl MySqlCollaborationStore {
    pub(super) async fn insert_run(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<()> {
        let run_sql = "INSERT INTO bcs_state_machine_runs \
                       (env, run_id, root_run_id, rerun_of, definition_id, definition_version, group_id, \
                        group_version, session_id, session_activation_count, created_by, status, input_json, \
                        opening_message_override_json, output_text, error_message, created_at_ms, updated_at_ms, \
                        completed_at_ms, record_status) \
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')";
        let mut steps = vec![DbTransactionStep::Execute(DbStatement::with_params(
            run_sql,
            run_insert_params(&self.env, &run)?,
        ))];
        if let Some((node_sql, node_params)) =
            build_node_runs_insert(&self.env, &run.run_id, &nodes)
        {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                node_sql,
                node_params,
            )));
        }
        self.db.transaction(steps).await.map_err(|error| {
            ServiceError::InternalError(format!("state machine run create: {error}"))
        })?;
        Ok(())
    }

    pub(super) async fn insert_idle_run(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<bool> {
        let lock_suffix = match self.flavor {
            DbSqlFlavor::Mysql => " FOR UPDATE",
            DbSqlFlavor::Sqlite => "",
        };
        let lock_sql = format!(
            "SELECT session_id FROM bcs_group_sessions \
             WHERE env = ? AND session_id = ?{lock_suffix}"
        );
        let run_sql = "INSERT INTO bcs_state_machine_runs \
                       (env, run_id, root_run_id, rerun_of, definition_id, definition_version, group_id, \
                        group_version, session_id, session_activation_count, created_by, status, input_json, \
                        opening_message_override_json, output_text, error_message, created_at_ms, updated_at_ms, \
                        completed_at_ms, record_status) \
                       SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active' \
                       FROM bcs_group_sessions session_lock \
                       WHERE session_lock.env = ? AND session_lock.session_id = ? \
                         AND NOT EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_runs active_run \
                           WHERE active_run.env = ? \
                             AND active_run.session_id = ? \
                             AND active_run.status IN ('pending', 'running') \
                             AND active_run.record_status = 'active' \
                         ) \
                       LIMIT 1";
        let mut run_params = run_insert_params(&self.env, &run)?;
        run_params.extend([
            DbValue::from(self.env.as_str()),
            DbValue::from(run.session_id.as_str()),
            DbValue::from(self.env.as_str()),
            DbValue::from(run.session_id.as_str()),
        ]);
        let mut steps = vec![
            DbTransactionStep::Query(DbStatement::with_params(
                lock_sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run.session_id.as_str()),
                ],
            )),
            DbTransactionStep::Execute(DbStatement::with_params(run_sql, run_params)),
        ];
        steps.extend(build_guarded_node_runs_inserts(
            &self.env,
            &run.run_id,
            &nodes,
        ));
        let results = self.db.transaction(steps).await.map_err(|error| {
            ServiceError::InternalError(format!("state machine session run create: {error}"))
        })?;
        let created = matches!(
            results.get(1),
            Some(DbTransactionStepResult::Executed(result)) if result.affected_rows > 0
        );
        Ok(created)
    }

    pub(super) async fn insert_idle_rerun(
        &self,
        command: CreateStateMachineRerun,
    ) -> ServiceResult<CreateStateMachineRerunOutcome> {
        if let Some(existing) = self.get_direct_rerun(&command.source_run_id).await? {
            return Ok(CreateStateMachineRerunOutcome::Existing(existing));
        }
        let service_activation = i32::from(command.reactivate_service_session);
        let expected_activation = match command.run.session_activation_count {
            Some(activation) if command.reactivate_service_session && activation > 1 => {
                activation - 1
            }
            Some(_) if command.reactivate_service_session => {
                return Ok(CreateStateMachineRerunOutcome::Conflict);
            }
            _ => 0,
        };
        let lock_suffix = match self.flavor {
            DbSqlFlavor::Mysql => " FOR UPDATE",
            DbSqlFlavor::Sqlite => "",
        };
        let lock_sql = format!(
            "SELECT session_id FROM bcs_group_sessions \
             WHERE env = ? AND session_id = ?{lock_suffix}"
        );
        let run_sql = "INSERT INTO bcs_state_machine_runs \
                       (env, run_id, root_run_id, rerun_of, definition_id, definition_version, \
                        group_id, group_version, session_id, session_activation_count, created_by, \
                        status, input_json, opening_message_override_json, output_text, error_message, created_at_ms, updated_at_ms, \
                        completed_at_ms, record_status) \
                       SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, \
                              source_run.opening_message_override_json, ?, ?, ?, ?, ?, 'active' \
                       FROM bcs_state_machine_runs source_run \
                       INNER JOIN bcs_group_sessions session_state \
                         ON session_state.env = source_run.env \
                        AND session_state.session_id = source_run.session_id \
                       WHERE source_run.env = ? AND source_run.run_id = ? \
                         AND source_run.session_id = ? \
                         AND source_run.status = 'failed' \
                         AND source_run.record_status = 'active' \
                         AND session_state.group_id = source_run.group_id \
                         AND ( \
                           (? = 0 AND session_state.session_kind = 'chat' \
                            AND session_state.status = 'running') \
                           OR \
                           (? = 1 AND session_state.session_kind = 'service_invocation' \
                            AND session_state.status = 'completed' \
                            AND session_state.activation_count = ?) \
                         ) \
                         AND NOT EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_runs direct_child \
                           WHERE direct_child.env = source_run.env \
                             AND direct_child.rerun_of = source_run.run_id \
                             AND direct_child.record_status = 'active') \
                         AND NOT EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_runs active_run \
                           WHERE active_run.env = source_run.env \
                             AND active_run.session_id = source_run.session_id \
                             AND active_run.status IN ('pending', 'running') \
                             AND active_run.record_status = 'active') \
                         AND EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_definition_snapshots source_snapshot \
                           WHERE source_snapshot.env = source_run.env \
                             AND source_snapshot.run_id = source_run.run_id) \
                       LIMIT 1";
        let mut run_params = run_insert_params(&self.env, &command.run)?;
        // The rerun INSERT copies this value directly from the source row.
        run_params.remove(RUN_OPENING_MESSAGE_OVERRIDE_PARAM_INDEX);
        run_params.extend([
            DbValue::from(self.env.as_str()),
            DbValue::from(command.source_run_id.as_str()),
            DbValue::from(command.run.session_id.as_str()),
            DbValue::from(service_activation),
            DbValue::from(service_activation),
            DbValue::from(expected_activation),
        ]);
        let reactivate_sql = format!(
            "UPDATE bcs_group_sessions \
             SET status = 'running', output = NULL, error_message = NULL, \
                 input = ?, \
                 activation_count = activation_count + 1, completed_at = NULL, {} \
             WHERE ? = 1 AND env = ? AND session_id = ? \
               AND session_kind = 'service_invocation' AND status = 'completed' \
               AND activation_count = ? \
               AND EXISTS (SELECT 1 FROM bcs_state_machine_runs \
                           WHERE env = ? AND run_id = ? AND record_status = 'active')",
            self.flavor.set_modified_now(),
        );
        let snapshot_sql = "INSERT INTO bcs_state_machine_definition_snapshots \
                            (env, run_id, group_id, session_id, group_version, definition_id, \
                             definition_version, definition_content_hash, snapshot_blob_id, \
                             snapshot_json, resolved_participant_bindings_json, source_format, \
                             execution_plan_json, execution_plan_content_hash, execution_plan_compiler_version) \
                            SELECT source_snapshot.env, ?, source_snapshot.group_id, \
                                   source_snapshot.session_id, source_snapshot.group_version, \
                                   source_snapshot.definition_id, source_snapshot.definition_version, \
                                   source_snapshot.definition_content_hash, source_snapshot.snapshot_blob_id, \
                                   source_snapshot.snapshot_json, \
                                   source_snapshot.resolved_participant_bindings_json, \
                                   source_snapshot.source_format, source_snapshot.execution_plan_json, \
                                   source_snapshot.execution_plan_content_hash, \
                                   source_snapshot.execution_plan_compiler_version \
                            FROM bcs_state_machine_definition_snapshots source_snapshot \
                            WHERE source_snapshot.env = ? AND source_snapshot.run_id = ? \
                              AND EXISTS (SELECT 1 FROM bcs_state_machine_runs \
                                          WHERE env = ? AND run_id = ? \
                                            AND record_status = 'active')";
        let mut steps = vec![
            DbTransactionStep::Query(DbStatement::with_params(
                lock_sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.session_id.as_str()),
                ],
            )),
            DbTransactionStep::Execute(DbStatement::with_params(run_sql, run_params)),
            DbTransactionStep::Execute(DbStatement::with_params(
                reactivate_sql,
                vec![
                    DbValue::from(command.run.input.to_string()),
                    DbValue::from(service_activation),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.session_id.as_str()),
                    DbValue::from(expected_activation),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.run_id.as_str()),
                ],
            )),
            DbTransactionStep::Execute(DbStatement::with_params(
                snapshot_sql,
                vec![
                    DbValue::from(command.run.run_id.as_str()),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.source_run_id.as_str()),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.run_id.as_str()),
                ],
            )),
        ];
        steps.extend(build_guarded_node_runs_inserts(
            &self.env,
            &command.run.run_id,
            &command.nodes,
        ));
        let results = match self.db.transaction(steps).await {
            Ok(results) => results,
            Err(error) => {
                if let Some(existing) = self.get_direct_rerun(&command.source_run_id).await? {
                    return Ok(CreateStateMachineRerunOutcome::Existing(existing));
                }
                return Err(ServiceError::InternalError(format!(
                    "state machine rerun create: {error}"
                )));
            }
        };
        if matches!(
            results.get(1),
            Some(DbTransactionStepResult::Executed(result)) if result.affected_rows > 0
        ) {
            return Ok(CreateStateMachineRerunOutcome::Created);
        }
        if let Some(existing) = self.get_direct_rerun(&command.source_run_id).await? {
            return Ok(CreateStateMachineRerunOutcome::Existing(existing));
        }
        Ok(CreateStateMachineRerunOutcome::Conflict)
    }
}

fn run_insert_params(env: &str, run: &StateMachineRun) -> ServiceResult<Vec<DbValue>> {
    let opening_message_override_json = run
        .opening_message_override
        .as_ref()
        .map(serde_json::to_string)
        .transpose()
        .map_err(|error| {
            ServiceError::InternalError(format!(
                "serialize state-machine opening_message_override: {error}"
            ))
        })?;
    Ok(vec![
        DbValue::from(env),
        DbValue::from(run.run_id.as_str()),
        DbValue::from(run.root_run_id.as_deref()),
        DbValue::from(run.rerun_of.as_deref()),
        DbValue::from(run.definition_id.as_str()),
        DbValue::from(run.definition_version),
        DbValue::from(run.group_id.as_str()),
        DbValue::from(run.group_version),
        DbValue::from(run.session_id.as_str()),
        run.session_activation_count
            .map(DbValue::from)
            .unwrap_or(DbValue::Null),
        DbValue::from(run.created_by.as_deref()),
        DbValue::from(run_status_to_str(run.status)),
        DbValue::from(run.input.to_string()),
        DbValue::from(opening_message_override_json.as_deref()),
        DbValue::from(run.output.as_deref()),
        DbValue::from(run.error.as_deref()),
        DbValue::from(run.created_at),
        DbValue::from(run.updated_at),
        optional_u64_value(run.completed_at),
    ])
}

fn build_guarded_node_runs_inserts(
    env: &str,
    run_id: &str,
    nodes: &[StateMachineNodeRun],
) -> Vec<DbTransactionStep> {
    // 48 * 17 + 2 bind parameters stays below SQLite's legacy 999 limit.
    // Both dialects accept this derived UNION ALL table; the outer guard is
    // evaluated once per chunk inside the existing Session-locked transaction.
    const COLUMNS: &str = "env, run_id, node_id, status, attempt, node_timeout_ms, \
        timeout_deadline_ms, max_attempts, assignee_bot_id, outcome, responded_by, \
        delivery_request_id, bot_delivery_run_id, artifact_text, error_message, \
        started_at_ms, completed_at_ms, record_status";
    let first_row = COLUMNS.split(", ").enumerate().map(|(index, column)| {
        format!("{} AS {}", if index == 17 { "'active'" } else { "?" }, column)
    }).collect::<Vec<_>>().join(", ");
    nodes.chunks(48).map(|chunk| {
        let mut rows = vec![format!("SELECT {first_row}")];
        rows.extend((1..chunk.len()).map(|_| "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active'".into()));
        let sql = format!("INSERT INTO bcs_state_machine_node_runs ({COLUMNS}) \
            SELECT batch.* FROM ({}) AS batch WHERE EXISTS ( \
                SELECT 1 FROM bcs_state_machine_runs \
                WHERE env = ? AND run_id = ? AND record_status = 'active')", rows.join(" UNION ALL "));
        let mut params = Vec::with_capacity(chunk.len() * 17 + 2);
        for node in chunk { params.extend(node_insert_params(env, run_id, node)); }
        params.extend([DbValue::from(env), DbValue::from(run_id)]);
        DbTransactionStep::Execute(DbStatement::with_params(sql, params))
    }).collect()
}

fn build_node_runs_insert(
    env: &str,
    run_id: &str,
    nodes: &[StateMachineNodeRun],
) -> Option<(String, Vec<DbValue>)> {
    if nodes.is_empty() {
        return None;
    }
    let placeholders = nodes
        .iter()
        .map(|_| "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')")
        .collect::<Vec<_>>()
        .join(", ");
    let sql = format!(
        "INSERT INTO bcs_state_machine_node_runs \
         (env, run_id, node_id, status, attempt, node_timeout_ms, \
          timeout_deadline_ms, max_attempts, assignee_bot_id, outcome, responded_by, \
          delivery_request_id, bot_delivery_run_id, artifact_text, error_message, \
          started_at_ms, completed_at_ms, record_status) \
         VALUES {placeholders}"
    );
    let mut params = Vec::with_capacity(nodes.len() * 17);
    for node in nodes {
        params.extend(node_insert_params(env, run_id, node));
    }
    Some((sql, params))
}

fn node_insert_params(
    env: &str,
    run_id: &str,
    node: &StateMachineNodeRun,
) -> Vec<DbValue> {
    vec![
        DbValue::from(env),
        DbValue::from(run_id),
        DbValue::from(node.node_id.as_str()),
        DbValue::from(node_status_to_str(node.status)),
        DbValue::from(node.attempt),
        optional_u64_value(node.node_timeout_ms),
        optional_u64_value(node.timeout_deadline_ms),
        DbValue::from(node.max_attempts),
        DbValue::from(node.assignee_bot_id.as_deref().unwrap_or("")),
        DbValue::from(node.outcome.as_deref()),
        DbValue::from(node.responded_by.as_deref()),
        DbValue::from(node.delivery_request_id.as_deref()),
        DbValue::from(node.bot_delivery_run_id.as_deref()),
        DbValue::from(node.artifact_text.as_deref()),
        DbValue::from(node.error.as_deref()),
        optional_u64_value(node.started_at),
        optional_u64_value(node.completed_at),
    ]
}

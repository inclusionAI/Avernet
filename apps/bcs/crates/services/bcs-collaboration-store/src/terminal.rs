//! A single terminal Run CAS owns the optional startup fact, event and result.
//! No queue or transport work occurs while the Run is locked.
use super::*;
use bcs_service_api::port::repo::collaboration::STATE_MACHINE_NODE_BATCH_LIMIT;
use bcs_service_api::{
    FailStateMachineStartup, StateMachineMissingStartupFact as Missing, StateMachineStartupFailure,
    STATE_MACHINE_PREPARATION_GRACE_MS,
};

const PAGE: usize = STATE_MACHINE_NODE_BATCH_LIMIT + 1;

fn error(e: impl std::fmt::Display) -> ServiceError {
    ServiceError::InternalError(format!("state-machine terminal transition: {e}"))
}

pub(super) fn missing_startup(startup: FailStateMachineStartup) -> TerminateStateMachineRun {
    TerminateStateMachineRun {
        run_id: startup.run_id.clone(),
        status: StateMachineRunStatus::Failed,
        explicit_cancel: false,
        completed_at_ms: startup.failed_at_ms,
        error: None,
        startup: Some(startup),
        event: None,
        result: None,
    }
}

fn validate(c: &TerminateStateMachineRun) -> ServiceResult<()> {
    let kind = match c.status {
        StateMachineRunStatus::Failed => "state_machine.run.failed",
        StateMachineRunStatus::Aborted => "state_machine.run.aborted",
        _ => return Err(error("expected Failed or Aborted")),
    };
    if c.run_id.is_empty() || c.completed_at_ms > i64::MAX as u64 {
        return Err(error("invalid Run or timestamp"));
    }
    if c.explicit_cancel && c.status != StateMachineRunStatus::Aborted {
        return Err(error("only an aborted Run can be an explicit cancellation"));
    }
    if c.startup.as_ref().is_some_and(|startup| {
        startup.run_id != c.run_id || startup.failed_at_ms != c.completed_at_ms
            || c.status != StateMachineRunStatus::Failed
    }) {
        return Err(error("startup does not match terminal Run"));
    }
    if let Some(record) = &c.event {
        let event = &record.event;
        if event.subject.subject_type != "state_machine.run" || event.subject.id != c.run_id
            || event.scope.run_id.as_ref() != Some(&c.run_id) || event.event_type != kind
            || event.scope.group_id.is_none() || event.scope.session_id.is_none()
        {
            return Err(error("event does not match terminal Run"));
        }
    }
    if let Some((command, ids)) = &c.result {
        if command.run_id != c.run_id || command.created_at_ms != c.completed_at_ms
            || command.creator_bot_id.trim().is_empty() || command.content.is_empty()
            || ids.len() > PAGE || ids.windows(2).any(|pair| pair[0] >= pair[1])
        {
            return Err(error("invalid result or completed Node page"));
        }
    }
    Ok(())
}

fn too_early(run: &StateMachineRun, startup: &FailStateMachineStartup) -> bool {
    startup.preparation_error.is_none()
        && startup.failed_at_ms < run.created_at.saturating_add(STATE_MACHINE_PREPARATION_GRACE_MS)
}

fn completed_ids(inner: &StoreInner, run: &str) -> Vec<String> {
    inner.nodes.range((run.to_owned(), String::new())..)
        .take_while(|((id, _), _)| id == run)
        .filter(|(_, node)| node.status == StateMachineNodeStatus::Completed)
        .take(PAGE)
        .map(|((_, id), _)| id.clone())
        .collect()
}

impl MemoryCollaborationStore {
    pub(super) async fn completed_summary(&self, run: &str) -> ServiceResult<Vec<String>> {
        let inner = self.inner.read().await;
        Ok(completed_ids(&inner, run))
    }

    pub(super) async fn commit_terminal(&self, c: &TerminateStateMachineRun) -> ServiceResult<bool> {
        validate(c)?;
        let mut inner = self.inner.write().await;
        let Some(run) = inner.runs.get(&c.run_id) else { return Ok(false); };
        if !matches!(run.status, StateMachineRunStatus::Pending | StateMachineRunStatus::Running) {
            return Ok(false);
        }
        use bcs_service_api::StateMachineChatResultStatus::{Delivered, Delivering};
        if (c.explicit_cancel || c.result.is_some()) && inner.publications.get(&c.run_id)
            .is_some_and(|saved| saved.delivery_unknown || matches!(saved.status, Delivering | Delivered)) {
            return Ok(false);
        }
        if let Some(record) = &c.event {
            let scope = &record.event.scope;
            if scope.group_id.as_ref() != Some(&run.group_id) || scope.session_id.as_ref() != Some(&run.session_id) {
                return Ok(false);
            }
        }
        if let Some((cmd, expected)) = &c.result {
            if cmd.group_id != run.group_id || cmd.session_id != run.session_id
                || Some(&cmd.creator_bot_id) != run.created_by.as_ref()
                || *expected != completed_ids(&inner, &c.run_id)
            {
                return Ok(false);
            }
            if inner.run_results.contains_key(&c.run_id) {
                return Err(error("unexpected result on active Run"));
            }
        }
        let fact = if let Some(startup) = &c.startup {
            let repaired = match startup.missing {
                Missing::Snapshot => inner.run_snapshots.contains_key(&c.run_id),
                Missing::Opening => inner.openings.contains_key(&c.run_id),
            };
            if repaired || too_early(run, startup) { return Ok(false); }
            Some(recovery_gap::failure(run, startup)?)
        } else { None };
        // Prepare and validate first. This infallible closure runs only after
        // the Event store has accepted the append; no clone of unrelated Runs.
        let StoreInner { runs, startup_failures, run_results, .. } = &mut *inner;
        let Some(run) = runs.get_mut(&c.run_id) else { return Ok(false); };
        let commit = || {
            run.status = c.status;
            run.output = None;
            run.error = fact.as_ref().map(|f| f.error.clone()).or_else(|| c.error.clone());
            run.updated_at = c.completed_at_ms;
            run.completed_at = Some(c.completed_at_ms);
            if let Some(fact) = fact {
                startup_failures.insert(c.run_id.clone(), fact);
            }
            if let Some((cmd, _)) = &c.result {
                run_results.insert(c.run_id.clone(), run_result_delivery::Saved::new(cmd.clone()));
            }
        };
        if let Some(event) = &c.event {
            let events = self.event_store.as_ref().ok_or_else(|| error("shared Event store required"))?;
            events.commit_business_mutations(std::slice::from_ref(event), || { commit(); Ok(()) })
                .await.map_err(error)?;
        } else {
            commit();
        }
        Ok(true)
    }
}

impl MySqlCollaborationStore {
    fn binary_prefix(&self) -> &'static str {
        match self.flavor { DbSqlFlavor::Mysql => "BINARY ", DbSqlFlavor::Sqlite => "" }
    }

    pub(super) async fn completed_summary(&self, run: &str) -> ServiceResult<Vec<String>> {
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT node_id FROM bcs_state_machine_node_runs WHERE env = ? AND run_id = ? \
             AND status = 'completed' AND record_status = 'active' ORDER BY {}node_id LIMIT {PAGE}",
            self.binary_prefix()), vec![self.env.as_str().into(), run.into()])).await.map_err(error)?;
        rows.into_iter().map(|row| db_string(&row, "node_id")).collect()
    }

    // SQLite begins write transactions with BEGIN IMMEDIATE. InnoDB must
    // acquire the Run lock explicitly before examining or changing any Nodes.
    pub(super) fn lock_run(&self, run: &str) -> DbTransactionStep {
        let suffix = match self.flavor { DbSqlFlavor::Mysql => " FOR UPDATE", DbSqlFlavor::Sqlite => "" };
        DbTransactionStep::Query(DbStatement::with_params(format!(
            "SELECT run_id FROM bcs_state_machine_runs WHERE env = ? AND run_id = ? AND record_status = 'active'{suffix}"),
            vec![self.env.as_str().into(), run.into()]))
    }

    // Node completion and Chat publication updates also inspect Run status.
    // Acquire the Run before the child row, matching the terminal CAS order.
    pub(super) async fn update_run_child(&self, run: &str, statement: DbStatement) -> Result<bool, DbError> {
        if self.flavor == DbSqlFlavor::Sqlite {
            return self.db.execute(statement).await.map(|r| r.affected_rows == 1);
        }
        let rows = self.db.transaction(vec![self.lock_run(run), DbTransactionStep::Execute(statement)]).await?;
        match rows.last() {
            Some(DbTransactionStepResult::Executed(result)) => Ok(result.affected_rows == 1),
            _ => Err(DbError::Backend("missing guarded Run update result".into())),
        }
    }

    fn terminal_cas(&self, c: &TerminateStateMachineRun, fact: Option<&StateMachineStartupFailure>) -> DbStatement {
        let mut sql = format!(
            "UPDATE bcs_state_machine_runs SET status = ?, output_text = NULL, error_message = ?, \
             updated_at_ms = ?, completed_at_ms = ?, {} WHERE env = ? AND run_id = ? \
             AND status IN ('pending','running') AND record_status = 'active'", self.flavor.set_modified_now());
        let mut params = vec![
            run_status_to_str(c.status).into(), DbValue::from(fact.map(|f| f.error.as_str()).or(c.error.as_deref())),
            c.completed_at_ms.into(), c.completed_at_ms.into(), self.env.as_str().into(), c.run_id.as_str().into(),
        ];
        if c.explicit_cancel || c.result.is_some() {
            // Chat progress is reserved for delivery_unknown. An unexpected
            // value must also fail closed before authorizing another send.
            sql.push_str(" AND NOT EXISTS (SELECT 1 FROM bcs_collaboration_delivery_checkpoints c \
                          WHERE c.env = bcs_state_machine_runs.env AND c.operation_key = ? \
                          AND (c.status IN ('delivering','delivered') OR c.progress_json IS NOT NULL))");
            params.push(publication::key(&c.run_id).into());
        }
        if let Some(fact) = fact {
            sql.push_str(" AND created_at_ms = ? AND NOT EXISTS (");
            params.push(fact.run_created_at_ms.into());
            match fact.missing {
                Missing::Snapshot => {
                    sql.push_str("SELECT 1 FROM bcs_state_machine_definition_snapshots s WHERE s.env = bcs_state_machine_runs.env AND s.run_id = ?)");
                    params.push(c.run_id.as_str().into());
                }
                Missing::Opening => {
                    sql.push_str("SELECT 1 FROM bcs_collaboration_delivery_checkpoints c WHERE c.env = bcs_state_machine_runs.env AND c.operation_key = ?)");
                    params.push(format!("smrun:{}:opening", c.run_id).into());
                }
            }
        }
        let binary = self.binary_prefix();
        if let Some(record) = &c.event {
            sql.push_str(&format!(" AND {binary}group_id = ? AND {binary}session_id = ?"));
            params.extend([DbValue::from(record.event.scope.group_id.as_deref()),
                DbValue::from(record.event.scope.session_id.as_deref())]);
        }
        if let Some((cmd, ids)) = &c.result {
            sql.push_str(&format!(" AND {binary}created_by = ? AND {binary}group_id = ? AND {binary}session_id = ?"));
            params.extend([DbValue::from(cmd.creator_bot_id.as_str()), DbValue::from(cmd.group_id.as_str()),
                DbValue::from(cmd.session_id.as_str())]);
            // Check exact set equality over the same sorted prefix. On a full
            // page only rows up to and including the lookahead ID can affect it.
            sql.push_str(" AND (SELECT COUNT(*)");
            if !ids.is_empty() {
                let marks = vec!["?"; ids.len()].join(",");
                sql.push_str(&format!(" = ? AND COUNT(CASE WHEN {binary}n.node_id IN ({marks}) THEN 1 END)"));
                params.push((ids.len() as u64).into());
                params.extend(ids.iter().cloned().map(DbValue::from));
            }
            sql.push_str(" = ? FROM bcs_state_machine_node_runs n WHERE n.env = ? AND n.run_id = ? \
                          AND n.status = 'completed' AND n.record_status = 'active'");
            params.extend([DbValue::from(ids.len() as u64), self.env.as_str().into(), c.run_id.as_str().into()]);
            if ids.len() == PAGE {
                sql.push_str(&format!(" AND {binary}n.node_id <= ?"));
                params.push(ids[PAGE - 1].as_str().into());
            }
            sql.push(')');
        }
        DbStatement::with_params(sql, params)
    }

    pub(super) async fn commit_terminal(&self, c: &TerminateStateMachineRun) -> ServiceResult<bool> {
        validate(c)?;
        let fact = if let Some(startup) = &c.startup {
            let Some(run) = self.get_run(&c.run_id).await? else { return Ok(false); };
            if too_early(&run, startup) { return Ok(false); }
            Some(recovery_gap::failure(&run, startup)?)
        } else { None };
        let mut steps = Vec::new();
        if self.flavor == DbSqlFlavor::Mysql { steps.push(self.lock_run(&c.run_id)); }
        steps.push(DbTransactionStep::ExecuteChecked {
            statement: self.terminal_cas(c, fact.as_ref()), expected_affected_rows: 1,
        });
        if let Some(fact) = fact {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                "INSERT INTO bcs_collaboration_delivery_checkpoints \
                 (env, operation_key, aggregate_kind, aggregate_id, operation_kind, payload_json, status, created_at_ms) \
                 VALUES (?, ?, 'state_machine_run', ?, 'startup_failure', ?, 'failed', ?)",
                vec![self.env.as_str().into(), recovery_gap::key(&c.run_id).into(), c.run_id.as_str().into(),
                    serde_json::to_string(&fact).map_err(error)?.into(), c.completed_at_ms.into()])));
        }
        if let Some((cmd, _)) = &c.result {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                "INSERT INTO bcs_collaboration_delivery_checkpoints \
                 (env, operation_key, aggregate_kind, aggregate_id, operation_kind, payload_json, status, created_at_ms) \
                 VALUES (?, ?, 'state_machine_run', ?, 'run_result', ?, 'pending', ?)",
                vec![self.env.as_str().into(), format!("run-result:{}", c.run_id).into(), c.run_id.as_str().into(),
                    serde_json::to_string(cmd).map_err(error)?.into(), c.completed_at_ms.into()])));
        }
        if let Some(record) = &c.event {
            if record.env != self.env { return Err(error("event environment mismatch")); }
            let plan = EventAppendTransactionPlan::build(record, self.flavor, steps.len()).map_err(error)?;
            steps.extend(plan.steps);
        }
        match self.db.transaction(steps).await {
            Ok(_) => Ok(true),
            Err(DbError::ConditionFailed { expected: 1, actual: 0 }) => Ok(false),
            Err(e) => Err(error(e)),
        }
    }
}

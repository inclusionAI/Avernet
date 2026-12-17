//! Immutable terminal Run result checkpoint and delivery lease.
use super::*;
use bcs_service_api::{
    StateMachineRunResultCheckpoint, StateMachineRunResultCheckpointStatus as Status,
    StateMachineRunResultClaim as Claim, StateMachineRunResultOutcome as Outcome,
    StateMachineRunResultPayload as Payload,
};

fn key(run: &str) -> String {
    format!("run-result:{run}")
}

fn invalid(message: &str) -> ServiceError {
    ServiceError::InternalError(message.into())
}

pub(super) fn validate_run_result_payload(payload: &Payload) -> ServiceResult<()> {
    if payload.run_id.is_empty()
        || payload.run_id.len() > 128
        || payload.group_id.is_empty()
        || payload.session_id.is_empty()
        || payload.recipient_bot_id.is_empty()
        || payload.workflow_name.is_empty()
        || payload.deadline_ms <= payload.created_at_ms
        || payload.deadline_ms > i64::MAX as u64
    {
        return Err(invalid("invalid Run result payload"));
    }
    Ok(())
}

fn status_name(status: Status) -> &'static str {
    match status {
        Status::Pending => "pending",
        Status::Delivered => "delivered",
        Status::Skipped => "skipped",
        Status::Failed => "failed",
    }
}

fn parse_status(value: &str) -> ServiceResult<Status> {
    match value {
        "pending" => Ok(Status::Pending),
        "delivered" => Ok(Status::Delivered),
        "skipped" => Ok(Status::Skipped),
        "failed" => Ok(Status::Failed),
        _ => Err(invalid("invalid Run result checkpoint status")),
    }
}

const EXPIRED: &str =
    "Run result delivery deadline reached; delivery may be unknown and is not retried";

impl MemoryCollaborationStore {
    pub(super) async fn run_result_get(
        &self,
        run: &str,
    ) -> ServiceResult<Option<StateMachineRunResultCheckpoint>> {
        Ok(self.inner.read().await.run_results.get(run).cloned())
    }

    pub(super) async fn run_result_list_pending(
        &self,
        after: Option<&str>,
        limit: usize,
    ) -> ServiceResult<Vec<String>> {
        if limit == 0 {
            return Ok(Vec::new());
        }
        let inner = self.inner.read().await;
        Ok(inner
            .run_results
            .iter()
            .filter(|(run, checkpoint)| {
                checkpoint.status == Status::Pending
                    && after.is_none_or(|after| run.as_str() > after)
            })
            .take(limit)
            .map(|(run, _)| run.clone())
            .collect())
    }

    pub(super) async fn run_result_claim(
        &self,
        run: &str,
        owner: String,
        now: u64,
        until: u64,
    ) -> ServiceResult<Option<Claim>> {
        if owner.is_empty() || owner.len() > 64 || until <= now || until > i64::MAX as u64 {
            return Err(invalid("invalid Run result lease"));
        }
        let mut inner = self.inner.write().await;
        let Some(saved) = inner.run_results.get_mut(run) else {
            return Ok(None);
        };
        if saved.status != Status::Pending {
            return Ok(None);
        }
        if now >= saved.payload.deadline_ms {
            saved.status = Status::Failed;
            saved.error = Some(EXPIRED.to_string());
            saved.lease_owner = None;
            saved.lease_until_ms = None;
            return Ok(None);
        }
        if saved
            .lease_owner
            .as_ref()
            .zip(saved.lease_until_ms)
            .is_some_and(|(_, lease_until)| lease_until > now)
        {
            return Ok(None);
        }
        let lease_until = until.min(saved.payload.deadline_ms);
        saved.lease_owner = Some(owner.clone());
        saved.lease_token = saved.lease_token.checked_add(1).ok_or_else(|| invalid("Run result lease token exhausted"))?;
        saved.lease_until_ms = Some(lease_until);
        Ok(Some(Claim {
            payload: saved.payload.clone(),
            owner,
            token: saved.lease_token,
            lease_until_ms: lease_until,
        }))
    }

    fn owns(claim: &Claim, saved: &StateMachineRunResultCheckpoint) -> bool {
        saved.payload == claim.payload
            && saved.lease_owner.as_ref() == Some(&claim.owner)
            && saved.lease_token == claim.token
            && saved.lease_until_ms == Some(claim.lease_until_ms)
    }

    pub(super) async fn run_result_finish(
        &self,
        claim: &Claim,
        outcome: Outcome,
        now: u64,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        let Some(saved) = inner.run_results.get_mut(&claim.payload.run_id) else {
            return Ok(false);
        };
        if saved.status != Status::Pending || !Self::owns(claim, saved) {
            return Ok(false);
        }
        match outcome {
            Outcome::Delivered => {
                saved.status = Status::Delivered;
                saved.error = None;
                saved.delivered_at_ms = Some(now);
            }
            Outcome::Skipped => {
                saved.status = Status::Skipped;
                saved.error = None;
            }
            Outcome::Failed { error } => {
                saved.status = Status::Failed;
                saved.error = Some(error);
            }
        }
        saved.lease_owner = None;
        saved.lease_until_ms = None;
        Ok(true)
    }

    pub(super) async fn run_result_release(&self, claim: &Claim) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        let Some(saved) = inner.run_results.get_mut(&claim.payload.run_id) else {
            return Ok(false);
        };
        if saved.status != Status::Pending || !Self::owns(claim, saved) {
            return Ok(false);
        }
        saved.lease_owner = None;
        saved.lease_until_ms = None;
        Ok(true)
    }
}

fn db_error(error: DbError) -> ServiceError {
    invalid(&format!("Run result store: {error}"))
}

const RUN_RESULT_COLUMNS: &str = "operation_key, aggregate_kind, aggregate_id, operation_kind, \
    payload_json, status, created_at_ms, deadline_ms, lease_owner, lease_token, lease_until_ms, \
    last_error, delivered_at_ms";

impl MySqlCollaborationStore {
    fn run_result_row(
        &self,
        run: &str,
        row: &DbRow,
    ) -> ServiceResult<StateMachineRunResultCheckpoint> {
        let payload: Payload = serde_json::from_str(
            &db_get_column::<String>(row, "payload_json").map_err(db_error)?,
        )
        .map_err(|error| invalid(&error.to_string()))?;
        validate_run_result_payload(&payload)?;
        let status = parse_status(&db_get_column::<String>(row, "status").map_err(db_error)?)?;
        let lease_token: i64 = db_get_column(row, "lease_token").map_err(db_error)?;
        let created_at_ms: u64 = db_get_column(row, "created_at_ms").map_err(db_error)?;
        let deadline_ms: Option<u64> = db_get_column_opt(row, "deadline_ms").map_err(db_error)?;
        let aggregate_id: String = db_get_column(row, "aggregate_id").map_err(db_error)?;
        if payload.run_id != run
            || aggregate_id != run
            || db_get_column::<String>(row, "aggregate_kind").map_err(db_error)? != "state_machine_run"
            || db_get_column::<String>(row, "operation_kind").map_err(db_error)? != "run_result"
            || db_get_column::<String>(row, "operation_key").map_err(db_error)? != key(run)
            || created_at_ms != payload.created_at_ms
            || deadline_ms != Some(payload.deadline_ms)
            || payload.created_at_ms != created_at_ms
        {
            return Err(invalid("invalid Run result checkpoint identity"));
        }
        Ok(StateMachineRunResultCheckpoint {
            payload,
            status,
            lease_owner: db_get_column_opt(row, "lease_owner").map_err(db_error)?,
            lease_token,
            lease_until_ms: db_get_column_opt(row, "lease_until_ms").map_err(db_error)?,
            error: db_get_column_opt(row, "last_error").map_err(db_error)?,
            delivered_at_ms: db_get_column_opt(row, "delivered_at_ms").map_err(db_error)?,
        })
    }

    pub(super) async fn run_result_get(
        &self,
        run: &str,
    ) -> ServiceResult<Option<StateMachineRunResultCheckpoint>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                format!(
                    "SELECT {RUN_RESULT_COLUMNS} FROM bcs_collaboration_delivery_checkpoints \
                     WHERE env = ? AND operation_key = ? AND aggregate_kind = 'state_machine_run' \
                       AND aggregate_id = ? AND operation_kind = 'run_result'"
                ),
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(key(run)),
                    DbValue::from(run),
                ],
            ))
            .await
            .map_err(db_error)?;
        rows.first().map(|row| self.run_result_row(run, row)).transpose()
    }

    pub(super) async fn run_result_list_pending(
        &self,
        after: Option<&str>,
        limit: usize,
    ) -> ServiceResult<Vec<String>> {
        if limit == 0 {
            return Ok(Vec::new());
        }
        let sql = if after.is_some() {
            "SELECT aggregate_id FROM bcs_collaboration_delivery_checkpoints \
             WHERE env = ? AND operation_kind = 'run_result' AND status = 'pending' \
               AND aggregate_id > ? ORDER BY aggregate_id ASC LIMIT ?"
                .to_string()
        } else {
            "SELECT aggregate_id FROM bcs_collaboration_delivery_checkpoints \
             WHERE env = ? AND operation_kind = 'run_result' AND status = 'pending' \
               AND aggregate_id > '' ORDER BY aggregate_id ASC LIMIT ?"
                .to_string()
        };
        let mut params = vec![DbValue::from(self.env.as_str())];
        if let Some(after) = after {
            params.push(DbValue::from(after));
        }
        params.push(DbValue::from(limit as u64));
        let rows = self
            .db
            .query(DbStatement::with_params(sql, params))
            .await
            .map_err(db_error)?;
        rows.iter()
            .map(|row| db_get_column::<String>(row, "aggregate_id").map_err(db_error))
            .collect()
    }

    pub(super) async fn run_result_claim(
        &self,
        run: &str,
        owner: String,
        now: u64,
        until: u64,
    ) -> ServiceResult<Option<Claim>> {
        if owner.is_empty() || owner.len() > 64 || until <= now || until > i64::MAX as u64 {
            return Err(invalid("invalid Run result lease"));
        }
        let Some(saved) = self.run_result_get(run).await? else {
            return Ok(None);
        };
        if saved.status != Status::Pending {
            return Ok(None);
        }
        if now >= saved.payload.deadline_ms {
            self.db
                .execute(DbStatement::with_params(
                    "UPDATE bcs_collaboration_delivery_checkpoints SET status = 'failed', last_error = ?, \
                     lease_owner = NULL, lease_until_ms = NULL WHERE env = ? AND operation_key = ? \
                     AND operation_kind = 'run_result' AND status = 'pending' AND lease_token = ?",
                    vec![
                        DbValue::from(EXPIRED),
                        DbValue::from(self.env.as_str()),
                        DbValue::from(key(run)),
                        DbValue::from(saved.lease_token),
                    ],
                ))
                .await
                .map_err(db_error)?;
            return Ok(None);
        }
        let lease_until = until.min(saved.payload.deadline_ms);
        let next_token = saved
            .lease_token
            .checked_add(1)
            .ok_or_else(|| invalid("Run result lease token exhausted"))?;
        let changed = self
            .db
            .execute(DbStatement::with_params(
                "UPDATE bcs_collaboration_delivery_checkpoints \
                 SET lease_owner = ?, lease_token = ?, lease_until_ms = ? \
                 WHERE env = ? AND operation_key = ? AND operation_kind = 'run_result' \
                   AND status = 'pending' AND lease_token = ? \
                   AND (lease_owner IS NULL OR lease_until_ms IS NULL OR lease_until_ms <= ?) \
                   AND deadline_ms > ?",
                vec![
                    DbValue::from(owner.as_str()),
                    DbValue::from(next_token),
                    DbValue::from(lease_until),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(key(run)),
                    DbValue::from(saved.lease_token),
                    DbValue::from(now),
                    DbValue::from(now),
                ],
            ))
            .await
            .map_err(db_error)?;
        if changed.affected_rows == 0 {
            return Ok(None);
        }
        Ok(Some(Claim {
            payload: saved.payload,
            owner,
            token: next_token,
            lease_until_ms: lease_until,
        }))
    }

    pub(super) async fn run_result_finish(
        &self,
        claim: &Claim,
        outcome: Outcome,
        now: u64,
    ) -> ServiceResult<bool> {
        let (status, error, delivered_at): (&str, Option<String>, Option<u64>) = match outcome {
            Outcome::Delivered => ("delivered", None, Some(now)),
            Outcome::Skipped => ("skipped", None, None),
            Outcome::Failed { error } => ("failed", Some(error), None),
        };
        let changed = self
            .db
            .execute(DbStatement::with_params(
                "UPDATE bcs_collaboration_delivery_checkpoints \
                 SET status = ?, last_error = ?, delivered_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL \
                 WHERE env = ? AND operation_key = ? AND operation_kind = 'run_result' \
                   AND status = 'pending' AND lease_owner = ? AND lease_token = ? AND lease_until_ms = ? \
                   AND payload_json = ?",
                vec![
                    DbValue::from(status),
                    DbValue::from(error.as_deref()),
                    optional_u64_value(delivered_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(key(&claim.payload.run_id)),
                    DbValue::from(claim.owner.as_str()),
                    DbValue::from(claim.token),
                    DbValue::from(claim.lease_until_ms),
                    DbValue::from(
                        serde_json::to_string(&claim.payload).map_err(|error| invalid(&error.to_string()))?,
                    ),
                ],
            ))
            .await
            .map_err(db_error)?;
        Ok(changed.affected_rows > 0)
    }

    pub(super) async fn run_result_release(&self, claim: &Claim) -> ServiceResult<bool> {
        let changed = self
            .db
            .execute(DbStatement::with_params(
                "UPDATE bcs_collaboration_delivery_checkpoints \
                 SET lease_owner = NULL, lease_until_ms = NULL \
                 WHERE env = ? AND operation_key = ? AND operation_kind = 'run_result' \
                   AND status = 'pending' AND lease_owner = ? AND lease_token = ? AND lease_until_ms = ?",
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(key(&claim.payload.run_id)),
                    DbValue::from(claim.owner.as_str()),
                    DbValue::from(claim.token),
                    DbValue::from(claim.lease_until_ms),
                ],
            ))
            .await
            .map_err(db_error)?;
        Ok(changed.affected_rows > 0)
    }
}

// Keep the status-name helper referenced by SQL explain tests if needed.
#[allow(dead_code)]
fn _status_name(status: Status) -> &'static str {
    status_name(status)
}

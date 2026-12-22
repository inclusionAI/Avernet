//! Lease and acknowledge an immutable intent created by the terminal Run CAS.
//! A released lease with a future expiry is the retry delay. Thus an index page
//! can skip both sleeping and in-flight notifications without reading payloads.
use super::*;
use bcs_service_api::{RunResultCommand, RunResultPath};
use bcs_service_api::port::repo::{
    RunResultCheckpoint as Checkpoint, RunResultProgress as Progress, RunResultRepoPort,
    RunResultStatus as Status, RunResultUpdate as Update,
};

pub(super) type Saved = Checkpoint;

fn invalid() -> ServiceError {
    ServiceError::InternalError("invalid Run result checkpoint or transition".into())
}

fn validate_lease(owner: &str, now: u64, until: u64) -> ServiceResult<()> {
    if owner.is_empty() || owner.len() > 64 || until <= now || until > i64::MAX as u64 {
        return Err(invalid());
    }
    Ok(())
}

fn advance(c: &Checkpoint, update: Update, now: u64)
    -> ServiceResult<(Checkpoint, Option<&'static str>)> {
    let mut next = c.clone();
    let p = &mut next.progress;
    let direct = p.path == Some(RunResultPath::Direct);
    let managed = p.path == Some(RunResultPath::Managed);
    let mut error = None;
    next.lease_owner = None;
    next.lease_until_ms = None;
    next.status = match update {
        Update::Begin(path) if !p.sending && p.path.is_none_or(|saved| saved == path) => {
            p.path = Some(path);
            p.sending = path == RunResultPath::Direct;
            p.attempts = p.attempts.saturating_add(1);
            p.next_attempt_at_ms = 0;
            next.lease_owner = c.lease_owner.clone();
            next.lease_until_ms = c.lease_until_ms;
            Status::Pending
        }
        Update::Retry { at_ms } if at_ms > now && at_ms <= i64::MAX as u64 => {
            p.sending = false;
            // A policy read can fail before Begin.
            if p.path.is_none() { p.attempts = p.attempts.saturating_add(1); }
            p.next_attempt_at_ms = at_ms;
            next.lease_until_ms = Some(at_ms);
            Status::Pending
        }
        Update::Queued { delivery_id } if managed && !delivery_id.is_empty() => {
            p.delivery_id = Some(delivery_id);
            Status::Delivered
        }
        Update::Delivered if direct && p.sending => Status::Delivered,
        Update::Ineligible => Status::Skipped,
        Update::Expired if !p.sending => { error = Some("expired"); Status::Failed }
        Update::Unknown => { error = Some("unknown"); Status::Unknown }
        Update::Conflict => { error = Some("conflict"); Status::Failed }
        Update::Rejected => { error = Some("rejected"); Status::Failed }
        _ => return Err(invalid()),
    };
    if next.status != Status::Pending { p.sending = false; }
    Ok((next, error))
}

fn live(c: &Checkpoint, now: u64) -> bool {
    c.status == Status::Pending && c.lease_owner.is_some() && c.lease_until_ms.is_some_and(|t| t > now)
}

#[async_trait]
impl RunResultRepoPort for MemoryCollaborationStore {
    async fn get_result(&self, run: &str) -> ServiceResult<Option<Checkpoint>> {
        Ok(self.inner.read().await.run_results.get(run).cloned())
    }

    async fn pending_results(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<(String, u64)>> {
        use std::ops::Bound::{Excluded, Unbounded};
        let inner = self.inner.read().await;
        Ok(inner.run_results.range::<str, _>((after.map_or(Unbounded, Excluded), Unbounded))
            .filter(|(_, c)| c.status == Status::Pending).take(limit.min(32))
            .map(|(id, c)| (id.clone(), c.lease_until_ms.unwrap_or_default())).collect())
    }

    async fn claim_result(&self, run: &str, owner: String, now: u64, until: u64)
        -> ServiceResult<Option<Checkpoint>> {
        validate_lease(&owner, now, until)?;
        let mut inner = self.inner.write().await;
        let Some(c) = inner.run_results.get_mut(run) else { return Ok(None); };
        if c.status != Status::Pending || c.lease_until_ms.is_some_and(|t| t > now) { return Ok(None); }
        c.lease_token = c.lease_token.checked_add(1).ok_or_else(invalid)?;
        c.lease_owner = Some(owner);
        c.lease_until_ms = Some(until);
        Ok(Some(c.clone()))
    }

    async fn advance_result(&self, claim: &Checkpoint, update: Update, now: u64)
        -> ServiceResult<Option<Checkpoint>> {
        if !live(claim, now) { return Ok(None); }
        let mut inner = self.inner.write().await;
        let Some(saved) = inner.run_results.get_mut(&claim.command.run_id) else { return Ok(None); };
        if saved != claim { return Ok(None); }
        *saved = advance(claim, update, now)?.0;
        Ok(Some(saved.clone()))
    }
}

fn key(run: &str) -> String { format!("run-result:{run}") }
fn db_error(e: DbError) -> ServiceError {
    ServiceError::InternalError(format!("Run result store: {e}"))
}

#[async_trait]
impl RunResultRepoPort for MySqlCollaborationStore {
    async fn get_result(&self, run: &str) -> ServiceResult<Option<Checkpoint>> {
        let rows = self.db.query(DbStatement::with_params(
            "SELECT aggregate_id, payload_json, progress_json, status, created_at_ms, lease_owner, lease_token, lease_until_ms \
             FROM bcs_collaboration_delivery_checkpoints WHERE env = ? AND operation_key = ? \
             AND operation_kind = 'run_result' AND aggregate_kind = 'state_machine_run'",
            vec![DbValue::from(self.env.as_str()), DbValue::from(key(run))])).await.map_err(db_error)?;
        rows.first().map(|row| {
            let string = |name: &str| db_get_column::<String>(row, name).map_err(db_error);
            let command: RunResultCommand = serde_json::from_str(&string("payload_json")?).map_err(|_| invalid())?;
            let progress: Progress = db_get_column_opt::<String>(row, "progress_json").map_err(db_error)?
                .map(|json| serde_json::from_str(&json).map_err(|_| invalid())).transpose()?.unwrap_or_default();
            let status: Status = serde_json::from_value(serde_json::Value::String(string("status")?)).map_err(|_| invalid())?;
            if command.run_id != run || string("aggregate_id")? != run
                || db_get_column::<u64>(row, "created_at_ms").map_err(db_error)? != command.created_at_ms
                || (progress.sending && progress.path != Some(RunResultPath::Direct)) {
                return Err(invalid());
            }
            Ok(Checkpoint {
                command, progress, status,
                lease_owner: db_get_column_opt(row, "lease_owner").map_err(db_error)?,
                lease_token: db_get_column(row, "lease_token").map_err(db_error)?,
                lease_until_ms: db_get_column_opt(row, "lease_until_ms").map_err(db_error)?,
            })
        }).transpose()
    }

    async fn pending_results(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<(String, u64)>> {
        if limit == 0 { return Ok(Vec::new()); }
        let mut params = vec![DbValue::from(self.env.as_str())];
        let cursor = if let Some(id) = after {
            params.push(DbValue::from(id));
            " AND aggregate_id > ?"
        } else { "" };
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT aggregate_id, lease_until_ms FROM bcs_collaboration_delivery_checkpoints \
             WHERE env = ? AND operation_kind = 'run_result' AND status = 'pending'{cursor} \
             ORDER BY aggregate_id LIMIT {}", limit.min(32)), params)).await.map_err(db_error)?;
        rows.iter().map(|r| Ok((db_get_column(r, "aggregate_id").map_err(db_error)?,
            db_get_column_opt(r, "lease_until_ms").map_err(db_error)?.unwrap_or_default()))).collect()
    }

    async fn claim_result(&self, run: &str, owner: String, now: u64, until: u64)
        -> ServiceResult<Option<Checkpoint>> {
        validate_lease(&owner, now, until)?;
        let result = self.db.execute(DbStatement::with_params(
            "UPDATE bcs_collaboration_delivery_checkpoints SET lease_owner = ?, lease_until_ms = ?, lease_token = lease_token + 1 \
             WHERE env = ? AND operation_key = ? AND operation_kind = 'run_result' AND status = 'pending' \
             AND (lease_until_ms IS NULL OR lease_until_ms <= ?)",
            vec![DbValue::from(owner.as_str()), DbValue::from(until), DbValue::from(self.env.as_str()),
                DbValue::from(key(run)), DbValue::from(now)])).await.map_err(db_error)?;
        if result.affected_rows == 0 { return Ok(None); }
        Ok(self.get_result(run).await?.filter(|c| c.status == Status::Pending
            && c.lease_owner.as_ref() == Some(&owner) && c.lease_until_ms == Some(until)))
    }

    async fn advance_result(&self, claim: &Checkpoint, update: Update, now: u64)
        -> ServiceResult<Option<Checkpoint>> {
        if !live(claim, now) { return Ok(None); }
        let (next, error) = advance(claim, update, now)?;
        let status = match next.status {
            Status::Pending => "pending", Status::Delivered => "delivered", Status::Skipped => "skipped",
            Status::Failed => "failed", Status::Unknown => "unknown",
        };
        let mut params = vec![
            DbValue::from(serde_json::to_string(&next.progress).map_err(|_| invalid())?),
            DbValue::from(status), DbValue::from(error),
            optional_u64_value((next.status == Status::Delivered).then_some(now)),
            DbValue::from(next.lease_owner.as_deref()), optional_u64_value(next.lease_until_ms),
            DbValue::from(self.env.as_str()), DbValue::from(key(&claim.command.run_id)),
            DbValue::from(claim.lease_owner.as_deref()), DbValue::from(claim.lease_token),
            optional_u64_value(claim.lease_until_ms), DbValue::from(now),
        ];
        let fence = if claim.progress == Progress::default() {
            "progress_json IS NULL"
        } else {
            params.push(DbValue::from(serde_json::to_string(&claim.progress).map_err(|_| invalid())?));
            match self.flavor {
                DbSqlFlavor::Mysql => "progress_json = CAST(? AS JSON)",
                DbSqlFlavor::Sqlite => "progress_json = ?",
            }
        };
        let result = self.db.execute(DbStatement::with_params(format!(
            "UPDATE bcs_collaboration_delivery_checkpoints SET progress_json = ?, status = ?, last_error = ?, \
             delivered_at_ms = ?, lease_owner = ?, lease_until_ms = ? WHERE env = ? AND operation_key = ? \
             AND operation_kind = 'run_result' AND status = 'pending' AND lease_owner = ? AND lease_token = ? \
             AND lease_until_ms = ? AND lease_until_ms > ? AND {fence}"), params)).await.map_err(db_error)?;
        Ok((result.affected_rows == 1).then_some(next))
    }
}

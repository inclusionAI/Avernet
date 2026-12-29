//! Capacity fences shared by fresh admissions and private result recovery.
//! The writer lock orders in-process work. Locking counts and conditional
//! DML in the final transaction also fence a stale plan at leader handoff.
use super::*;
use bcs_db_api::DbTransactionParam as Param;
use bcs_domain::message_delivery::DeliveryFlowKind;
use std::collections::BTreeMap;

#[derive(Debug, Default, Clone, Copy)]
pub(crate) struct Occupancy {
    pub queued: u64,
    pub waiting: u64,
    pub lane_waiters: u64,
}

impl Occupancy {
    pub(super) fn can_queue(self, limit: u32) -> bool {
        self.lane_waiters == 0 && self.queued + self.waiting < u64::from(limit)
    }

    pub(super) fn add(&mut self, status: Status, same_lane: bool) {
        match status {
            Status::Queued => self.queued += 1,
            Status::WaitingCapacity => {
                self.waiting += 1;
                self.lane_waiters += u64::from(same_lane);
            }
            _ => {}
        }
    }

    fn remove(&mut self, status: Status, same_lane: bool) {
        match status {
            Status::Queued => self.queued = self.queued.saturating_sub(1),
            Status::WaitingCapacity => {
                self.waiting = self.waiting.saturating_sub(1);
                self.lane_waiters = self.lane_waiters.saturating_sub(u64::from(same_lane));
            }
            _ => {}
        }
    }
}

pub(crate) fn occupancy<'a>(rows: impl Iterator<Item = &'a PersistedMessageDelivery>, env: &str, bot: &str, session: &str) -> Occupancy {
    let mut counts = Occupancy::default();
    for d in rows.filter(|d| d.env == env && d.target_bot_id == bot && d.state.kind == DeliveryType::Send) {
        counts.add(d.state.status, d.session_id == session);
    }
    counts
}

pub(crate) fn validate_result(c: &AdmitMessageDeliveries) -> Result<(), MessageDeliveryRepoError> {
    if c.flow_kind != DeliveryFlowKind::System || c.targets.len() != 1
        || c.targets[0].kind != DeliveryType::Send || c.message.run_id.is_empty()
        || c.targets[0].semantic_projection_json["state_machine_run_result"].as_str() != Some(c.message.run_id.as_str())
        || c.message.visibility_domain != bcs_domain::MessageVisibilityDomain::ManagerWorker
        || c.message.owner_bot_id.as_deref() != Some(&c.targets[0].target_bot_id)
        || c.message.audience.as_ref() != Some(&bcs_domain::MessageAudience::directed([c.targets[0].target_bot_id.clone()])
            .map_err(|e| MessageDeliveryRepoError::Invalid(e.into()))?)
    {
        return Err(MessageDeliveryRepoError::Invalid("invalid private Run result".into()));
    }
    Ok(())
}

fn unsent(row: &PersistedMessageDelivery) -> bool {
    row.state.kind == DeliveryType::Send && row.flow_kind == DeliveryFlowKind::System
        && row.attempt_no == 0 && !row.state.may_have_been_sent
        && row.request_id.is_none() && row.send_started_at_ms.is_none()
        && row.submitted_at_ms.is_none() && row.accepted_at_ms.is_none()
        && row.terminal_at_ms.is_none() && row.cancel_requested_at_ms.is_none()
        && row.run_id.is_some() && row.run_id == row.idempotency_key
}

pub(crate) fn validate_change(env: &str, change: &DeliveryCompareAndSet, next: Status) -> Result<(), MessageDeliveryRepoError> {
    let d = &change.delivery;
    if d.env != env || d.state.status != next || !unsent(d)
        || change.expected_state_version.checked_add(1) != Some(d.state.state_version)
        || (next == Status::Queued && d.expire_at_ms.is_some_and(|t| t <= d.updated_at_ms))
    {
        return Err(MessageDeliveryRepoError::Conflict);
    }
    Ok(())
}

pub(crate) fn can_claim(old: &PersistedMessageDelivery, change: &DeliveryCompareAndSet) -> bool {
    matches_waiter(old, change) && old.expire_at_ms.is_none_or(|t| t > change.delivery.updated_at_ms)
}

pub(crate) fn matches_waiter(old: &PersistedMessageDelivery, change: &DeliveryCompareAndSet) -> bool {
    let next = &change.delivery;
    unsent(old) && old.state.status == Status::WaitingCapacity && old.state.state_version == change.expected_state_version
        && old.delivery_id == next.delivery_id && old.env == next.env && old.session_id == next.session_id
        && old.source_message_id == next.source_message_id && old.source_session_seq == next.source_session_seq
        && old.target_bot_id == next.target_bot_id && old.group_id == next.group_id && old.run_id == next.run_id
}

// Deferral changes retry metadata only. The deadline belongs to the original admission.
pub(crate) fn apply_deferral(row: &mut PersistedMessageDelivery, next: &PersistedMessageDelivery) {
    row.state.state_version = next.state.state_version;
    row.available_at_ms = next.available_at_ms;
    row.updated_at_ms = next.updated_at_ms;
    row.wait_reason = next.wait_reason;
    row.last_error_code.clone_from(&next.last_error_code);
}

pub(crate) fn releases(rows: &[PersistedMessageDelivery], changes: &[DeliveryCompareAndSet]) -> BTreeMap<String, (i64, usize)> {
    let mut result = BTreeMap::new();
    for change in changes {
        let next = &change.delivery;
        if next.state.kind == DeliveryType::Send && next.state.status != Status::Queued
            && rows.iter().any(|r| r.delivery_id == next.delivery_id && r.state.status == Status::Queued)
        {
            let entry = result.entry(next.target_bot_id.clone()).or_insert((next.updated_at_ms, 0));
            entry.0 = entry.0.max(next.updated_at_ms);
            entry.1 = (entry.1 + 1).min(32);
        }
    }
    result
}

pub(super) struct AdmissionGuard {
    step: usize,
    observed: Occupancy,
}

impl MySqlMessageStore {
    fn locking_read(&self) -> &'static str {
        if self.flavor == DbSqlFlavor::Mysql { " FOR UPDATE" } else { "" }
    }

    // One capacity snapshot per distinct target, including same-batch replies.
    // The final transaction locks the Bot ranges in lexical order before the
    // Session CAS. An increment that no longer fits rolls back the whole plan.
    pub(super) async fn admission_counts(
        &self,
        commands: &[AdmitMessageDeliveries],
        rows: &[PersistedMessageDelivery],
        changes: &[DeliveryCompareAndSet],
        steps: &mut Vec<DbTransactionStep>,
    ) -> Result<(BTreeMap<String, Occupancy>, BTreeMap<String, AdmissionGuard>), MessageDeliveryRepoError> {
        let mut counts = BTreeMap::new();
        let mut guards = BTreeMap::new();
        let Some(first) = commands.first() else { return Ok((counts, guards)); };
        let session = &first.message.session_id;
        let bots = commands.iter().flat_map(|c| &c.targets).filter(|t| t.kind == DeliveryType::Send)
            .map(|t| &t.target_bot_id).collect::<BTreeSet<_>>();
        for bot in bots {
            let sql = "SELECT COUNT(*) AS total, COUNT(CASE WHEN status='waiting_capacity' THEN 1 END) AS waiting, \
                COUNT(CASE WHEN status='waiting_capacity' AND session_id=? THEN 1 END) AS lane_waiters \
                FROM bcs_message_deliveries WHERE env=? AND target_bot_id=? AND kind='send' AND status IN ('queued','waiting_capacity')";
            let params = vec![session.as_str().into(), self.env.as_str().into(), bot.as_str().into()];
            let snapshot = self.db.query(DbStatement::with_params(sql, params.clone())).await.map_err(storage)?;
            let row = snapshot.first().ok_or_else(|| storage("missing delivery count"))?;
            let total = db_get_column::<i64>(row, "total").map_err(storage)? as u64;
            let waiting = db_get_column::<i64>(row, "waiting").map_err(storage)? as u64;
            let lane_waiters = db_get_column::<i64>(row, "lane_waiters").map_err(storage)? as u64;
            let mut used = Occupancy { queued: total - waiting, waiting, lane_waiters };
            guards.insert(bot.clone(), AdmissionGuard { step: steps.len(), observed: used });
            steps.push(DbTransactionStep::Query(DbStatement::with_params(format!("{sql}{}", self.locking_read()), params)));
            // Primary CAS writes are appended after admissions in this plan.
            for c in changes.iter().filter(|c| &c.delivery.target_bot_id == bot && c.delivery.state.kind == DeliveryType::Send) {
                if let Some(old) = rows.iter().find(|r| r.delivery_id == c.delivery.delivery_id) {
                    used.remove(old.state.status, &old.session_id == session);
                    used.add(c.delivery.state.status, &c.delivery.session_id == session);
                }
            }
            counts.insert(bot.clone(), used);
        }
        Ok((counts, guards))
    }

    pub(super) async fn due_waiters(&self, now: i64, limit: usize) -> Result<Vec<WaitingCapacityCandidate>, MessageDeliveryRepoError> {
        // The schedule index implicitly ends with the physical row key on
        // both dialects. Tied timestamps require no unbounded delivery-ID sort.
        let tie = if self.flavor == DbSqlFlavor::Mysql { "id" } else { "rowid" };
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT w.* FROM bcs_message_deliveries w \
             WHERE w.env=? AND w.status='waiting_capacity' AND w.available_at_ms<=? \
             AND (w.expire_at_ms IS NULL OR w.expire_at_ms>?) \
             AND NOT EXISTS (SELECT 1 FROM bcs_message_deliveries p WHERE p.env=w.env \
              AND p.target_bot_id=w.target_bot_id AND p.kind='send' AND p.status='waiting_capacity' \
              AND p.session_id=w.session_id AND p.source_session_seq<w.source_session_seq) \
             ORDER BY w.available_at_ms, w.{tie} LIMIT ?"),
            vec![self.env.as_str().into(), now.into(), now.into(), (limit.min(32) as i64).into()],
        )).await.map_err(storage)?;
        if rows.is_empty() { return Ok(vec![]); }
        let rows = rows.into_iter().map(row_to_delivery).collect::<Result<Vec<_>,_>>()?;
        let bots = rows.iter().map(|r| &r.target_bot_id).collect::<BTreeSet<_>>();
        let mut params = vec![self.env.as_str().into()];
        params.extend(bots.iter().map(|bot| DbValue::from(bot.as_str())));
        let counts = self.db.query(DbStatement::with_params(format!(
            "SELECT target_bot_id, COUNT(*) AS n FROM bcs_message_deliveries WHERE env=? AND kind='send' \
             AND status='queued' AND target_bot_id IN ({}) GROUP BY target_bot_id", vec!["?"; bots.len()].join(",")),
            params)).await.map_err(storage)?;
        let mut queued = BTreeMap::new();
        for r in counts {
            queued.insert(db_get_column::<String>(&r, "target_bot_id").map_err(storage)?,
                db_get_column::<i64>(&r, "n").map_err(storage)? as u64);
        }
        Ok(rows.into_iter().map(|delivery| WaitingCapacityCandidate {
            queued: queued.get(&delivery.target_bot_id).copied().unwrap_or_default(), delivery,
        }).collect())
    }
}

pub(super) fn checked_insert(
    row: &PersistedMessageDelivery,
    guard: &AdmissionGuard,
    used: Occupancy,
    max_queued: u32,
) -> Result<DbTransactionStep, MessageDeliveryRepoError> {
    // A stale standalone count must not turn a released waiting slot into a
    // permanent rejection. Fence that decision with the same locking read.
    let (column, before, after, op) = match row.state.status {
        Status::WaitingCapacity => ("waiting", guard.observed.waiting, used.waiting, "<"),
        Status::RejectedCapacity => ("waiting", guard.observed.waiting, used.waiting, ">="),
        _ => ("total", guard.observed.queued + guard.observed.waiting, used.queued + used.waiting, "<"),
    };
    let mut params = values(row)?.into_iter().map(Param::from).collect::<Vec<_>>();
    params.push(Param::query_result(guard.step, 0, column));
    params.push(Param::value(i64::from(max_queued) + before as i64 - after as i64));
    let queue_guard = match row.state.status {
        Status::Queued => {
            params.push(Param::query_result(guard.step, 0, "lane_waiters"));
            params.push(Param::value(guard.observed.lane_waiters));
            " AND ?=?"
        }
        Status::WaitingCapacity => {
            // A Run result is the only admission in its terminal transaction.
            // Recheck the inverse of can_queue before assigning the waiting TTL.
            // A released slot requires replanning with direct context binding.
            params.push(Param::query_result(guard.step, 0, "total"));
            params.push(Param::value(i64::from(max_queued)));
            params.push(Param::query_result(guard.step, 0, "lane_waiters"));
            " AND (? >= ? OR ? > 0)"
        }
        _ => "",
    };
    Ok(DbTransactionStep::ExecuteChecked {
        statement: DbStatement::with_transaction_params(format!(
            "INSERT INTO bcs_message_deliveries ({}) SELECT {} WHERE ? {op} ?{queue_guard}",
            COLS.join(", "), vec!["?"; COLS.len()].join(", ")), params),
        expected_affected_rows: 1,
    })
}

pub(super) fn wake(env: &str, bot: &str, now: i64, slots: usize) -> DbTransactionStep {
    // Fence stale full-queue scans even if the waiter was already due. Use
    // original age so fresh arrivals cannot keep passing the deferred head.
    // Wake once until the next deferral. Repeated releases must not invalidate
    // in-flight authorization forever. Version one also covers same-ms wakes.
    // Never shorten authorization backoff. LIMIT materializes the MySQL subquery.
    DbTransactionStep::Execute(DbStatement::with_params(
        "UPDATE bcs_message_deliveries SET available_at_ms=created_at_ms, updated_at_ms=?, state_version=state_version+1 \
         WHERE env=? AND target_bot_id=? AND status='waiting_capacity' AND wait_reason='bot_capacity' \
         AND (state_version=1 OR available_at_ms<>created_at_ms) \
         AND delivery_id IN (SELECT chosen.delivery_id FROM (SELECT w.delivery_id FROM bcs_message_deliveries w \
           WHERE w.env=? AND w.target_bot_id=? AND w.kind='send' AND w.status='waiting_capacity' \
           AND w.wait_reason='bot_capacity' AND (w.expire_at_ms IS NULL OR w.expire_at_ms>?) \
           AND (w.state_version=1 OR w.available_at_ms<>w.created_at_ms) \
           AND NOT EXISTS (SELECT 1 FROM bcs_message_deliveries p WHERE p.env=w.env AND p.target_bot_id=w.target_bot_id \
            AND p.kind='send' AND p.status='waiting_capacity' AND p.session_id=w.session_id AND p.source_session_seq<w.source_session_seq) \
           ORDER BY w.created_at_ms, w.delivery_id LIMIT ?) chosen)",
        vec![now.into(), env.into(), bot.into(), env.into(), bot.into(), now.into(), (slots as i64).into()]))
}

const UNSENT: &str = "env=? AND delivery_id=? AND target_bot_id=? AND session_id=? AND group_id=? \
    AND source_message_id=? AND source_session_seq=? AND run_id=? AND idempotency_key=run_id \
    AND kind='send' AND flow_kind='system' AND status='waiting_capacity' AND state_version=? \
    AND may_have_been_sent=0 AND attempt_no=0 AND request_id IS NULL AND send_started_at_ms IS NULL \
    AND submitted_at_ms IS NULL AND accepted_at_ms IS NULL AND terminal_at_ms IS NULL AND cancel_requested_at_ms IS NULL";

fn identity(c: &DeliveryCompareAndSet) -> [DbValue; 9] {
    let row = &c.delivery;
    [row.env.as_str().into(), row.delivery_id.as_str().into(), row.target_bot_id.as_str().into(),
        row.session_id.as_str().into(), row.group_id.as_str().into(), row.source_message_id.as_str().into(),
        row.source_session_seq.into(), row.run_id.as_deref().into(), c.expected_state_version.into()]
}

pub(super) fn defer_statement(change: &DeliveryCompareAndSet) -> Result<DbStatement, MessageDeliveryRepoError> {
    let row = &change.delivery;
    let reason = serde_json::to_value(row.wait_reason).map_err(storage)?;
    let mut params = vec![row.available_at_ms.into(), row.updated_at_ms.into(),
        reason.as_str().into(), row.last_error_code.as_deref().into()];
    params.extend(identity(change));
    Ok(DbStatement::with_params(format!(
        "UPDATE bcs_message_deliveries SET state_version=state_version+1, available_at_ms=?, \
         updated_at_ms=?, wait_reason=?, last_error_code=? WHERE {UNSENT}"), params))
}

type Guards = Vec<tokio::sync::OwnedMutexGuard<()>>;

impl MySqlMessageStore {
    async fn capacity_write(&self, steps: Vec<DbTransactionStep>, guards: Guards)
        -> Result<Vec<DbTransactionStepResult>, MessageDeliveryRepoError>
    {
        let db = self.db.clone();
        tokio::spawn(async move {
            let _guards = guards;
            db.transaction(steps).await
        }).await.map_err(storage)?.map_err(|e| match e {
            DbError::ConditionFailed { .. } => MessageDeliveryRepoError::Conflict,
            other => storage(other),
        })
    }

    pub(super) fn policy_expression(&self) -> String {
        let suffix = if self.flavor == DbSqlFlavor::Mysql { " LOCK IN SHARE MODE" } else { "" };
        format!("COALESCE((SELECT version FROM bcs_message_delivery_policy WHERE env=?{suffix}), 0)")
    }

    fn policy_read(&self) -> DbTransactionStep {
        DbTransactionStep::Query(DbStatement::with_params(format!(
            "SELECT {} AS current_version", self.policy_expression()),
            vec![self.env.as_str().into()]))
    }

    pub(super) async fn defer_waiters(&self, changes: Vec<DeliveryCompareAndSet>, guards: Guards, require_all: bool)
        -> Result<(), MessageDeliveryRepoError>
    {
        if changes.is_empty() { return Ok(()); }
        if changes.len() > 32 { return Err(MessageDeliveryRepoError::Invalid("wait batch too large".into())); }
        let mut steps = Vec::with_capacity(changes.len());
        for change in changes {
            validate_change(&self.env, &change, Status::WaitingCapacity)?;
            let statement = defer_statement(&change)?;
            steps.push(if require_all {
                DbTransactionStep::ExecuteChecked { statement, expected_affected_rows: 1 }
            } else {
                DbTransactionStep::Execute(statement)
            });
        }
        self.capacity_write(steps, guards).await?;
        Ok(())
    }

    pub(super) async fn claim_waiter(&self, change: DeliveryCompareAndSet, policy_version: u64, max_queued: u32)
        -> Result<bool, MessageDeliveryRepoError>
    {
        validate_change(&self.env, &change, Status::Queued)?;
        let d = &change.delivery;
        let now = d.updated_at_ms;
        let guards = self.delivery_writer.acquire(BTreeSet::from([
            (0, d.target_bot_id.clone()), (1, d.session_id.clone()),
        ])).await;
        let usage = DbTransactionStep::Query(DbStatement::with_params(format!(
            "SELECT COUNT(CASE WHEN status='queued' THEN 1 END) AS queued, \
             COUNT(CASE WHEN status='waiting_capacity' AND session_id=? AND source_session_seq<? THEN 1 END) AS prior_waiters, \
             COUNT(CASE WHEN status='waiting_capacity' AND delivery_id=? AND state_version=? THEN 1 END) AS current_waiter \
             FROM bcs_message_deliveries WHERE env=? AND target_bot_id=? AND kind='send' \
             AND status IN ('queued','waiting_capacity'){}", self.locking_read()),
            vec![d.session_id.as_str().into(), d.source_session_seq.into(), d.delivery_id.as_str().into(),
                change.expected_state_version.into(), self.env.as_str().into(), d.target_bot_id.as_str().into()]));
        let mut params = vec![Param::value(now), Param::value(now)];
        params.extend(identity(&change).into_iter().map(Param::from));
        params.extend([Param::value(now), Param::query_result(0, 0, "current_version"),
            Param::value(policy_version), Param::query_result(1, 0, "queued"),
            Param::value(i64::from(max_queued)), Param::query_result(1, 0, "prior_waiters")]);
        // On a CAS miss, skip the context write. Neither the read locks nor
        // the context update span permission lookup or transport I/O.
        let claim = DbTransactionStep::Execute(DbStatement::with_transaction_params(format!(
            "UPDATE bcs_message_deliveries SET status='queued', state_version=state_version+1, \
             available_at_ms=?, updated_at_ms=?, wait_reason=NULL, last_error_code=NULL WHERE {UNSENT} \
             AND (expire_at_ms IS NULL OR expire_at_ms>?) AND ?=? AND ?<? AND ?=0"), params)
            .with_transaction_stop_on_no_rows());
        let bind = DbTransactionStep::Execute(DbStatement::with_params(
            "UPDATE bcs_message_deliveries SET status='bound', state_version=state_version+1, \
             bound_to_delivery_id=?, updated_at_ms=? WHERE env=? AND target_bot_id=? AND session_id=? \
             AND kind='inject' AND status='pending_context' AND bound_to_delivery_id IS NULL \
             AND source_session_seq<? AND (expire_at_ms IS NULL OR expire_at_ms>?)",
            vec![d.delivery_id.as_str().into(), now.into(), self.env.as_str().into(), d.target_bot_id.as_str().into(),
                d.session_id.as_str().into(), d.source_session_seq.into(), now.into()]));
        let result = self.capacity_write(vec![self.policy_read(), usage, claim, bind], guards).await?;
        match result.as_slice() {
            [_, _, DbTransactionStepResult::Executed(write), _] if write.affected_rows == 1 => Ok(true),
            [DbTransactionStepResult::Rows(policy), DbTransactionStepResult::Rows(usage), _] => {
                let get = |rows: &[DbRow], key| rows.first().and_then(|r| r.get(key)).and_then(DbValue::as_i64);
                if get(policy, "current_version") == Some(policy_version as i64)
                    && get(usage, "current_waiter") == Some(1)
                    && (get(usage, "queued").is_some_and(|n| n >= i64::from(max_queued))
                        || get(usage, "prior_waiters").is_some_and(|n| n > 0))
                {
                    Ok(false)
                } else { Err(MessageDeliveryRepoError::Conflict) }
            }
            _ => Err(storage("incomplete capacity transaction")),
        }
    }
}

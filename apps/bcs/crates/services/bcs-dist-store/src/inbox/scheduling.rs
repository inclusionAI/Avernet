use super::{StoreInboxProducer, state::*, storage::*};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{admission::*, common::*, control::*, inbox::*};
use bcs_store_api::zset::{ZSetEntry, ZSetRange};
use std::ops::Bound;

impl StoreInboxProducer {
    pub(super) async fn sealed(&self, owner: &SessionOwnership) -> Result<bool, StoreError> {
        Ok(self.sealed_checkpoint(owner).await?.is_some())
    }
    async fn sealed_checkpoint(&self, owner: &SessionOwnership) -> Result<Option<serde_json::Value>, StoreError> {
        if crate::layout::KeyLayout::shard_of(&owner.sid)? != owner.shard { return Ok(None); }
        Ok(self.load::<serde_json::Value>(&self.inner.layout.ckpt(&owner.sid)?).await?
            .map(|(_, c)| c).filter(|c| serde_json::from_value::<ShardOwner>(c["owner"].clone()).ok().as_ref() == Some(&owner.owner)))
    }
    pub(super) async fn activate(&self, sid: &Sid, op: &str, deadline: TimestampMillis) -> Result<(), StoreError> {
        let key = self.inner.layout.schedule(sid)?;
        let mut budget = EqBudget::new();
        loop {
            budget.attempt(op).await?;
            let (v, mut s) = budget.io(op, self.schedule(sid)).await?;
            if v.is_none() && deadline.0 != 0 {
                return Err(invalid("session_schedule_missing"));
            }
            s.activation = s
                .activation
                .checked_add(1)
                .ok_or_else(|| invalid("activation_exhausted"))?;
            s.next_check = Some(self.inner.clock.now());
            if budget.io(op, self.save(&key, v, &s, op)).await? {
                // Activation is mandatory for each append. Only its caller's wake may be batched.
                return self.ensure_publication(sid).await;
            }
        }
    }
}
// Extract only the identity; never deserialize/copy the effects just to observe a token.
fn batch_head(raw: &serde_json::Value) -> Option<SettledHead> {
    let checkpoint = raw.get("checkpoint")?;
    let batch = checkpoint.get("outbox")?;
    let sequence = checkpoint.get("commit_seq")?.as_u64()?;
    if batch.get("source_commit")?.as_u64()? != sequence { return None; }
    Some(SettledHead {
        source_commit: CommitSeq(sequence),
        commit_id: serde_json::from_value(batch.get("commit_id")?.clone()).ok()?,
        content_digest: serde_json::from_value(batch.get("content_digest")?.clone()).ok()?,
    })
}
#[async_trait]
impl InboxSchedulingPort for StoreInboxProducer {
    async fn settled_head(&self, sid: &Sid) -> Result<Option<SettledHead>, StoreError> {
        let (_, schedule) = self.schedule(sid).await?;
        self.certify_retired(sid, &schedule)?;
        Ok(schedule.settled_head)
    }
    fn scan_budget_profile(
        &self,
    ) -> Option<bcs_service_api::port::repo::distributed::budget::ScanBudgetProfile> {
        Some(self.inner.scan_budget.profile())
    }
    async fn observe(&self, owner: &SessionOwnership) -> Result<ScheduleObservation, StoreError> {
        let key = self.inner.layout.schedule(&owner.sid)?;
        let mut budget = EqBudget::new();
        loop {
            budget.attempt("schedule_observe").await?;
            let Some(raw) = budget.io("schedule_observe", self.sealed_checkpoint(owner)).await? else {
                return Ok(ScheduleObservation::Fenced);
            };
            let (v, mut s) = budget
                .io("schedule_observe", self.schedule(&owner.sid))
                .await?;
            if v.is_none() && let Some(store) = &self.sessions {
                s.expires_at_ms = store.deadlines.get(&owner.sid, &self.inner.layout, self.inner.documents.as_ref()).await?;
            }
            if s.owner.as_ref().is_some_and(|o| {
                o.epoch > owner.owner.epoch || (o.epoch == owner.owner.epoch && o != &owner.owner)
            }) {
                return Ok(ScheduleObservation::Fenced);
            }
            self.certify_retired(&owner.sid, &s)?;
            let observed = ScheduleToken {
                sid: owner.sid.clone(),
                owner_epoch: owner.owner.epoch,
                opaque: match batch_head(&raw) {
                    Some(head) => serde_json::to_string(&(s.activation, head)).map_err(|_| invalid("schedule_token"))?,
                    None => s.activation.to_string(),
                },
            };
            if s.owner.as_ref() == Some(&owner.owner) && s.listening {
                return Ok(ScheduleObservation::Observed(observed));
            }
            s.owner = Some(owner.owner.clone());
            s.listening = true;
            if budget
                .io(
                    "schedule_observe",
                    self.save_until(&key, v, &s, "schedule_observe", s.expires_at_ms),
                )
                .await?.is_some()
            {
                return Ok(ScheduleObservation::Observed(observed));
            }
        }
    }
    async fn settle(&self, r: SettleSession) -> Result<SettleOutcome, StoreError> {
        if r.observed.sid != r.owner.sid || r.observed.owner_epoch != r.owner.owner.epoch {
            return Ok(SettleOutcome::Fenced);
        }
        let (expected, observed_head) = match r.observed.opaque.parse::<u64>() {
            Ok(revision) => (revision, None), // legacy tokens carry no outbox evidence
            Err(_) => {
                let (revision, head) = serde_json::from_str::<(u64, SettledHead)>(&r.observed.opaque)
                    .map_err(|_| invalid("schedule_token"))?;
                (revision, Some(head))
            }
        };
        let key = self.inner.layout.schedule(&r.owner.sid)?;
        let mut budget = EqBudget::new();
        budget.attempt("schedule_settle").await?;
        let Some(raw) = budget.io("schedule_settle", self.sealed_checkpoint(&r.owner)).await? else {
            return Ok(SettleOutcome::Fenced);
        };
        let (v, mut s) = budget
            .io("schedule_settle", self.schedule(&r.owner.sid))
            .await?;
        if s.owner.as_ref() != Some(&r.owner.owner) {
            return Ok(SettleOutcome::Fenced);
        }
        if s.activation != expected || observed_head != batch_head(&raw) {
            return Ok(SettleOutcome::NeedsRecheck);
        }
        let previous = s.retire_before;
        s.activation = s.activation.checked_add(1).ok_or_else(|| invalid("activation_exhausted"))?;
        // Never certify a batch that appeared after this work decision.
        s.settled_head = observed_head;
        s.next_check = r.next_check;
        s.listening = false;
        if r.next_check.is_none() { s.retire_before = s.activation; }
        if budget
            .io("schedule_settle", self.save(&key, v, &s, "schedule_settle"))
            .await?
        {
            if r.next_check.is_some() { self.ensure_publication(&r.owner.sid).await?; }
            self.stage_predecessors(&r.owner.sid, previous, &s)?;
            if let Err(error) = self.cleanup_discovery(r.owner.shard).await {
                // Required coverage is already durable. Keep retirement hints
                // for maintenance rather than revoke the consumed settlement.
                tracing::warn!(%error, shard=r.owner.shard.0, "Deferred retired discovery cleanup");
            }
            if r.next_check.is_some() { let _ = self.wake(&r.owner.sid).await; }
            return Ok(SettleOutcome::Applied);
        }
        // An EQ conflict invalidates the work decision. Never refresh a token
        // and retry the caller's old result without checking obligations again.
        Ok(SettleOutcome::NeedsRecheck)
    }
    async fn due(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        page: PageRequest,
    ) -> Result<Page<Sid>, StoreError> {
        let work = async {
            let _scan_io =
                self.inner
                    .scan_budget
                    .try_io()
                    .ok_or_else(|| StoreError::NotApplied {
                        code: "scan_io_busy".into(),
                    })?;
            if page.limit.get() > 128 {
                return Err(invalid("page_limit"));
            }
            let after = page
                .after
                .map(|p| {
                    serde_json::from_str::<(f64, String)>(&p.0)
                        .map(|(score, member)| ZSetEntry { score, member })
                        .map_err(|_| invalid("due_cursor"))
                })
                .transpose()?;
            let _permit = self.io_permit().await?;
            let entries = tokio::time::timeout(
                std::time::Duration::from_millis(500),
                self.inner.zset.range(
                    &self.inner.layout.active(shard),
                    &ZSetRange {
                        min: Bound::Unbounded,
                        max: Bound::Included(now.0 as f64),
                        after,
                        limit: page.limit,
                    },
                ),
            )
            .await
            .map_err(|_| unknown("due_scan"))?
            .map_err(|e| crate::error::from_read(&e))?;
            drop(_permit);
            let next = entries
                .last()
                .filter(|_| entries.len() == page.limit.get() as usize)
                .map(|e| {
                    serde_json::to_string(&(e.score, &e.member))
                        .map(PageToken)
                        .map_err(|_| invalid("due_cursor"))
                })
                .transpose()?;
            // This is an accelerator page. The caller's observe + final obligation
            // check consults the authority document before settling or running work.
            let items = self.discovery_items(shard, &entries)?;
            Ok(Page { items, next })
        };
        tokio::time::timeout(std::time::Duration::from_millis(500), work)
            .await
            .map_err(|_| unknown("due_page"))?
    }
}
#[async_trait]
impl AdmissionControlPort for StoreInboxProducer {
    async fn gate_state(&self, owner: &SessionOwnership) -> Result<AdmissionGateState, StoreError> {
        if !self.sealed(owner).await? {
            return Err(invalid("gate_owner_fenced"));
        }
        let (_, s) = self.schedule(&owner.sid).await?;
        if s.owner.as_ref() != Some(&owner.owner) {
            return Err(invalid("gate_owner_fenced"));
        }
        Ok(AdmissionGateState {
            generation: s.generation,
            closed_operation: s.closed.as_ref().map(|c| c.operation.clone()),
            closure: s.closed.map(|c| AdmissionClosure {
                sid: owner.sid.clone(),
                generation: c.generation,
                operation_id: c.operation,
            }),
        })
    }
    async fn close_gate(
        &self,
        guard: ControlGuard,
        generation: u64,
        operation: RequestId,
    ) -> Result<GateCloseOutcome, StoreError> {
        if operation.0.is_empty() || operation.0.len() > 256 {
            return Err(invalid("closure_identity"));
        }
        let owner = &guard.owner;
        let key = self.inner.layout.schedule(&owner.sid)?;
        let mut budget = EqBudget::new();
        loop {
            budget.attempt(&operation.0).await?;
            if !budget.io(&operation.0, self.sealed(owner)).await? {
                return Ok(GateCloseOutcome::Fenced);
            }
            if !budget
                .io(&operation.0, self.authorized_close(&guard, &operation))
                .await?
            {
                return Ok(GateCloseOutcome::Conflict);
            }
            let (v, mut s) = budget.io(&operation.0, self.schedule(&owner.sid)).await?;
            if s.owner.as_ref() != Some(&owner.owner) {
                return Ok(GateCloseOutcome::Fenced);
            }
            if s.generation != generation || s.control_revision > guard.expected_revision {
                return Ok(GateCloseOutcome::Conflict);
            }
            s.control_revision = guard.expected_revision;
            if s.closed
                .as_ref()
                .is_some_and(|closed| closed.operation != operation)
            {
                // A freshly authorized isolation supersedes an older close.
                // Session-local closure work is re-evaluated for the new operation.
                s.closed = None;
            }
            if let Some(closed) = &s.closed {
                if closed.operation != operation || closed.generation != generation {
                    return Ok(GateCloseOutcome::Conflict);
                }
                if budget
                    .io(&operation.0, self.save(&key, v, &s, &operation.0))
                    .await?
                {
                    self.ensure_publication(&owner.sid).await?;
                    return Ok(GateCloseOutcome::Closed(AdmissionClosure {
                        sid: owner.sid.clone(),
                        generation,
                        operation_id: operation,
                    }));
                }
                continue;
            }
            s.closed = Some(ClosedGate {
                operation: operation.clone(),
                generation,
            });
            s.activation = s
                .activation
                .checked_add(1)
                .ok_or_else(|| invalid("activation_exhausted"))?;
            s.next_check = Some(self.inner.clock.now());
            if budget
                .io(&operation.0, self.save(&key, v, &s, &operation.0))
                .await?
            {
                // The cut is read only after close is durably confirmed. A lost
                // response repeats this identity and cannot reopen the gate.
                budget = EqBudget::new();
            }
        }
    }
    async fn closure_obligations(
        &self,
        closure: &AdmissionClosure,
        page: PageRequest,
    ) -> Result<Page<AdmissionObligation>, StoreError> {
        if page.limit.get() > 128 || page.after.is_some() {
            return Err(invalid("closure_cursor"));
        }
        let (_, schedule) = self.schedule(&closure.sid).await?;
        if !schedule.closed.as_ref().is_some_and(|c| {
            c.operation == closure.operation_id && c.generation == closure.generation
        }) {
            return Err(invalid("stale_closure"));
        }
        // There is no shard-wide admission journal in the MVP.  Admission
        // documents are repaired by the caller's InputId retry; closure work
        // covers the Session checkpoint, current schedule slots and Inbox.
        Ok(Page { items: Vec::new(), next: None })
    }

}

impl StoreInboxProducer {
    pub(super) async fn authorized_close(
        &self,
        guard: &ControlGuard,
        operation: &RequestId,
    ) -> Result<bool, StoreError> {
        let Some((_, raw)) = self
            .load::<serde_json::Value>(&self.inner.layout.ckpt(&guard.owner.sid)?)
            .await?
        else {
            return Ok(false);
        };
        let control: SessionControl = crate::codec::decode_json(
            raw.get("control").cloned().unwrap_or(
                serde_json::to_value(SessionControl::default())
                    .map_err(|_| invalid("control_encoding"))?,
            ),
        )?;
        let matching = matches!(&control.mode,ControlMode::Quarantined { isolation } | ControlMode::Blocked { isolation } if isolation.operation_id==*operation);
        Ok(matching
            && control.revision == guard.expected_revision
            && raw["owner"]
                == serde_json::to_value(&guard.owner.owner)
                    .map_err(|_| invalid("owner_encoding"))?
            && raw["checkpoint"]["commit_seq"] == guard.expected_head.0)
    }
}

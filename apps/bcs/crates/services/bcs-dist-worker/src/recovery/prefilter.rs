//! A directory member or stream hint is not proof a Slot is needed. None of
//! these reads acquire an owner, open a reader, acknowledge, help, or settle.
use super::*;
use crate::scan_resources::ScanVisit;
use bcs_service_api::port::repo::distributed::control::ControlMode;
use std::sync::Arc;

enum Probe {
    Work,
    LegacyControl,
    Quiet(Option<TimestampMillis>),
}

impl WorkerRuntime {
    pub(crate) fn install_recovery_clock(
        &self,
        clock: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    ) -> Result<(), RuntimeError> {
        self.recovery_clock.get_or_init(|| clock);
        Ok(())
    }
    pub(super) fn recovery_now(&self) -> TimestampMillis {
        if let Some(clock) = self.recovery_clock.get() {
            return clock();
        }
        TimestampMillis(
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis()
                .min(i64::MAX as u128) as i64,
        )
    }
    pub(super) async fn acquire_woken(
        &self,
        hint: &flight::Hint,
    ) -> Result<bool, RuntimeError> {
        let slot = self.cold_slots.clone().acquire_owned().await
            .map_err(|_| err("cold_wake_closed"))?;
        let Some(visit) = self.begin_visit(&hint.sid, &hint.claim, VisitKind::Wake)? else {
            return Ok(false);
        };
        let Some(permit) = self.begin_session_visit(Some(slot))? else {
            self.retry_later(&visit, RetryReason::Budget, self.config.check_interval)?;
            return Ok(false);
        };
        tracing::debug!(wake_to_probe_ms=hint.received.elapsed().as_millis() as u64,
            "Worker cold wake probe");
        let full = self.reconcile_sid(&visit, &permit).await?;
        if full {
            self.request_space(&visit)?;
        }
        Ok(full)
    }
    async fn probe(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        resident: bool,
    ) -> Result<Probe, RuntimeError> {
        let now = self.recovery_now();
        let (work, deadline, consumed, batch) = if resident {
            let state = self.state()?;
            let Some(s) = state.sessions.get(sid) else {
                return Ok(Probe::Quiet(None));
            };
            let c = &s.acquired.envelope.checkpoint;
            (
                s.phase == Phase::Recovering
                    || s.pending_effects != 0
                    || s.pending_schedule
                    || obligations(c, now),
                c.deadlines.iter().map(|d| d.at).min(),
                c.consumed.clone(),
                None,
            )
        } else {
            match self.bounded(self.sessions.load_for_recovery(sid)).await {
                Ok(Some(RecoveryRead {
                    envelope,
                    control_mode: control,
                })) => {
                    let needs_control = match control {
                        Some(ControlMode::Blocked { isolation }) => {
                            Some(isolation.closure.is_none())
                        }
                        Some(ControlMode::Quarantined { isolation }) => {
                            Some(isolation.completion.is_none())
                        }
                        Some(ControlMode::Recovering { .. }) => Some(false), // explicit admin continuation
                        None if envelope.recovery.quarantined => return Ok(Probe::LegacyControl),
                        _ => None,
                    };
                    if let Some(unfinished) = needs_control {
                        // A successor still needs to seal the new owner before an admin
                        // can resume; a completed closure on this owner stays parked.
                        return Ok(if unfinished || envelope.owner != claim.owner {
                            Probe::Work
                        } else {
                            Probe::Quiet(None)
                        });
                    }
                    let c = &envelope.checkpoint;
                    if c.outbox.as_ref().map_or(c.commit_seq != CommitSeq(0), |b| {
                        b.source_commit != c.commit_seq
                    }) {
                        return Err(err("store_invalid"));
                    }
                    // A consumed-only commit can still owe delivery cleanup after a crash.
                    let batch = c
                        .outbox
                        .as_ref()
                        .filter(|b| !b.effects.is_empty() || c.consumed.is_some())
                        .map(|b| SettledHead {
                            source_commit: b.source_commit,
                            commit_id: b.commit_id.clone(),
                            content_digest: b.content_digest.clone(),
                        });
                    (
                        obligations(c, now),
                        c.deadlines.iter().map(|d| d.at).min(),
                        c.consumed.clone(),
                        batch,
                    )
                }
                Ok(None) => (false, None, None, None), // the first Start may already exist
                Err(e) => return Err(e),
            }
        };
        if work {
            return Ok(Probe::Work);
        }
        let checked_schedule = batch.is_some();
        if checked_schedule && batch != self.bounded(self.scheduling.settled_head(sid)).await? {
            return Ok(Probe::Work);
        }
        if self
            .bounded(self.inbox.has_unconsumed(sid, consumed.as_ref()))
            .await?
        {
            return Ok(Probe::Work);
        }
        // Also certify staged directory revisions for quiet names that will not
        // reach observe. One schedule read at most, and no extra read on first input.
        if !checked_schedule {
            self.bounded(self.scheduling.settled_head(sid)).await?;
        }
        Ok(Probe::Quiet(deadline))
    }
    pub(super) async fn reconcile_sid(
        &self,
        visit: &Visit<'_>,
        permit: &ScanVisit,
    ) -> Result<bool, RuntimeError> {
        let sid = &visit.sid;
        let claim = &visit.claim;
        let resident = {
            let mut state = visit.state()?;
            if !self.ready_locked(&state) || state.shards.get(&claim.shard) != Some(claim)
                || state.cooling(sid, claim)
            {
                return Ok(false);
            }
            if let Some(retry) = state.retries.remove(sid) {
                tracing::debug!(reason=?retry.reason, wait_ms=retry.since.elapsed().as_millis() as u64,
                    "Worker Session retry started");
            }
            state.recovery_timers.remove(sid);
            state.sessions.contains_key(sid)
        };
        let probe = match self.probe(sid, claim, resident).await {
            Ok(result) => result,
            Err(error) => {
                tracing::warn!(sid=%sid.0, code=%error.code, "recovery prefilter deferred");
                if matches!(error.code.as_str(), "store_invalid" | "store_format") {
                    self.retry_later(visit, RetryReason::Diagnostic, self.config.check_interval.max(Duration::from_secs(30)))?;
                    return Err(error);
                }
                self.retry_later(visit, RetryReason::Store, self.config.check_interval)?;
                return Ok(false);
            }
        };
        {
            let mut state = visit.state()?;
            if !self.ready_locked(&state)
                || state.shards.get(&claim.shard) != Some(claim)
                || state.acquisitions.contains_key(sid)
                || state.sessions.contains_key(sid) != resident
                || state.cooling(sid, claim)
            {
                return Ok(false);
            }
            if let Probe::Quiet(deadline) = probe {
                // Resident deadlines already belong to the processor's event timer.
                // Overflow remains on the revision-qualified durable directory.
                if !resident
                    && let Some(at) = deadline
                    && state.recovery_timers.len() < self.config.max_active_sessions
                {
                    state
                        .recovery_timers
                        .insert(sid.clone(), (claim.clone(), at));
                    self.timer_changed.notify_one();
                }
                return Ok(false);
            }
            if resident {
                drop(state);
                self.signal_sid(claim.shard, sid.clone())?;
                return Ok(false);
            }
            if state.sessions.len() + state.acquisitions.len() >= self.config.max_active_sessions {
                return Ok(matches!(probe, Probe::Work));
            }
        }
        self.activate(visit, permit, matches!(probe, Probe::Work)).await
    }
}

fn obligations(c: &Checkpoint, now: TimestampMillis) -> bool {
    c.deadlines.iter().any(|d| d.at <= now)
        || c.tasks
            .iter()
            .any(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        || (c.pending_cancel_did.is_none()
            && !c.tasks.iter().any(|t| t.phase == TaskPhase::Running)
            && c.tasks.iter().any(|t| t.phase == TaskPhase::Queued))
}

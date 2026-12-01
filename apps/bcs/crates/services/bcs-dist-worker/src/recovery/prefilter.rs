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
    pub(super) fn probe_eligible(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
    ) -> Result<bool, RuntimeError> {
        let state = self.state()?;
        Ok(sid.shard() == Ok(claim.shard)
            && self.ready_locked(&state)
            && state.shards.get(&claim.shard) == Some(claim)
            && !state.acquisitions.contains_key(sid)
            && !state
                .retries
                .get(sid)
                .is_some_and(|(c, at)| c == claim && *at > Instant::now()))
    }
    /// The processor may evict a clean waiter ONLY on `true`. Do not use a
    /// queue entry, lack of quota or an unknown read as eviction evidence.
    pub(crate) async fn acquire_woken(
        &self,
        shard: ShardId,
        sid: &Sid,
    ) -> Result<bool, RuntimeError> {
        let claim = {
            let state = self.state()?;
            if state.sessions.contains_key(sid) {
                return Ok(false);
            }
            state.shards.get(&shard).cloned()
        };
        let Some(claim) = claim else { return Ok(false) };
        if !self.probe_eligible(sid, &claim)? {
            return Ok(false);
        }
        // A coordination sweep holds the guard across many bounded RPCs. Never
        // queue the processor's hot turns behind it. Duplicate stream hints
        // must not postpone an existing retry, including diagnostic backoff.
        let Ok(_guard) = self.tick_guard.try_lock() else {
            let mut state = self.state()?;
            if self.ready_locked(&state)
                && state.shards.get(&shard) == Some(&claim)
                && !state.sessions.contains_key(sid)
                && !state.acquisitions.contains_key(sid)
                && state.retries.len() < self.config.max_active_sessions
            {
                state
                    .retries
                    .entry(sid.clone())
                    .or_insert_with(|| (claim, Instant::now() + self.config.check_interval));
            }
            return Ok(false);
        };
        let Some(permit) = self.begin_session_scan()? else {
            self.retry_later(sid, &claim, self.config.check_interval)?;
            return Ok(false);
        };
        match self.reconcile_sid(sid, &claim, &permit).await {
            // Individual store failures already have a bounded retry or an exact
            // in-flight acquisition. They must not fail the scheduler's turn.
            Err(e)
                if matches!(
                    e.code.as_str(),
                    "session_acquire_unknown"
                        | "store_outcome_unknown"
                        | "store_not_applied"
                        | "store_invalid"
                        | "store_format"
                        | "pending_session_spec_missing"
                ) =>
            {
                tracing::warn!(sid=%sid.0, code=%e.code, "cold wake deferred");
                Ok(false)
            }
            result => result,
        }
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
    /// Caller holds the tick guard and one shared session/IO grant for the
    /// entire visit (prefilter and any subsequent acquisition).
    pub(super) async fn reconcile_sid(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        permit: &ScanVisit,
    ) -> Result<bool, RuntimeError> {
        if !self.probe_eligible(sid, claim)? {
            return Ok(false);
        }
        let resident = {
            let mut state = self.state()?;
            state.retries.remove(sid);
            state.recovery_timers.remove(sid);
            state.sessions.contains_key(sid)
        };
        let probe = match self.probe(sid, claim, resident).await {
            Ok(result) => result,
            Err(error) => {
                tracing::warn!(sid=%sid.0, code=%error.code, "recovery prefilter deferred");
                if matches!(error.code.as_str(), "store_invalid" | "store_format") {
                    self.retry_later(
                        sid,
                        claim,
                        self.config.check_interval.max(Duration::from_secs(30)),
                    )?;
                    return Err(error); // report corruption, without sealing or allocating a Slot
                }
                self.retry_later(sid, claim, self.config.check_interval)?;
                return Ok(false);
            }
        };
        {
            let mut state = self.state()?;
            if !self.ready_locked(&state)
                || state.shards.get(&claim.shard) != Some(claim)
                || state.acquisitions.contains_key(sid)
                || state.sessions.contains_key(sid) != resident
            {
                return Ok(false);
            }
            if let Probe::Quiet(deadline) = probe {
                state.publication_retries.remove(sid);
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
                state.publication_retries.remove(sid);
                drop(state);
                self.signal_sid(claim.shard, sid.clone())?;
                return Ok(false);
            }
            if state.sessions.len() + state.acquisitions.len() >= self.config.max_active_sessions {
                return Ok(matches!(probe, Probe::Work));
            }
        }
        self.acquire_session(sid, claim, permit).await?;
        Ok(false)
    }
}

fn obligations(c: &Checkpoint, now: TimestampMillis) -> bool {
    !c.feed_publications.is_empty()
        || c.deadlines.iter().any(|d| d.at <= now)
        || c.tasks
            .iter()
            .any(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        || (c.pending_cancel_did.is_none()
            && !c.tasks.iter().any(|t| t.phase == TaskPhase::Running)
            && c.tasks.iter().any(|t| t.phase == TaskPhase::Queued))
}

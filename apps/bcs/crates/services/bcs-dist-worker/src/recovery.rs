use crate::runtime::*;
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::{common::*, inbox::*, ownership::*, session::*},
    types::dist_runtime::*,
};
use std::{num::NonZeroU32, time::Duration};
use tokio::time::{Instant, timeout};
mod prefilter;
#[cfg(test)]
mod tests;
mod timers;

enum RecoveryVisit {
    Visited,
    Deferred,
}

impl WorkerRuntime {
    pub(crate) async fn recover_owned(&self, budget: &mut usize) -> Result<(), RuntimeError> {
        let started = Instant::now();
        self.prune_cold_timers()?;
        let start_cursor = self.state()?.recovery_cursor;
        let initial_budget = *budget;
        let mut deferred = false;
        let mut visited = std::collections::BTreeSet::new();
        let mut failure = None;
        for _ in 0..self.config.max_shards_per_tick {
            if *budget == 0 {
                break;
            }
            let claim = {
                let mut state = self.state()?;
                let priority = if state.recovery_turn && !state.recovery_priority.is_empty() {
                    state.recovery_turn = false;
                    state
                        .recovery_priority
                        .pop_front()
                        .and_then(|s| state.shards.get(&s).cloned())
                } else {
                    state.recovery_turn = true;
                    None
                };
                if let Some(claim) = priority {
                    Some((claim, false))
                } else {
                    let after = state.recovery_cursor;
                    state
                        .shards
                        .iter()
                        .filter(|(s, _)| after.is_none_or(|a| **s > a))
                        .chain(
                            state
                                .shards
                                .iter()
                                .filter(|(s, _)| after.is_some_and(|a| **s <= a)),
                        )
                        .find(|(s, _)| !visited.contains(*s))
                        .map(|(_, claim)| (claim.clone(), true))
                }
            };
            let Some((claim, normal)) = claim else {
                break;
            };
            if !visited.insert(claim.shard) {
                continue;
            }
            match self.recover_page(&claim, budget).await {
                // Keep both cursors so the next round starts with the first
                // shard that could not read a page.
                Ok(RecoveryVisit::Deferred) => {
                    deferred = true;
                    break;
                }
                Ok(RecoveryVisit::Visited) => {}
                Err(error) => {
                    failure.get_or_insert(error);
                }
            }
            if normal {
                self.state()?.recovery_cursor = Some(claim.shard);
            }
        }
        {
            let state = self.state()?;
            tracing::debug!(node=%self.instance.node, elapsed_ms=started.elapsed().as_millis() as u64,
                ?start_cursor, end_cursor=?state.recovery_cursor, selected_shards=visited.len(),
                deferred, acquire_used=initial_budget - *budget, owned_shards=state.shards.len(),
                active_sessions=state.sessions.len(), acquisitions=state.acquisitions.len(),
                ready=self.ready_locked(&state), "Worker recovery scan summary");
        }
        failure.map_or(Ok(()), Err)
    }

    async fn recover_page(
        &self,
        claim: &ShardClaim,
        budget: &mut usize,
    ) -> Result<RecoveryVisit, RuntimeError> {
        if self.state()?.draining || *budget == 0 {
            return Ok(RecoveryVisit::Visited);
        }
        let need_page = self
            .state()?
            .scans
            .get(&claim.shard)
            .is_none_or(|s| s.queue.is_empty());
        if need_page {
            if self
                .state()?
                .scans
                .get(&claim.shard)
                .and_then(|s| s.restart_at)
                .is_some_and(|at| at > Instant::now())
            {
                return Ok(RecoveryVisit::Visited);
            }
            let after = self
                .state()?
                .scans
                .get(&claim.shard)
                .and_then(|s| s.next.clone());
            let page = timeout(
                self.config.request_timeout,
                self.inbox.enumerate_pending(
                    claim.shard,
                    PageRequest {
                        after,
                        limit: NonZeroU32::new(self.config.page_size)
                            .ok_or_else(|| err("page_size"))?,
                    },
                ),
            )
            .await
            .map_err(|_| err("store_outcome_unknown"))?;
            let page = match page {
                Err(StoreError::NotApplied { code }) if code == PENDING_SCAN_DEFERRED => {
                    return Ok(RecoveryVisit::Deferred);
                }
                result => result.map_err(store_error)?,
            };
            self.state()?.scans.insert(
                claim.shard,
                Scan {
                    queue: page.items.into(),
                    restart_at: (page.next.is_none() && self.inbox.supports_sid_wakes())
                        .then(|| Instant::now() + self.config.check_interval),
                    next: page.next,
                },
            );
        }
        let mut failure = None;
        // Names, not Slots, are the unit of scan progress. A full worker still
        // visits later names (including already resident waiters missing a Final).
        for _ in 0..self.config.page_size {
            if *budget == 0 {
                break;
            }
            let sid = {
                let state = self.state()?;
                if !self.ready_locked(&state) || state.shards.get(&claim.shard) != Some(claim) {
                    break;
                }
                state
                    .scans
                    .get(&claim.shard)
                    .and_then(|s| s.queue.front().cloned())
            };
            let Some(sid) = sid else { break };
            if !self.probe_eligible(&sid, claim)? {
                self.state()?
                    .scans
                    .get_mut(&claim.shard)
                    .and_then(|s| s.queue.pop_front());
                continue;
            }
            let Some(permit) = self.begin_session_scan()? else {
                return Ok(RecoveryVisit::Deferred);
            };
            *budget -= 1;
            self.state()?
                .scans
                .get_mut(&claim.shard)
                .and_then(|s| s.queue.pop_front());
            match self.reconcile_sid(&sid, claim, &permit).await {
                Ok(true) => self.signal_sid(claim.shard, sid.clone())?,
                Ok(false) => {}
                Err(error) => {
                    tracing::warn!(sid=%sid.0, shard=claim.shard.0, code=%error.code, "Worker session recovery will retry");
                    failure.get_or_insert(error);
                }
            }
        }
        failure.map_or(Ok(RecoveryVisit::Visited), Err)
    }
    fn retry_later(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        delay: Duration,
    ) -> Result<(), RuntimeError> {
        let mut state = self.state()?;
        // Only a scheduling hint. Overflow entries remain discoverable in the
        // persistent pending index; never evict uncertain in-flight operations.
        if state.retries.contains_key(sid) || state.retries.len() < self.config.max_active_sessions
        {
            state
                .retries
                .insert(sid.clone(), (claim.clone(), Instant::now() + delay));
        }
        Ok(())
    }
    /// In-place succession after an out-of-band fenced writer replaced the
    /// session's sealed envelope (plan T7 slice 2: the strict rounds terminal
    /// CAS): reinstall the durable successor acquisition under the SAME
    /// ownership — fresh envelope, Recovering phase, pending effects from
    /// the persisted batch — exactly as a successor processor generation
    /// would have acquired it.
    pub(crate) fn refresh_local_reacquire(
        &self,
        owner: &SessionOwnership,
        acquired: AcquiredSession,
    ) -> Result<(), RuntimeError> {
        let mut state = self.state()?;
        let Some(session) = state.sessions.get_mut(&owner.sid) else {
            return Err(err("session_not_active"));
        };
        if session.acquired.ownership != *owner
            || acquired.ownership != *owner
            || acquired.envelope.owner != owner.owner
        {
            return Err(err("session_owner_changed"));
        }
        let pending = acquired
            .envelope
            .checkpoint
            .outbox
            .as_ref()
            .map_or(0, |batch| batch.effects.len() as u64);
        session.acquired = acquired;
        session.phase = Phase::Recovering;
        session.pending_effects = pending;
        session.pending_schedule = false;
        Ok(())
    }

    /// Release only quiescent local state. This never removes persistent pending
    /// work or changes ownership; a later scan can recover it again if required.
    ///
    /// The publication follower lane (plan T7 slice 2): a released session
    /// whose durable register still holds undelivered feed obligations
    /// keeps a deferred reacquire — the register is pending work, and the
    /// bounded publisher's retry cadence must survive the release.
    pub async fn release_session(&self, owner: &SessionOwnership) -> Result<(), RuntimeError> {
        let publications_pending = {
            let mut state = self.state()?;
            let s = state
                .sessions
                .get_mut(&owner.sid)
                .ok_or_else(|| err("session_not_active"))?;
            if s.acquired.ownership != *owner
                || !matches!(s.phase, Phase::Idle | Phase::Releasing)
                || s.pending_schedule
                || s.pending_effects != 0
            {
                return Err(err("session_not_quiescent"));
            }
            s.phase = Phase::Releasing;
            s.drain_retry_at = Instant::now() + self.config.check_interval;
            !s.acquired
                .envelope
                .checkpoint
                .feed_publications
                .is_empty()
        };
        let feed = self
            .feeds
            .lock()
            .map_err(|_| err("worker_feed_poisoned"))?
            .get(&owner.shard)
            .cloned();
        if let Some(feed) = feed {
            self.bounded(async {
                feed.lock()
                    .await
                    .as_mut()
                    .ok_or_else(reader_rebuilding)?
                    .unwatch(&owner.sid)
                    .await
            })
            .await?;
        }
        // Cleanup follows transfer/unwatch I/O; its own retry interval starts
        // here, not at the earlier batch-selection or transfer timestamp.
        if let Some(session) = self.state()?.sessions.get_mut(&owner.sid) {
            session.drain_retry_at = Instant::now() + self.config.check_interval;
        }
        self.bounded(self.sessions.release_local(owner)).await?;
        let mut state = self.state()?;
        if state
            .sessions
            .get(&owner.sid)
            .is_some_and(|s| s.acquired.ownership == *owner && s.phase == Phase::Releasing)
        {
            state.sessions.remove(&owner.sid);
            if publications_pending
                && !state.draining
                && let Some(claim) = state
                    .shards
                    .get(&owner.shard)
                    .filter(|claim| claim.owner == owner.owner)
                    .cloned()
                && (state.publication_retries.contains_key(&owner.sid)
                    || state.publication_retries.len() < self.config.max_active_sessions)
            {
                state.publication_retries.insert(
                    owner.sid.clone(),
                    (claim, Instant::now() + self.config.check_interval),
                );
            }
            state.made_progress();
        }
        drop(state);
        self.close_unused_feeds()?;
        Ok(())
    }

    async fn acquire_session(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        _permit: &crate::scan_resources::ScanVisit,
    ) -> Result<(), RuntimeError> {
        if !self.state()?.acquisitions.contains_key(sid) {
            // Nothing that can change ownership has been issued yet. Missing
            // spec or initializer failure must not become an in-flight write.
            let prepare = async {
                let spec = self
                    .bounded(self.sessions.get_spec(sid))
                    .await?
                    .ok_or_else(|| err("pending_session_spec_missing"))?;
                (self.initialize)(&spec)
            }
            .await;
            let initial = match prepare {
                Ok(initial) => initial,
                Err(error) => {
                    self.retry_later(sid, claim, self.config.check_interval)?;
                    return Err(error);
                }
            };
            let mut state = self.state()?;
            if !self.ready_locked(&state)
                || state.shards.get(&claim.shard) != Some(claim)
                || state.sessions.contains_key(sid)
                || state.acquisitions.contains_key(sid)
                || state.sessions.len() + state.acquisitions.len()
                    >= self.config.max_active_sessions
            {
                return Ok(());
            }
            state.retries.remove(sid);
            state.acquisitions.insert(
                sid.clone(),
                Acquisition {
                    claim: claim.clone(),
                    stage: AcquisitionStage::Acquire {
                        initial: Box::new(initial),
                        uncertain: false,
                    },
                    retry_at: Instant::now(),
                },
            );
        }
        let pending = self
            .state()?
            .acquisitions
            .get(sid)
            .cloned()
            .ok_or_else(|| err("acquisition_missing"))?;
        match pending.stage {
            AcquisitionStage::Acquire { initial, uncertain } => {
                // Set uncertainty BEFORE issuing: cancellation can occur at any
                // await. Retries reuse the exact initial state and original claim.
                if let Some(pending) = self.state()?.acquisitions.get_mut(sid) {
                    pending.stage = AcquisitionStage::Acquire {
                        initial: initial.clone(),
                        uncertain: true,
                    };
                    pending.retry_at = Instant::now() + self.config.check_interval;
                }
                match timeout(
                    self.config.request_timeout,
                    self.sessions.acquire(sid, &pending.claim, *initial),
                )
                .await
                {
                    Ok(Ok(AcquireOutcome::Acquired(acquired))) => {
                        let mut state = self.state()?;
                        state
                            .acquisitions
                            .get_mut(sid)
                            .ok_or_else(|| err("acquisition_missing"))?
                            .stage = AcquisitionStage::Observe(Box::new(acquired));
                        state.made_progress();
                    }
                    Ok(Ok(AcquireOutcome::Deferred { check_after })) if !uncertain => {
                        self.state()?.acquisitions.remove(sid);
                        self.retry_later(
                            sid,
                            &pending.claim,
                            check_after.min(self.config.check_interval),
                        )?;
                        return Ok(());
                    }
                    Ok(Ok(AcquireOutcome::Fenced)) => {
                        // Fenced is durable evidence that this exact claim may
                        // no longer acquire; its late write cannot regain rights.
                        let mut state = self.state()?;
                        state.acquisitions.remove(sid);
                        state.publication_retries.remove(sid);
                        state.made_progress();
                        return Ok(());
                    }
                    Ok(Ok(AcquireOutcome::Deferred { .. })) => {
                        return Err(err("session_acquire_unknown"));
                    }
                    Ok(Err(StoreError::OutcomeUnknown { .. })) | Err(_) => {
                        return Err(err("session_acquire_unknown"));
                    }
                    Ok(Err(
                        error @ (StoreError::Invalid { .. } | StoreError::UnsupportedFormat { .. }),
                    )) => {
                        let code = store_error(error).code;
                        if let Some(acquisition) = self.state()?.acquisitions.get_mut(sid) {
                            acquisition.stage = AcquisitionStage::Diagnostic { code: code.clone() };
                        }
                        return Err(err(&code));
                    }
                    Ok(Err(error)) => {
                        if !uncertain {
                            self.state()?.acquisitions.remove(sid);
                            self.retry_later(sid, &pending.claim, self.config.check_interval)?;
                        }
                        return Err(store_error(error));
                    }
                }
            }
            AcquisitionStage::Diagnostic { code } => {
                return self.defer_bad_acquisition(sid, &pending.claim, &code).await;
            }
            AcquisitionStage::Observe(_) | AcquisitionStage::Release(_) => {}
        }
        let stage = self.state()?.acquisitions.get(sid).map(|a| a.stage.clone());
        if let Some(AcquisitionStage::Observe(acquired)) = stage {
            match self
                .bounded(self.scheduling.observe(&acquired.ownership))
                .await
            {
                Ok(ScheduleObservation::Observed(_)) => {
                    let pending = acquired
                        .envelope
                        .checkpoint
                        .outbox
                        .as_ref()
                        .map_or(0, |b| b.effects.len() as u64);
                    let mut state = self.state()?;
                    state.sessions.insert(
                        sid.clone(),
                        Session {
                            acquired: *acquired,
                            phase: Phase::Recovering,
                            pending_effects: pending,
                            pending_schedule: false,
                            drain_retry_at: Instant::now(),
                        },
                    );
                    state.acquisitions.remove(sid);
                    state.publication_retries.remove(sid);
                    state.made_progress();
                    return Ok(());
                }
                Ok(ScheduleObservation::Fenced) => {
                    let mut state = self.state()?;
                    state
                        .acquisitions
                        .get_mut(sid)
                        .ok_or_else(|| err("acquisition_missing"))?
                        .stage = AcquisitionStage::Release(acquired.ownership);
                    state.made_progress();
                }
                Err(error) => return Err(error),
            }
        }
        let release = self
            .state()?
            .acquisitions
            .get(sid)
            .and_then(|a| match &a.stage {
                AcquisitionStage::Release(owner) => Some(owner.clone()),
                _ => None,
            });
        if let Some(owner) = release {
            self.bounded(self.sessions.release_local(&owner)).await?;
            let mut state = self.state()?;
            state.acquisitions.remove(sid);
            state.publication_retries.remove(sid);
            state.made_progress();
        }
        Ok(())
    }
    pub(crate) async fn resolve_acquisitions(&self) -> Result<(), RuntimeError> {
        let mut budget = self.config.max_acquires_per_tick;
        self.resolve_acquisition_budget(&mut budget).await
    }
    pub(crate) async fn resolve_acquisition_budget(
        &self,
        budget: &mut usize,
    ) -> Result<(), RuntimeError> {
        let pending = {
            let state = self.state()?;
            let after = state.acquisition_cursor.as_ref();
            let mut due = state
                .acquisitions
                .iter()
                .filter(|(_, a)| a.retry_at <= Instant::now())
                .map(|(sid, a)| (sid.clone(), a.claim.clone()))
                .collect::<std::collections::BTreeMap<_, _>>();
            if self.ready_locked(&state) {
                let now = self.recovery_now();
                due.extend(
                    state
                        .recovery_timers
                        .iter()
                        .filter(|(_, (claim, at))| {
                            *at <= now && state.shards.get(&claim.shard) == Some(claim)
                        })
                        .map(|(sid, (claim, _))| (sid.clone(), claim.clone())),
                );
                due.extend(
                    state
                        .retries
                        .iter()
                        .filter(|(_, (claim, at))| {
                            *at <= Instant::now() && state.shards.get(&claim.shard) == Some(claim)
                        })
                        .map(|(sid, (claim, _))| (sid.clone(), claim.clone())),
                );
                // Publication work remains eligible even when its Inbox page
                // is empty. Use the same bounded, cursor-fair retry lane.
                let now = Instant::now();
                due.extend(
                    state
                        .publication_retries
                        .iter()
                        .filter(|(sid, (claim, at))| {
                            *at <= now
                                && state.shards.get(&claim.shard) == Some(claim)
                                && !state.acquisitions.contains_key(*sid)
                                && !state.retries.get(*sid).is_some_and(|(retry_claim, retry_at)| {
                                    retry_claim == claim && *retry_at > now
                                })
                        })
                        .map(|(sid, (claim, _))| (sid.clone(), claim.clone())),
                );
            }
            due.iter()
                .filter(|(sid, _)| after.is_none_or(|after| *sid > after))
                .chain(
                    due.iter()
                        .filter(|(sid, _)| after.is_some_and(|after| *sid <= after)),
                )
                .take(*budget)
                .map(|(sid, claim)| (sid.clone(), claim.clone()))
                .collect::<Vec<_>>()
        };
        let mut failure = None;
        for (sid, claim) in pending {
            let Some(permit) = self.begin_session_scan()? else {
                break;
            };
            *budget -= 1;
            self.state()?.acquisition_cursor = Some(sid.clone());
            let in_flight = {
                let mut state = self.state()?;
                if let Some(a) = state.acquisitions.get_mut(&sid) {
                    a.retry_at = Instant::now() + self.config.check_interval;
                    true
                } else {
                    false
                }
            };
            let result = if in_flight {
                // A possibly issued write must resolve under its original claim/identity.
                self.acquire_session(&sid, &claim, &permit).await
            } else {
                match self.reconcile_sid(&sid, &claim, &permit).await {
                    Ok(true) => self.signal_sid(claim.shard, sid.clone()),
                    other => other.map(|_| ()),
                }
            };
            if let Err(error) = result {
                failure.get_or_insert(error);
            }
        }
        failure.map_or(Ok(()), Err)
    }
}

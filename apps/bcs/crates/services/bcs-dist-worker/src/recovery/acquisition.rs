use super::*;
use crate::scan_resources::ScanVisit;

impl Visit<'_> {
    fn entry<'state>(
        &self,
        state: &'state mut State,
    ) -> Result<&'state mut Acquisition, RuntimeError> {
        state
            .acquisitions
            .get_mut(&self.sid)
            .filter(|entry| entry.claim == self.claim)
            .ok_or_else(|| err("acquisition_missing"))
    }
}

impl WorkerRuntime {
    pub(super) async fn activate(
        &self,
        visit: &Visit<'_>,
        permit: &ScanVisit,
        actionable: bool,
    ) -> Result<bool, RuntimeError> {
        let measure = self.measure("session_load", Some(&visit.sid), None, false);
        let loading = Instant::now();
        let initial = self
            .bounded(self.sessions.get_spec(&visit.sid))
            .await
            .and_then(|spec| spec.ok_or_else(|| err("pending_session_spec_missing")))
            .and_then(|spec| {
                let spec_load = loading.elapsed();
                (self.initialize)(&spec).map(|initial| (spec, spec_load, initial))
            });
        if let Some(span) = measure {
            span.finish(initial.as_ref().map(|_| ()).map_err(|e| e.code.as_str()));
        }
        let (spec, spec_load, initial) = match initial {
            Ok(initial) => initial,
            Err(error) => {
                self.retry_later(visit, RetryReason::Store, self.config.check_interval)?;
                return Err(error);
            }
        };
        {
            let mut state = visit.state()?;
            if !visit.can_reserve(&state) {
                return Ok(false);
            }
            if state.sessions.len() + state.acquisitions.len() >= self.config.max_active_sessions {
                return Ok(actionable);
            }
            let started = Instant::now();
            state.acquisitions.insert(
                visit.sid.clone(),
                Acquisition {
                    spec: spec.into(),
                    spec_load,
                    claim: visit.claim.clone(),
                    stage: AcquisitionStage::Acquire {
                        initial: Box::new(initial),
                        uncertain: false,
                    },
                    started,
                    retry_at: started,
                },
            );
        }
        self.advance_acquisition(visit, permit).await?;
        Ok(false)
    }

    pub(crate) async fn diagnose_pending(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
    ) -> Result<(), RuntimeError> {
        let Some(visit) = self.begin_visit(sid, claim, VisitKind::Diagnostic)? else {
            return Ok(());
        };
        let Some(permit) = self.begin_session_scan()? else {
            return Ok(());
        };
        self.advance_acquisition(&visit, &permit).await
    }

    pub(super) async fn advance_acquisition(
        &self,
        visit: &Visit<'_>,
        _permit: &ScanVisit,
    ) -> Result<(), RuntimeError> {
        let sid = &visit.sid;
        let claim = &visit.claim;
        let acquire = {
            let mut state = visit.state()?;
            let ready = self.ready_locked(&state) && state.shards.get(&claim.shard) == Some(claim);
            let entry = visit.entry(&mut state)?;
            entry.retry_at = Instant::now() + self.config.check_interval;
            let deadline = entry.spec.expires_at_ms;
            if deadline.0 != 0 && deadline <= self.recovery_now() {
                entry.stage = AcquisitionStage::Release(SessionOwnership {
                    sid: sid.clone(),
                    shard: claim.shard,
                    owner: claim.owner.clone(),
                });
            }
            if let AcquisitionStage::Acquire { initial, uncertain } = &mut entry.stage {
                if !*uncertain && !ready {
                    state.acquisitions.remove(sid);
                    return Ok(());
                }
                let was_unknown = *uncertain;
                *uncertain = true;
                Some((initial.clone(), was_unknown))
            } else {
                None
            }
        };
        if let Some((initial, was_unknown)) = acquire {
            let outcome = timeout(
                self.config.request_timeout,
                self.sessions.acquire(sid, claim, *initial),
            )
            .await;
            let mut state = visit.state()?;
            let closing = state.draining || state.shards.get(&claim.shard) != Some(claim);
            let entry = visit.entry(&mut state)?;
            if !matches!(entry.stage, AcquisitionStage::Acquire { .. }) {
                return Err(err("acquisition_stage_changed"));
            }
            match outcome {
                Ok(Ok(AcquireOutcome::Acquired(acquired))) => {
                    if acquired.ownership.sid != *sid
                        || acquired.ownership.shard != claim.shard
                        || acquired.ownership.owner != claim.owner
                    {
                        return Err(err("session_acquire_unknown"));
                    }
                    entry.stage = if closing {
                        AcquisitionStage::Release(acquired.ownership)
                    } else {
                        AcquisitionStage::Observe(Box::new(acquired))
                    };
                    state.made_progress();
                }
                Ok(Ok(AcquireOutcome::Deferred { check_after })) if !was_unknown => {
                    state.acquisitions.remove(sid);
                    drop(state);
                    return self.retry_later(
                        visit,
                        RetryReason::Handoff,
                        check_after.min(self.config.check_interval),
                    );
                }
                Ok(Ok(AcquireOutcome::Fenced)) => {
                    state.acquisitions.remove(sid);
                    state.made_progress();
                    return Ok(());
                }
                Ok(Ok(AcquireOutcome::Deferred { .. }))
                | Ok(Err(StoreError::OutcomeUnknown { .. }))
                | Err(_) => {
                    return Err(err("session_acquire_unknown"));
                }
                Ok(Err(
                    error @ (StoreError::Invalid { .. } | StoreError::UnsupportedFormat { .. }),
                )) if !was_unknown => {
                    let code = store_error(error).code;
                    entry.stage = AcquisitionStage::Diagnostic { code: code.clone() };
                    entry.retry_at = Instant::now();
                    return Err(err(&code));
                }
                Ok(Err(error)) => {
                    if !was_unknown {
                        state.acquisitions.remove(sid);
                        drop(state);
                        self.retry_later(visit, RetryReason::Store, self.config.check_interval)?;
                    }
                    return Err(store_error(error));
                }
            }
        }
        self.finish_acquisition(visit).await
    }

    async fn finish_acquisition(&self, visit: &Visit<'_>) -> Result<(), RuntimeError> {
        let sid = &visit.sid;
        let claim = &visit.claim;
        let (owner, observe, diagnostic) = {
            let mut state = visit.state()?;
            let lost = state.shards.get(&claim.shard) != Some(claim);
            let entry = visit.entry(&mut state)?;
            match &entry.stage {
                AcquisitionStage::Observe(acquired) => {
                    let owner = acquired.ownership.clone();
                    if lost {
                        entry.stage = AcquisitionStage::Release(owner.clone());
                    } else if !state.draining && !self.ready_locked(&state) {
                        return Ok(());
                    }
                    (owner, !lost, None)
                }
                AcquisitionStage::Release(owner) => (owner.clone(), false, None),
                AcquisitionStage::Diagnostic { code } => (
                    SessionOwnership {
                        sid: sid.clone(),
                        shard: claim.shard,
                        owner: claim.owner.clone(),
                    },
                    false,
                    Some(code.clone()),
                ),
                AcquisitionStage::Acquire { .. } => return Err(err("acquisition_stage_changed")),
            }
        };
        if observe {
            let outcome = self.bounded(self.scheduling.observe(&owner)).await?;
            let mut state = visit.state()?;
            if !matches!(visit.entry(&mut state)?.stage, AcquisitionStage::Observe(_)) {
                return Err(err("acquisition_stage_changed"));
            }
            if matches!(outcome, ScheduleObservation::Observed(_))
                && !state.draining
                && state.shards.get(&claim.shard) == Some(claim)
            {
                if !self.ready_locked(&state) {
                    return Ok(());
                }
                let Some(Acquisition {
                    spec,
                    spec_load,
                    stage: AcquisitionStage::Observe(acquired),
                    started,
                    ..
                }) = state.acquisitions.remove(sid)
                else {
                    return Err(err("acquisition_missing"));
                };
                let pending_effects = acquired
                    .envelope
                    .checkpoint
                    .outbox
                    .as_ref()
                    .map_or(0, |batch| batch.effects.len() as u64);
                let discovered = self.activity.get().map(|_| acquired.envelope.checkpoint.tasks.iter()
                    .filter(|t| t.phase != TaskPhase::Done)
                    .map(|t| t.tid.clone()).collect::<Vec<_>>());
                state.sessions.insert(
                    sid.clone(),
                    Session {
                        spec,
                        spec_load,
                        acquired: *acquired,
                        phase: Phase::Recovering,
                        pending_effects,
                        pending_schedule: false,
                        drain_retry_at: Instant::now(),
                    },
                );
                state.made_progress();
                drop(state);
                for tid in discovered.into_iter().flatten() {
                    self.signal(crate::activity::Activity::Recovery { sid, tid: &tid, stage: "discovered" });
                }
                self.processor_notify.notify_one();
                tracing::debug!(
                    acquire_ms = started.elapsed().as_millis() as u64,
                    "Worker Session installed"
                );
                return Ok(());
            }
            visit.entry(&mut state)?.stage = AcquisitionStage::Release(owner.clone());
            state.made_progress();
        }
        self.bounded(self.sessions.release_local(&owner)).await?;
        let mut state = visit.state()?;
        if !matches!(
            visit.entry(&mut state)?.stage,
            AcquisitionStage::Release(_) | AcquisitionStage::Diagnostic { .. }
        ) {
            return Err(err("acquisition_stage_changed"));
        }
        state.acquisitions.remove(sid);
        state.made_progress();
        drop(state);
        if let Some(code) = diagnostic {
            tracing::warn!(
                code,
                "Worker deferred unreadable Session acquisition; durable state is unchanged"
            );
            self.retry_later(
                visit,
                RetryReason::Diagnostic,
                self.config.check_interval.max(Duration::from_secs(30)),
            )?;
            return Err(err(&code));
        }
        Ok(())
    }
}

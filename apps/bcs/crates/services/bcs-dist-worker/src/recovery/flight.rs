use super::*;
use std::{
    collections::{BTreeMap, VecDeque},
    sync::{Arc, MutexGuard},
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum RetryReason {
    Budget,
    Store,
    Handoff,
    Diagnostic,
    Local,
}

pub(crate) struct Retry {
    pub claim: ShardClaim,
    pub due: Instant,
    pub reason: RetryReason,
    pub since: Instant,
}

impl Retry {
    pub(crate) fn new(claim: ShardClaim, delay: Duration, reason: RetryReason) -> Self {
        let since = Instant::now();
        Self {
            claim,
            due: since + delay,
            reason,
            since,
        }
    }
}

pub(super) struct Hint {
    pub sid: Sid,
    pub claim: ShardClaim,
    pub received: Instant,
}

struct Flight {
    token: Arc<()>,
    recheck: bool,
}

#[derive(Default)]
pub(crate) struct ColdState {
    active: BTreeMap<Sid, Flight>,
    pub(super) queue: VecDeque<Hint>,
    pub(super) pressure: VecDeque<Hint>,
}

impl ColdState {
    pub(crate) fn queued(&self) -> usize {
        self.queue.len() + self.pressure.len()
    }

    pub(crate) fn in_progress(&self) -> usize {
        self.active.len()
    }

    pub(super) fn merge(&mut self, sid: &Sid) -> bool {
        if let Some(flight) = self.active.get_mut(sid) {
            flight.recheck = true;
            return true;
        }
        false
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum VisitKind {
    Scan,
    Wake,
    Retry,
    Diagnostic,
}

pub(super) struct Visit<'runtime> {
    runtime: &'runtime WorkerRuntime,
    pub sid: Sid,
    pub claim: ShardClaim,
    token: Arc<()>,
}

impl Visit<'_> {
    fn matches(&self, state: &State) -> bool {
        state
            .cold
            .active
            .get(&self.sid)
            .is_some_and(|flight| Arc::ptr_eq(&self.token, &flight.token))
    }

    pub(super) fn state(&self) -> Result<MutexGuard<'_, State>, RuntimeError> {
        let state = self.runtime.state()?;
        if state.stopped || !self.matches(&state) {
            return Err(err("session_visit_expired"));
        }
        Ok(state)
    }

    pub(super) fn can_reserve(&self, state: &State) -> bool {
        self.runtime.ready_locked(state)
            && state.shards.get(&self.claim.shard) == Some(&self.claim)
            && !state.sessions.contains_key(&self.sid)
            && !state.acquisitions.contains_key(&self.sid)
            && !state.cooling(&self.sid, &self.claim)
    }
}

impl Drop for Visit<'_> {
    fn drop(&mut self) {
        let Ok(mut state) = self.runtime.state() else {
            return;
        };
        if !self.matches(&state) {
            return;
        }
        let recheck = state
            .cold
            .active
            .remove(&self.sid)
            .is_some_and(|flight| flight.recheck)
            && self.runtime.ready_locked(&state)
            && !state.acquisitions.contains_key(&self.sid)
            && !state.cooling(&self.sid, &self.claim);
        if state.cold.active.is_empty() && state.draining {
            self.runtime.visits_finished.notify_waiters();
        }
        drop(state);
        if recheck && let Err(error) = self.runtime.signal_sid(self.claim.shard, self.sid.clone()) {
            tracing::warn!(code=%error.code, "Worker wake recheck deferred to discovery");
        }
    }
}

impl State {
    pub(crate) fn outstanding_visits(&self) -> usize {
        self.acquisitions.len()
            + self
                .cold
                .active
                .keys()
                .filter(|sid| !self.acquisitions.contains_key(*sid))
                .count()
    }

    pub(super) fn cooling(&self, sid: &Sid, claim: &ShardClaim) -> bool {
        self.retries
            .get(sid)
            .is_some_and(|retry| retry.claim == *claim && retry.due > Instant::now())
    }
}

impl WorkerRuntime {
    pub(super) fn begin_visit(
        &self,
        sid: &Sid,
        claim: &ShardClaim,
        kind: VisitKind,
    ) -> Result<Option<Visit<'_>>, RuntimeError> {
        let mut state = self.state()?;
        if state.stopped || state.quiescing || sid.shard() != Ok(claim.shard) {
            return Ok(None);
        }
        let ready = self.ready_locked(&state);
        if kind == VisitKind::Retry {
            if !(ready || state.draining) {
                return Ok(None);
            }
        } else if !ready || state.shards.get(&claim.shard) != Some(claim) {
            return Ok(None);
        }
        if let Some(flight) = state.cold.active.get_mut(sid) {
            flight.recheck |= kind == VisitKind::Wake;
            return Ok(None);
        }
        let pending = state.acquisitions.get(sid);
        let eligible = match kind {
            VisitKind::Diagnostic => pending.is_some_and(|entry| {
                entry.claim == *claim
                    && entry.retry_at <= Instant::now()
                    && matches!(entry.stage, AcquisitionStage::Diagnostic { .. })
            }),
            VisitKind::Retry => pending
                .is_some_and(|entry| entry.claim == *claim && entry.retry_at <= Instant::now()),
            VisitKind::Scan | VisitKind::Wake => {
                pending.is_none()
                    && !state.cooling(sid, claim)
                    && (kind == VisitKind::Scan || !state.sessions.contains_key(sid))
            }
        };
        if !eligible {
            return Ok(None);
        }
        state.cold.pressure.retain(|hint| hint.sid != *sid);
        let token = Arc::new(());
        state.cold.active.insert(
            sid.clone(),
            Flight {
                token: token.clone(),
                recheck: false,
            },
        );
        Ok(Some(Visit {
            runtime: self,
            sid: sid.clone(),
            claim: claim.clone(),
            token,
        }))
    }

    pub(crate) fn close_admissions(&self, quiesce: bool) -> Result<(), RuntimeError> {
        let mut state = self.state()?;
        state.draining = true;
        state.quiescing |= quiesce;
        state.cold.queue.clear();
        state.cold.pressure.clear();
        Ok(())
    }

    pub(crate) async fn wait_for_visits(&self) -> Result<(), RuntimeError> {
        loop {
            let notified = self.visits_finished.notified();
            if self.state()?.cold.active.is_empty() {
                return Ok(());
            }
            notified.await;
        }
    }
}

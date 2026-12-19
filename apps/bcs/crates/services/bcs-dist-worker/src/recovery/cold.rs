use super::{flight::Hint, *};
use futures::{StreamExt, stream::FuturesUnordered};
use tokio::sync::watch;

impl WorkerRuntime {
    pub(crate) fn enqueue_cold(
        &self,
        shard: ShardId,
        sid: Sid,
        received: Instant,
    ) -> Result<(), RuntimeError> {
        let mut state = self.state()?;
        let Some(claim) = state.shards.get(&shard).cloned() else {
            return Ok(());
        };
        if !self.ready_locked(&state) || sid.shard() != Ok(shard) {
            return Ok(());
        }
        if state.cold.merge(&sid) || state.acquisitions.contains_key(&sid) {
            tracing::debug!(reason = "in_flight", "Worker cold wake merged");
            return Ok(());
        }
        if state.sessions.contains_key(&sid) {
            drop(state);
            self.processor_notify.notify_one();
            return Ok(());
        }
        if state.cooling(&sid, &claim) {
            tracing::debug!(reason = "backoff", "Worker cold wake deferred");
            return Ok(());
        }
        if state
            .cold
            .queue
            .iter()
            .chain(&state.cold.pressure)
            .any(|hint| hint.sid == sid && hint.claim == claim)
        {
            tracing::debug!(reason = "queued", "Worker cold wake merged");
            return Ok(());
        }
        if state.cold.queue.len() >= self.config.max_active_sessions {
            tracing::debug!(
                reason = "queue_full",
                "Worker cold wake deferred to discovery"
            );
            return Ok(());
        }
        state.cold.queue.push_back(Hint {
            sid,
            claim,
            received,
        });
        drop(state);
        self.cold_ready.notify_one();
        Ok(())
    }

    pub(super) fn request_space(&self, visit: &Visit<'_>) -> Result<(), RuntimeError> {
        if !self.inbox.supports_sid_wakes() {
            return Ok(());
        }
        let mut state = visit.state()?;
        if !visit.can_reserve(&state)
            || state.cold.pressure.iter().any(|hint| hint.sid == visit.sid)
        {
            return Ok(());
        }
        if state.cold.pressure.len() >= self.config.max_active_sessions {
            tracing::debug!(
                reason = "pressure_queue_full",
                "Worker cold wake deferred to discovery"
            );
            return Ok(());
        }
        state.cold.pressure.push_back(Hint {
            sid: visit.sid.clone(),
            claim: visit.claim.clone(),
            received: Instant::now(),
        });
        drop(state);
        self.processor_notify.notify_one();
        Ok(())
    }

    pub(crate) fn take_pressure(&self) -> Result<Option<(ShardId, Sid)>, RuntimeError> {
        let mut state = self.state()?;
        while let Some(hint) = state.cold.pressure.pop_front() {
            if !self.ready_locked(&state)
                || state.shards.get(&hint.claim.shard) != Some(&hint.claim)
                || state.sessions.contains_key(&hint.sid)
                || state.acquisitions.contains_key(&hint.sid)
                || state.cooling(&hint.sid, &hint.claim)
            {
                continue;
            }
            if state.sessions.len() + state.acquisitions.len() < self.config.max_active_sessions {
                drop(state);
                self.enqueue_cold(hint.claim.shard, hint.sid, hint.received)?;
                self.processor_notify.notify_one();
                return Ok(None);
            }
            if !state.cold.pressure.is_empty() {
                self.processor_notify.notify_one();
            }
            tracing::debug!(
                capacity_wait_ms = hint.received.elapsed().as_millis() as u64,
                "Worker cold wake requesting capacity"
            );
            return Ok(Some((hint.claim.shard, hint.sid)));
        }
        Ok(None)
    }

    async fn process_cold(&self, hint: Hint) -> Result<(), RuntimeError> {
        if let Err(error) = self.acquire_woken(&hint).await {
            if matches!(
                error.code.as_str(),
                "worker_state_poisoned" | "scan_budget_poisoned" | "wake_queue_poisoned"
            ) {
                return Err(error);
            }
            tracing::warn!(code=%error.code, "Worker cold wake deferred");
        }
        Ok(())
    }

    fn cold_batch(&self, limit: usize) -> Result<Vec<Hint>, RuntimeError> {
        let mut state = self.state()?;
        if !self.ready_locked(&state) {
            return Ok(Vec::new());
        }
        let count = limit
            .min(state.cold.queue.len())
            .min(self.config.max_acquires_per_tick);
        Ok(state.cold.queue.drain(..count).collect())
    }

    fn cold_limit(&self) -> Result<usize, RuntimeError> {
        let budget = self
            .scan_budget
            .lock()
            .map_err(|_| err("scan_budget_poisoned"))?;
        Ok(budget
            .as_ref()
            .map_or(1, |budget| budget.profile().io_slots))
    }

    pub(crate) async fn drive_cold_batch(&self) -> Result<(), RuntimeError> {
        let batch = self.cold_batch(self.cold_limit()?)?;
        let mut jobs = batch
            .into_iter()
            .map(|hint| self.process_cold(hint))
            .collect::<FuturesUnordered<_>>();
        while let Some(result) = jobs.next().await {
            result?;
        }
        Ok(())
    }

    pub(crate) async fn run_cold_wakes(
        &self,
        mut stop: watch::Receiver<bool>,
    ) -> Result<(), RuntimeError> {
        if !self.inbox.supports_sid_wakes() {
            return std::future::pending().await;
        }
        let limit = self.cold_limit()?;
        let mut jobs = FuturesUnordered::new();
        let mut processed = 0;
        while !*stop.borrow() {
            for hint in self.cold_batch(limit - jobs.len())? {
                jobs.push(self.process_cold(hint));
            }
            tokio::select! {
                changed = stop.changed() => if changed.is_err() { break },
                _ = self.cold_ready.notified(), if jobs.len() < limit => {},
                Some(result) = jobs.next(), if !jobs.is_empty() => {
                    result?;
                    processed += 1;
                    if processed >= self.config.max_acquires_per_tick {
                        processed = 0;
                        tokio::task::yield_now().await;
                    }
                }
            }
        }
        Ok(())
    }
}

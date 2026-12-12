use super::*;
use tokio::sync::watch;

impl WorkerRuntime {
    pub(super) fn prune_cold_timers(&self) -> Result<(), RuntimeError> {
        let mut state = self.state()?;
        let State {
            shards,
            recovery_timers,
            ..
        } = &mut *state;
        recovery_timers.retain(|_, (claim, _)| shards.get(&claim.shard) == Some(claim));
        Ok(())
    }
    /// One owner-local timer loop, not a task per SID. Due times wake only the
    /// named SID. Like a stream hint, firing cannot authorize acquisition.
    pub(crate) async fn run_cold_timers(
        &self,
        mut stop: watch::Receiver<bool>,
    ) -> Result<(), RuntimeError> {
        if !self.inbox.supports_sid_wakes() {
            return std::future::pending().await;
        }
        loop {
            if *stop.borrow() {
                return Ok(());
            }
            let now = self.recovery_now();
            let (due, next) = {
                let mut state = self.state()?;
                if !self.ready_locked(&state) {
                    state.recovery_timers.clear();
                }
                let due: Vec<_> = state
                    .recovery_timers
                    .iter()
                    .filter(|(_, (_, at))| *at <= now)
                    .take(self.config.max_acquires_per_tick)
                    .map(|(sid, (claim, _))| (claim.clone(), sid.clone()))
                    .collect();
                for (_, sid) in &due {
                    state.recovery_timers.remove(sid);
                }
                (due, state.recovery_timers.values().map(|(_, at)| *at).min())
            };
            for (claim, sid) in due {
                self.signal_sid(claim.shard, sid)?;
            }
            tokio::select! {
                changed = stop.changed() => if changed.is_err() || *stop.borrow() { return Ok(()); },
                _ = self.timer_changed.notified() => {},
                _ = async { if let Some(at) = next {
                    tokio::time::sleep(Duration::from_millis(at.0.saturating_sub(now.0).max(0) as u64)).await;
                } else { std::future::pending().await } } => {},
            }
        }
    }
}

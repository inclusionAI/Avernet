//! A single scheduling turn consumes hints, not Inbox payloads. Slot state is
//! serialized across turns: an arriving wake stays in the independent bounded
//! mailbox even if the current turn is just transitioning to sleep.
use super::engine::*;
use crate::runtime::err;
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::inbox::ReadLimits, types::dist_runtime::RuntimeError,
};
use futures::{StreamExt, stream::FuturesUnordered};
use std::{num::NonZeroU32, time::Duration};
use tokio::time::Instant;

impl WorkerProcessor {
    pub(super) async fn run_events(
        &self,
        mut stop: tokio::sync::watch::Receiver<bool>,
    ) -> Result<(), RuntimeError> {
        let mut retry: Option<Duration> = None;
        loop {
            if *stop.borrow() {
                return Ok(());
            }
            let ready = self.next_event_delay().await?;
            let delay = match (retry.take(), ready) {
                (Some(retry), Some(ready)) => Some(retry.min(ready)),
                (retry, ready) => retry.or(ready),
            };
            tokio::select! {
                changed = stop.changed() => if changed.is_err() || *stop.borrow() { return Ok(()); } else { continue; },
                _ = self.runtime.processor_notify.notified() => {},
                _ = async { match delay { Some(d) => tokio::time::sleep(d).await, None => std::future::pending().await } } => {},
            }
            if let Err(error) = self.tick_events().await {
                tracing::warn!(code=%error.code, "Worker event turn deferred");
                retry = Some(self.config.retry_delay);
            }
        }
    }
    async fn next_event_delay(&self) -> Result<Option<Duration>, RuntimeError> {
        let state = self.state.lock().await;
        if !self.runtime.ready_locked(&*self.runtime.state()?) {
            return Ok(None);
        }
        let now = Instant::now();
        let wall = (self.ports.now)();
        let slots = state.slots.values().filter_map(|slot| {
            let wait = if slot.waiting {
                let due = slot
                    .acquired
                    .envelope
                    .checkpoint
                    .deadlines
                    .iter()
                    .map(|d| d.at.0)
                    .min()?;
                Duration::from_millis(due.saturating_sub(wall.0).max(0) as u64)
            } else {
                Duration::ZERO
            };
            Some(wait.max(slot.retry_at.saturating_duration_since(now)))
        });
        Ok(slots
            .chain(
                state
                    .deferred
                    .values()
                    .map(|(_, at)| at.saturating_duration_since(now)),
            )
            .min())
    }
    pub(super) async fn tick_events(&self) -> Result<(), RuntimeError> {
        let mut state = self.state.lock().await;
        self.refresh_slots(&mut state)?;
        if !self.runtime.ready_locked(&*self.runtime.state()?) {
            return Ok(());
        }
        let mut signals = self.runtime.take_signals(self.config.max_sessions)?;
        let now = Instant::now();
        state.deferred.retain(|sid, (shard, at)| {
            if *at <= now {
                signals.push((*shard, sid.clone()));
                false
            } else {
                true
            }
        });
        let mut failure = None;
        let mut cold = None;
        // Mark hot SIDs first. A backlog of obsolete cold hints must not keep
        // ready local Sessions behind remote acquisition or prefilter calls.
        for (shard, sid) in signals {
            if let Some(slot) = state.slots.get_mut(&sid) {
                if !slot.releasing {
                    slot.waiting = false;
                    continue;
                }
                if state.deferred.len() < self.config.max_sessions {
                    state
                        .deferred
                        .insert(sid, (shard, now + self.config.retry_delay));
                }
            } else if cold.is_none() {
                cold = Some((shard, sid));
            } else if state.deferred.len() < self.config.max_sessions {
                state.deferred.insert(sid, (shard, now));
            }
        }
        self.refresh_slots(&mut state)?;
        let wall = (self.ports.now)();
        for slot in state.slots.values_mut() {
            if slot.waiting
                && slot
                    .acquired
                    .envelope
                    .checkpoint
                    .deadlines
                    .iter()
                    .any(|d| d.at <= wall)
            {
                slot.waiting = false;
            }
        }
        let after = state.cursor.as_ref();
        let selected: Vec<_> = state
            .slots
            .iter()
            .filter(|(s, _)| after.is_none_or(|a| *s > a))
            .chain(
                state
                    .slots
                    .iter()
                    .filter(|(s, _)| after.is_some_and(|a| *s <= a)),
            )
            .filter(|(_, s)| !s.waiting && s.retry_at <= now)
            .take(self.config.concurrency)
            .map(|(s, _)| s.clone())
            .collect();
        if let Some(last) = selected.last() {
            state.cursor = Some(last.clone());
        }
        // Complete targeted reads before starting any Session visits. A whole-feed
        // failure invalidates every receipt from its generation, not just the SID
        // whose read observed the failure. A previously delivered sibling can
        // still commit its frozen input; ack uses the durable committed position.
        for sid in &selected {
            let Some(slot) = state.slots.get_mut(sid) else {
                continue;
            };
            if slot.idle() && slot.input.is_none() && !slot.reader_paused && !slot.round_started {
                let owner = slot.acquired.ownership.clone();
                match self.read_targeted(sid, slot).await {
                    Ok(()) => {}
                    Err(e) => {
                        slot.retry_at = Instant::now() + self.config.retry_delay;
                        for sibling in state
                            .slots
                            .values_mut()
                            .filter(|s| s.acquired.ownership.shard == owner.shard)
                        {
                            sibling.delivery_valid = false;
                        }
                        if let Err(rebuild) = self.runtime.rebuild_feed(owner.shard).await {
                            failure.get_or_insert(rebuild);
                        }
                        failure.get_or_insert(e);
                    }
                }
            }
        }
        let mut turns = FuturesUnordered::new();
        for (sid, slot) in &mut state.slots {
            if selected.contains(sid) && slot.retry_at <= Instant::now() {
                turns.push(self.visit(sid.clone(), slot));
            }
        }
        while let Some(result) = turns.next().await {
            if let Err(e) = result {
                failure.get_or_insert(e);
            }
        }
        drop(turns);
        // At most one remote discovery visit per turn, after hot work. The
        // recovery loop owns retries when its scan permit or guard is busy.
        if let Some((shard, sid)) = cold {
            match self.runtime.acquire_woken(shard, &sid).await {
                Ok(false) => {}
                Ok(true) => {
                    // Only a confirmed actionable SID may displace a waiter.
                    // Eviction must first publish its recovery timer, using a
                    // fresh schedule token; a conflicting admit wins a recheck.
                    if let Some(slot) = state
                        .slots
                        .values_mut()
                        .find(|s| s.waiting && s.idle() && s.input.is_none() && !s.round_started)
                    {
                        slot.waiting = false;
                        if let Err(e) = self.settle(slot).await {
                            slot.retry_at = Instant::now() + self.config.retry_delay;
                            failure.get_or_insert(e);
                        }
                    }
                    if state.deferred.len() < self.config.max_sessions {
                        state
                            .deferred
                            .insert(sid, (shard, now + self.config.retry_delay));
                    }
                }
                Err(e) => {
                    failure.get_or_insert(e);
                }
            }
        }
        self.refresh_slots(&mut state)?;
        failure.map_or(Ok(()), Err)
    }
    async fn read_targeted(&self, sid: &Sid, slot: &mut Slot) -> Result<(), RuntimeError> {
        let limits = ReadLimits {
            max_sessions: NonZeroU32::MIN,
            max_entries: NonZeroU32::MIN,
            max_bytes: NonZeroU32::new(128 * 1024).ok_or_else(|| err("processor_input_budget"))?,
        };
        let started = Instant::now();
        let mut batch = self
            .runtime
            .read_sid(&slot.acquired.ownership, limits)
            .await?;
        if !batch.failures.is_empty() {
            self.runtime
                .rewatch_inputs(&slot.acquired.ownership)
                .await?;
            slot.retry_at = Instant::now() + self.config.retry_delay;
            return Ok(());
        }
        let pending = batch.hints.contains(sid);
        if let Some(input) = batch.sessions.pop() {
            if &input.sid != sid || !batch.sessions.is_empty() {
                return Err(err("targeted_read_scope"));
            }
            self.observe_read(slot, &input, started);
            slot.input = Some(input);
            slot.delivery_valid = true;
        }
        // An undecided physical row needs the provider's retry/help. It isn't
        // an empty Inbox, and must not let settlement hide later accepted rows.
        if pending
            && slot.input.is_none()
            && !slot
                .acquired
                .envelope
                .checkpoint
                .deadlines
                .iter()
                .any(|d| d.at <= (self.ports.now)())
        {
            slot.retry_at = Instant::now() + self.config.retry_delay;
        }
        Ok(())
    }
}

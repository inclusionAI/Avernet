//! How a Connector process ends: the exit of `run`, the one shutdown that
//! every `drain` waits for, the heartbeat stop, and stopping the actors.

use super::{ConnectorEngine, Inner, failed, lock};
use crate::config::Backoff;
use crate::observer::ConnectorEvent;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::ownership::{Renewal, RuntimeRole};
use bcs_service_api::types::dist_runtime::{DrainOutcome, RuntimeError};
use futures::FutureExt;
use futures::future::{BoxFuture, Shared};
use std::sync::atomic::Ordering;
use std::time::Duration;
use tokio::time::Instant;

/// The shutdown job: its outcome, shared by every `drain` caller.
pub(super) type Shutdown = Shared<BoxFuture<'static, Result<DrainOutcome, RuntimeError>>>;

impl ConnectorEngine {
    /// Starts the shutdown on its own task the first time (with this call's
    /// `grace`), then waits for it. The task is not tied to any caller: a
    /// dropped `drain` future leaves it running to the end (actors stopped
    /// and joined, partitions offered, registration retired), and drains
    /// never overlap.
    pub(super) async fn drain_once(&self, grace: Duration) -> Result<DrainOutcome, RuntimeError> {
        let job = {
            let mut slot = lock(&self.inner.shutdown);
            match slot.as_ref() {
                Some(job) => job.clone(),
                None => {
                    let engine = self.clone();
                    let task = tokio::spawn(async move {
                        // A panic in the shutdown must still end with the
                        // calls stopped and the registration retired: no
                        // caller (or later drain) would finish it otherwise.
                        match std::panic::AssertUnwindSafe(engine.shut_down(grace)).catch_unwind().await {
                            Ok(outcome) => outcome,
                            Err(_) => {
                                tracing::error!("drain panicked; stopping the calls and retiring");
                                engine.stop_actors().await;
                                engine.retire().await;
                                Err(failed("drain_failed"))
                            }
                        }
                    });
                    let job: Shutdown = async move { task.await.unwrap_or_else(|_| Err(failed("drain_failed"))) }
                        .boxed()
                        .shared();
                    *slot = Some(job.clone());
                    job
                }
            }
        };
        job.await
    }
}

/// Stops the heartbeat for good: no renewal starts after this returns
/// (`abort` takes effect at the task's next await point, before a renewal).
pub(super) fn silence_heartbeat(inner: &Inner) {
    inner.quiet.store(true, Ordering::SeqCst);
    if let Some(task) = lock(&inner.heartbeat).as_ref() {
        task.abort();
    }
}

/// The end of `run`, the same on every path (return, error, panic, or the
/// `run` future dropped): clears `ready` and `looping`, wakes a waiting
/// drain, and while `armed` silences the heartbeat, unless a drain is
/// already running (it keeps the registration alive until it retires it).
pub(super) struct Exit<'a> {
    pub(super) inner: &'a Inner,
    pub(super) armed: bool,
}

impl Drop for Exit<'_> {
    fn drop(&mut self) {
        if self.armed && !self.inner.draining.load(Ordering::SeqCst) {
            silence_heartbeat(self.inner);
        }
        self.inner.ready.store(false, Ordering::SeqCst);
        self.inner.looping.store(false, Ordering::SeqCst);
        self.inner.wake.notify_waiters();
    }
}

impl ConnectorEngine {
    /// Stops local claims and actors, then retires the registration. Held
    /// calls and partitions stay durable for the next owner to recover.
    /// Dropping this future cancels retirement. Call [Self::abort] to finish
    /// local cleanup when this runtime no longer has access to its store.
    pub async fn quiesce_and_retire(&self, grace: Duration) -> Result<DrainOutcome, RuntimeError> {
        let deadline = Instant::now().checked_add(grace).ok_or_else(|| failed("drain_budget"))?;
        let _shutdown = tokio::time::timeout_at(deadline, self.inner.shutdown_gate.lock())
            .await
            .map_err(|_| failed("drain_budget"))?;
        self.stop_claiming();
        self.yield_calls();

        let calls_until = deadline - self.inner.config.peer_timeout.min(grace / 2);
        let _ = tokio::time::timeout_at(calls_until, self.wait_for_calls()).await;
        let stopped = self.stop_local().await;
        let orphans = lock(&self.inner.orphans).len();
        let retirement = tokio::time::timeout_at(deadline, self.retire()).await;
        let remaining = stopped + orphans + usize::from(!matches!(retirement, Ok(true)));
        Ok(if remaining == 0 {
            DrainOutcome::Drained
        } else {
            DrainOutcome::DeadlineReached { remaining: remaining as u64 }
        })
    }

    /// Scoped version of the runtime control-port drain.
    /// Unlike the shared control-port job, this runs on the caller's future
    /// so a host can cancel handoff on revocation and run local cleanup.
    pub async fn drain_scoped(&self, grace: Duration) -> Result<DrainOutcome, RuntimeError> {
        self.shut_down(grace).await
    }

    /// Stop the run loop, heartbeat and all actors without touching the store.
    /// A host must drop any active scoped shutdown future before calling this.
    pub async fn abort(&self) {
        self.stop_claiming();
        self.stop_local().await;
    }

    fn stop_claiming(&self) {
        self.inner.draining.store(true, Ordering::SeqCst);
        self.inner.stop.notify_one();
        self.inner.wake.notify_waiters();
    }

    fn yield_calls(&self) {
        self.inner.yielding.store(true, Ordering::SeqCst);
        for actor in lock(&self.inner.actors).values() {
            actor.poke.notify_one();
        }
    }

    async fn wait_for_calls(&self) {
        while self.inner.looping.load(Ordering::SeqCst) || self.live() > 0 {
            let _ = tokio::time::timeout(Duration::from_millis(20), self.inner.wake.notified()).await;
        }
    }

    async fn stop_local(&self) -> usize {
        self.inner.halt.notify_one();
        silence_heartbeat(&self.inner);
        loop {
            let wake = self.inner.wake.notified();
            if !self.inner.looping.load(Ordering::SeqCst) {
                break;
            }
            wake.await;
        }
        let stopped = self.stop_actors().await;
        // A heartbeat spawned while the run loop was starting also sees
        // the quiet flag and is aborted before the run loop exits.
        loop {
            let mut task = lock(&self.inner.heartbeat);
            if task.as_ref().is_none_or(tokio::task::JoinHandle::is_finished) {
                task.take();
                break;
            }
            drop(task);
            tokio::task::yield_now().await;
        }
        stopped
    }

    pub(super) async fn stop_actor(&self, did: &bcs_dist_model::Did) {
        let task = lock(&self.inner.actors).get(did).map(|actor| actor.task.abort_handle());
        if let Some(task) = task {
            task.abort();
            while !task.is_finished() {
                tokio::task::yield_now().await;
            }
            lock(&self.inner.actors).remove(did);
        }
    }

    /// Retain handles until every task is stopped, so cancelling this
    /// cleanup leaves the next cleanup able to await the same actors.
    pub(super) async fn stop_actors(&self) -> usize {
        let leftover: Vec<_> = lock(&self.inner.actors)
            .values()
            .filter(|actor| !actor.task.is_finished())
            .map(|actor| actor.task.abort_handle())
            .collect();
        for task in &leftover {
            task.abort();
        }
        while leftover.iter().any(|task| !task.is_finished()) {
            tokio::task::yield_now().await;
        }
        lock(&self.inner.actors).clear();
        leftover.len()
    }
}

impl ConnectorEngine {
    /// The body of `drain`, run once by `drain_once`.
    async fn shut_down(&self, grace: Duration) -> Result<DrainOutcome, RuntimeError> {
        let _shutdown = self.inner.shutdown_gate.lock().await;
        let inner = &self.inner;
        self.stop_claiming();
        let lease = lock(&inner.lease).clone();
        if let Some(lease) = lease {
            if let Err(error) = inner.ports.membership.set_draining(&lease).await {
                tracing::warn!(?error, "membership drain mark failed");
            }
        }
        self.yield_calls();
        let started = Instant::now();
        let deadline = started + grace;
        // Renewals already stopped (the main loop failed or was dropped
        // before this drain): this instance is about to read `Dead`, so its
        // calls are stopped at once and nothing is offered (a peer's store
        // needs a live source).
        let silenced = inner.quiet.load(Ordering::SeqCst);
        let me = &inner.config.me;
        tracing::info!(node = %me.node, incarnation = %me.incarnation, pool = %inner.config.pool.0,
            grace_ms = grace.as_millis() as u64, owned = ?self.owned_partitions().1, active_calls = self.live(),
            silenced, "Connector drain started");
        let calls_until = if silenced {
            Instant::now()
        } else {
            deadline - inner.config.handoff_reserve.min(grace / 2)
        };
        // First the main loop must leave its iteration: a claim in flight may
        // still take a call. Then the held calls get the rest of the grace.
        // Short waits instead of one long one: a wake-up can be missed.
        // The heartbeat keeps renewing meanwhile (until `retire`), so other
        // Connectors cannot take over calls whose actors still run here.
        let step = Duration::from_millis(20);
        while (inner.looping.load(Ordering::SeqCst) || self.live() > 0) && Instant::now() < calls_until {
            let _ = tokio::time::timeout(step, inner.wake.notified()).await;
        }
        // Whatever still runs is stopped here, not left behind: once the
        // registration is gone, another Connector may take these calls over,
        // and the dispatch fences only this actor's `disp` writes, not its
        // agent calls or inbox writes.
        // The set collected below is complete: `draining` is already set,
        // and `spawn` starts no actor once it is (it checks under the same
        // lock). So retiring after stopping them is safe even if the main
        // loop is still inside a claim; that claim's call is left held.
        let stopped = self.stop_actors().await;
        // No claim made under the current ownership may still be running
        // when a partition moves: it could take a call back from the new
        // owner. Wait for claims in flight (the main loop may be inside one);
        // if one does not end in time, hand nothing over: the partitions
        // then move only once this instance is `Dead`.
        let gate_until = deadline.checked_sub(inner.config.peer_timeout).unwrap_or(deadline);
        let left = match tokio::time::timeout_at(gate_until, inner.claim_gate.write()).await {
            Ok(_) if silenced => {
                let owned = self.owned_partitions().1;
                tracing::warn!(owned = ?owned, "registration already lost; partitions are not handed over");
                owned.len()
            }
            Ok(_quiet_claims) => self.hand_off(deadline).await,
            Err(_) => {
                tracing::warn!("a claim is still running; partitions are not handed over");
                self.owned_partitions().1.len()
            }
        };
        let orphans = lock(&inner.orphans).len();
        let remaining = stopped + orphans + left;
        self.retire().await;
        let looping = inner.looping.load(Ordering::SeqCst);
        let outcome = if remaining == 0 && !looping {
            DrainOutcome::Drained
        } else {
            DrainOutcome::DeadlineReached {
                remaining: remaining as u64,
            }
        };
        let elapsed_ms = started.elapsed().as_millis() as u64;
        tracing::info!(node = %me.node, incarnation = %me.incarnation, ?outcome, calls_stopped = stopped, orphans,
            partitions_left = left, main_loop_running = looping, elapsed_ms, "Connector drain finished");
        Ok(outcome)
    }

    /// Registers this instance before anything is claimed.
    pub(super) async fn register(&self) -> Result<(), RuntimeError> {
        let inner = &self.inner;
        let config = &inner.config;
        let mut backoff = Backoff::new(config);
        let started = Instant::now();
        let mut retried = false;
        loop {
            if inner.draining.load(Ordering::SeqCst) {
                return Ok(());
            }
            let registered = inner
                .ports
                .membership
                .register(
                    config.me.clone(),
                    RuntimeRole::Connector,
                    config.control_address.clone(),
                    config.membership_ttl,
                )
                .await;
            match registered {
                Ok(lease) => {
                    *lock(&inner.lease) = Some(lease.clone());
                    if inner.draining.load(Ordering::SeqCst) {
                        if let Err(error) = inner.ports.membership.set_draining(&lease).await {
                            tracing::warn!(?error, "could not mark the registration as draining");
                        }
                        return Ok(());
                    }
                    if retried && !self.renew().await {
                        return Err(failed("membership_lost"));
                    }
                    return Ok(());
                }
                Err(error @ (StoreError::Invalid { .. } | StoreError::UnsupportedFormat { .. })) => {
                    tracing::error!(?error, "membership registration refused");
                    return Err(failed("membership_registration_refused"));
                }
                Err(error) => {
                    if started.elapsed() >= config.membership_ttl {
                        tracing::error!(?error, "membership registration not confirmed within its lifetime");
                        return Err(failed("membership_lost"));
                    }
                    tracing::warn!(?error, "membership registration failed; retrying before any claim");
                    retried = true;
                }
            }
            tokio::select! {
                () = backoff.wait() => {}
                () = inner.stop.notified() => {}
            }
        }
    }

    /// Renews the registration every `membership_renew` on its own task.
    pub(super) fn start_heartbeat(&self) {
        if lock(&self.inner.lease).is_none() {
            return;
        }
        let engine = self.clone();
        let task = tokio::spawn(async move {
            let inner = &engine.inner;
            let period = inner.config.membership_renew;
            let mut interval = tokio::time::interval_at(Instant::now() + period, period);
            interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            loop {
                interval.tick().await;
                if inner.quiet.load(Ordering::SeqCst) {
                    return;
                }
                if !engine.renew().await {
                    inner.lost.store(true, Ordering::SeqCst);
                    inner.stop.notify_one();
                    inner.wake.notify_waiters();
                    return;
                }
            }
        });
        *lock(&self.inner.heartbeat) = Some(task);
        if self.inner.quiet.load(Ordering::SeqCst) {
            silence_heartbeat(&self.inner);
        }
    }

    /// `false` when the registration is definitely lost.
    async fn renew(&self) -> bool {
        let Some(lease) = lock(&self.inner.lease).clone() else {
            return true;
        };
        let started = Instant::now();
        let renewal = self.inner.ports.membership.renew(&lease, self.inner.config.membership_ttl).await;
        self.observe(ConnectorEvent::Renewal { outcome: renewal.as_ref().ok().copied(), elapsed: started.elapsed() });
        match renewal {
            Ok(Renewal::Renewed) => true,
            Ok(Renewal::Lost) => {
                tracing::error!("membership lost; no new claims (held calls stay fenced by their dispatch)");
                false
            }
            Err(error) => {
                tracing::warn!(?error, "membership renewal failed");
                true
            }
        }
    }

    /// Ends this instance's registration for good (drain only).
    pub(super) async fn retire(&self) -> bool {
        silence_heartbeat(&self.inner);
        let Some(lease) = lock(&self.inner.lease).clone() else {
            return true;
        };
        match self.inner.ports.membership.retire(&lease).await {
            Ok(()) => {
                tracing::info!(node = %lease.instance.node, incarnation = %lease.instance.incarnation,
                    "membership retired");
                true
            }
            Err(error) => {
                tracing::warn!(?error, "membership retire failed; the registration expires on its own");
                false
            }
        }
    }
}

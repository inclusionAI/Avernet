use super::{effects::*, references::References};
use crate::{
    WorkerRuntime,
    runtime::{err, store_error},
};
use bcs_dist_model::*;
use bcs_service_api::{
    core::{dist_projection::OutputProjectionCoreService, dist_runner::DistRunnerCoreService},
    port::{
        repo::distributed::{
            budget::*, common::*, dispatch::*, inbox::*, result::*,
            session::*, task_feed::*,
        },
    },
    types::dist_runtime::RuntimeError,
};
use futures::{StreamExt, stream::FuturesUnordered};
use std::sync::atomic::AtomicU64;
use std::{collections::BTreeMap, num::NonZeroU32, sync::Arc, time::Duration};
use tokio::sync::Mutex;

/// Host supplies services, time and storage; no concrete provider or Agent client
/// belongs to the Worker processor. `run` also owns coordination/heartbeat loops.
pub struct ProcessorPorts {
    pub scan_budget: Arc<dyn ScanBudgetPort>,
    pub runner: Arc<dyn DistRunnerCoreService>,
    pub projection: Arc<dyn OutputProjectionCoreService>,
    pub tasks: Arc<dyn TaskReaderPort>,
    pub output: Arc<dyn TaskPublisherPort>,
    pub blobs: Arc<dyn BlobStorePort>,
    pub results: Arc<dyn ResultStorePort>,
    pub dispatch: Arc<dyn DispatchControlPort>,
    pub now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
}
#[derive(Debug, Clone)]
pub struct ProcessorConfig {
    pub concurrency: usize,
    pub max_sessions: usize,
    pub request_timeout: Duration,
    pub cancel_grace: Duration,
    pub poll_interval: Duration,
    pub retry_delay: Duration,
    /// Legacy runners only. Direct A2A uses a per-stream byte budget before Inbox admission.
    pub thinking_events_per_second: u32,
    pub max_commits_per_turn: u32,
    /// Reserved for the actual provider envelope metadata, above the
    /// Task's separate finalization reserve. Checked again after digest encoding.
    pub envelope_reserve_bytes: usize,
}
impl Default for ProcessorConfig {
    fn default() -> Self {
        Self {
            concurrency: 4,
            max_sessions: 128,
            request_timeout: Duration::from_secs(2),
            cancel_grace: Duration::from_secs(15),
            poll_interval: Duration::from_millis(50),
            retry_delay: Duration::from_millis(200),
            thinking_events_per_second: 32,
            max_commits_per_turn: 8,
            envelope_reserve_bytes: 64 * 1024,
        }
    }
}
pub(super) struct Prepared {
    pub candidate: Checkpoint,
    pub finalizing: bool,
    pub id: CommitId,
}
pub(super) struct Slot {
    pub timing: super::timing::SlotTiming,
    pub acquired: AcquiredSession,
    pub commits_since_yield: u32,
    pub head_verified: bool,
    pub spec: Arc<SessionSpec>,
    pub mode_config: Option<Arc<dyn std::any::Any + Send + Sync>>,
    pub dispatch_specs: BTreeMap<Did, DispatchSpec>,
    pub recovering: bool,
    pub effects_pending: bool,
    pub completed: Option<CompletedEffects>,
    /// Last Task snapshot publication observed by this slot; recovery starts cold.
    pub last_publication: Option<(Tid, CommitSeq)>,
    pub replay: Option<ReplayProgress>,
    pub input: Option<SessionBatch>,
    pub delivery_valid: bool,
    pub reader_paused: bool,
    pub releasing: bool,
    pub parking_replay: bool,
    pub prepared: Option<Prepared>,
    pub evaluation: Option<super::prepare::FrozenDecision>,
    pub settlement: Option<SettleSession>,
    pub pending: Option<CommitRequest>,
    pub pending_since: Option<tokio::time::Instant>,
    pub round_started: bool,
    pub retry_at: tokio::time::Instant,
    pub ack_pending: bool,
    pub waiting: bool,
}
impl Slot {
    fn new(session: &crate::runtime::Session) -> Self {
        let acquired = session.acquired.clone();
        let ack_pending = acquired.last_commit.is_some();
        let mut timing = super::timing::SlotTiming::default();
        timing.session_load = Some(session.spec_load);
        Self {
            timing,
            effects_pending: acquired.envelope.checkpoint.outbox.is_some(),
            acquired,
            commits_since_yield: 0,
            head_verified: false,
            spec: session.spec.clone(),
            mode_config: None,
            dispatch_specs: BTreeMap::new(),
            recovering: true,
            completed: None,
            last_publication: None,
            replay: None,
            input: None,
            delivery_valid: false,
            reader_paused: false,
            releasing: false,
            parking_replay: false,
            prepared: None,
            pending: None,
            pending_since: None,
            evaluation: None,
            settlement: None,
            round_started: false,
            retry_at: tokio::time::Instant::now(),
            ack_pending,
            waiting: false,
        }
    }
    pub fn expired(&self, now: TimestampMillis) -> bool {
        self.spec.expires_at_ms.0 != 0 && self.spec.expires_at_ms <= now
    }
    pub fn idle(&self) -> bool {
        !self.recovering
            && !self.effects_pending
            && self.pending.is_none()
            && self.prepared.is_none()
            && self.evaluation.is_none()
            && self.settlement.is_none()
            && !self.ack_pending
            && !self.releasing
    }
}
#[derive(Default)]
pub(super) struct ProcessorState {
    pub(super) slots: BTreeMap<Sid, Slot>,
    pub(super) cursor: Option<Sid>,
    pub(super) deferred: BTreeMap<Sid, (ShardId, tokio::time::Instant)>,
    shard_cursor: usize,
}
pub struct WorkerProcessor {
    pub(super) contexts_bound: AtomicU64,
    pub(super) context_conflicts: AtomicU64,
    pub(super) cancel_grace_expirations: AtomicU64,
    pub(super) runtime: Arc<WorkerRuntime>,
    pub(super) ports: ProcessorPorts,
    pub(super) config: ProcessorConfig,
    /// Where every new Dispatch of this Worker runs. Applied before the
    /// `CreateDispatch` effect is committed and never read again afterwards.
    pub(super) dispatch_pool: PoolId,
    pub(super) references: References,
    pub(super) effects: EffectPorts,
    pub(super) thinking_budget: std::sync::Mutex<super::thinking::ThinkingBudget>,
    pub(super) evaluations: std::sync::Mutex<BTreeMap<Sid, (CommitSeq, super::timing::EvaluationKey)>>,
    pub(super) state: Mutex<ProcessorState>,
}
impl WorkerProcessor {
    pub fn new(
        runtime: Arc<WorkerRuntime>,
        ports: ProcessorPorts,
        config: ProcessorConfig,
        dispatch_pool: PoolId,
    ) -> Result<Self, RuntimeError> {
        if dispatch_pool.validate().is_err() {
            return Err(err("processor_dispatch_pool"));
        }
        if config.cancel_grace.is_zero() || config.concurrency == 0
            || config.concurrency > 32
            || config.max_sessions == 0
            || config.max_sessions > 128
            || runtime.config.max_active_sessions > config.max_sessions
            || runtime.config.page_size > 128
            || config.request_timeout.is_zero()
            || config.request_timeout > Duration::from_secs(2)
            || config.poll_interval.is_zero()
            || config.retry_delay < Duration::from_millis(5)
            || config.retry_delay > Duration::from_secs(5)
            || !(1..=128).contains(&config.thinking_events_per_second)
            || !(1..=128).contains(&config.max_commits_per_turn)
            || config.envelope_reserve_bytes < 64 * 1024
            || config.envelope_reserve_bytes > 128 * 1024
        {
            return Err(err("processor_config"));
        }
        super::capacity::validate(runtime.sessions.checkpoint_capacity(), config.envelope_reserve_bytes)
            .map_err(store_error)?;
        let profile = ports.scan_budget.profile();
        if ports.dispatch.scan_budget_profile().as_ref() != Some(&profile) {
            return Err(err("processor_scan_budget_mismatch"));
        }
        runtime.install_scan_budget(ports.scan_budget.clone())?;
        runtime.install_recovery_clock(ports.now.clone())?;
        let references = References {
            blobs: ports.blobs.clone(),
            timeout: config.request_timeout,
            envelope_reserve: config.envelope_reserve_bytes,
        };
        let effects = EffectPorts {
            output: ports.output.clone(),
            results: ports.results.clone(),
            dispatch: ports.dispatch.clone(),
        };
        Ok(Self {
            evaluations: Default::default(),
            contexts_bound: AtomicU64::new(0),
            context_conflicts: AtomicU64::new(0),
            cancel_grace_expirations: AtomicU64::new(0),
            thinking_budget: std::sync::Mutex::new(super::thinking::ThinkingBudget::new(
                config.thinking_events_per_second,
            )),
            runtime,
            ports,
            config,
            dispatch_pool,
            references,
            effects,
            state: Mutex::new(ProcessorState::default()),
        })
    }
    pub async fn run(&self, stop: tokio::sync::watch::Receiver<bool>) -> Result<(), RuntimeError> {
        if self.runtime.inbox.supports_sid_wakes() {
            return tokio::select! {
                result = self.runtime.run(stop.clone()) => result,
                result = self.runtime.listen_shards(stop.clone()) => result,
                result = self.run_events(stop) => result,
            };
        }
        let mut processor_stop = stop.clone();
        let processing = async {
            let mut interval = tokio::time::interval(self.config.poll_interval);
            loop {
                tokio::select! {
                    changed = processor_stop.changed() => if changed.is_err() || *processor_stop.borrow() { return Ok(()) },
                    _ = interval.tick() => {
                        if *processor_stop.borrow() { return Ok(()) }
                        if let Err(error) = self.tick().await {
                            tracing::warn!(code=%error.code, "Worker processor iteration deferred");
                        }
                    }
                }
            }
        };
        tokio::select! { result = self.runtime.run(stop) => result, result = processing => result }
    }
    /// At most one round per Session, bounded concurrent Sessions, rotating every
    /// visit (including failures). Unknown requests remain in their original slot.
    pub async fn tick(&self) -> Result<(), RuntimeError> {
        if self.runtime.inbox.supports_sid_wakes() {
            self.tick_events().await?;
            return self.runtime.drive_cold_batch().await;
        }
        let started = tokio::time::Instant::now();
        let acquisition_started = tokio::time::Instant::now();
        let mut failure = self.diagnose_acquisition().await.err();
        let acquisition_ms = acquisition_started.elapsed().as_millis() as u64;
        let acquisition_code = failure.as_ref().map(|e| e.code.clone()).unwrap_or_default();
        let mut state = self.state.lock().await;
        self.refresh_slots(&mut state)?;
        let read_started = tokio::time::Instant::now();
        let read_result = self.read_one(&mut state).await;
        let read_ms = read_started.elapsed().as_millis() as u64;
        let read_code = read_result.as_ref().err().map(|e| e.code.clone()).unwrap_or_default();
        if let Err(error) = read_result {
            failure.get_or_insert(error);
        }
        let after = state.cursor.as_ref();
        let now = tokio::time::Instant::now();
        let selected = state
            .slots
            .iter()
            .filter(|(sid, _)| after.is_none_or(|a| *sid > a))
            .chain(
                state
                    .slots
                    .iter()
                    .filter(|(sid, _)| after.is_some_and(|a| *sid <= a)),
            )
            .filter(|(_, slot)| slot.retry_at <= now)
            .take(self.config.concurrency)
            .map(|(sid, _)| sid.clone())
            .collect::<Vec<_>>();
        state.cursor = selected.last().cloned().or(state.cursor.clone());
        let visits_started = tokio::time::Instant::now();
        let mut results = FuturesUnordered::new();
        for (sid, slot) in &mut state.slots {
            if selected.contains(sid) {
                results.push(self.visit(sid.clone(), slot));
            }
        }
        // Slots stay in the map throughout every await. Cancellation drops only
        // the future, never a frozen candidate or its unknown commit identity.
        while let Some(result) = results.next().await {
            if let Err(error) = result {
                failure.get_or_insert(error);
            }
        }
        drop(results);
        tracing::debug!(target: "bcs_dist_worker::processor::timing",
            node=%self.runtime.instance.node, elapsed_ms=started.elapsed().as_millis() as u64,
            acquisition_ms, %acquisition_code, read_ms, %read_code,
            visits_ms=visits_started.elapsed().as_millis() as u64,
            slots=state.slots.len(), selected=selected.len(), "Worker processor timing");
        failure.map_or(Ok(()), Err)
    }
    pub(super) fn refresh_slots(&self, state: &mut ProcessorState) -> Result<(), RuntimeError> {
        let runtime = self.runtime.state()?;
        state.slots.retain(|sid, slot| runtime.sessions.get(sid)
            .is_some_and(|session| session.acquired.ownership == slot.acquired.ownership));
        for (sid, session) in &runtime.sessions {
            if session.phase != crate::runtime::Phase::Recovering {
                continue;
            }
            if let Some(slot) = state.slots.get_mut(sid) {
                // Reacquisition can use the same shard owner/epoch after a local
                // idle release. Runtime Recovering is the new lifecycle signal.
                if !slot.recovering {
                    *slot = Slot::new(session);
                }
            } else if state.slots.len() < self.config.max_sessions {
                state.slots.insert(sid.clone(), Slot::new(session));
            }
        }
        Ok(())
    }
    pub(super) async fn visit(&self, sid: Sid, slot: &mut Slot) -> Result<(), RuntimeError> {
        let started = tokio::time::Instant::now();
        let visit = self.runtime.measure("visit", Some(&sid), None, slot.pending.is_some() || slot.parking_replay);
        let head_before = slot.acquired.envelope.checkpoint.commit_seq.0;
        let pending_commit = slot.pending.is_some();
        let prepared = slot.prepared.is_some();
        let recovering = slot.recovering;
        let effects_pending = slot.effects_pending;
        let ack_pending = slot.ack_pending;
        let settlement = slot.settlement.is_some();
        let recovery = if recovering && self.runtime.activity.get().is_some() {
            self.observe_recovery(slot);
            self.runtime.measure("recovery", Some(&sid), None, false)
        } else { None };
        let mut result = if self.runtime.observer.get().is_some() {
            bcs_observability::with_trace_id(slot.trace_id(), self.step(slot)).await
        } else {
            self.step(slot).await
        };
        for span in [visit, recovery].into_iter().flatten() {
            span.finish(result.as_ref().map(|_| ()).map_err(|e| e.code.as_str()));
        }
        if recovering && self.runtime.activity.get().is_some() && let Err(error) = &result {
            self.observe_recovery_error(slot, &error.code);
        }
        if let Err(error) = &result
            && super::diagnostics::requires_block(&error.code)
        {
            let code = error.code.clone();
            result = self.block(slot, &code).await;
        }
        if let Err(error) = &result {
            slot.retry_at = tokio::time::Instant::now() + self.config.retry_delay;
            tracing::warn!(sid=%sid.0, code=%error.code, "Worker session round deferred");
        }
        tracing::debug!(target: "bcs_dist_worker::processor::timing",
            sid=%sid.0, elapsed_ms=started.elapsed().as_millis() as u64,
            head_before, head_after=slot.acquired.envelope.checkpoint.commit_seq.0,
            pending_commit, prepared, recovering, effects_pending, ack_pending, settlement,
            code=result.as_ref().err().map_or("", |error| error.code.as_str()),
            "Worker session step timing");
        result
    }
    async fn read_one(&self, state: &mut ProcessorState) -> Result<(), RuntimeError> {
        let shards = state
            .slots
            .values()
            .filter(|s| {
                s.idle()
                    && s.input.is_none()
                    && s.commits_since_yield < self.config.max_commits_per_turn
            })
            .map(|s| s.acquired.ownership.shard)
            .collect::<std::collections::BTreeSet<_>>()
            .into_iter()
            .collect::<Vec<_>>();
        if shards.is_empty() {
            return Ok(());
        }
        let shard = shards[state.shard_cursor % shards.len()];
        state.shard_cursor = state.shard_cursor.wrapping_add(1);
        let limits = ReadLimits {
            max_sessions: NonZeroU32::MIN,
            max_entries: NonZeroU32::MIN,
            max_bytes: NonZeroU32::new(128 * 1024).ok_or_else(|| err("processor_input_budget"))?,
        };
        let started = tokio::time::Instant::now();
        let measure = self.runtime.measure("inbox_read", None, None, false);
        let result = self.runtime.read_inputs(shard, limits, Duration::ZERO).await;
        if let Some(span) = measure {
            span.finish(result.as_ref().map(|_| ()).map_err(|e| e.code.as_str()));
        }
        let batch = match result
        {
            Ok(batch) => batch,
            Err(error) => {
                for slot in state
                    .slots
                    .values_mut()
                    .filter(|s| s.acquired.ownership.shard == shard)
                {
                    slot.delivery_valid = false;
                }
                self.runtime.rebuild_feed(shard).await?;
                return Err(error);
            }
        };
        let mut repairs = Vec::new();
        // Store every delivered batch before awaiting failure recovery. A failed
        // sibling watch must not discard input whose reader cursor advanced.
        for batch in batch.sessions {
            if let Some(slot) = state.slots.get_mut(&batch.sid) {
                if slot.idle()
                    && slot.input.is_none()
                    && slot.commits_since_yield < self.config.max_commits_per_turn
                {
                    self.observe_read(slot, &batch, started);
                    slot.input = Some(batch);
                    slot.delivery_valid = true;
                } else {
                    slot.delivery_valid = false;
                    slot.reader_paused = true;
                    repairs.push((slot.acquired.ownership.clone(), true));
                }
            }
        }
        for failure in batch.failures {
            if let Some(slot) = state.slots.get_mut(&failure.sid) {
                slot.delivery_valid = false;
                repairs.push((slot.acquired.ownership.clone(), false));
            }
        }
        let mut failure = None;
        for (owner, pause) in repairs {
            let result = if pause {
                self.runtime.pause_inputs(&owner).await
            } else {
                self.runtime.rewatch_inputs(&owner).await
            };
            if let Err(error) = result {
                failure.get_or_insert(error);
            }
        }
        failure.map_or(Ok(()), Err)
    }
    pub(super) async fn io<T>(
        &self,
        future: impl Future<Output = Result<T, StoreError>>,
    ) -> Result<T, RuntimeError> {
        tokio::time::timeout(self.config.request_timeout, future)
            .await
            .map_err(|_| err("store_outcome_unknown"))?
            .map_err(store_error)
    }
}

//! Body-free local gauges. Durable ages survive takeover; unknown ages stay None.
use super::engine::WorkerProcessor;
use bcs_dist_model::{Sid, TimestampMillis};
use bcs_service_api::{
    port::repo::distributed::session::{Checkpoint, TaskPhase},
    types::dist_runtime::RuntimeError,
};
use std::sync::atomic::Ordering;
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResidentTask {
    pub tid: bcs_dist_model::Tid,
    pub phase: &'static str,
    pub age_ms: Option<u64>,
    pub idle_ms: Option<u64>,
    pub over_deadline: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ProcessorObservations {
    /// First assignments confirmed by this processor since startup.
    pub contexts_bound: u64,
    /// Observed conflicting assignments, including retried attempts.
    pub context_conflicts: u64,
    /// Queues released by a confirmed timeout without a terminal event.
    pub cancel_grace_expirations: u64,
    pub resident_sessions: usize,
    pub tasks: Vec<ResidentTask>,
    pub pending_acquisitions: usize,
    pub unknown_commits: usize,
    pub oldest_unknown_millis: Option<u64>,
    pub pending_outboxes: usize,
    pub oldest_outbox_millis: Option<u64>,
    pub outboxes_without_timestamp: usize,
    pub awaiting_results: usize,
    pub oldest_archive_wait_millis: Option<u64>,
    pub cached_dispatch_specs: usize,
    pub cached_reader_handles: usize,
    pub reader_restarts: u64,
    pub scan_io_in_use: Option<usize>,
}
impl WorkerProcessor {
    pub(super) fn observe_context_commit(&self, sid: &Sid, prior: &Checkpoint, next: &Checkpoint) {
        if next.downstream_contexts.len() > prior.downstream_contexts.len() {
            self.contexts_bound.fetch_add(1, Ordering::Relaxed);
        }
        // Confirmation by a terminal event always advances the consumed position.
        if let Some(did) = &prior.pending_cancel_did
            && next.pending_cancel_did.is_none()
            && next.consumed == prior.consumed
        {
            self.cancel_grace_expirations.fetch_add(1, Ordering::Relaxed);
            tracing::warn!(sid = %sid.0, did = %did.0,
                "Cancel grace expired without remote confirmation, released queued work");
        }
    }

    pub async fn observations(&self) -> Result<ProcessorObservations, RuntimeError> {
        let state = self.state.lock().await;
        let now = (self.ports.now)();
        let mut result = ProcessorObservations {
            contexts_bound: self.contexts_bound.load(Ordering::Relaxed),
            context_conflicts: self.context_conflicts.load(Ordering::Relaxed),
            cancel_grace_expirations: self.cancel_grace_expirations.load(Ordering::Relaxed),
            resident_sessions: state.slots.len(),
            pending_acquisitions: self.runtime.state()?.acquisitions.len(),
            cached_reader_handles: self
                .runtime
                .feeds
                .lock()
                .map_err(|_| crate::runtime::err("worker_feed_poisoned"))?
                .len(),
            reader_restarts: self
                .runtime
                .reader_restarts
                .load(Ordering::Relaxed),
            scan_io_in_use: self.ports.scan_budget.io_in_use(),
            ..Default::default()
        };
        for slot in state.slots.values() {
            result.cached_dispatch_specs += slot.dispatch_specs.len();
            if slot.pending.is_some() {
                result.unknown_commits += 1;
                if let Some(at) = slot.pending_since {
                    max_age(
                        &mut result.oldest_unknown_millis,
                        at.elapsed().as_millis().min(u128::from(u64::MAX)) as u64,
                    );
                }
            }
            if (slot.effects_pending || slot.recovering)
                && let Some(batch) = &slot.acquired.envelope.checkpoint.outbox
            {
                result.pending_outboxes += 1;
                if let Some(at) = batch.created_at {
                    max_age(&mut result.oldest_outbox_millis, age(now, at));
                } else {
                    result.outboxes_without_timestamp += 1;
                }
            }
            let head = &slot.acquired.envelope.checkpoint;
            for task in &head.tasks {
                let (idle, published) = slot.progress(&task.tid);
                if !published && (task.phase != TaskPhase::Done || slot.effects_pending || slot.recovering) {
                    let (phase, created, deadline) = super::timing::task_state(head, task, &slot.spec);
                    result.tasks.push(ResidentTask {
                        tid: task.tid.clone(), phase,
                        age_ms: created.filter(|at| *at <= now.0).map(|at| age(now, TimestampMillis(at))),
                        idle_ms: idle.map(|v| v.as_millis() as u64),
                        over_deadline: deadline.is_some_and(|at| at < now.0),
                    });
                }
                if matches!(task.phase, TaskPhase::AwaitingResult { .. }) {
                    result.awaiting_results += 1;
                    if let Some(frozen) = &task.finalization {
                        max_age(
                            &mut result.oldest_archive_wait_millis,
                            age(now, frozen.record.finalized_at),
                        );
                    }
                }
            }
        }
        Ok(result)
    }
}
fn age(now: TimestampMillis, at: TimestampMillis) -> u64 {
    now.0.saturating_sub(at.0).max(0) as u64
}
fn max_age(current: &mut Option<u64>, next: u64) {
    *current = Some(current.map_or(next, |prior| prior.max(next)));
}

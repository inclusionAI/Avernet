use crate::WorkerRuntime;
use bcs_dist_model::{Did, HopTiming, ShardId, Sid, TerminalStatus, Tid, WorkerEpoch};
use bcs_service_api::port::repo::distributed::ownership::{HandoffOutcome, LeaseClaim, Renewal};
use std::{panic::AssertUnwindSafe, time::Duration};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Direction {
    Forward,
    Callback,
    Cancel,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeliveryKind {
    Live,
    Retry,
    Recovery,
}

#[derive(Debug)]
pub struct CommittedStep {
    pub sid: Sid,
    pub tid: Tid,
    pub did: Option<Did>,
    pub shard: ShardId,
    pub epoch: WorkerEpoch,
    pub trace_id: Option<String>,
    pub direction: Direction,
    pub delivery: DeliveryKind,
    pub timing: HopTiming,
    pub inbox_read: Duration,
    pub session_load: Option<Duration>,
    pub runner: Option<Duration>,
    pub commit: Duration,
    pub total: Duration,
    pub cas_retries: u32,
    pub events_emitted: usize,
    pub offloaded: bool,
}

#[derive(Debug)]
pub struct PublishedTask {
    pub sid: Sid,
    pub tid: Tid,
    pub did: Option<Did>,
    pub shard: ShardId,
    pub epoch: WorkerEpoch,
    pub trace_id: Option<String>,
    pub status: TerminalStatus,
    pub reason: &'static str,
    pub queue_wait_ms: Option<u64>,
    pub elapsed_ms: u64,
    pub archive_write: Option<Duration>,
    pub step_count: u32,
    pub dispatch_count: usize,
    pub redeliver_count: u64,
}

#[derive(Debug, Clone, Copy)]
pub enum OwnershipAction {
    Claim,
    Takeover,
    Handoff,
}

#[derive(Debug, Clone, Copy)]
pub enum OwnershipResult {
    Confirmed,
    Conflict,
    Rejected,
    Unknown,
}

#[derive(Debug)]
pub enum WorkerEvent {
    Step(CommittedStep),
    Task(PublishedTask),
    ScanPermit { granted: bool },
    Renewal { outcome: Option<Renewal>, elapsed: Duration },
    Ownership {
        action: OwnershipAction,
        outcome: OwnershipResult,
        shard: ShardId,
        epoch: Option<WorkerEpoch>,
        elapsed: Duration,
    },
}

pub struct WorkerCapacity {
    pub owned_shards: usize,
    pub active_sessions: usize,
}

impl WorkerRuntime {
    pub fn install_observer(&self, observer: impl Fn(WorkerEvent) + Send + Sync + 'static) -> bool {
        self.observer.set(Box::new(observer)).is_ok()
    }

    pub fn capacity(&self) -> Option<WorkerCapacity> {
        let state = self.state().ok()?;
        Some(WorkerCapacity {
            owned_shards: state.shards.len(),
            active_sessions: state.sessions.len(),
        })
    }

    pub(crate) fn observe(&self, event: WorkerEvent) {
        if let Some(observer) = self.observer.get() {
            let _ = std::panic::catch_unwind(AssertUnwindSafe(|| observer(event)));
        }
    }

    pub(crate) fn observe_claim(
        &self,
        shard: ShardId,
        previous: Option<WorkerEpoch>,
        result: Option<&LeaseClaim>,
        elapsed: Duration,
    ) {
        let (outcome, epoch) = match result {
            Some(LeaseClaim::Claimed(claim) | LeaseClaim::AlreadyClaimed(claim)) =>
                (OwnershipResult::Confirmed, Some(claim.owner.epoch)),
            Some(LeaseClaim::Conflict) => (OwnershipResult::Conflict, previous),
            None => (OwnershipResult::Unknown, previous),
        };
        self.observe(WorkerEvent::Ownership {
            action: if previous.is_some() { OwnershipAction::Takeover } else { OwnershipAction::Claim },
            shard, epoch, outcome, elapsed,
        });
    }

    pub(crate) fn observe_handoff(
        &self,
        shard: ShardId,
        previous: WorkerEpoch,
        result: Option<&HandoffOutcome>,
        elapsed: Duration,
    ) {
        let (outcome, epoch) = match result {
            Some(HandoffOutcome::Accepted(record)) => (OwnershipResult::Confirmed, record.claim.owner.epoch),
            Some(HandoffOutcome::Fenced) => (OwnershipResult::Conflict, previous),
            Some(HandoffOutcome::Rejected) => (OwnershipResult::Rejected, previous),
            None => (OwnershipResult::Unknown, previous),
        };
        self.observe(WorkerEvent::Ownership {
            action: OwnershipAction::Handoff, shard, epoch: Some(epoch), outcome, elapsed,
        });
    }
}

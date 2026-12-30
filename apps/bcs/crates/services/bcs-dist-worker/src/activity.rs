//! Optional, synchronous signals for a host's bounded execution metrics.
//! No callbacks run under the runtime state lock. Never await an observer.
use crate::{WorkerRuntime, runtime::Phase};
use bcs_dist_model::{Sid, Tid};
use bcs_service_api::types::dist_runtime::RuntimeError;
use std::{panic::AssertUnwindSafe, sync::atomic::{AtomicU64, Ordering}, time::Duration};
use tokio::time::Instant;

pub(crate) type Listener = Box<dyn Fn(Activity<'_>) + Send + Sync>;

#[derive(Clone, Copy, Debug)]
pub enum Activity<'a> {
    Begin { id: u64, stage: &'static str },
    End {
        id: u64, stage: &'static str, elapsed: Duration,
        sid: Option<&'a Sid>, tid: Option<&'a Tid>, retried: bool,
        /// None means the future was dropped before returning.
        result: Option<Result<(), &'a str>>,
    },
    Task { sid: &'a Sid, tid: &'a Tid, phase: &'static str, created_at_ms: Option<i64> },
    Dispatch { sid: &'a Sid, tid: &'a Tid, did: &'a bcs_dist_model::Did },
    Recovery { sid: &'a Sid, tid: &'a Tid, stage: &'static str },
}

#[derive(Default, Debug)]
pub struct LocalLoad {
    pub running: usize,
    pub recovering: usize,
    pub releasing: usize,
    pub pending_commits: usize,
    pub pending_outboxes: usize,
    pub cold_queue: usize,
    pub retry_sessions: usize,
    pub max_sessions: usize,
    pub ready: bool,
}

fn notify(listener: &Listener, signal: Activity<'_>) {
    let _ = std::panic::catch_unwind(AssertUnwindSafe(|| listener(signal)));
}

pub(crate) struct Measure<'a> {
    listener: &'a Listener,
    id: u64,
    stage: &'static str,
    started: Instant,
    sid: Option<&'a Sid>,
    tid: Option<&'a Tid>,
    retried: bool,
    finished: bool,
}

impl Measure<'_> {
    pub(crate) fn finish(mut self, result: Result<(), &str>) {
        self.finished = true;
        self.report(Some(result));
    }

    fn report(&self, result: Option<Result<(), &str>>) {
        notify(self.listener, Activity::End {
            id: self.id, stage: self.stage, elapsed: self.started.elapsed(),
            sid: self.sid, tid: self.tid, retried: self.retried, result,
        });
    }
}

impl Drop for Measure<'_> {
    fn drop(&mut self) {
        if !self.finished { self.report(None); }
    }
}

impl WorkerRuntime {
    pub fn install_activity_observer(&self, callback: impl Fn(Activity<'_>) + Send + Sync + 'static) -> bool {
        self.activity.set(Box::new(callback)).is_ok()
    }

    pub(crate) fn signal(&self, event: Activity<'_>) {
        if let Some(listener) = self.activity.get() { notify(listener, event); }
    }

    pub(crate) fn measure<'a>(&'a self, stage: &'static str, sid: Option<&'a Sid>,
        tid: Option<&'a Tid>, retried: bool) -> Option<Measure<'a>> {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        let listener = self.activity.get()?;
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        notify(listener, Activity::Begin { id, stage });
        Some(Measure { listener, id, stage, started: Instant::now(), sid, tid, retried, finished: false })
    }

    pub(crate) async fn timed<T>(&self, stage: &'static str, sid: &Sid, retry: bool,
        future: impl Future<Output = Result<T, RuntimeError>>) -> Result<T, RuntimeError> {
        let measured = self.measure(stage, Some(sid), None, retry);
        let result = future.await;
        if let Some(span) = measured {
            span.finish(result.as_ref().map(|_| ()).map_err(|e| e.code.as_str()));
        }
        result
    }

    /// Unlike a readiness probe, this never consults the membership store.
    pub fn local_load(&self) -> Option<LocalLoad> {
        let state = self.state().ok()?;
        let mut load = LocalLoad {
            cold_queue: state.cold.queued(), retry_sessions: state.retries.len(),
            max_sessions: self.config.max_active_sessions, ready: self.ready_locked(&state),
            ..Default::default()
        };
        for session in state.sessions.values() {
            load.pending_outboxes += usize::from(session.pending_effects != 0);
            match session.phase {
                Phase::Running => load.running += 1,
                Phase::Recovering => load.recovering += 1,
                Phase::Releasing => load.releasing += 1,
                Phase::Unknown => load.pending_commits += 1,
                _ => {}
            }
        }
        Some(load)
    }
}

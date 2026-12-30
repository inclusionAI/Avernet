//! Process-local accelerators only. Neither a spec hit nor a pending wake proves discovery.
use super::{StoreInboxProducer, producer::{Inner, WriteGeneration}, storage::invalid};
use bcs_dist_model::{
    AgentEvent, AgentEventKind, Did, HolderEpoch, InputBody, InputEnvelope, SessionSpec, Sid,
};
use bcs_service_api::port::repo::distributed::common::StoreError;
use std::{
    collections::{BTreeSet, VecDeque},
    sync::{Arc, Mutex, Weak},
    time::Duration,
};
use tokio::{sync::Semaphore, time::Instant};

const CAPACITY: usize = 128;
const DELTA_WINDOW: Duration = Duration::from_millis(50);

pub(super) struct Streaming {
    specs: Mutex<VecDeque<Arc<SessionSpec>>>,
    hints: Mutex<DeltaHints>,
    // Includes timers currently doing store IO, not just SIDs waiting to flush.
    timer_slots: Arc<Semaphore>,
}
impl Default for Streaming {
    fn default() -> Self {
        Self {
            specs: Mutex::default(),
            hints: Mutex::default(),
            timer_slots: Arc::new(Semaphore::new(CAPACITY)),
        }
    }
}
#[derive(Default)]
struct DeltaHints {
    streams: VecDeque<(Did, HolderEpoch)>,
    pending: BTreeSet<Sid>,
}

// Dropping a sleeping task (including runtime shutdown) releases the registration.
// Do not keep the producer or its store alive for an optional hint.
struct PendingWake {
    inner: Weak<Inner>,
    writer: Option<Arc<WriteGeneration>>,
    sid: Sid,
    deadline: Instant,
}

enum DeltaWake {
    Leading,
    Covered,
    Trailing(PendingWake),
}

impl PendingWake {
    async fn flush(self) {
        tokio::time::sleep_until(self.deadline).await;
        let Some(inner) = self.inner.upgrade() else { return };
        let sid = self.sid.clone();
        let writer = self.writer.clone();
        // Close the batch before issuing IO: the reader could drain this wake
        // while its write reply is still in flight.
        drop(self);
        let _ = StoreInboxProducer { inner, sessions: None, writer }.wake(&sid).await;
    }
}

impl Drop for PendingWake {
    fn drop(&mut self) {
        if let Some(inner) = self.inner.upgrade()
            && let Ok(mut hints) = inner.streaming.hints.lock()
        {
            hints.pending.remove(&self.sid);
        }
    }
}

impl StoreInboxProducer {
    /// Read through on handoff, eviction or absence. Never cache a caller's proposed spec.
    pub(super) async fn frozen_spec(&self, sid: &Sid) -> Result<Option<Arc<SessionSpec>>, StoreError> {
        let cache = &self.inner.streaming.specs;
        if let Ok(specs) = cache.lock()
            && let Some(spec) = specs.iter().find(|s| &s.sid == sid)
        {
            return Ok((!crate::expiry::elapsed(spec.expires_at_ms, self.inner.clock.now())).then(|| spec.clone()));
        }
        let Some((_, spec)) = self.load::<SessionSpec>(&self.inner.layout.spec(sid)?).await? else {
            return Ok(None);
        };
        if &spec.sid != sid {
            return Err(invalid("stored_spec_sid_mismatch"));
        }
        if crate::expiry::elapsed(spec.expires_at_ms, self.inner.clock.now()) {
            return Ok(None);
        }
        if let Some(sessions) = &self.sessions {
            sessions.deadlines.remember(&spec);
        }
        let spec = Arc::new(spec);
        if let Ok(mut specs) = cache.lock()
            && !specs.iter().any(|s| &s.sid == sid)
        {
            if specs.len() == CAPACITY {
                specs.pop_front();
            }
            specs.push_back(spec.clone());
        }
        Ok(Some(spec))
    }

    pub(super) async fn notify_intermediate(&self, input: &InputEnvelope, known_followup: bool) {
        if let InputBody::Agent { event } = &input.body
            && event.kind == AgentEventKind::ArtifactDelta
        {
            match self.register_delta(&input.sid, event, known_followup) {
                DeltaWake::Covered => return,
                DeltaWake::Trailing(batch) => {
                    // Detached jobs are bounded, including during wake IO. At capacity
                    // this existing caller drives the same timer; other appends can
                    // still join its SID, and there is no overflow task queue.
                    if let Ok(slot) = self.inner.streaming.timer_slots.clone().try_acquire_owned() {
                        tokio::spawn(async move {
                            let _slot = slot;
                            batch.flush().await
                        });
                    } else {
                        batch.flush().await;
                    }
                    return;
                }
                DeltaWake::Leading => {}
            }
        }
        let _ = self.wake(&input.sid).await;
    }

    fn register_delta(&self, sid: &Sid, event: &AgentEvent, known_followup: bool) -> DeltaWake {
        let Ok(mut hints) = self.inner.streaming.hints.lock() else {
            return DeltaWake::Leading;
        };
        if !known_followup
            && !hints
                .streams
                .iter()
                .any(|(d, e)| d == &event.did && *e == event.holder_epoch)
        {
            if hints.streams.len() == CAPACITY {
                hints.streams.pop_front();
            }
            hints.streams.push_back((event.did.clone(), event.holder_epoch));
            return DeltaWake::Leading;
        }
        if !hints.pending.insert(sid.clone()) {
            return DeltaWake::Covered;
        }
        DeltaWake::Trailing(PendingWake {
            inner: Arc::downgrade(&self.inner),
            writer: self.writer.clone(),
            sid: sid.clone(),
            deadline: Instant::now() + DELTA_WINDOW,
        })
    }
}

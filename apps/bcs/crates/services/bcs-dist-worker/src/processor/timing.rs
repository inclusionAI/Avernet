use super::{effects::Publication, engine::{Slot, WorkerProcessor}};
use crate::observer::{CommittedStep, DeliveryKind, Direction, PublishedTask, WorkerEvent};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{
    inbox::SessionBatch,
    session::{Checkpoint, EffectKind, TaskPhase},
};
use std::{collections::BTreeMap, time::Duration};
use tokio::time::Instant;

#[derive(Default)]
pub(super) struct SlotTiming {
    pub read: Option<(Instant, Duration, HopTiming)>,
    pub session_load: Option<Duration>,
    pub runner: Option<Duration>,
    pub attempts: u32,
    tasks: BTreeMap<Tid, TaskTiming>,
}

#[derive(Default)]
struct TaskTiming {
    working_at: Option<TimestampMillis>,
    archive_write: Option<Duration>,
}

impl Slot {
    pub(super) fn trace_id(&self) -> Option<String> {
        let head = &self.acquired.envelope.checkpoint;
        let (checkpoint, next) = if let Some(candidate) = self.pending.as_ref().map(|request| &request.candidate)
            .or_else(|| self.prepared.as_ref().map(|prepared| &prepared.candidate))
        {
            if candidate.consumed != head.consumed {
                let batch = self.input.as_ref()?;
                if candidate.consumed.as_ref() == Some(&batch.read_through) {
                    return batch.entries.first()?.hop.trace_id.clone();
                }
                return None;
            }
            (candidate, 0)
        } else if self.effects_pending || self.recovering {
            (head, self.replay.as_ref().map_or(0, |progress| progress.next))
        } else {
            return None;
        };
        let effect = checkpoint.outbox.as_ref()?.effects.get(next)?;
        let tid = match &effect.kind {
            EffectKind::CreateDispatch { spec } => return spec.hop.trace_id.clone(),
            EffectKind::PublishWorking { event, .. } => return event.hop.trace_id.clone(),
            EffectKind::AppendEvents { events, .. } => return events.first()?.hop.trace_id.clone(),
            EffectKind::PublishSnapshot { snapshot } => &snapshot.tid,
            EffectKind::SaveResult { record } => &record.tid,
            EffectKind::RequestCancel { did, .. } | EffectKind::PushInput { did, .. } =>
                &checkpoint.dispatch_seq.get(did)?.tid,
        };
        checkpoint.tasks.iter().find(|task| &task.tid == tid)?.trace_id.clone()
    }
}

impl WorkerProcessor {
    pub(super) fn observe_read(&self, slot: &mut Slot, batch: &SessionBatch, started: Instant) {
        if self.runtime.observer.get().is_some()
            && let [input] = batch.entries.as_slice()
        {
            slot.timing.read = Some((started, started.elapsed(), input.hop.timing_at((self.ports.now)().0)));
            slot.timing.runner = None;
            slot.timing.attempts = 0;
        }
    }

    pub(super) fn observe_commit(&self, slot: &mut Slot, checkpoint: &Checkpoint) {
        if !slot.timing.tasks.is_empty() {
            slot.timing.tasks.retain(|tid, _| checkpoint.tasks.iter().any(|task| &task.tid == tid));
        }
        let Some(batch) = &slot.input else { return };
        if checkpoint.consumed.as_ref() != Some(&batch.read_through)
            || checkpoint.consumed == slot.acquired.envelope.checkpoint.consumed
        {
            return;
        }
        let ([input], Some((started, inbox_read, timing)), Some(pending)) =
            (batch.entries.as_slice(), slot.timing.read.take(), slot.pending_since)
        else { return };
        let confirmed = Instant::now();
        let total = confirmed.duration_since(started);
        let commit = confirmed.duration_since(pending);
        let owner = &slot.acquired.ownership;
        let (direction, mut did, mut offloaded) = match &input.body {
            InputBody::Agent { event } =>
                (Direction::Callback, Some(event.did.clone()), matches!(event.payload, Payload::Ref(_))),
            InputBody::Cancel { .. } => (Direction::Cancel, None, false),
            InputBody::User { payload } | InputBody::HumanReply { payload, .. } =>
                (Direction::Forward, None, matches!(payload, Payload::Ref(_))),
        };
        let mut events_emitted = 0;
        for effect in checkpoint.outbox.iter().flat_map(|batch| &batch.effects) {
            match &effect.kind {
                EffectKind::CreateDispatch { spec } => {
                    did.get_or_insert_with(|| spec.did.clone());
                    offloaded |= matches!(spec.request, Payload::Ref(_));
                }
                EffectKind::RequestCancel { did: target, .. } => {
                    did.get_or_insert_with(|| target.clone());
                }
                EffectKind::PushInput { did: target, input } => {
                    did.get_or_insert_with(|| target.clone());
                    offloaded |= matches!(input.payload, Payload::Ref(_));
                }
                EffectKind::AppendEvents { events, .. } => {
                    events_emitted += events.len();
                    offloaded |= events.iter().any(|event| matches!(&event.body, OutputBody::Artifact {
                        update: ArtifactUpdate::Upsert { content: Payload::Ref(_) }
                            | ArtifactUpdate::UpsertParts { content: Payload::Ref(_) }
                            | ArtifactUpdate::AppendText { delta: Payload::Ref(_) }
                            | ArtifactUpdate::AppendParts { delta: Payload::Ref(_) }, ..
                    }));
                }
                EffectKind::PublishWorking { snapshot, .. } | EffectKind::PublishSnapshot { snapshot } => {
                    events_emitted += usize::from(matches!(effect.kind, EffectKind::PublishWorking { .. }));
                    offloaded |= matches!(snapshot.content.snapshot, Payload::Ref(_));
                }
                EffectKind::SaveResult { record } => {
                    offloaded |= matches!(record.snapshot, Payload::Ref(_)) || matches!(record.result, Payload::Ref(_));
                }
            }
        }
        let delivery = match &input.body {
            InputBody::Agent { event } if event.holder_epoch.0 != 1 => DeliveryKind::Recovery,
            InputBody::Agent { event } if slot.acquired.envelope.checkpoint.dispatch_seq.get(&event.did)
                .is_some_and(|prior| event.holder_epoch == prior.holder_epoch && event.seq <= prior.sequence)
                => DeliveryKind::Retry,
            _ => DeliveryKind::Live,
        };
        self.runtime.observe(WorkerEvent::Step(CommittedStep {
            sid: owner.sid.clone(), tid: input.tid.clone(), did, shard: owner.shard,
            epoch: owner.owner.epoch, trace_id: input.hop.trace_id.clone(),
            direction, delivery, timing, inbox_read, session_load: slot.timing.session_load.take(),
            runner: slot.timing.runner.take(), commit, total, cas_retries: slot.timing.attempts.saturating_sub(1),
            events_emitted, offloaded,
        }));
    }

    pub(super) fn observe_effect(&self, slot: &mut Slot, effect: &EffectKind, publication: Publication) {
        let snapshot = match (effect, publication) {
            (EffectKind::SaveResult { record }, Publication::Archive(elapsed)) => {
                slot.timing.tasks.entry(record.tid.clone()).or_default().archive_write = Some(elapsed);
                return;
            }
            (EffectKind::PublishWorking { snapshot, .. }, Publication::Output) => {
                slot.timing.tasks.entry(snapshot.tid.clone()).or_default().working_at = Some((self.ports.now)());
                return;
            }
            (EffectKind::AppendEvents { events, .. }, Publication::Output) => {
                if let Some(event) = events.iter().find(|event|
                    matches!(event.body, OutputBody::Status { status: TaskStatus::Working, .. }))
                {
                    slot.timing.tasks.entry(event.tid.clone()).or_default().working_at.get_or_insert_with(|| (self.ports.now)());
                }
                return;
            }
            (EffectKind::PublishSnapshot { snapshot }, Publication::Output) if snapshot.content.result_ref.is_some() => snapshot,
            _ => return,
        };
        let timing = slot.timing.tasks.remove(&snapshot.tid).unwrap_or_default();
        let checkpoint = &slot.acquired.envelope.checkpoint;
        let Some(task) = checkpoint.tasks.iter().find(|task| task.tid == snapshot.tid && task.phase == TaskPhase::Done)
        else { return };
        let Some(finalization) = task.finalization.as_ref() else { return };
        let record = &finalization.record;
        let owner = &slot.acquired.ownership;
        let dispatches = checkpoint.dispatch_seq.iter().filter(|(_, seq)| seq.tid == task.tid);
        let dispatch_count = dispatches.clone().count();
        let did = dispatches.clone().next().map(|(did, _)| did.clone());
        let redeliver_count = dispatches.fold(0u64, |count, (_, seq)|
            count.saturating_add(seq.holder_epoch.0.saturating_sub(1)));
        let since_admission = |time: TimestampMillis| time.0.saturating_sub(snapshot.created_at.0).max(0) as u64;
        self.runtime.observe(WorkerEvent::Task(PublishedTask {
            sid: owner.sid.clone(), tid: task.tid.clone(), did, shard: owner.shard,
            epoch: owner.owner.epoch, trace_id: task.trace_id.clone(), status: record.status,
            reason: super::diagnostics::terminal_reason(record.status, &record.result),
            queue_wait_ms: timing.working_at.map(since_admission),
            elapsed_ms: since_admission((self.ports.now)()), archive_write: timing.archive_write,
            step_count: task.steps, dispatch_count, redeliver_count,
        }));
    }
}

use super::{decision::*, engine::*, lifecycle::*, transitions::*};
use crate::runtime::{err, store_error};
use bcs_dist_model::*;
use bcs_service_api::{
    core::dist_runner::*,
    port::repo::distributed::session::*,
    types::dist_runtime::RuntimeError,
};
use futures::FutureExt;
use std::{collections::BTreeMap, panic::AssertUnwindSafe};

pub(super) enum FrozenDecision {
    Ready(Box<Evaluation>),
    // A bad persisted state/configuration is not evidence against other tasks.
    // Do not let a later timer consume this input after the failed evaluation.
    Paused(&'static str),
}
pub(super) struct Evaluation {
    base: Checkpoint,
    metadata: TaskSnapshot,
    decision: Decision,
    now: TimestampMillis,
    dispatches: BTreeMap<Did, DispatchSpec>,
    display: DisplaySnapshot,
}
impl WorkerProcessor {
    pub(super) async fn prepare(
        &self,
        slot: &mut Slot,
    ) -> Result<Option<(Checkpoint, bool)>, RuntimeError> {
        if slot.evaluation.is_some() {
            return self.finish_evaluation(slot).await.map(Some);
        }
        let base = business_base(&slot.acquired.envelope.checkpoint, slot.completed.as_ref())
            .map_err(store_error)?;
        let before = base.as_ref();
        let spec = slot.spec.as_ref();
        let now = (self.ports.now)();
        if let Some(task) = before
            .tasks
            .iter()
            .find(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        {
            let metadata = self.metadata(slot, spec, &task.tid).await?;
            let completed = slot
                .completed
                .as_ref()
                .ok_or_else(|| err("archive_unconfirmed"))?;
            return archive_confirmed(before, &metadata, now, completed)
                .map(|c| Some((c, true)))
                .map_err(store_error);
        }
        // Only a terminal confirms cancellation. An eligible assignment already
        // delivered for this dispatch gets one turn before the same timer expires.
        let pending = slot.input.as_ref().and_then(|batch| {
            let [input] = batch.entries.as_slice() else { return None };
            let InputBody::Agent { event } = &input.body else { return None };
            (before.pending_cancel_did.as_ref() == Some(&event.did)).then_some((input, event))
        });
        let confirmed_cancel = pending.and_then(|(_, event)| {
            matches!(event.kind, AgentEventKind::Terminal { .. }).then_some(&event.did)
        });
        let pending_binding = pending.and_then(|(input, event)| {
            let AgentEventKind::ContextBound { context_id } = &event.kind else { return None };
            super::context::eligible_binding(before, spec, input, event, context_id)
                .then_some((&event.did, input.hop.enqueued_at_ms))
        });
        if let Some(deadline) = before
            .deadlines
            .iter()
            .filter(|d| d.at <= now)
            .filter(|d| !matches!(&d.kind, DeadlineKind::CancelGrace { did }
                if confirmed_cancel == Some(did)
                    || pending_binding.is_some_and(|(id, at)| id == did && at <= d.at.0)))
            .min_by_key(|d| d.at)
            .cloned()
        {
            let tid = match &deadline.kind {
                DeadlineKind::CancelGrace { did } => {
                    let mut candidate = next_checkpoint(before, slot.completed.as_ref()).map_err(store_error)?;
                    if candidate.pending_cancel_did.as_ref() == Some(did) {
                        candidate.pending_cancel_did = None;
                        candidate.dispatch_seq.remove(did);
                    }
                    candidate.deadlines.retain(|d| d.id != deadline.id);
                    return Ok(Some((candidate, false)));
                }
                DeadlineKind::Task { tid }
                | DeadlineKind::Snapshot { tid }
                | DeadlineKind::Dispatch { tid, .. } => tid,
            };
            if deadline.id == task_timeout_id(tid)
                && before.tasks.iter().any(|t| t.tid == *tid && t.phase == TaskPhase::Queued)
            {
                let metadata = self.metadata(slot, spec, tid).await?;
                return self.expire_task(before, &metadata, now, slot);
            }
            if before
                .tasks
                .iter()
                .any(|t| t.tid == *tid && t.phase == TaskPhase::Running)
            {
                let metadata = self.metadata(slot, spec, tid).await?;
                if deadline.id == task_timeout_id(tid) {
                    return finalize_independently(
                        before,
                        &metadata,
                        TerminalStatus::Failed,
                        "TaskDeadlineExceeded",
                        now,
                        slot.completed.as_ref(),
                    )
                    .map(|c| Some((c, true)))
                    .map_err(store_error);
                }
                let mut base = before.clone();
                if !matches!(deadline.kind, DeadlineKind::Snapshot { .. }) {
                    base.deadline_history
                        .insert(deadline.id.clone(), deadline.clone());
                }
                base.deadlines.retain(|d| d.id != deadline.id);
                if matches!(deadline.kind, DeadlineKind::Snapshot { .. }) {
                    let display = self.display(before, &metadata).await?;
                    return flush_snapshot(
                        before,
                        &metadata,
                        display,
                        now,
                        slot.completed.as_ref(),
                    )
                    .map(|c| Some((c, false)))
                    .map_err(store_error);
                }
                self.evaluate(
                    slot,
                    base,
                    metadata,
                    vec![RunnerInput::Timeout(deadline)],
                    now,
                    false,
                )
                .await?;
                return self.finish_evaluation(slot).await.map(Some);
            }
            let mut candidate =
                next_checkpoint(before, slot.completed.as_ref()).map_err(store_error)?;
            candidate.deadlines.retain(|d| d.id != deadline.id);
            return Ok(Some((candidate, false)));
        }
        if before.pending_cancel_did.is_none()
            && !before.tasks.iter().any(|t| t.phase == TaskPhase::Running)
            && let Some(task) = before.tasks.iter().find(|t| t.phase == TaskPhase::Queued)
        {
            let metadata = self.metadata(slot, spec, &task.tid).await?;
            return self.start_task(slot, before.clone(), metadata, now).await;
        }
        let Some(batch) = &slot.input else {
            return Ok(None);
        };
        if batch.entries.len() > 1 {
            return Err(err("processor_input_batch_bound"));
        }
        let mut base = before.clone();
        base.consumed = Some(batch.read_through.clone());
        let Some(input) = batch.entries.first() else {
            return next_checkpoint(&base, slot.completed.as_ref())
                .map(|c| Some((c, false)))
                .map_err(store_error);
        };
        if input.sid != spec.sid || input.schema_version != INBOX_SCHEMA_VERSION {
            return Err(err("processor_input_scope"));
        }
        if let InputBody::User { payload } = &input.body {
            if !base.tasks.iter().any(|t| t.tid == input.tid) {
                let metadata = self.metadata(slot, spec, &input.tid).await?;
                if matches!(
                    metadata.content.status,
                    TaskStatus::Completed
                        | TaskStatus::Failed
                        | TaskStatus::Canceled
                        | TaskStatus::Rejected
                ) {
                    return next_checkpoint(&base, slot.completed.as_ref())
                        .map(|c| Some((c, false)))
                        .map_err(store_error);
                }
                let maximum =
                    spec.limits
                        .max_queued_tasks
                        .min(metadata.output_limits.max_queued_tasks) as usize;
                let full = base
                    .tasks
                    .iter()
                    .filter(|t| t.phase == TaskPhase::Queued)
                    .count()
                    >= maximum;
                let direct = base.tasks.is_empty() && base.pending_cancel_did.is_none();
                base.tasks.push_back(TaskProgress {
                    trace_id: input.hop.trace_id.clone(),
                    steps: 0,
                    tid: input.tid.clone(),
                    phase: TaskPhase::Queued,
                    input: payload.clone(),
                    result_ref: None,
                    output_limits: metadata.output_limits,
                    output_usage: metadata.output_usage,
                    publication: SnapshotProgress::default(),
                    finalization: None,
                });
                if full {
                    return finalize_independently(
                        &base,
                        &metadata,
                        TerminalStatus::Rejected,
                        "QueueCapacityExceeded",
                        now,
                        slot.completed.as_ref(),
                    )
                    .map(|c| Some((c, true)))
                    .map_err(store_error);
                }
                if direct {
                    return self.start_task(slot, base, metadata, now).await;
                }
                let at = admission_deadline(spec, &metadata)?;
                base.deadlines.push(task_deadline(&metadata.tid, at));
            }
            return next_checkpoint(&base, slot.completed.as_ref())
                .map(|c| Some((c, false)))
                .map_err(store_error);
        }
        if let Some(confirmed) = confirmed_cancel {
            base.pending_cancel_did = None;
            base.dispatch_seq.remove(confirmed);
            base.deadlines.retain(|d| !matches!(&d.kind, DeadlineKind::CancelGrace { did } if did == confirmed));
            return next_checkpoint(&base, slot.completed.as_ref()).map(|c| Some((c, false))).map_err(store_error);
        }
        if let InputBody::Agent { event } = &input.body
            && let AgentEventKind::ContextBound { context_id } = &event.kind
        {
            self.bind_context(&mut base, spec, input, event, context_id).await?;
            return next_checkpoint(&base, slot.completed.as_ref())
                .map(|c| Some((c, false)))
                .map_err(store_error);
        }
        let Some(task) = base.tasks.iter_mut().find(|t| t.tid == input.tid) else {
            return next_checkpoint(&base, slot.completed.as_ref())
                .map(|c| Some((c, false)))
                .map_err(store_error);
        };
        let metadata = self.metadata(slot, spec, &input.tid).await?;
        if matches!(input.body, InputBody::Cancel { .. }) {
            task.trace_id.clone_from(&input.hop.trace_id);
            return finalize_independently(
                &base,
                &metadata,
                TerminalStatus::Canceled,
                "CanceledByUser",
                now,
                slot.completed.as_ref(),
            )
            .map(|c| Some((c, true)))
            .map_err(store_error);
        }
        if task.phase != TaskPhase::Running {
            return next_checkpoint(&base, slot.completed.as_ref())
                .map(|c| Some((c, false)))
                .map_err(store_error);
        }
        let runner_input = match &input.body {
            InputBody::HumanReply {
                waiting_input_id,
                responder,
                payload,
            } => {
                let content = base
                    .view_drafts
                    .get(&input.tid)
                    .unwrap_or(&metadata.content);
                let open = content.detail.waiting.as_ref().is_some_and(|w|
                    &w.input_id == waiting_input_id && w.expires_at_ms.is_none_or(|at| now.0 < at));
                if !open {
                    return next_checkpoint(&base, slot.completed.as_ref())
                        .map(|c| Some((c, false)))
                        .map_err(store_error);
                }
                RunnerInput::HumanReply {
                    input_id: input.input_id.clone(),
                    tid: input.tid.clone(),
                    waiting_input_id: waiting_input_id.clone(),
                    responder: responder.clone(),
                    payload: Payload::Inline(
                        self.references
                            .resolve(payload, PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES)
                            .await
                            .map_err(store_error)?,
                    ),
                }
            }
            InputBody::Agent { event } => {
                let critical = event.kind.reliable();
                let Some(sequence) = base.dispatch_seq.get_mut(&event.did) else {
                    return next_checkpoint(&base, slot.completed.as_ref())
                        .map(|c| Some((c, false)))
                        .map_err(store_error);
                };
                if sequence.tid != input.tid {
                    return Err(err("dispatch_task_identity"));
                }
                if !critical
                    && (event.holder_epoch < sequence.holder_epoch
                        || (event.holder_epoch == sequence.holder_epoch
                            && event.seq <= sequence.sequence))
                {
                    return next_checkpoint(&base, slot.completed.as_ref())
                        .map(|c| Some((c, false)))
                        .map_err(store_error);
                }
                if event.holder_epoch > sequence.holder_epoch
                    || (event.holder_epoch == sequence.holder_epoch
                        && event.seq > sequence.sequence)
                {
                    sequence.holder_epoch = event.holder_epoch;
                    sequence.sequence = event.seq;
                }
                if matches!(event.kind, AgentEventKind::Terminal { .. }) {
                    sequence.terminal_seen = true;
                }
                let mut event = event.clone();
                event.payload = Payload::Inline(
                    self.references
                        .resolve(&event.payload, PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES)
                        .await
                        .map_err(store_error)?,
                );
                if spec.mode_envelope.mode != CollaborationMode::DirectA2a && event.kind == AgentEventKind::Stream
                    && let Payload::Inline(frame) = &event.payload
                    && let Some(update) = frame.get("statusUpdate")
                    && update["status"]["message"]["extensions"].as_array().is_some_and(|uris| uris.iter().any(|uri| uri == THINKING_V1))
                {
                    task.trace_id.clone_from(&input.hop.trace_id);
                    return self.thinking(slot, &base, &metadata, &event, update).await.map(|c| Some((c, false)));
                }
                RunnerInput::Agent {
                    input_id: input.input_id.clone(),
                    tid: input.tid.clone(),
                    event,
                }
            }
            _ => return Err(err("processor_input_kind")),
        };
        task.trace_id.clone_from(&input.hop.trace_id);
        self.evaluate(slot, base, metadata, vec![runner_input], now, false)
            .await?;
        self.finish_evaluation(slot).await.map(Some)
    }
    fn expire_task(
        &self, base: &Checkpoint, metadata: &TaskSnapshot, now: TimestampMillis, slot: &Slot,
    ) -> Result<Option<(Checkpoint, bool)>, RuntimeError> {
        finalize_independently(base, metadata, TerminalStatus::Failed, "TaskDeadlineExceeded",
            now, slot.completed.as_ref()).map(|candidate| Some((candidate, true))).map_err(store_error)
    }

    async fn start_task(
        &self, slot: &mut Slot, mut base: Checkpoint, metadata: TaskSnapshot, now: TimestampMillis,
    ) -> Result<Option<(Checkpoint, bool)>, RuntimeError> {
        let spec = slot.spec.as_ref();
        let deadline = admission_deadline(spec, &metadata)?;
        let timer = task_deadline(&metadata.tid, deadline);
        match base.deadlines.iter().find(|d| d.id == timer.id) {
            Some(queued) if queued != &timer => return Err(err("task_deadline_conflict")),
            Some(_) => {},
            None => base.deadlines.push(timer),
        }
        if now >= deadline {
            return self.expire_task(&base, &metadata, now, slot);
        }
        let task = base.tasks.iter_mut().find(|t| t.tid == metadata.tid && t.phase == TaskPhase::Queued)
            .ok_or_else(|| err("queued_task_missing"))?;
        let payload = self.references.resolve(&task.input, PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES)
            .await.map_err(store_error)?;
        task.phase = TaskPhase::Running;
        let input = RunnerInput::Start { tid: metadata.tid.clone(), deadline, payload: Payload::Inline(payload) };
        self.evaluate(slot, base, metadata, vec![input], now, true).await?;
        self.finish_evaluation(slot).await.map(Some)
    }
    pub(super) async fn metadata(
        &self,
        slot: &Slot,
        spec: &SessionSpec,
        tid: &Tid,
    ) -> Result<TaskSnapshot, RuntimeError> {
        let cached = slot.last_publication.as_ref()
            .filter(|(published_tid, _)| published_tid == tid && !slot.recovering && slot.head_verified)
            .and_then(|(_, seq)| self.ports.tasks.locally_published_snapshot(
                &spec.scope, tid, &slot.acquired.ownership, *seq,
            ));
        let metadata = match cached {
            Some(metadata) => metadata,
            None => self.io(self.ports.tasks.load_snapshot(&spec.scope, tid)).await?
                .ok_or_else(|| err("task_snapshot_missing"))?,
        };
        if metadata.sid != spec.sid || metadata.tid != *tid || metadata.scope != spec.scope {
            return Err(err("task_snapshot_identity"));
        }
        self.ports
            .projection
            .validate_task_limits(&metadata, &metadata.output_limits)
            .map_err(|_| err("frozen_task_limits"))?;
        self.ports
            .projection
            .validate_session_limits(spec, &metadata.output_limits)
            .map_err(|_| err("session_capacity_profile"))?;
        Ok(metadata)
    }
    async fn display(
        &self,
        base: &Checkpoint,
        metadata: &TaskSnapshot,
    ) -> Result<DisplaySnapshot, RuntimeError> {
        let content = base
            .view_drafts
            .get(&metadata.tid)
            .unwrap_or(&metadata.content);
        let value = self
            .references
            .resolve_output(&content.snapshot)
            .await
            .map_err(store_error)?;
        serde_json::from_value(value).map_err(|_| err("display_format"))
    }
    async fn evaluate(
        &self,
        slot: &mut Slot,
        mut base: Checkpoint,
        metadata: TaskSnapshot,
        inputs: Vec<RunnerInput>,
        now: TimestampMillis,
        initialize: bool,
    ) -> Result<(), RuntimeError> {
        let spec = slot.spec.clone();
        let mut dispatches = BTreeMap::new();
        for (did, _) in base
            .dispatch_seq
            .iter()
            .filter(|(_, sequence)| sequence.tid == metadata.tid)
        {
            if dispatches.len() >= metadata.output_limits.max_dispatches as usize {
                return Err(err("dispatch_set_bound"));
            }
            if let Some(cached) = slot.dispatch_specs.get(did) {
                dispatches.insert(did.clone(), cached.clone());
                continue;
            }
            let record = self
                .io(self.ports.dispatch.get(did))
                .await?
                .ok_or_else(|| err("dispatch_missing"))?;
            if record.view.spec.tid != metadata.tid || record.view.spec.sid != spec.sid {
                return Err(err("dispatch_task_identity"));
            }
            // Immutable definitions survive yielding. At most one missing
            // Dispatch read per visit, even with the maximum active set.
            slot.dispatch_specs.insert(did.clone(), record.view.spec);
            return Err(err("processor_preparing"));
        }
        let display = self.display(&base, &metadata).await?;
        let task = base
            .tasks
            .iter_mut()
            .find(|t| t.tid == metadata.tid)
            .ok_or_else(|| err("runner_task_missing"))?;
        // A Runner evaluation may only relay a stream update. Count it for diagnostics.
        task.steps = task.steps.saturating_add(1);
        let config = if let Some(config) = &slot.mode_config {
            config.clone()
        } else {
            // Inline Direct A2A configurations require no directory or database lookup.
            let raw = self.references.resolve(&spec.mode_envelope.payload, PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES)
                .await.map_err(store_error)?;
            match std::panic::catch_unwind(AssertUnwindSafe(|| self.ports.runner.validate_session(&spec, &raw))) {
                Ok(Ok(config)) => {
                    slot.mode_config = Some(config.clone());
                    config
                }
                Ok(Err(error)) => return pause_runner(slot, runner_code(error)),
                Err(_) => return Err(err("runner_panicked")),
            }
        };
        let context = EvaluationContext {
            spec: &spec,
            config: config.as_ref(),
            downstream_contexts: &base.downstream_contexts,
            tid: &metadata.tid,
            now,
        };
        // Only catch the pure plugin call. No external effect or checkpoint write
        // can have occurred, so a recoverable panic may retry from the same head.
        let started = tokio::time::Instant::now();
        let retried = self.runtime.activity.get().is_some() && self.runner_retry(slot, &inputs);
        let measure = self.runtime.measure("runner", Some(&spec.sid), Some(&metadata.tid), retried);
        let result = AssertUnwindSafe(async {
            let state = if initialize {
                self.ports.runner.init(&context).await?
            } else {
                base.runner_state.as_ref().filter(|s| s.tid == metadata.tid)
                    .map(|s| s.state.clone()).ok_or_else(|| RunnerError::CorruptState {
                        code: "runner_state_missing".into(),
                    })?
            };
            self.ports.runner.reduce(&context, &state, &inputs).await
        }).catch_unwind().await;
        if let Some(span) = measure.into_iter().next() {
            span.finish(match &result {
                Ok(Ok(_)) => Ok(()),
                Ok(Err(_)) => Err("runner_error"),
                Err(_) => Err("runner_panicked"),
            });
        }
        let result = result.map_err(|_| err("runner_panicked"))?;
        if slot.input.as_ref().is_some_and(|batch| Some(&batch.read_through) == base.consumed.as_ref()) {
            slot.timing.runner = Some(started.elapsed());
        }
        let decision = match result {
            Ok(decision) => decision,
            Err(RunnerError::InvalidWorkflow { .. }) => {
                let candidate = finalize_independently(&base, &metadata, TerminalStatus::Failed,
                    "RunnerInvalidWorkflow", now, slot.completed.as_ref()).map_err(store_error)?;
                slot.prepared = Some(Prepared { candidate, finalizing: true,
                    id: CommitId(uuid::Uuid::new_v4().to_string()) });
                return Ok(());
            }
            Err(error) => return pause_runner(slot, runner_code(error)),
        };
        // Freeze before any asynchronous reference validation/Blob externalization.
        slot.evaluation = Some(FrozenDecision::Ready(Box::new(Evaluation {
            base,
            metadata,
            decision,
            now,
            dispatches,
            display,
        })));
        Ok(())
    }
    async fn finish_evaluation(&self, slot: &mut Slot) -> Result<(Checkpoint, bool), RuntimeError> {
        if let Some(prepared) = slot.prepared.take() {
            return Ok((prepared.candidate, prepared.finalizing));
        }
        let frozen = match slot.evaluation.as_mut().ok_or_else(|| err("evaluation_missing"))? {
            FrozenDecision::Paused(code) => return Err(err(code)),
            FrozenDecision::Ready(frozen) => frozen,
        };
        if frozen.decision.actions.len() <= frozen.metadata.output_limits.max_actions as usize {
            for action in &mut frozen.decision.actions {
                let payload = match action {
                    ActionIntent::Show { update, .. } => match update {
                        ArtifactUpdate::Document { content, .. } | ArtifactUpdate::Upsert { content } | ArtifactUpdate::UpsertParts { content } => Some(content),
                        ArtifactUpdate::AppendText { delta } | ArtifactUpdate::AppendParts { delta } => Some(delta),
                    },
                    ActionIntent::StartDispatch(spec) => Some(&mut spec.request),
                    ActionIntent::ContinueDispatch { input, .. } => Some(&mut input.payload),
                    ActionIntent::FinishTask { result, .. } => Some(result),
                    _ => None,
                };
                if let Some(payload) = payload
                    && matches!(payload, Payload::Ref(_))
                {
                    *payload = Payload::Inline(
                        self.references
                            .resolve_output(payload)
                            .await
                            .map_err(store_error)?,
                    );
                    // Persist each resolved action in the frozen local Decision;
                    // a slow later reference cannot restart earlier reads/Runner.
                    return Err(err("processor_preparing"));
                }
            }
        }
        let decision = frozen.decision.clone();
        let task = frozen
            .base
            .tasks
            .iter()
            .find(|t| t.tid == frozen.metadata.tid)
            .ok_or_else(|| err("active_task_missing"))?;
        let validation = validate_decision(
            DecisionContext {
                enqueued_at_ms: (self.ports.now)().0,
                spec: &slot.spec,
                task,
                display: &frozen.display,
                dispatches: &frozen.dispatches,
                registered_deadlines: &frozen.base.deadlines,
                deadline_history: &frozen.base.deadline_history,
                dispatch_pool: &self.dispatch_pool,
            },
            decision,
            self.ports.projection.as_ref(),
        );
        let (candidate, finalizing) = match validation {
            Ok(decision) => {
                let finalizing = decision.finish.is_some();
                (
                    apply_decision(
                        &frozen.base,
                        &frozen.metadata,
                        decision,
                        frozen.now,
                        slot.completed.as_ref(),
                    )
                    .map_err(store_error)?,
                    finalizing,
                )
            }
            Err(DecisionFailure::OutputQuota) => (
                finalize_independently(
                    &frozen.base,
                    &frozen.metadata,
                    TerminalStatus::Failed,
                    "OutputQuotaExceeded",
                    frozen.now,
                    slot.completed.as_ref(),
                )
                .map_err(store_error)?,
                true,
            ),
            Err(DecisionFailure::Invalid(_)) => (
                // The base contains only validated input/Task identity and the
                // prior committed state, never any action from the bad decision.
                finalize_independently(&frozen.base, &frozen.metadata, TerminalStatus::Failed,
                    "RunnerInvalidDecision", frozen.now, slot.completed.as_ref()).map_err(store_error)?,
                true,
            ),
            Err(DecisionFailure::UnsafeState(code)) => return pause_runner(slot, code),
        };
        slot.evaluation = None;
        Ok((candidate, finalizing))
    }
}

fn task_deadline(tid: &Tid, at: TimestampMillis) -> Deadline {
    Deadline { id: task_timeout_id(tid), at, kind: DeadlineKind::Task { tid: tid.clone() } }
}
fn admission_deadline(spec: &SessionSpec, metadata: &TaskSnapshot) -> Result<TimestampMillis, RuntimeError> {
    let at = metadata.deadline.ok_or_else(|| err("task_deadline_missing"))?;
    if i64::try_from(spec.limits.task_timeout_millis).ok().and_then(|ms| metadata.created_at.0.checked_add(ms)) != Some(at.0) {
        return Err(err("task_deadline_conflict"));
    }
    Ok(at)
}
fn pause_runner<T>(slot: &mut Slot, code: &'static str) -> Result<T, RuntimeError> {
    slot.evaluation = Some(FrozenDecision::Paused(code));
    Err(err(code))
}
fn runner_code(error: RunnerError) -> &'static str {
    match error {
        RunnerError::CorruptState { .. } => "runner_corrupt_state",
        RunnerError::UnsupportedFormat { .. } => "runner_unsupported_format",
        RunnerError::InvalidWorkflow { .. } => "runner_invalid_workflow",
    }
}

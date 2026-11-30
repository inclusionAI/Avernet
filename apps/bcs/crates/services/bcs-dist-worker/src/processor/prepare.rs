use super::{decision::*, engine::*, lifecycle::*, terminal::StopBarrier, transitions::*};
use crate::runtime::{err, store_error};
use bcs_dist_model::*;
use bcs_service_api::{
    core::dist_runner::*,
    port::repo::distributed::{common::StoreError, session::*},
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
    purpose: CommitPurpose,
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
        let committed = &slot.acquired.envelope.checkpoint;
        if let Some(task) = committed.tasks.iter().find(|task| {
            task.phase == TaskPhase::Done && task_license(committed, &task.tid).is_some()
        }) {
            // The sealed strict Done task belongs to the terminal authority
            // until cold confirmation, not to generic lazy retirement.
            let tid = task.tid.clone();
            let done = committed.clone();
            if self.strict_round_closes(&done, &tid, slot).await? {
                return Ok(None);
            }
            return retire_closed_round(&done, &tid, slot.completed.as_ref())
                .map(|candidate| Some((candidate, false)))
                .map_err(store_error);
        }
        let base = business_base(committed, slot.completed.as_ref()).map_err(store_error)?;
        let before = base.as_ref();
        let spec = slot
            .spec
            .as_ref()
            .ok_or_else(|| err("session_spec_missing"))?;
        let now = (self.ports.now)();
        if let Some(task) = before
            .tasks
            .iter()
            .find(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        {
            let metadata = self.metadata(spec, &task.tid).await?;
            let completed = slot
                .completed
                .as_ref()
                .ok_or_else(|| err("archive_unconfirmed"))?;
            // Licensed strict rounds close through the T7 spine: the stop
            // barrier holds the Done transition until every registered
            // attempt is provably stopped, and the per-task archive is
            // evidence-verified before any authority claim.
            match self.strict_round_prepares_done(
                before, &task.tid, now, completed, &spec.sid, slot.acquired.last_commit.clone(),
            ).await? {
                StopBarrier::Register(candidate) => return Ok(Some((candidate, false))),
                StopBarrier::Waiting => {
                    slot.retry_at = tokio::time::Instant::now() + self.config.retry_delay;
                    return Err(err("processor_preparing"));
                }
                StopBarrier::Ready => {}
            }
            return archive_confirmed(before, &metadata, now, completed)
                .map(|c| Some((c, true)))
                .map_err(store_error);
        }
        // A terminal event already in this delivery confirms the remote dispatch,
        // even if its CancelGrace deadline has become due on the same visit.
        let confirmed_cancel = slot.input.as_ref().and_then(|batch| match batch.entries.as_slice() {
            [InputEnvelope { body: InputBody::Agent { event }, .. }]
                if before.pending_cancel_did.as_ref() == Some(&event.did)
                    && matches!(event.kind, AgentEventKind::Final | AgentEventKind::Error) =>
            {
                Some(&event.did)
            }
            _ => None,
        });
        if let Some(deadline) = before
            .deadlines
            .iter()
            .filter(|d| d.at <= now)
            .filter(|d| !matches!(&d.kind, DeadlineKind::CancelGrace { did } if confirmed_cancel == Some(did)))
            .min_by_key(|d| d.at)
            .cloned()
        {
            let tid = match &deadline.kind {
                DeadlineKind::CancelGrace { did } => {
                    let mut candidate = next_checkpoint(before, slot.completed.as_ref()).map_err(store_error)?;
                    if candidate.pending_cancel_did.as_ref() == Some(did) {
                        candidate.downstream_generation = candidate.downstream_generation.checked_add(1)
                            .ok_or_else(|| err("downstream_generation_exhausted"))?;
                        candidate.pending_cancel_did = None;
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
                let metadata = self.metadata(spec, tid).await?;
                return self.expire_task(before, &metadata, now, slot);
            }
            if before
                .tasks
                .iter()
                .any(|t| t.tid == *tid && t.phase == TaskPhase::Running)
            {
                let metadata = self.metadata(spec, tid).await?;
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
            let metadata = self.metadata(spec, &task.tid).await?;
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
        if input.sid != spec.sid || input.schema_version != 1 {
            return Err(err("processor_input_scope"));
        }
        if let InputBody::User { payload } = &input.body {
            if !base.tasks.iter().any(|t| t.tid == input.tid) {
                let metadata = self.metadata(spec, &input.tid).await?;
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
            base.deadlines.retain(|d| !matches!(&d.kind, DeadlineKind::CancelGrace { did } if did == confirmed));
            return next_checkpoint(&base, slot.completed.as_ref()).map(|c| Some((c, false))).map_err(store_error);
        }
        let Some(task) = base.tasks.iter().find(|t| t.tid == input.tid) else {
            return next_checkpoint(&base, slot.completed.as_ref())
                .map(|c| Some((c, false)))
                .map_err(store_error);
        };
        let metadata = self.metadata(spec, &input.tid).await?;
        if matches!(input.body, InputBody::Cancel { .. }) {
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
                interaction,
                responder,
                payload,
            } => {
                let content = base
                    .view_drafts
                    .get(&input.tid)
                    .unwrap_or(&metadata.content);
                if !content.interactions.iter().any(|i| i.id == *interaction) {
                    return next_checkpoint(&base, slot.completed.as_ref())
                        .map(|c| Some((c, false)))
                        .map_err(store_error);
                }
                RunnerInput::HumanReply {
                    tid: input.tid.clone(),
                    interaction: interaction.clone(),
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
                let critical = matches!(
                    event.kind,
                    AgentEventKind::InputRequired { .. }
                        | AgentEventKind::AuthRequired { .. }
                        | AgentEventKind::Final
                        | AgentEventKind::Error
                );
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
                if matches!(event.kind, AgentEventKind::Final | AgentEventKind::Error) {
                    sequence.terminal_seen = true;
                }
                if matches!(event.kind, AgentEventKind::Thinking) {
                    return self
                        .thinking(slot, &base, &metadata, event)
                        .await
                        .map(|c| Some((c, false)));
                }
                let mut event = event.clone();
                event.payload = match self.references.resolve(&event.payload, PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES).await {
                    Ok(value) => Payload::Inline(value),
                    Err(StoreError::Invalid { code }) if code == "encoded_budget" && task_license(&base, &input.tid).is_some() => {
                        return finalize_independently(&base, &metadata, TerminalStatus::Failed, "NODE_RESULT_TOO_LARGE", now, slot.completed.as_ref())
                            .map(|c| Some((c, true))).map_err(store_error);
                    }
                    Err(error) => return Err(store_error(error)),
                };
                RunnerInput::Agent {
                    tid: input.tid.clone(),
                    event,
                }
            }
            _ => return Err(err("processor_input_kind")),
        };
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

        let spec = slot.spec.as_ref().ok_or_else(|| err("session_spec_missing"))?;
        let task = base.tasks.iter_mut().find(|t| t.tid == metadata.tid && t.phase == TaskPhase::Queued)
            .ok_or_else(|| err("queued_task_missing"))?;
        let strict = if CreationSource::of_sid(&spec.sid) == Some(CreationSource::GroupA2a) {
            // The queued entry is only a stub. The mounted round authority
            // supplies the frozen input and its absolute execution deadline.
            let rounds = self.rounds.as_ref().ok_or_else(|| err("strict_rounds_unconfigured"))?;
            let Payload::Inline(payload) = &task.input else {
                return Err(err("strict_round_stub_missing"));
            };
            let generation = payload.get("generation").and_then(serde_json::Value::as_u64)
                .and_then(std::num::NonZeroU64::new)
                .ok_or_else(|| err("strict_round_stub_missing"))?;
            let key = RoundKey {
                scope: spec.scope.clone(),
                group: crate::admission::group_of(spec).map_err(store_error)?.clone(),
                sid: spec.sid.clone(),
                tid: metadata.tid.clone(),
                generation,
            };
            let view = self.io(rounds.get(&key)).await?
                .ok_or_else(|| err("strict_round_view_missing"))?;
            if view.accepted.input.key != key || view.terminal.is_some() {
                return Err(err("strict_round_view_mismatch"));
            }
            Some(view.accepted.input)
        } else {
            None
        };
        let deadline = match &strict {
            Some(input) => input.execution_deadline,
            None => admission_deadline(spec, &metadata)?,
        };
        let timer = task_deadline(&metadata.tid, deadline);
        match base.deadlines.iter().find(|d| d.id == timer.id) {
            Some(queued) if queued != &timer => return Err(err("task_deadline_conflict")),
            Some(_) => {},
            None => base.deadlines.push(timer),
        }
        if now >= deadline {
            return self.expire_task(&base, &metadata, now, slot);
        }
        let input = match strict {
            Some(input) => RunnerInput::GroupStart { input },
            None => {
                let payload = self.references.resolve(&task.input, PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES)
                    .await.map_err(store_error)?;
                RunnerInput::Start { tid: metadata.tid.clone(), deadline, payload: Payload::Inline(payload) }
            }
        };
        task.phase = TaskPhase::Running;
        self.evaluate(slot, base, metadata, vec![input], now, true).await?;
        self.finish_evaluation(slot).await.map(Some)
    }
    pub(super) async fn metadata(
        &self,
        spec: &SessionSpec,
        tid: &Tid,
    ) -> Result<TaskSnapshot, RuntimeError> {
        let metadata = self
            .io(self.ports.tasks.load_snapshot(&spec.scope, tid))
            .await?
            .ok_or_else(|| err("task_snapshot_missing"))?;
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
        let spec = slot
            .spec
            .clone()
            .ok_or_else(|| err("session_spec_missing"))?;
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
        if task.steps >= spec.limits.max_task_steps {
            let candidate = finalize_independently(
                &base,
                &metadata,
                TerminalStatus::Failed,
                "TaskStepLimitExceeded",
                now,
                slot.completed.as_ref(),
            )
            .map_err(store_error)?;
            slot.prepared = Some(Prepared {
                candidate,
                finalizing: true,
                id: CommitId(uuid::Uuid::new_v4().to_string()),
                purpose: self.ordinary_purpose(slot)?,
            });
            return Ok(());
        }
        task.steps = task
            .steps
            .checked_add(1)
            .ok_or_else(|| err("task_steps_exhausted"))?;
        let purpose = self.ordinary_purpose(slot)?;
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
            downstream_generation: base.downstream_generation,
            tid: &metadata.tid,
            now,
        };
        // Only catch the pure plugin call. No external effect or checkpoint write
        // can have occurred, so a recoverable panic may retry from the same head.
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
        }).catch_unwind().await.map_err(|_| err("runner_panicked"))?;
        let decision = match result {
            Ok(decision) => decision,
            Err(RunnerError::InvalidWorkflow { .. }) => {
                let candidate = finalize_independently(&base, &metadata, TerminalStatus::Failed,
                    "RunnerInvalidWorkflow", now, slot.completed.as_ref()).map_err(store_error)?;
                slot.prepared = Some(Prepared { candidate, finalizing: true,
                    id: CommitId(uuid::Uuid::new_v4().to_string()), purpose });
                return Ok(());
            }
            Err(error) => return pause_runner(slot, runner_code(error)),
        };
        // Freeze before any asynchronous reference validation/Blob externalization.
        slot.evaluation = Some(FrozenDecision::Ready(Box::new(Evaluation {
            purpose,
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
        let purpose = self.ordinary_purpose(slot)?;
        let frozen = match slot.evaluation.as_mut().ok_or_else(|| err("evaluation_missing"))? {
            FrozenDecision::Paused(code) => return Err(err(code)),
            FrozenDecision::Ready(frozen) if frozen.purpose == purpose => frozen,
            FrozenDecision::Ready(_) => {
                slot.evaluation = None;
                return Err(err("processor_preparing"));
            }
        };
        if frozen.decision.actions.len() <= frozen.metadata.output_limits.max_actions as usize {
            for action in &mut frozen.decision.actions {
                let payload = match action {
                    ActionIntent::Show { update, .. } => match update {
                        ArtifactUpdate::Upsert { content } | ArtifactUpdate::UpsertParts { content } => Some(content),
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
        // The sealed license, not the Runner/body, supplies the history binding.
        let spec = slot.spec.as_ref().ok_or_else(|| err("session_spec_missing"))?;
        let decision = frozen.decision.clone();
        let task = frozen
            .base
            .tasks
            .iter()
            .find(|t| t.tid == frozen.metadata.tid)
            .ok_or_else(|| err("active_task_missing"))?;
        let validation = validate_decision(
            DecisionContext {
                spec: slot
                    .spec
                    .as_ref()
                    .ok_or_else(|| err("session_spec_missing"))?,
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
        // A valid group result can grow the speculative FSM state past its
        // budget. Discard that decision (including any successor dispatch),
        // and use the ordinary failed-task stop barrier. Stored state and
        // untrusted/corrupt runner errors retain their isolation semantics.
        let validation = match validation {
            Err(DecisionFailure::UnsafeState("runner_state_bound"))
                if task_license(&frozen.base, &task.tid).is_some() => Err(DecisionFailure::OutputQuota),
            other => other,
        };
        let (mut candidate, finalizing) = match validation {
            Ok(mut decision) => {
                if let Some(license) = task_license(&frozen.base, &frozen.metadata.tid) {
                    for effect in &mut decision.effects {
                        if let EffectKind::CreateDispatch { spec: call } = effect {
                            let mode = crate::admission::config_of(spec).map_err(store_error)?;
                            let binding = mode.participants.iter().find(|p| p.node == call.source && p.agent == call.agent && p.isolated_memory)
                                .ok_or_else(|| err("group_dispatch_binding"))?;
                            call.node_history = Some(DispatchHistory { query_by_task:binding.query_by_task, query_by_request:binding.query_by_request, round:license.round_key(), workflow:mode.workflow,
                                source:call.source.clone(), agent:call.agent.clone(), binding_version:binding.binding_version.clone(),
                                isolated_memory:binding.isolated_memory, cut_manifest:license.history_cut.clone().ok_or_else(|| err("group_history_cut_missing"))? });
                        }
                    }
                }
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
        if finalizing && let Some(license) = task_license(&frozen.base, &task.tid)
            && !self.public_result_fits(&candidate, &task.tid, &license).await?
        {
            candidate = finalize_independently(&frozen.base, &frozen.metadata, TerminalStatus::Failed,
                "PUBLIC_RESULT_TOO_LARGE", frozen.now, slot.completed.as_ref()).map_err(store_error)?;
        }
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

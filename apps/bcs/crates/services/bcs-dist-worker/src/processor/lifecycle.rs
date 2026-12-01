//! Runner-independent terminal transitions share the ordinary archive protocol.
use super::{
    effects::CompletedEffects,
    transitions::{install_effects, next_checkpoint, terminal_authority_state},
};
use bcs_dist_encoding::{digest_fields, hex_of};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::*, session::*};

pub(super) fn finalize_independently(
    before: &Checkpoint,
    metadata: &TaskSnapshot,
    status: TerminalStatus,
    reason: &'static str,
    now: TimestampMillis,
    completed: Option<&CompletedEffects>,
) -> Result<Checkpoint, StoreError> {
    let mut candidate = next_checkpoint(before, completed)?;
    let task = candidate
        .tasks
        .iter_mut()
        .find(|task| task.tid == metadata.tid)
        .ok_or_else(|| invalid("finalizer_task_missing"))?;
    if !matches!(task.phase, TaskPhase::Running | TaskPhase::Queued)
        || task.finalization.is_some()
        || task.output_limits != metadata.output_limits
    {
        return Err(invalid("finalizer_frozen_task"));
    }
    let content = candidate
        .view_drafts
        .get(&task.tid)
        .unwrap_or(&metadata.content);
    let record = FinalTaskRecord {
        schema_version: 1,
        scope: metadata.scope.clone(),
        sid: metadata.sid.clone(),
        tid: task.tid.clone(),
        status,
        snapshot: content.snapshot.clone(),
        result: Payload::Inline(serde_json::json!({"code":reason})),
        source_commit: candidate.commit_seq,
        finalized_at: now,
    };
    let identity = digest_fields(&[
        b"independent-finalize:v1",
        metadata.tid.0.as_bytes(),
        &candidate.commit_seq.0.to_be_bytes(),
        reason.as_bytes(),
    ]);
    let operation_id = RequestId(format!("finalize-{}", hex_of(&identity)));
    task.phase = TaskPhase::AwaitingResult { status };
    task.finalization = Some(TaskFinalization {
        operation_id: operation_id.clone(),
        record: record.clone(),
        terminal_event_id: None,
        terminal_published: false,
    });
    // Independent finals of a licensed round keep the frozen authority
    // markers; the spine owns them until the cold proof transferred.
    if let Some(previous) = before
        .runner_state
        .as_ref()
        .filter(|state| state.tid == metadata.tid)
    {
        candidate.runner_state = terminal_authority_state(Some(previous))
            .map(|state| TaskRunnerState {
                tid: metadata.tid.clone(),
                state,
            });
    }
    let mut effects = Vec::new();
    for (did, _) in candidate
        .dispatch_seq
        .iter()
        .filter(|(_, sequence)| sequence.tid == metadata.tid && !sequence.terminal_seen)
    {
        let identity = digest_fields(&[
            b"finalizer-cancel:v1",
            operation_id.0.as_bytes(),
            did.0.as_bytes(),
        ]);
        effects.push(EffectKind::RequestCancel {
            did: did.clone(),
            intent: CancelIntent {
                request_id: RequestId(format!("cancel-{}", hex_of(&identity))),
                reason: Some(reason.into()),
            },
        });
    }
    effects.push(EffectKind::SaveResult { record });
    install_effects(&mut candidate, &metadata.sid, effects)?;
    Ok(candidate)
}

/// Same-sequence, local-only view. A quiescent visit may discard this view;
/// only a subsequent business transition advances the sequence and persists it.
/// Isolation keeps its explicit retirement step under its original protocol.
pub(super) fn business_base<'a>(
    before: &'a Checkpoint,
    completed: Option<&CompletedEffects>,
) -> Result<std::borrow::Cow<'a, Checkpoint>, StoreError> {
    if !before.tasks.iter().any(|task| task.phase == TaskPhase::Done) {
        return Ok(std::borrow::Cow::Borrowed(before));
    }
    let batch = before.outbox.as_ref().filter(|batch| completed.is_some_and(|proof|
        proof.matches(batch) && batch.source_commit == before.commit_seq
    )).ok_or_else(|| invalid("terminal_proof_missing"))?;
    let mut done = Vec::new();
    for task in before.tasks.iter().filter(|task| task.phase == TaskPhase::Done) {
        let finalization = task.finalization.as_ref().ok_or_else(|| invalid("terminal_proof_missing"))?;
        let id = finalization.terminal_event_id.ok_or_else(|| invalid("terminal_proof_missing"))?;
        let reference = task.result_ref.as_ref().ok_or_else(|| invalid("terminal_proof_missing"))?;
        let record = &finalization.record;
        // A matching *empty* or unrelated completed batch does not prove this
        // task's terminal publication. Archive identity was frozen by the prior
        // AwaitingResult -> Done CAS; both terminal writes reverify that archive.
        let appended = batch.effects.iter().any(|effect| matches!(&effect.kind,
            EffectKind::AppendEvents { events, .. } if events.iter().any(|e| e.id == id
                && e.tid == task.tid && matches!(&e.body, OutputBody::Terminal {status, result_ref}
                    if *status == record.status && result_ref == reference))));
        let published = batch.effects.iter().any(|effect| matches!(&effect.kind,
            EffectKind::PublishSnapshot { snapshot } if snapshot.tid == task.tid
                && snapshot.sid == record.sid && snapshot.scope == record.scope
                && snapshot.source_commit == id.commit && snapshot.snapshot_event_id == Some(id)
                && snapshot.content.status == super::transitions::terminal_status(record.status)
                && snapshot.content.result_ref.as_ref() == Some(reference)));
        if record.tid != task.tid || id.commit != batch.source_commit || !appended || !published {
            return Err(invalid("terminal_proof_missing"));
        }
        done.push(task.tid.clone());
    }
    let mut candidate = before.clone();
    discard_done(&mut candidate, &done);
    Ok(std::borrow::Cow::Owned(candidate))
}

/// Strict retirement follows cold confirmation, not replay of the generic
/// Terminal/snapshot batch. Preserve the closed license and feed obligations.
pub(super) fn retire_closed_round(
    before: &Checkpoint, tid: &Tid, completed: Option<&CompletedEffects>,
) -> Result<Checkpoint, StoreError> {
    let mut candidate = next_checkpoint(before, completed)?;
    discard_done(&mut candidate, std::slice::from_ref(tid));
    Ok(candidate)
}

fn discard_done(candidate: &mut Checkpoint, done: &[Tid]) {
    candidate.tasks.retain(|task| !done.contains(&task.tid));
    candidate
        .deadline_history
        .retain(|_, deadline| match &deadline.kind {
            DeadlineKind::CancelGrace { .. } => false,
            DeadlineKind::Task { tid }
            | DeadlineKind::Snapshot { tid }
            | DeadlineKind::Dispatch { tid, .. } => !done.contains(tid),
        });
    candidate.view_drafts.retain(|tid, _| !done.contains(tid));
    candidate
        .dispatch_seq
        .retain(|_, sequence| !done.contains(&sequence.tid));
}

pub(super) fn retire_published(
    before: &Checkpoint, completed: Option<&CompletedEffects>,
) -> Result<Checkpoint, StoreError> {
    next_checkpoint(business_base(before, completed)?.as_ref(), completed)
}
fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}

pub(super) fn task_timeout_id(tid: &Tid) -> DeadlineId {
    let digest = digest_fields(&[b"task-deadline:v1", tid.0.as_bytes()]);
    DeadlineId(format!("task-{}", hex_of(&digest)))
}

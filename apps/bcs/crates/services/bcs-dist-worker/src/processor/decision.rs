use super::encoding::encoded_size;
use super::terminal_output::Confirmation;
use bcs_dist_model::*;
use bcs_service_api::{
    core::{dist_projection::*, dist_runner::*},
    port::repo::distributed::session::*,
};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, PartialEq, Eq)]
pub(super) enum DecisionFailure {
    OutputQuota,
    Invalid(&'static str),
    UnsafeState(&'static str),
}
pub(super) struct DecisionContext<'a> {
    pub enqueued_at_ms: i64,
    pub spec: &'a SessionSpec,
    pub task: &'a TaskProgress,
    pub display: &'a DisplaySnapshot,
    pub dispatches: &'a BTreeMap<Did, DispatchSpec>,
    pub deadline_history: &'a BTreeMap<DeadlineId, Deadline>,
    pub registered_deadlines: &'a [Deadline],
    pub dispatch_pool: &'a PoolId,
}
pub(super) struct ValidatedDecision {
    pub hop: HopMetadata,
    pub next_state: RunnerState,
    pub display: DisplaySnapshot,
    pub usage: OutputUsage,
    pub events: Vec<OutputBody>,
    pub effects: Vec<EffectKind>,
    pub detail: Option<StatusDetail>,
    pub finish: Option<(TerminalStatus, Payload)>,
    pub deadlines: Vec<Deadline>,
    pub status: Option<TaskStatus>,
}

/// Build only local values. No state, input coverage or effect becomes visible
/// until every action and the complete display candidate has passed validation.
pub(super) fn validate_decision(
    context: DecisionContext<'_>,
    decision: Decision,
    projection: &dyn OutputProjectionCoreService,
) -> Result<ValidatedDecision, DecisionFailure> {
    let limits = &context.task.output_limits;
    let hop = HopMetadata::new(context.enqueued_at_ms, context.task.trace_id.clone());
    projection
        .validate_limits(limits)
        .map_err(projection_error)?;
    if context.task.phase != TaskPhase::Running || context.task.finalization.is_some() {
        return Err(DecisionFailure::UnsafeState("runner_task_phase"));
    }
    // A terminal status supplies fields for FinishTask, without its own event.
    let terminal_detail = decision.actions.iter().any(|a| matches!(a, ActionIntent::ReportStatus {
        status: TaskStatus::Completed | TaskStatus::Canceled | TaskStatus::Rejected | TaskStatus::Failed, .. }));
    if decision.actions.len() > limits.max_actions as usize + usize::from(terminal_detail) {
        return Err(DecisionFailure::OutputQuota);
    }
    if encoded_size(&decision.next_state, limits.max_runner_state_bytes as usize).is_none() {
        return Err(DecisionFailure::Invalid("runner_state_bound"));
    }
    if decision.next_deadlines.len() > limits.max_actions as usize {
        return Err(DecisionFailure::Invalid("deadline_count"));
    }
    let mut changes = Vec::new();
    let mut events = Vec::new();
    let mut effects = Vec::new();
    let mut status_change = None;
    let mut detail = None;
    let mut finish = None;
    let mut terminal_report = None;
    let mut created = BTreeSet::new();
    let confirmation = match (&context.spec.mode_envelope.mode, decision.actions.last()) {
        (CollaborationMode::DirectA2a, Some(ActionIntent::FinishTask { status: TerminalStatus::Completed, .. })) => Confirmation::Final,
        (CollaborationMode::DirectA2a, _) => Confirmation::Committed,
        _ => Confirmation::Forbidden,
    };
    for action in decision.actions {
        if finish.is_some() {
            return Err(DecisionFailure::Invalid("action_after_finish"));
        }
        match action {
            ActionIntent::Observe { tid, content } => {
                task_identity(&context, &tid)?;
                payload(&content, limits)?;
                events.push(OutputBody::Observation { content });
            }
            ActionIntent::SetTaskMetadata { tid, metadata } => {
                task_identity(&context, &tid)?;
                payload(&metadata, limits)?;
                if detail.is_some() {
                    return Err(DecisionFailure::Invalid("multiple_status_actions"));
                }
                detail = Some(StatusDetail { task_metadata: Some(metadata), ..Default::default() });
            }
            ActionIntent::ReportStatus { tid, status, detail: update } => {
                task_identity(&context, &tid)?;
                if status_change.is_some() || detail.is_some() {
                    return Err(DecisionFailure::Invalid("multiple_status_actions"));
                }
                match (status, update.waiting.as_ref()) {
                    (TaskStatus::InputRequired, Some(wait)) if wait.mode != WaitingMode::Authorization => identity(&wait.input_id.0, limits)?,
                    (TaskStatus::AuthRequired, Some(wait)) if wait.mode == WaitingMode::Authorization => identity(&wait.input_id.0, limits)?,
                    (TaskStatus::InputRequired | TaskStatus::AuthRequired, _) | (_, Some(_)) => {
                        return Err(DecisionFailure::Invalid("invalid_waiting_state"));
                    }
                    _ => {}
                }
                if let Some(reply) = &update.reply { identity(&reply.0, limits)?; }
                for value in update.update.iter().chain(&update.task_metadata) { payload(value, limits)?; }
                if matches!(status, TaskStatus::Submitted | TaskStatus::Working | TaskStatus::InputRequired | TaskStatus::AuthRequired) {
                    events.push(OutputBody::Status { status, detail: update.clone() });
                    status_change = Some(status);
                } else {
                    terminal_report = Some(status);
                }
                detail = Some(update);
            }
            ActionIntent::Show {
                tid,
                source,
                artifact_id,
                class,
                completion,
                update,
            } => {
                task_identity(&context, &tid)?;
                super::terminal_output::record(context.display, &mut changes, &mut events,
                    ArtifactChange { source, artifact_id, class, completion, update }, confirmation)?;
            }
            ActionIntent::CompleteArtifact { tid, source, artifact_id, class } => {
                task_identity(&context, &tid)?;
                super::terminal_output::complete(context.display, &mut changes, &mut events,
                    source, artifact_id, class)?;
            }
            ActionIntent::StartDispatch(mut request) => {
                task_identity(&context, &request.tid)?;
                identity(&request.did.0, limits)?;
                if request.schema_version != DISPATCH_SCHEMA_VERSION
                    || request.sid != context.spec.sid
                    || !request.did.0.starts_with(&format!("{}.", context.task.tid.0))
                    || request.attempt == 0
                    || !created.insert(request.did.clone())
                    || context.dispatches.contains_key(&request.did)
                {
                    return Err(DecisionFailure::Invalid("dispatch_identity"));
                }
                if context.dispatches.len() + created.len() > limits.max_dispatches as usize {
                    return Err(DecisionFailure::Invalid("dispatch_count"));
                }
                identity(&request.source.0, limits)?;
                if let Some(downstream) = &request.downstream_context {
                    identity(downstream, limits)?;
                }
                if !context.spec.authorized_agents.iter().any(|binding| binding.agent == request.agent) {
                    return Err(DecisionFailure::Invalid("dispatch_binding"));
                }
                identity(&context.dispatch_pool.0, limits)?;
                payload(&request.request, limits)?;
                // The Worker is the authority even for a plugin that proposes a
                // later deadline. Freeze the actual Task timer into every call.
                let id = super::lifecycle::task_timeout_id(&request.tid);
                let deadline = context.registered_deadlines.iter().find(|d| d.id == id
                    && matches!(&d.kind, DeadlineKind::Task { tid } if tid == &request.tid))
                    .ok_or(DecisionFailure::UnsafeState("task_deadline_missing"))?;
                request.deadline = deadline.at;
                effects.push(EffectKind::CreateDispatch {
                    spec: request.route(context.dispatch_pool.clone(), hop.clone()),
                });
            }
            ActionIntent::CancelDispatch { did, intent } => {
                dispatch(&context, &did, &created)?;
                identity(&intent.request_id.0, limits)?;
                if let Some(reason) = &intent.reason {
                    identity(reason, limits)?;
                }
                if encoded_size(&intent, 4096).is_none() {
                    return Err(DecisionFailure::Invalid("cancel_bound"));
                }
                effects.push(EffectKind::RequestCancel { did, intent });
            }
            ActionIntent::ContinueDispatch { did, input } => {
                dispatch(&context, &did, &created)?;
                identity(&input.input_id.0, limits)?;
                identity(&input.business_digest.0, limits)?;
                if input.seq.0 == 0 {
                    return Err(DecisionFailure::Invalid("dispatch_input_sequence"));
                }
                payload(&input.payload, limits)?;
                effects.push(EffectKind::PushInput { did, input });
            }
            ActionIntent::FinishTask {
                tid,
                status,
                result,
            } => {
                task_identity(&context, &tid)?;
                payload(&result, limits).map_err(|_| DecisionFailure::OutputQuota)?;
                finish = Some((status, result));
            }
        }
    }
    if let Some(reported) = terminal_report
        && finish.as_ref().is_none_or(|(status, _)| TaskStatus::from(*status) != reported)
    {
        return Err(DecisionFailure::Invalid("terminal_report_mismatch"));
    }
    let mut deadline_ids = BTreeSet::new();
    for deadline in &decision.next_deadlines {
        identity(&deadline.id.0, limits)?;
        if context
            .deadline_history
            .get(&deadline.id)
            .is_some_and(|prior| prior != deadline)
            || !deadline_ids.insert(&deadline.id)
            || context
                .registered_deadlines
                .iter()
                .any(|prior| prior.id == deadline.id && prior != deadline)
        {
            return Err(DecisionFailure::Invalid("deadline_identity_conflict"));
        }
        match &deadline.kind {
            DeadlineKind::Task { tid } if *tid == context.task.tid => {}
            DeadlineKind::Dispatch { tid, did } if *tid == context.task.tid => {
                dispatch(&context, did, &created)?;
            }
            _ => return Err(DecisionFailure::Invalid("deadline_scope")),
        }
    }
    let new_occurrences = decision
        .next_deadlines
        .iter()
        .filter(|d| !context.deadline_history.contains_key(&d.id))
        .count();
    if context
        .deadline_history
        .len()
        .saturating_add(new_occurrences)
        > 256
    {
        return Err(DecisionFailure::Invalid("deadline_history_capacity"));
    }
    let output = projection.project_candidate(context.display, context.task.output_usage, &changes, limits)
        .map_err(projection_error)?;
    if matches!(finish, Some((TerminalStatus::Completed, _)))
        && output.snapshot.units.iter().any(|unit| unit.completion == ArtifactCompletion::InProgress)
    {
        return Err(DecisionFailure::Invalid("artifact_unfinished"));
    }
    Ok(ValidatedDecision {
        hop,
        next_state: decision.next_state,
        display: output.snapshot,
        usage: output.usage,
        events,
        effects,
        detail,
        finish,
        deadlines: decision.next_deadlines,
        status: status_change,
    })
}

fn task_identity(context: &DecisionContext<'_>, tid: &Tid) -> Result<(), DecisionFailure> {
    if *tid != context.task.tid {
        return Err(DecisionFailure::Invalid("action_task_scope"));
    }
    Ok(())
}
fn identity(value: &str, limits: &OutputLimits) -> Result<(), DecisionFailure> {
    if value.is_empty() || encoded_size(&value, limits.max_identity_bytes as usize).is_none() {
        return Err(DecisionFailure::Invalid("action_identity"));
    }
    Ok(())
}
fn dispatch(
    context: &DecisionContext<'_>,
    did: &Did,
    created: &BTreeSet<Did>,
) -> Result<(), DecisionFailure> {
    if !created.contains(did)
        && !context
            .dispatches
            .get(did)
            .is_some_and(|spec| spec.tid == context.task.tid && spec.sid == context.spec.sid)
    {
        return Err(DecisionFailure::Invalid("action_dispatch_scope"));
    }
    Ok(())
}
fn payload(payload: &Payload, limits: &OutputLimits) -> Result<(), DecisionFailure> {
    let valid = match payload {
        Payload::Inline(_) => true,
        Payload::Ref(reference) => {
            encoded_size(reference, limits.max_reference_metadata_bytes as usize).is_some()
        }
    };
    if !valid {
        return Err(DecisionFailure::Invalid("action_payload_bound"));
    }
    Ok(())
}
fn projection_error(error: ProjectionError) -> DecisionFailure {
    match error {
        ProjectionError::OutputQuotaExceeded { .. } => DecisionFailure::OutputQuota,
        ProjectionError::InvalidArtifact { code } => DecisionFailure::Invalid(code),
        ProjectionError::UnresolvedReference => DecisionFailure::Invalid("unresolved_output"),
        _ => DecisionFailure::UnsafeState("persisted_output_invalid"),
    }
}

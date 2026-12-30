//! Admission rules: who may admit what, and when.
//!
//! | Input | Check | Failure |
//! | --- | --- | --- |
//! | new session | spec and task carry the caller's scope | `ScopeMismatch` |
//! | new task, existing session | the session exists in the caller's scope | `NotFound` / `ScopeMismatch` |
//! | reply | the task is in the caller's scope and this session, waits for input, and the interaction is open | `NotFound` / `ScopeMismatch` / `InvalidTransition` |
//! | cancel | the task is in the caller's scope and not finished | `NotFound` / `ScopeMismatch` / `InvalidTransition` |
//!
//! The write order itself belongs to the `InboxProducerPort` provider.

use crate::DistGatewayCore;
use crate::error::{admit_error, read_error};
use bcs_dist_model::*;
use bcs_service_api::core::dist_gateway::*;
use bcs_service_api::port::repo::distributed::inbox::AdmitOutcome;
use bcs_service_api::port::repo::distributed::task_feed::RestoredTask;

pub(crate) async fn admit(
    core: &DistGatewayCore,
    scope: &TaskScope,
    command: AdmitTaskCommand,
) -> Result<CoreAdmission, DistGatewayCoreError> {
    check(core, scope, &command).await?;
    let input_id = command.input.input_id.clone();
    let kind = input_kind(&command.input.body);
    let new_session = command.create_session.is_some();
    match core.inbox.admit(scope, command).await {
        Ok(AdmitOutcome::Accepted(receipt)) => {
            if kind == "user" && let Some(callback) = &core.admitted {
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| callback(&receipt)));
            }
            Ok(admitted(receipt, kind, "accepted", new_session))
        }
        Ok(AdmitOutcome::Duplicate(receipt)) => Ok(admitted(receipt, kind, "duplicate", new_session)),
        Ok(AdmitOutcome::ContentConflict) => Err(DistGatewayCoreError::ContentConflict),
        Err(error) => Err(admit_error(error, &input_id)),
    }
}

async fn check(
    core: &DistGatewayCore,
    scope: &TaskScope,
    command: &AdmitTaskCommand,
) -> Result<(), DistGatewayCoreError> {
    let input = &command.input;
    match (&command.create_session, command.start_task) {
        (Some(_), true) => starts_work(&input.body),
        (Some(_), false) => Err(DistGatewayCoreError::InvalidTransition),
        (None, true) => {
            match core.sessions.get_spec(&input.sid).await.map_err(read_error)? {
                Some(spec) if &spec.scope == scope => starts_work(&input.body),
                Some(_) => Err(DistGatewayCoreError::ScopeMismatch),
                None => Err(DistGatewayCoreError::NotFound),
            }
        }
        (None, false) => existing_task(core, scope, input).await,
    }
}

/// The first hop of a task trace: tid -> sid -> shard (the Worker owning it).
fn admitted(receipt: AdmissionReceipt, kind: &'static str, result: &'static str, new_session: bool) -> CoreAdmission {
    tracing::info!(tid = %receipt.tid.0, sid = %receipt.sid.0, shard = receipt.sid.shard().ok().map(|s| s.0),
        input_id = %receipt.input_id.0, kind, result, new_session, "Gateway task admission recorded");
    CoreAdmission(receipt)
}

/// The input's kind for logs; never its payload.
fn input_kind(body: &InputBody) -> &'static str {
    match body {
        InputBody::User { .. } => "user",
        InputBody::HumanReply { .. } => "human_reply",
        InputBody::Cancel { .. } => "cancel",
        InputBody::Agent { .. } => "agent",
    }
}

/// Only a user message starts a task.
fn starts_work(body: &InputBody) -> Result<(), DistGatewayCoreError> {
    match body {
        InputBody::User { .. } => Ok(()),
        _ => Err(DistGatewayCoreError::InvalidTransition),
    }
}

/// An input for a task that already exists: a reply or a cancel.
async fn existing_task(
    core: &DistGatewayCore,
    scope: &TaskScope,
    input: &InputEnvelope,
) -> Result<(), DistGatewayCoreError> {
    let view = match core.tasks.restore(scope, &input.tid).await.map_err(read_error)? {
        None => return Err(DistGatewayCoreError::NotFound),
        // A finished task takes no further input.
        Some(RestoredTask::Final(_)) => return Err(DistGatewayCoreError::InvalidTransition),
        Some(RestoredTask::Live { view, .. }) => view,
    };
    if view.sid != input.sid {
        return Err(DistGatewayCoreError::ScopeMismatch);
    }
    match &input.body {
        InputBody::Cancel { .. } => Ok(()),
        InputBody::HumanReply { waiting_input_id, .. } => {
            let waiting = matches!(
                view.content.status,
                TaskStatus::InputRequired | TaskStatus::AuthRequired
            );
            let open = view.content.detail.waiting.as_ref().is_some_and(|w| &w.input_id == waiting_input_id);
            if waiting && open {
                Ok(())
            } else {
                Err(DistGatewayCoreError::InvalidTransition)
            }
        }
        // A plain user message needs a new task; agent events are not Gateway inputs.
        InputBody::User { .. } | InputBody::Agent { .. } => {
            Err(DistGatewayCoreError::InvalidTransition)
        }
    }
}

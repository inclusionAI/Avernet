//! Session selection and sender authorization shared by Group send paths.
use super::*;

/// F4 parity for the NON-managed path (review R1): when the queue
/// admission did not select a Session but eventing persistence
/// WILL anchor this message to one (eventing-enabled
/// Chat/ManagerWorker send), resolve the SAME Session up front —
/// the exact lookup `try_persist_group_message` performs — so the
/// sender-membership gate below sees the actual write target and
/// the resolved id flows unchanged to routing, persistence and
/// delivery. Group-only sends (no eventing, or a StateMachine
/// Group, whose persistence never anchors to a Session) resolve
/// to `None` and keep their legacy shape. Without any Running
/// Session the eventing contract fails closed with the same error
/// persistence would raise — before ANY side effect, not after.
pub(in super::super) async fn resolve_unmanaged_eventing_session(
    flow: &BcsMessageFlow,
    group: &Group,
) -> ServiceResult<Option<String>> {
    if flow.event_record_factory.is_none() || group.group_strategy == GroupStrategy::StateMachine {
        return Ok(None);
    }
    let session_management = flow.session_management.as_ref().ok_or_else(|| {
        ServiceError::InternalError(
            "Eventing message persistence requires session management".to_string(),
        )
    })?;
    let session = session_management
        .list_by_group(&group.id, Some(SessionStatus::Running), 0, 1, None, None)
        .await
        .map_err(|error| ServiceError::InternalError(error.to_string()))?
        .into_iter()
        .next()
        .ok_or_else(|| ServiceError::InvalidOperation {
            message: format!(
                "cannot persist message.created for Group '{}' without a running Session",
                group.id
            ),
            request_id: None,
        })?;
    Ok(Some(session.id))
}

/// F4 target-membership gate for a Session the admission layer
/// selected implicitly (no explicit `session_id` reached this
/// boundary). The Session is read once through Session
/// management; a missing row or storage failure is an error —
/// never a membership bypass. Rejection happens BEFORE any
/// status reactivation, routing or persistence side effect.
pub(in super::super) async fn ensure_resolved_session_sender_membership(
    flow: &BcsMessageFlow,
    session_id: &str,
    from_actor_id: &str,
) -> ServiceResult<()> {
    let session = flow
        .session_management
        .as_ref()
        .ok_or_else(|| {
            ServiceError::InternalError("queue Session management unavailable".into())
        })?
        .get(session_id)
        .await
        .map_err(|error| {
            ServiceError::InternalError(format!("queue Session membership read failed: {error}"))
        })?
        .ok_or_else(|| {
            ServiceError::InternalError(format!(
                "queue admission resolved unknown Session '{session_id}'"
            ))
        })?;
    match session
        .participants
        .iter()
        .find(|participant| participant.bot_uuid == from_actor_id)
    {
        Some(participant) if participant.effective_mode() != ParticipantMode::Absent => {
            Ok(())
        }
        _ => Err(ServiceError::Forbidden(format!(
            "sender '{from_actor_id}' is not a participant of the resolved Session"
        ))),
    }
}

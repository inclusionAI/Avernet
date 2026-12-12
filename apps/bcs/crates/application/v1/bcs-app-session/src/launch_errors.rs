//! V1 errors returned by Session launch and state-machine execution.

use super::{ApplicationError, CollaborationRuntimeError, ServiceError, SessionLaunchError, map_service_error};

pub(super) fn map_launch_error(error: SessionLaunchError) -> ApplicationError {
    match error {
        SessionLaunchError::GroupNotFound(group_id) => ApplicationError::not_found(
            "group_not_found",
            format!("Group '{group_id}' was not found"),
        ),
        SessionLaunchError::SessionNotFound(session_id) => ApplicationError::not_found(
            "session_not_found",
            format!("Session '{session_id}' was not found"),
        ),
        SessionLaunchError::Forbidden(message) => ApplicationError::forbidden(message),
        SessionLaunchError::InvalidRole(message) => {
            ApplicationError::invalid("invalid_participant", message)
        }
        SessionLaunchError::InvalidRequest(message) => {
            ApplicationError::invalid("invalid_request", message)
        }
        SessionLaunchError::Conflict(message) => ApplicationError::conflict("conflict", message),
        SessionLaunchError::Runtime(CollaborationRuntimeError::Internal(cause))
            if matches!(cause, ServiceError::BotNotFound(_) | ServiceError::BotNotRegistered(_)) => {
                map_service_error(cause)
            }
        SessionLaunchError::Runtime(error) => map_runtime_error(error),
        SessionLaunchError::Internal(error) => map_service_error(error),
    }
}

pub(super) fn map_runtime_error(error: CollaborationRuntimeError) -> ApplicationError {
    match error {
        CollaborationRuntimeError::Unauthenticated => ApplicationError::Unauthenticated,
        CollaborationRuntimeError::Forbidden(message) => ApplicationError::forbidden(message),
        CollaborationRuntimeError::InvalidDefinition(message)
        | CollaborationRuntimeError::InvalidParticipantBinding(message)
        | CollaborationRuntimeError::InvalidRequest(message) => {
            ApplicationError::invalid("invalid_request", message)
        }
        CollaborationRuntimeError::Conflict(message) => {
            ApplicationError::conflict("conflict", message)
        }
        other => ApplicationError::internal(other.to_string()),
    }
}

//! Error translation for the V1 Session facade.

use super::{ApplicationError, CollaborationRuntimeError, GroupUseCaseError, ServiceError, SessionLaunchError, SessionUseCaseError};

pub(super) fn map_session_error(error: SessionUseCaseError) -> ApplicationError {
    match error {
        SessionUseCaseError::NotFound(sid) => ApplicationError::not_found(
            "session_not_found",
            format!("Session '{sid}' was not found"),
        ),
        SessionUseCaseError::InvalidParams(message) => {
            ApplicationError::invalid("invalid_request", message)
        }
        SessionUseCaseError::Conflict(message) => ApplicationError::conflict("conflict", message),
        SessionUseCaseError::Internal(service_error) => map_service_error(service_error),
    }
}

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

/// Map one authority read to application errors: a strict
/// deny (`Forbidden`) is 403; every other read failure
/// propagates as an internal error (spec §3.2: 存储错误
/// 返回错误 — never a deny-as-false).
pub(super) fn map_authority_error(error: ServiceError) -> ApplicationError {
    match error {
        ServiceError::Forbidden(message) => ApplicationError::forbidden(message),
        other => ApplicationError::internal(format!(
            "bot authority lookup failed: {other}"
        )),
    }
}

pub(super) fn map_service_error(error: ServiceError) -> ApplicationError {
    match error {
        ServiceError::SessionNotFound(sid) => ApplicationError::not_found(
            "session_not_found",
            format!("Session '{sid}' was not found"),
        ),
        ServiceError::GroupNotFound(id) => {
            ApplicationError::not_found("group_not_found", format!("Group '{id}' was not found"))
        }
        ServiceError::BotNotFound(id) | ServiceError::BotNotRegistered(id) => {
            ApplicationError::not_found("bot_not_found", format!("Bot '{id}' was not found"))
        }
        ServiceError::ParticipantNotFound(id) => ApplicationError::not_found(
            "participant_not_found",
            format!("Participant '{id}' was not found"),
        ),
        ServiceError::Unauthorized(_) => ApplicationError::Unauthenticated,
        ServiceError::Forbidden(message) => ApplicationError::forbidden(message),
        ServiceError::Conflict(message) => ApplicationError::conflict("conflict", message),
        ServiceError::SessionInvalidParams(message)
        | ServiceError::InvalidOperation { message, .. } => {
            ApplicationError::invalid("invalid_request", message)
        }
        other => ApplicationError::internal(other.to_string()),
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

/// Map the legacy `GroupUseCaseError` returned by the shared
/// Session-history application service into the stable V1 error surface.
pub(super) fn map_group_use_case_error(error: GroupUseCaseError) -> ApplicationError {
    match error {
        GroupUseCaseError::Unauthorized(_) => ApplicationError::Unauthenticated,
        GroupUseCaseError::Forbidden(message) => ApplicationError::forbidden(message),
        GroupUseCaseError::InvalidHistoryLimit(limit) => ApplicationError::invalid(
            "invalid_request",
            format!("limit must be greater than zero, got {limit}"),
        ),
        GroupUseCaseError::Service(service_error) => map_service_error(service_error),
        other => ApplicationError::internal(other.to_string()),
    }
}

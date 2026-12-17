use crate::ChatRunState;
use bcs_service_api::{
    ServiceError, ServiceResult,
    port::repo::chat_run::ChatGatewayRun,
    types::a2a_delivery::{A2aRunRecord, A2aRunState},
};
use std::time::Duration;

pub(crate) const FIRST_SESSION_TTL: Duration = Duration::from_secs(60);

pub(crate) fn conflict() -> ServiceError {
    ServiceError::Conflict("chat gateway Run, Session or Task conflict".into())
}

pub(crate) fn check_identity(run: &A2aRunRecord) -> ServiceResult<&str> {
    let context = run.context_id.as_deref().ok_or_else(conflict)?;
    let invalid = |id: &str| id.trim().is_empty() || id.chars().count() > 256 || id.chars().any(char::is_control);
    if invalid(context) || run.remote_task_id.as_deref().is_some_and(invalid) {
        return Err(conflict());
    }
    Ok(context)
}

pub(crate) fn gateway_run(
    run_id: &str,
    bot_id: String,
    session_id: String,
    state: ChatRunState,
    deadline_ms: u64,
    managed: bool,
    context_id: Option<String>,
    remote_task_id: Option<String>,
) -> ServiceResult<ChatGatewayRun> {
    if remote_task_id.is_some() && context_id.is_none() { return Err(conflict()); }
    let state = match state {
        ChatRunState::Completed => A2aRunState::Completed,
        ChatRunState::Failed => A2aRunState::Failed,
        ChatRunState::Cancelled => A2aRunState::Canceled,
        _ if remote_task_id.is_some() => A2aRunState::Running,
        _ => A2aRunState::Submitting,
    };
    Ok(ChatGatewayRun {
        run_id: run_id.into(), bot_id, session_id, state, deadline_ms, managed, context_id, remote_task_id,
    })
}

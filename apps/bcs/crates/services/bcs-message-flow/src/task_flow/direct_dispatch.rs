use super::*;
use bcs_service_api::{
    CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER, DirectTaskDispatchCommand,
    DirectTaskDispatchOutcome,
};

fn invalid(message: &str) -> ServiceError {
    ServiceError::InvalidOperation {
        message: message.into(),
        request_id: None,
    }
}

pub(crate) async fn dispatch_session_task(
    flow: &BcsMessageFlow,
    cmd: DirectTaskDispatchCommand,
) -> ServiceResult<DirectTaskDispatchOutcome> {
    if cmd.session_id.trim().is_empty()
        || cmd.session_id.len() > 128
        || cmd.session_id.chars().any(char::is_control)
        || cmd.message.trim().is_empty()
        || cmd.message.len() > 1_048_576
        || cmd.target_bot.trim().is_empty()
        || cmd.timeout_s == Some(0)
        || !matches!(
            cmd.response_mode.as_deref(),
            None | Some("full" | "after-last-tool-call")
        )
    {
        return Err(invalid("invalid_request: invalid task dispatch parameters"));
    }
    let sessions = flow
        .session_management
        .as_ref()
        .ok_or_else(|| ServiceError::InternalError("session management unavailable".into()))?;
    let session = sessions
        .get(&cmd.session_id)
        .await
        .map_err(|e| ServiceError::InternalError(e.to_string()))?
        .filter(|session| session.group_id != cmd.session_id)
        .ok_or_else(|| ServiceError::SessionNotFound(cmd.session_id.clone()))?;
    if session.status != SessionStatus::Running {
        return Err(invalid("session_not_running"));
    }
    let mut group = flow
        .group
        .get(&session.group_id)
        .await
        .ok_or_else(|| ServiceError::GroupNotFound(session.group_id.clone()))?;
    group.participants = session.participants;
    bcs_service_api::backfill_bot_names(flow.registry.as_ref(), &mut group).await;
    ensure_task_dispatch_allowed(&group)?;
    let driver = if group.group_strategy == GroupStrategy::ManagerWorker {
        let mut managers = group
            .participants
            .iter()
            .filter(|p| p.is_bot() && p.role == ParticipantRole::Manager);
        let manager = managers
            .next()
            .ok_or_else(|| invalid("manager_not_found"))?;
        if managers.next().is_some() {
            return Err(invalid("ambiguous_manager"));
        }
        &manager.bot_uuid
    } else {
        if group.driver_bot.trim().is_empty() {
            return Err(invalid("manager_not_found"));
        }
        &group.driver_bot
    };
    if cmd
        .caller_actor_id
        .as_ref()
        .is_some_and(|actor| actor != driver)
    {
        return Err(ServiceError::Unauthorized(
            "caller is not the session manager".into(),
        ));
    }
    let target = dispatch::resolve_target(flow, &group, &cmd.target_bot).await
        .filter(|p| p.is_bot()).ok_or_else(|| ServiceError::BotNotFound(cmd.target_bot.clone()))?;
    if group.group_strategy == GroupStrategy::ManagerWorker
        && target.role != ParticipantRole::Worker
    {
        return Err(invalid("target is not a Worker"));
    }
    if target.mode == Some(ParticipantMode::Muted) {
        return Err(invalid("target bot is muted"));
    }
    if let Some(deps) = &flow.caller_admission {
        let configuration = deps
            .control_plane
            .get_caller_configuration(&target.bot_uuid, &bcs_config::resolve_env_str())
            .await
            .map_err(|_| ServiceError::InternalError("caller configuration unavailable".into()))?;
        if configuration
            .and_then(|config| config.snapshot)
            .is_some_and(|snapshot| snapshot.caller_identity.enabled)
        {
            return Err(ServiceError::Forbidden(format!(
                "{CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER}: target worker requires authenticated caller identity; use event-stream coordination"
            )));
        }
    }
    let mut payload = serde_json::json!({"session_id": cmd.session_id, "message": cmd.message});
    if let Some(mode) = cmd.response_mode {
        payload["response_mode"] = mode.into();
    }
    if let Some(seconds) = cmd.timeout_s {
        payload["timeout_s"] = seconds.into();
    }
    let outcome = dispatch::dispatch(
        flow,
        TaskDispatchCommand {
            driver_bot_id: driver.clone(),
            group_id: session.group_id,
            target_bot_id: target.bot_uuid.clone(),
            target_bot_name: None,
            caller_delegation: None,
            payload,
        },
        dispatch::Origin::Session,
    )
    .await
    .map_err(|error| match error {
        // Policy-provided text cannot opt in to the trusted Caller fallback.
        ServiceError::Forbidden(message)
            if message.starts_with(CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER) =>
        {
            ServiceError::Forbidden(format!("dispatch forbidden: {message}"))
        }
        ServiceError::InvalidOperation { message, .. }
            if message == "task_dispatch_rejected:Worker 任务队列已满，任务未发出" =>
        {
            ServiceError::MessageLimitReached(message)
        }
        other => other,
    })?;
    Ok(DirectTaskDispatchOutcome {
        task_ref: crate::task_presentation::reference(None, &outcome.task_id),
        task_id: outcome.task_id,
        status: outcome.status,
    })
}

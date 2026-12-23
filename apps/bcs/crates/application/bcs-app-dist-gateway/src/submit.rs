//! Admission use cases: a user message, a reply to an open question, a cancel.

use crate::error::{admit_error, core_error};
use crate::identity::*;
use crate::{DistGateway, invalid, scope_of};
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::core::dist_gateway::{AdmitTaskCommand, CoreAdmission, DistGatewayCoreError};
use bcs_service_api::port::dist_agent::{DirectoryError, FrozenSessionProposal};
use serde_json::json;

const SCHEMA_VERSION: u32 = 1;

pub(crate) async fn submit(
    gateway: &DistGateway,
    caller: &GatewayCaller,
    request: SubmitInput,
) -> Result<AdmissionReceipt, GatewayError> {
    let received_at = (gateway.now)();
    let scope = scope_of(caller)?;
    check_request_id(&request.message_id)?;
    if request.target.id().is_empty() {
        return Err(invalid("target_missing"));
    }
    gateway.directory.authorize(&scope, &request.target).await.map_err(directory_error)?;
    if let Some(binding) = &request.external_session
        && (request.task.is_some() || request.session.as_ref() != Some(&binding.sid)
            || binding.scope != scope || binding.target != request.target
            || !valid_context_id(&binding.external_context_id)
            || (binding.expires_at_ms.0 != 0 && binding.expires_at_ms <= received_at))
    {
        return Err(invalid("external_session_mismatch"));
    }
    let command = match (&request.session, &request.task) {
        (_, Some(tid)) => reply(gateway, &scope, &request, tid, scope.principal.clone()).await?,
        (Some(sid), None) => {
            parse_session(sid)?;
            let spec = match gateway.check_target(&scope, sid, &request.target).await {
                Ok(external) if external.as_ref() == request.external_session.as_ref().map(|e| &e.external_context_id) => None,
                Ok(_) => return Err(GatewayError::NotFound),
                Err(GatewayError::NotFound) if request.external_session.is_some() => {
                    // A winning reservation can outlive the Gateway that created it.
                    let mut proposal = new_spec(gateway, &scope, &request.target).await?;
                    proposal.external_session = request.external_session.clone();
                    Some(proposal)
                }
                Err(error) => return Err(error),
            };
            new_task(&scope, &request, sid.clone(), spec, received_at)
        }
        (None, None) => {
            let sid = session_id(
                &scope,
                &request.target,
                &request.message_id,
                gateway.config.shard_count,
                gateway.config.session_id_prefix.as_deref(),
            );
            let spec = match new_spec(gateway, &scope, &request.target).await {
                Ok(spec) => Some(spec),
                // An authorized retry can reuse the already-frozen configuration.
                Err(error) => match gateway.core.session_target(&scope, &sid).await {
                    Ok(frozen) if frozen == request.target => None,
                    _ => return Err(error),
                },
            };
            new_task(&scope, &request, sid, spec, received_at)
        }
    };
    let CoreAdmission(receipt) = gateway
        .core
        .admit(&scope, command)
        .await
        .map_err(|e| admit_error(e, &request.message_id))?;
    Ok(receipt)
}

pub(crate) async fn cancel(
    gateway: &DistGateway,
    caller: &GatewayCaller,
    request: CancelTask,
) -> Result<AdmissionReceipt, GatewayError> {
    let scope = scope_of(caller)?;
    check_request_id(&request.request_id)?;
    let sid = session_of_task(&request.tid)?;
    gateway.check_target(&scope, &sid, &request.target).await?;
    let body = InputBody::Cancel {
        reason: request.reason.clone(),
    };
    let command = AdmitTaskCommand {
        received_at: None,
        input: InputEnvelope {
            hop: HopMetadata::new((gateway.now)().0, bcs_observability::current_trace_id()),
            schema_version: SCHEMA_VERSION,
            input_id: cancel_input_id(&scope, &request.tid, &sid, &request.request_id),
            business_digest: content_digest(&json!({
                "kind": "cancel",
                "tid": request.tid.0,
                "reason": request.reason,
            })),
            sid,
            tid: request.tid.clone(),
            body,
        },
        create_session: None,
        start_task: false,
    };
    match gateway.core.admit(&scope, command).await {
        Ok(CoreAdmission(receipt)) => Ok(receipt),
        // The only state a cancel is refused in: the task is finished.
        Err(DistGatewayCoreError::InvalidTransition) => Err(GatewayError::NotCancelable),
        Err(error) => Err(admit_error(error, &request.request_id)),
    }
}

/// Freezes the target for a new session.
async fn new_spec(
    gateway: &DistGateway,
    scope: &TaskScope,
    target: &SessionTarget,
) -> Result<FrozenSessionProposal, GatewayError> {
    let frozen = gateway.directory.resolve(scope, target).await.map_err(directory_error)?;
    // The session is frozen for, and later only reached through, the target
    // that was addressed. A directory that answers with another id (an alias
    // or a canonical form) would create a session its own URL cannot reach.
    if &frozen.target != target || frozen.external_session.is_some() {
        return Err(GatewayError::Unavailable {
            code: "session_directory_mismatch".to_owned(),
        });
    }
    Ok(frozen)
}

pub(crate) fn directory_error(error: DirectoryError) -> GatewayError {
    match error {
        DirectoryError::NotFound => GatewayError::NotFound,
        DirectoryError::AccessDenied => GatewayError::AccessDenied,
        DirectoryError::Unavailable => GatewayError::Unavailable { code: "session_directory_unavailable".into() },
        DirectoryError::InvalidRevision => GatewayError::Unavailable { code: "session_revision_invalid".into() },
    }
}

/// A user message that starts a task in a new or existing session.
fn new_task(
    scope: &TaskScope,
    request: &SubmitInput,
    sid: Sid,
    spec: Option<FrozenSessionProposal>,
    received_at: TimestampMillis,
) -> AdmitTaskCommand {
    let tid = task_id(&sid, &request.message_id);
    AdmitTaskCommand {
        received_at: Some(received_at),
        input: InputEnvelope {
            hop: HopMetadata::new(received_at.0, bcs_observability::current_trace_id()),
            schema_version: SCHEMA_VERSION,
            input_id: user_input_id(scope, &request.target, &sid, &request.message_id),
            business_digest: content_digest(&json!({
                "kind": "user",
                "target": request.target,
                "content": request.content,
            })),
            sid,
            tid,
            body: InputBody::User {
                payload: request.content.clone(),
            },
        },
        create_session: spec,
        start_task: true,
    }
}

/// A message to an existing task: the answer to its open question. Without an
/// interaction in the request, the task's single open interaction is answered.
async fn reply(
    gateway: &DistGateway,
    scope: &TaskScope,
    request: &SubmitInput,
    tid: &Tid,
    responder: PrincipalId,
) -> Result<AdmitTaskCommand, GatewayError> {
    let sid = session_of_task(tid)?;
    let external = gateway.check_target(scope, &sid, &request.target).await?;
    if request.session.as_ref().is_some_and(|given| given.0 != external.as_ref().unwrap_or(&sid.0).as_str()) {
        return Err(invalid("task_not_in_session"));
    }
    let cut = gateway.core.restore_task(scope, tid).await.map_err(core_error)?;
    let interaction = if let Some(wait) = &cut.view.content.detail.waiting {
        if request.interaction.as_ref().is_some_and(|i| i.0 != wait.input_id.0) {
            return Err(GatewayError::Conflict);
        }
        validate_reply(wait, &request.content, (gateway.now)().0)?;
        if wait.mode == WaitingMode::StructuredHitl {
            let (Some(Payload::Inline(update)), Payload::Inline(reply)) = (&cut.view.content.detail.update, &request.content) else {
                return Err(invalid("missing_hitl_batch"));
            };
            let expected = hitl_batch(&update["message"], "requested").ok_or_else(|| invalid("invalid_hitl_batch"))?;
            if request.session.is_none() || hitl_batch(reply, "resolve").as_ref() != Some(&expected) {
                return Err(invalid("wrong_hitl_batch"));
            }
        }
        // The generic reply port carries the Inbox key directly for Direct A2A.
        InteractionId(wait.input_id.0.clone())
    } else if let Some(interaction) = &request.interaction {
        interaction.clone()
    } else {
        let mut open = cut.view.content.interactions.into_iter();
        match (open.next(), open.next()) {
            (Some(only), None) => only.id,
            (None, _) => return Err(invalid("interaction_not_open")),
            (Some(_), Some(_)) => return Err(invalid("interaction_ambiguous")),
        }
    };
    Ok(AdmitTaskCommand {
        received_at: None,
        input: InputEnvelope {
            hop: HopMetadata::new((gateway.now)().0, bcs_observability::current_trace_id()),
            schema_version: SCHEMA_VERSION,
            input_id: reply_input_id(scope, tid, &sid, &request.message_id),
            business_digest: content_digest(&json!({
                "kind": "human_reply",
                "tid": tid.0,
                "interaction": interaction.0,
                "content": request.content,
            })),
            sid,
            tid: tid.clone(),
            body: InputBody::HumanReply {
                interaction,
                responder,
                payload: request.content.clone(),
            },
        },
        create_session: None,
        start_task: false,
    })
}

fn validate_reply(wait: &WaitingState, content: &Payload, now: i64) -> Result<(), GatewayError> {
    let structured = matches!(content, Payload::Inline(v) if v["extensions"].as_array().is_some_and(|a| a.iter().any(|e| e == HITL_V1)));
    if structured != (wait.mode == WaitingMode::StructuredHitl) || wait.expires_at_ms.is_some_and(|t| now >= t) {
        return Err(invalid("invalid_waiting_mode_or_expired"));
    }
    Ok(())
}

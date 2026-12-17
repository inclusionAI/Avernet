//! Bot-only terminal Run result notification shared by the Group Send queue
//! and the legacy direct transport.
use super::*;
use bcs_domain::message_delivery::DeliveryFlowKind;
use bcs_service_api::port::repo::message_delivery::{
    AdmitMessageDeliveries, DeliveryAdmissionTarget,
};
use bcs_service_api::{
    StateMachineRunResultPublishCommand, StateMachineRunResultPublishOutcome,
};

fn invalid(message: &str) -> ServiceError {
    ServiceError::InternalError(message.into())
}

fn result_key(run_id: &str) -> String {
    format!("run-result:{run_id}")
}

fn expected_message(command: &StateMachineRunResultPublishCommand, key: &str) -> ServiceResult<NewMessage> {
    Ok(NewMessage {
        group_id: command.group_id.clone(),
        session_id: command.session_id.clone(),
        sender_id: "system".into(),
        sender_type: SenderType::System,
        message_type: "system".into(),
        content: serde_json::json!({"text": command.content}),
        client_msg_id: Some(key.to_string()),
        owner_bot_id: Some(command.recipient_bot_id.clone()),
        visibility_domain: MessageVisibilityDomain::StateMachine,
        audience: Some(
            MessageAudience::directed([command.recipient_bot_id.clone()])
                .map_err(|error| invalid(error))?,
        ),
        created_at: command.created_at_ms,
        run_id: command.run_id.clone(),
    })
}

fn matches_message(saved: &bcs_domain::PersistedMessage, wanted: &NewMessage) -> bool {
    saved.group_id == wanted.group_id
        && saved.session_id == wanted.session_id
        && saved.sender_id == wanted.sender_id
        && saved.sender_type == wanted.sender_type
        && saved.message_type == wanted.message_type
        && saved.content == wanted.content
        && saved.client_msg_id == wanted.client_msg_id
        && saved.owner_bot_id == wanted.owner_bot_id
        && saved.run_id == wanted.run_id
        && saved.created_at == wanted.created_at
        && saved.visibility_domain == Some(wanted.visibility_domain)
        && saved.audience == wanted.audience
}

pub(super) async fn publish(
    flow: &BcsMessageFlow,
    command: StateMachineRunResultPublishCommand,
) -> ServiceResult<StateMachineRunResultPublishOutcome> {
    if command.run_id.is_empty() || command.recipient_bot_id.is_empty() {
        return Err(invalid("Run result command identity is empty"));
    }
    let group = flow
        .group
        .get(&command.group_id)
        .await
        .ok_or_else(|| ServiceError::GroupNotFound(command.group_id.clone()))?;
    // Boundary parity with focused TaskResult delivery: current Group,
    // Session and recipient Bot membership are authoritative at admission.
    if group.status != GroupStatus::Active {
        return Ok(StateMachineRunResultPublishOutcome::Skipped);
    }
    let session_management = flow
        .session_management
        .as_ref()
        .ok_or_else(|| invalid("Run result session authorization unavailable"))?;
    let session = session_management
        .get(&command.session_id)
        .await
        .map_err(|error| invalid(&format!("Run result session read failed: {error}")))?;
    let Some(session) = session else {
        return Ok(StateMachineRunResultPublishOutcome::Skipped);
    };
    if session.group_id != command.group_id
        || session.status != SessionStatus::Running
        || session.session_kind != bcs_service_api::SessionKind::Chat
    {
        return Ok(StateMachineRunResultPublishOutcome::Skipped);
    }
    if !session.participants.iter().any(|participant| {
        participant.is_bot() && participant.bot_uuid == command.recipient_bot_id
    }) {
        return Ok(StateMachineRunResultPublishOutcome::Skipped);
    }
    let mut scope = group.clone();
    scope.participants = session.participants.clone();
    let key = result_key(&command.run_id);
    let message = expected_message(&command, &key)?;
    let repo = flow
        .message_repo
        .as_ref()
        .ok_or_else(|| invalid("Run result history repository missing"))?;
    // Fast replay check before any delivery admission.
    if let Some(saved) = repo
        .get_message_by_id(&command.session_id, &key)
        .await
        .map_err(|error| invalid(&format!("Run result history read failed: {error}")))?
    {
        if !matches_message(&saved, &message) {
            return Err(ServiceError::Conflict(
                "Run result history conflicts with saved publication".into(),
            ));
        }
        return Ok(StateMachineRunResultPublishOutcome::Accepted);
    }

    let policy = match &flow.delivery_policy {
        Some(live) => Some(live.snapshot.read().await.clone()),
        None => None,
    };
    let managed = policy.as_ref().map_or_else(
        || flow.group_delivery_limits.contains_key(&command.recipient_bot_id),
        |policy| policy.policy.manages_group(&command.recipient_bot_id),
    );
    if managed {
        let service = flow
            .managed_deliveries
            .as_ref()
            .ok_or_else(|| invalid("Run result queue service unavailable"))?;
        let mut projection = serde_json::to_value(
            crate::queued_group::QueuedGroupProjection::system(
                &scope,
                &command.recipient_bot_id,
                false,
            )?,
        )
        .map_err(|error| invalid(&format!("Run result projection failed: {error}")))?;
        if let Some(policy) = &policy {
            projection["policy_version"] = serde_json::json!(policy.version);
        }
        let limit = policy.as_ref().map_or_else(
            || {
                flow.group_delivery_limits
                    .get(&command.recipient_bot_id)
                    .copied()
                    .unwrap_or(100)
            },
            |policy| policy.policy.bot(&command.recipient_bot_id).max_queued,
        );
        let now_ms = Utc::now().timestamp_millis();
        let expiry = policy
            .as_ref()
            .map_or(flow.delivery_queue_ttl_ms, |policy| {
                policy.policy.queue_ttl_ms.map(|ttl| ttl as i64)
            })
            .map(|ttl| now_ms.saturating_add(ttl));
        let admission = AdmitMessageDeliveries {
            display_message: None,
            message_id: key.clone(),
            message: message.clone(),
            flow_kind: DeliveryFlowKind::System,
            targets: vec![DeliveryAdmissionTarget {
                rejection: None,
                target_bot_id: command.recipient_bot_id.clone(),
                kind: DeliveryType::Send,
                max_queued: limit,
                semantic_projection_json: projection,
                run_id: None,
            }],
            now_ms,
            expire_at_ms: expiry,
            event: None,
        };
        let admitted = service
            .admit(admission)
            .await
            .map_err(|error| invalid(&format!("Run result queue admission failed: {error}")))?;
        if admitted.duplicate && !matches_message(&admitted.message, &message) {
            return Err(ServiceError::Conflict(
                "Run result admission conflicts with saved publication".into(),
            ));
        }
        if let Some(delivery) = admitted
            .deliveries
            .iter()
            .find(|delivery| delivery.target_bot_id == command.recipient_bot_id)
        {
            if matches!(
                delivery.state.status,
                bcs_domain::message_delivery::MessageDeliveryStatus::Failed
                    | bcs_domain::message_delivery::MessageDeliveryStatus::RejectedCapacity
            ) {
                return Err(invalid("Run result queue target rejected"));
            }
        } else if !admitted.duplicate {
            return Err(invalid("Run result queue admission missed target"));
        }
        return Ok(StateMachineRunResultPublishOutcome::Accepted);
    }

    // Legacy path: stable history identity first, then one direct Send.
    let saved = repo
        .append_message_with_id(key.clone(), message.clone())
        .await
        .map_err(|error| invalid(&format!("Run result history persistence failed: {error}")))?;
    if !matches_message(&saved, &message) {
        return Err(ServiceError::Conflict(
            "Run result history conflicts with saved publication".into(),
        ));
    }
    let target = flow
        .registry
        .resolve_delivery_target(&command.recipient_bot_id)
        .await?;
    let protocol_version = frame_protocol_version(
        flow.registry.get_protocol_version(&command.recipient_bot_id).await,
        &target,
    );
    let mut group_context = group_context_input(&scope);
    group_context.bcs_session_id = Some(command.session_id.clone());
    let run_id = uuid::Uuid::new_v4().to_string();
    let frame = build_chat_send_frame(
        &run_id,
        &command.group_id,
        &group_context,
        &command.content,
        bcs_service_api::core::BCS_SYSTEM_MESSAGE,
        bcs_service_api::core::BCS_SYSTEM_MESSAGE,
        &[],
        &command.recipient_bot_id,
        &[],
        &None,
        &None,
        false,
        protocol_version,
        None,
        group_type_wire(GroupStrategy::Chat),
        Some(&command.session_id),
    );
    let delivery = flow
        .bot_delivery
        .deliver(BotDeliveryCommand {
            target,
            run_id,
            frame,
            delivery_kind: BotDeliveryKind::Send,
            provider_transport: Default::default(),
            provider_bypass_headers: Vec::new(),
        })
        .await?;
    if !delivery.delivered || delivery.error.is_some() {
        return Err(invalid("Run result legacy Send was not accepted"));
    }
    Ok(StateMachineRunResultPublishOutcome::Accepted)
}

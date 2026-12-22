//! Internal StateMachine failure/cancellation notices. The original creator
//! is the only permissible target, independent of subsequent driver changes.
use super::*;
use super::state_machine_result::ResultMessage;
use crate::queued_group::QueuedGroupProjection;
use bcs_domain::{
    BCS_STATE_MACHINE_MESSAGE_SENDER as SENDER, BCS_STATE_MACHINE_MESSAGE_SENDER_NAME as NAME,
    PersistedMessage, PersistedMessageStatus, Session, SessionKind, state_machine_history::physical_message_id,
    message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status, PersistedMessageDelivery},
};
use bcs_service_api::{
    ManagedDeliveryError, RunResultCommand, RunResultOutcome as Outcome, RunResultPath as Path,
    port::repo::message_delivery::{
        AdmitMessageDeliveries, DeliveryAdmissionResult, DeliveryAdmissionTarget, DeliveryLookup,
        MessageDeliveryRepoError as RepoError,
    },
};

fn unavailable(operation: &str) -> ServiceError {
    ServiceError::InternalError(format!("private run result {operation} unavailable"))
}

pub(super) async fn path(flow: &BcsMessageFlow, cmd: &RunResultCommand) -> ServiceResult<Path> {
    let enabled = match &flow.delivery_policy {
        Some(policy) => policy.snapshot.read().await.policy.manages_group(&cmd.creator_bot_id),
        None => flow.group_delivery_limits.contains_key(&cmd.creator_bot_id),
    };
    if enabled || crate::queued_admission::pending_context_carrier(
        flow, &cmd.creator_bot_id, DeliveryType::Send, Some(&cmd.session_id),
    ).await? {
        Ok(Path::Managed)
    } else {
        Ok(Path::Direct)
    }
}

pub(crate) async fn eligible(
    flow: &BcsMessageFlow, group: &Group, session: &Session, bot: &str,
) -> ServiceResult<bool> {
    // The display Group can still include a participant removed or muted
    // through another instance. Only a master snapshot can grant access.
    let Some(snapshot) = flow.group.read_authorization_snapshot(&group.id).await?
        else { return Ok(false); };
    let member = |p: &Participant| p.bot_uuid == bot && p.is_bot()
        && matches!(p.mode, None | Some(ParticipantMode::Auto));
    Ok(snapshot.live && snapshot.id == group.id && snapshot.status == GroupStatus::Active
        && snapshot.group_kind == group.group_kind && snapshot.group_strategy == group.group_strategy
        && snapshot.participants.iter().any(|p| p.actor_id == bot && p.actor_kind == ActorKind::Bot
            && p.effective_mode == ParticipantMode::Auto)
        && group.id == session.group_id && group.status == GroupStatus::Active
        && group.group_kind == GroupKind::Normal
        && matches!(group.group_strategy, GroupStrategy::Chat | GroupStrategy::ManagerWorker)
        && session.session_kind == SessionKind::Chat && session.status == SessionStatus::Running
        && group.participants.iter().any(member) && session.participants.iter().any(member))
}

pub(crate) async fn current_group(
    flow: &BcsMessageFlow, group_id: &str, session_id: &str, bot: &str,
) -> ServiceResult<Option<Group>> {
    let Some(mut group) = flow.group.try_get(group_id).await? else { return Ok(None); };
    let sessions = flow.session_management.as_ref().ok_or_else(|| unavailable("session service"))?;
    let Some(session) = sessions.get(session_id).await.map_err(|_| unavailable("session lookup"))?
        else { return Ok(None); };
    if group.id != group_id || session.id != session_id || !eligible(flow, &group, &session, bot).await? {
        return Ok(None);
    }
    let Some(actor) = flow.registry.try_get(bot).await? else { return Ok(None); };
    if actor.bot_uuid != bot || actor.actor_kind != ActorKind::Bot || actor.status == ActorStatus::Hidden {
        return Ok(None);
    }
    group.participants = session.participants;
    Ok(Some(group))
}

fn canonical(cmd: &RunResultCommand) -> ServiceResult<ResultMessage> {
    let key = format!("run-result:{}", cmd.run_id);
    let audience = MessageAudience::directed([&cmd.creator_bot_id])
        .map_err(|_| unavailable("creator"))?;
    Ok(ResultMessage {
        creator_send_possible: false,
        id: physical_message_id(&key),
        message: NewMessage {
            group_id: cmd.group_id.clone(), session_id: cmd.session_id.clone(),
            sender_id: SENDER.into(), sender_type: SenderType::System,
            message_type: "run_result".into(), content: serde_json::json!({"text": cmd.content}),
            client_msg_id: Some(key), owner_bot_id: Some(cmd.creator_bot_id.clone()),
            visibility_domain: MessageVisibilityDomain::StateMachine, audience: Some(audience),
            created_at: cmd.created_at_ms, run_id: cmd.run_id.clone(),
        },
    })
}

pub(crate) fn private(row: &PersistedMessageDelivery) -> bool {
    row.semantic_projection_json.get("run_result").and_then(Value::as_bool) == Some(true)
}

// The original Send admission anchors both initial offline waiting and the
// single retry of a pinned attempt that provably never entered the writer.
pub(crate) fn reconnect_until(row: &PersistedMessageDelivery) -> i64 {
    row.created_at_ms.saturating_add(15_000)
}

// Only a proven non-enqueue keeps the original run deadline while queued.
pub(crate) fn reconnecting(row: &PersistedMessageDelivery) -> bool {
    row.state.status == Status::Queued && row.run_deadline_at_ms.is_some() && private(row)
}

pub(crate) fn pinned(row: &PersistedMessageDelivery) -> bool {
    private(row) && row.transport_context_json.as_ref().is_some_and(|transport| {
        transport["owner"] == serde_json::json!(BotRunTransportOwner::WebSocket)
            && transport["connection_id"].as_str().is_some_and(|id| !id.is_empty())
    })
}

pub(crate) fn retry_deadline(row: &PersistedMessageDelivery) -> Option<i64> {
    if !pinned(row) || row.flow_kind != DeliveryFlowKind::Group || row.state.kind != DeliveryType::Send
        || row.state.status != Status::Dispatching || row.attempt_no != 1
        || row.submitted_at_ms.is_some() || row.accepted_at_ms.is_some() {
        return None;
    }
    let end = reconnect_until(row).min(row.run_deadline_at_ms?);
    Some(row.expire_at_ms.map_or(end, |ttl| end.min(ttl)))
}

/// Verify both the canonical row and the routing projection before queue I/O.
pub(crate) fn matches_send(source: &PersistedMessage, row: &PersistedMessageDelivery) -> bool {
    let key = format!("run-result:{}", source.run_id);
    private(row) && row.flow_kind == DeliveryFlowKind::Group && row.state.kind == DeliveryType::Send
        && !row.delivery_id.is_empty() && !row.target_bot_id.is_empty()
        && row.run_id.as_ref().is_some_and(|id| !id.is_empty() && id != &source.run_id)
        && row.source_message_id == source.message_id && row.source_session_seq == source.session_seq
        && row.session_id == source.session_id && row.group_id == source.group_id
        && source.sender_id == SENDER && source.sender_type == SenderType::System
        && source.status == PersistedMessageStatus::Normal && source.message_type == "run_result"
        && source.visibility_domain == Some(MessageVisibilityDomain::StateMachine)
        && source.owner_bot_id.as_ref() == Some(&row.target_bot_id)
        && source.audience == MessageAudience::directed([&row.target_bot_id]).ok()
        && !source.run_id.is_empty() && source.message_id == physical_message_id(&key)
        && source.client_msg_id.as_ref() == Some(&key)
        && source.content.as_object().is_some_and(|obj| obj.len() == 1)
        && source.content["text"].as_str().is_some_and(|s| !s.is_empty() && s.len() <= 4096)
}

fn verify(expected: &ResultMessage, result: DeliveryAdmissionResult) -> Outcome {
    let [row] = result.deliveries.as_slice() else { return Outcome::Conflict; };
    if expected.id != result.message.message_id || expected.validate(&result.message).is_err()
        || QueuedGroupProjection::decode(row).is_err()
        || !matches_send(&result.message, row) {
        return Outcome::Conflict;
    }
    match row.state.status {
        Status::Queued | Status::Dispatching | Status::Running | Status::Completed =>
            Outcome::Queued { delivery_id: row.delivery_id.clone() },
        Status::Unknown | Status::CancelUnknown | Status::Cancelling => Outcome::Unknown,
        Status::RejectedCapacity | Status::Failed | Status::Cancelled | Status::Expired => Outcome::Rejected,
        _ => Outcome::Conflict,
    }
}

pub(super) async fn publish(
    flow: &BcsMessageFlow, cmd: RunResultCommand, path: Path, lookup_only: bool,
) -> ServiceResult<Outcome> {
    if cmd.run_id.is_empty() || cmd.creator_bot_id.is_empty() || cmd.content.is_empty() || cmd.content.len() > 4096 {
        return Ok(Outcome::Conflict);
    }
    let result = publish_inner(flow, &cmd, path, lookup_only).await?;
    if matches!(result, Outcome::Conflict | Outcome::Rejected | Outcome::Unknown) {
        warn!(run_id = %cmd.run_id, ?path, ?result, "private run result handoff stopped");
    }
    Ok(result)
}

async fn publish_inner(
    flow: &BcsMessageFlow, cmd: &RunResultCommand, path: Path, lookup_only: bool,
) -> ServiceResult<Outcome> {
    let expected = canonical(cmd)?;
    // Reconcile before authorization: a former member's already committed
    // delivery still belongs to the queue, which rechecks access before I/O.
    if let Some(repo) = flow.message_repo.clone().and_then(|messages| messages.delivery_repository()) {
        match repo.lookup_run_result(&cmd.session_id, &cmd.run_id).await {
            Ok(Some(result)) => {
                let outcome = verify(&expected, result);
                // A direct checkpoint cannot accept a queue receipt. The
                // conflicting path must not produce another activation.
                return Ok(match (path, outcome) {
                    (Path::Direct, Outcome::Queued { .. }) => Outcome::Conflict,
                    (_, result) => result,
                });
            }
            Ok(None) => {}
            Err(RepoError::Conflict) => return Ok(Outcome::Conflict),
            Err(_) => return Err(unavailable("queue reconciliation")),
        }
    } else if path == Path::Managed || flow.managed_deliveries.is_some() {
        return Err(unavailable("queue repository"));
    }
    if lookup_only { return Ok(Outcome::Missing); }
    let Some(group) = current_group(flow, &cmd.group_id, &cmd.session_id, &cmd.creator_bot_id).await?
        else { return Ok(Outcome::Ineligible); };
    if path == Path::Direct { return direct(flow, cmd, &group).await; }
    let service = flow.managed_deliveries.as_ref().ok_or_else(|| unavailable("queue"))?;
    let target = &cmd.creator_bot_id;
    let projection = QueuedGroupProjection::run_result(&group, target)?;
    let now_ms = Utc::now().timestamp_millis();
    let admission = AdmitMessageDeliveries {
        display_message: None, message_id: expected.id.clone(), message: expected.message.clone(),
        flow_kind: DeliveryFlowKind::Group, event: None, now_ms,
        expire_at_ms: flow.delivery_queue_ttl_ms.map(|ttl| now_ms.saturating_add(ttl)),
        targets: vec![DeliveryAdmissionTarget {
            target_bot_id: target.clone(), kind: DeliveryType::Send, rejection: None, run_id: None,
            max_queued: flow.group_delivery_limits.get(target).copied().unwrap_or(100),
            semantic_projection_json: serde_json::to_value(projection)?,
        }],
    };
    match service.admit(admission).await {
        Ok(result) => Ok(verify(&expected, result)),
        Err(ManagedDeliveryError::Repository(RepoError::CapacityDeferred)) => Ok(Outcome::Deferred),
        Err(ManagedDeliveryError::Repository(RepoError::Invalid(_))) => Ok(Outcome::Conflict),
        Err(_) => Err(unavailable("queue admission")),
    }
}

async fn direct(flow: &BcsMessageFlow, cmd: &RunResultCommand, group: &Group) -> ServiceResult<Outcome> {
    let bot = &cmd.creator_bot_id;
    // A frozen direct path never overtakes an unfinished lane after a switch.
    if let Some(queue) = &flow.managed_deliveries {
        let pending = queue.lookup(DeliveryLookup::LanePending {
            bot: bot.clone(), session: cmd.session_id.clone(),
        }).await.map_err(|_| unavailable("lane lookup"))?;
        if !pending.is_empty() || crate::queued_admission::pending_context_carrier(
            flow, bot, DeliveryType::Send, Some(&cmd.session_id),
        ).await? {
            return Ok(Outcome::Deferred);
        }
    }
    let run_id = uuid::Uuid::new_v4().to_string();
    let target = RoutingTarget {
        bot_uuid: bot.clone(), url: String::new(), is_driver: group.driver_bot == *bot,
        delivery_type: DeliveryType::Send,
    };
    let message = GroupMessage {
        id: run_id.clone(), timestamp: cmd.created_at_ms, sender: SENDER.into(),
        content: cmd.content.clone(), message_type: GroupMessageType::System, bot_name: Some(NAME.into()),
        role: MessageRole::System, run_id: String::new(), history_meta: None, metadata: None, attachments: None,
    };
    let Ok(authorized) = apply_outbound_interceptors(flow, &group.id, &message, &target).await
        else { return Ok(Outcome::Rejected); };
    let delivery_target = flow.registry.resolve_delivery_target(bot).await?;
    if delivery_target.bot_id() != bot { return Ok(Outcome::Ineligible); }
    // Capture the socket before the availability and authorization checks.
    // A newly online creator can supply its pin on the second read. Legacy
    // transports without identities keep their existing direct send.
    let websocket = !delivery_target.is_http_provider();
    let mut connection = if websocket { flow.bot_delivery.connection_identity(&delivery_target).await } else { None };
    if !flow.bot_delivery.is_available(&delivery_target).await { return Ok(Outcome::Deferred); }
    if websocket && connection.is_none() {
        connection = flow.bot_delivery.connection_identity(&delivery_target).await;
    }
    let version = frame_protocol_version(flow.registry.get_protocol_version(bot).await, &delivery_target);
    let Some(current) = current_group(flow, &cmd.group_id, &cmd.session_id, bot).await?
        else { return Ok(Outcome::Ineligible); };
    let tags = if delivery_target.is_http_provider() {
        current.participants.iter().find(|p| p.bot_uuid == *bot).map(|p| p.tags.as_slice()).unwrap_or_default()
    } else { &[] };
    let frame = build_chat_send_frame(
        &run_id, &group.id, &group_context_input(&current), &authorized.content, SENDER, NAME,
        std::slice::from_ref(bot), bot, tags, &None, &None, false, version, None,
        group_type_wire(current.group_strategy), Some(&cmd.session_id),
    );
    flow.register_send_context(DeliveryType::Send, &delivery_target, &frame, &run_id, bot,
        &group.id, Some(&cmd.session_id), &[]).await?;
    let command = BotDeliveryCommand {
        target: delivery_target, run_id: run_id.clone(), frame, delivery_kind: BotDeliveryKind::Send,
        provider_transport: Default::default(), provider_bypass_headers: Vec::new(),
    };
    let result = match connection {
        Some(id) => flow.bot_delivery.deliver_on_connection(command, &id).await,
        None => flow.bot_delivery.deliver(command).await,
    };
    let outcome = direct_outcome(bot, result);
    if matches!(outcome, Outcome::Deferred | Outcome::Rejected)
        && flow.discard_send_context(&run_id).await.is_err() {
        // A cleanup failure must never turn a terminal rejection into a retry.
        warn!(%run_id, "failed to remove unsent run result context");
    }
    Ok(outcome)
}

fn direct_outcome(bot: &str, result: ServiceResult<BotDeliveryResult>) -> Outcome {
    match result {
        Ok(response) if response.target_bot_id != bot => Outcome::Unknown,
        Ok(response) if response.delivered && response.error.is_none() => Outcome::Delivered,
        Ok(response) if response.delivered => Outcome::Unknown,
        Ok(BotDeliveryResult { error: Some(ServiceError::DeliveryNotSent { retryable: true, .. }), .. })
        | Err(ServiceError::DeliveryNotSent { retryable: true, .. }) => Outcome::Deferred,
        Ok(_) | Err(ServiceError::DeliveryNotSent { .. }) => Outcome::Rejected,
        Err(_) => Outcome::Unknown,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_explicit_unsent_retryable_failures_can_retry() {
        let disconnected = |delivered| Ok(BotDeliveryResult {
            target_bot_id: "creator".into(), delivered,
            error: Some(ServiceError::BotNotConnected("creator".into())),
        });
        assert_eq!(direct_outcome("creator", disconnected(false)), Outcome::Rejected);
        assert_eq!(direct_outcome("creator", disconnected(true)), Outcome::Unknown);
        assert_eq!(direct_outcome("other", disconnected(false)), Outcome::Unknown);
        let unsent = |retryable| Err(ServiceError::DeliveryNotSent { code: "offline", retryable });
        assert_eq!(direct_outcome("creator", unsent(true)), Outcome::Deferred);
        assert_eq!(direct_outcome("creator", unsent(false)), Outcome::Rejected);
    }
}

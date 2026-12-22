//! Canonical Group admission shared by ingress and reply routing.
use crate::{
    BcsMessageFlow,
    queued_group::{QueuedGroupProjection, queued_inbound_content},
};
use bcs_domain::{GroupStrategy, NewMessage, SenderType, message_delivery::DeliveryFlowKind};
use bcs_service_api::port::repo::message_delivery::{
    AdmitMessageDeliveries, DeliveryAdmissionTarget,
};
use bcs_service_api::{Group, RoutingDecision, ServiceError, ServiceResult, WebSendCommand};

pub async fn manages_any(flow: &BcsMessageFlow, group: &Group) -> bool {
    if let Some(live) = &flow.delivery_policy {
        let policy = live.snapshot.read().await;
        group.participants.iter().any(|p| policy.policy.manages_group(&p.bot_uuid))
    } else {
        group.participants.iter().any(|p| flow.group_delivery_limits.contains_key(&p.bot_uuid))
    }
}

/// Disabling admission must not turn a pending lane into a legacy bypass.
/// Existing work keeps draining; callers can retry after it has settled.
pub async fn guard_legacy_targets(
    flow: &BcsMessageFlow,
    targets: &[bcs_service_api::RoutingTarget],
    session_id: Option<&str>,
) -> ServiceResult<()> {
    let Some(service) = &flow.managed_deliveries else {
        return Ok(());
    };
    let policy = match &flow.delivery_policy { Some(live) => Some(live.snapshot.read().await.clone()), None => None };
    let legacy: Vec<_> = targets
        .iter()
        .filter(|t| !policy.as_ref().map_or_else(|| flow.group_delivery_limits.contains_key(&t.bot_uuid), |p| p.policy.manages_group(&t.bot_uuid)))
        .collect();
    if legacy.is_empty() {
        return Ok(());
    }
    let mut rows = Vec::new();
    for target in &legacy {
        use bcs_service_api::port::repo::message_delivery::DeliveryLookup;
        let scope = match session_id {
            Some(session) => DeliveryLookup::LanePending { bot: target.bot_uuid.clone(), session: session.into() },
            None => DeliveryLookup::BotPending(target.bot_uuid.clone()),
        };
        rows.extend(service.lookup(scope).await.map_err(|_| ServiceError::InternalError("queue drain lookup failed".into()))?);
    }
    use bcs_domain::message_delivery::MessageDeliveryStatus as Status;
    if rows.iter().any(|row| {
        legacy
            .iter()
            .any(|target| target.bot_uuid == row.target_bot_id)
            && !matches!(
                row.state.status,
                Status::Completed
                    | Status::Failed
                    | Status::Cancelled
                    | Status::Expired
                    | Status::RejectedCapacity
                    | Status::Consumed
                    | Status::DiscardedContext
            )
    }) {
        return Err(ServiceError::InvalidOperation {
            message: "queue_draining: existing work in the target lane must settle before legacy delivery resumes"
                .into(),
            request_id: None,
        });
    }
    // Pending context never blocks drain. The next Send is admitted as its
    // carrier even after policy is disabled; initialization must not be lost.
    Ok(())
}

pub(crate) async fn pending_context_carrier(flow: &BcsMessageFlow, bot: &str, kind: bcs_domain::DeliveryType, session: Option<&str>) -> ServiceResult<bool> {
    if kind != bcs_domain::DeliveryType::Send { return Ok(false); }
    let (Some(service), Some(session)) = (&flow.managed_deliveries, session) else { return Ok(false); };
    let now = chrono::Utc::now().timestamp_millis();
    let rows = service.lookup(bcs_service_api::port::repo::message_delivery::DeliveryLookup::LanePendingContextCarrier {
        bot: bot.into(), session: session.into(), now_ms: now,
    }).await.map_err(|_| ServiceError::InternalError("queue context drain lookup failed".into()))?;
    Ok(!rows.is_empty())
}

pub async fn resolve_group_session(
    flow: &BcsMessageFlow,
    group: &Group,
    session: Option<String>,
) -> ServiceResult<Option<String>> {
    if session.is_some()
        || group.group_strategy == GroupStrategy::StateMachine
        || !manages_any(flow, group).await
    {
        return Ok(session);
    }
    let sessions = flow.session_management.as_ref().ok_or_else(|| {
        ServiceError::InternalError("queue Session management unavailable".into())
    })?;
    let candidates = sessions
        .list_by_group(
            &group.id,
            Some(bcs_service_api::SessionStatus::Running),
            0,
            2,
            None,
            None,
        )
        .await
        .map_err(|_| ServiceError::InternalError("queue Session lookup failed".into()))?;
    if candidates.len() != 1 {
        return Err(ServiceError::InvalidOperation { message: "queue admission requires an explicit canonical Session when no unique running Session exists".into(), request_id: None });
    }
    Ok(Some(candidates[0].id.clone()))
}

pub async fn find_managed_run(
    flow: &BcsMessageFlow,
    command: &bcs_service_api::BotEventCommand,
) -> ServiceResult<Option<bcs_domain::message_delivery::PersistedMessageDelivery>> {
    let Some(service) = &flow.managed_deliveries else {
        return Ok(None);
    };
    let matches_run = |row: &bcs_domain::message_delivery::PersistedMessageDelivery| {
        row.target_bot_id == command.bot_id
            && row.group_id == command.group_id
            && command
                .bcs_session_id
                .as_ref()
                .is_none_or(|session| session == &row.session_id)
            && (row.run_id.as_deref() == Some(command.run_id.as_str())
                || row.request_id.as_deref() == Some(command.run_id.as_str())
                || row
                    .transport_context_json
                    .as_ref()
                    .and_then(|v| v.get("downstream_run_id"))
                    .and_then(|v| v.as_str())
                    == Some(command.run_id.as_str()))
    };
    let lookup = || service.lookup(bcs_service_api::port::repo::message_delivery::DeliveryLookup::Run {
        bot: command.bot_id.clone(), alias: command.run_id.clone(),
    });
    // Retain a received terminal even if the first DB lookup fails. Never
    // replay the whole event pipeline (which may contain external effects).
    let rows = if matches!(command.state, bcs_service_api::ChatEventState::Final
        | bcs_service_api::ChatEventState::Error | bcs_service_api::ChatEventState::Aborted)
        && matches!(command.event_type.as_str(), "chat" | "chat.event") {
        crate::storage_retry::retry(crate::storage_retry::shutdown(flow), "terminal_lookup",
            crate::storage_retry::managed_storage, lookup).await
    } else { lookup().await }
        .map_err(|_| ServiceError::InternalError("managed run lookup failed".into()))?;
    if rows.iter().any(|row| row.flow_kind == DeliveryFlowKind::DirectA2a && !matches_run(row)) {
        return Err(ServiceError::InvalidOperation { message: "direct event scope mismatch".into(), request_id: None });
    }
    if let Some(row) = rows.into_iter().find(&matches_run) {
        return Ok(Some(row));
    }
    Ok(None)
}

/// Reuse the session or legacy group participants already resolved for routing.
pub(crate) async fn needs_reply(flow: &BcsMessageFlow, group: &Group) -> bool {
    if flow.managed_deliveries.is_none() || group.group_strategy == GroupStrategy::StateMachine { return false; }
    if manages_any(flow, group).await { return true; }
    // A reply from an old direct run may be the first Send that can carry
    // retained initialization after queue policy was disabled. The scoped
    // admission below performs the authoritative lookup and propagates errors.
    let service = flow.managed_deliveries.as_ref().expect("checked above");
    for participant in &group.participants {
        match service.lookup(bcs_service_api::port::repo::message_delivery::DeliveryLookup::BotPendingContexts(participant.bot_uuid.clone())).await {
            Ok(rows) if rows.is_empty() => {},
            _ => return true,
        }
    }
    false
}

pub(crate) struct QueuedReply {
    pub target_ids: Vec<String>,
    /// A newly admitted logical relay, not a count of recipients or attempts.
    pub relayed: bool,
}

/// Returns handled target ids, including capacity rejections, so they cannot
/// bypass admission via legacy delivery. Only fresh accepted work counts.
pub(crate) async fn commit_routed_reply(
    flow: &BcsMessageFlow,
    group: &Group,
    event: &bcs_service_api::BotEventCommand,
    text: &str,
    decision: &RoutingDecision,
    contexts: Vec<(bcs_service_api::RoutingTarget, bcs_protocol::GroupContext)>,
    sender_name: &str,
    sender_owner: Option<String>,
    forward_hop: Option<u32>,
    strip_mentions: bool,
    normalized: Option<&crate::run_reply::RunReply>,
) -> ServiceResult<Option<QueuedReply>> {
    if group.group_strategy == GroupStrategy::StateMachine {
        return Ok(None);
    }
    let original = find_managed_run(flow, event).await?;
    let build_timing = crate::reply_timing::Timer::new("final.reply_build_and_admission_reads");
    if original.is_none() {
        guard_legacy_targets(flow, &decision.targets, event.bcs_session_id.as_deref()).await?;
    }
    if original.as_ref().is_some_and(|row| {
        matches!(
            row.state.status,
            bcs_domain::message_delivery::MessageDeliveryStatus::Completed
                | bcs_domain::message_delivery::MessageDeliveryStatus::Failed
                | bcs_domain::message_delivery::MessageDeliveryStatus::Cancelled
                | bcs_domain::message_delivery::MessageDeliveryStatus::Expired
        )
    }) {
        return Ok(Some(QueuedReply { relayed: false, target_ids: decision
                .targets
                .iter()
                .map(|t| t.bot_uuid.clone())
                .collect() }));
    }
    let policy = match &flow.delivery_policy { Some(live) => Some(live.snapshot.read().await.clone()), None => None };
    let reply_limits = if original.is_some() {
        &flow.group_reply_delivery_limits
    } else {
        &flow.group_delivery_limits
    };
    let mut selected = Vec::new();
    for (target, context) in contexts {
        let limit = if let Some(p) = &policy {
            (original.is_some() || p.policy.manages_group(&target.bot_uuid)).then(|| p.policy.bot(&target.bot_uuid).max_queued)
        } else { reply_limits.get(&target.bot_uuid).copied() };
        if let Some(limit) = limit { selected.push((target, context, limit, false)); }
        else if pending_context_carrier(flow, &target.bot_uuid, target.delivery_type, event.bcs_session_id.as_deref()).await? {
            let limit = policy.as_ref().map_or(100, |p| p.policy.bot(&target.bot_uuid).max_queued);
            selected.push((target, context, limit, true));
        }
    }
    if original.is_none() && selected.is_empty() {
        return Ok(None);
    }
    let service = flow
        .managed_deliveries
        .as_ref()
        .ok_or_else(|| ServiceError::InternalError("queue reply service unavailable".into()))?;
    let session_id = original
        .as_ref()
        .map(|r| r.session_id.clone())
        .or_else(|| event.bcs_session_id.clone())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| ServiceError::InternalError("queue reply Session missing".into()))?;
    // The reply's own session captured ahead of the downstream moves.
    let sync_session_id = session_id.clone();
    let provider_bypass_headers = if let Some(row) = &original {
        let context: crate::queued_group::QueuedTransportContext = serde_json::from_value(row.transport_context_json.clone()
            .ok_or_else(|| ServiceError::InternalError("original queue transport missing".into()))?)
            .map_err(|_| ServiceError::InternalError("invalid original queue transport metadata".into()))?;
        context.relay_route_headers.unwrap_or(context.provider_route_headers)
    } else if let Some(contexts) = &flow.bot_run_context {
        contexts.find_active_run(&event.run_id).await?
            .filter(|context| context.scope.bot_id == event.bot_id && context.scope.group_id == group.id
                && context.scope.session_id == session_id)
            .map(|context| context.provider_bypass_headers).unwrap_or_default()
    } else { Vec::new() };
    // The original event is immutable; only the admitted queue payload uses
    // the reconstructed full reply.
    let text = normalized.map(|reply| reply.text.as_str()).unwrap_or(text);
    let command = WebSendCommand {
        caller_execution: None,
        caller_ingress: None,
        speaking_lease: None,
        caller: bcs_service_api::CallerContext::Public,
        group_id: group.id.clone(),
        session_id: Some(session_id.clone()),
        from_actor_id: event.bot_id.clone(),
        from_name: Some(sender_name.into()),
        message: text.into(),
        mentions: decision.mentions.clone(),
        attachments: None,
        thinking: None,
        idempotency_key: None,
        source_im_message_id: None,
        channel_sender_identity: None,
        sender_conn_id: None,
        provider_bypass_headers,
    };
    let mut targets = Vec::new();
    for (target, context, limit, drain) in selected {
        let projection = QueuedGroupProjection::capture(
            flow,
            group,
            &command,
            decision,
            &target,
            sender_name.into(),
            sender_owner.clone(),
        )
        .await?
        .with_reply_context(context, forward_hop, strip_mentions);
        let rejection = projection.admission_rejection;
        let mut projection = serde_json::to_value(projection)?;
        projection["drain_context"] = serde_json::json!(drain);
        if let Some(policy) = &policy { projection["policy_version"] = serde_json::json!(policy.version); }
        // §7.2/§918 群内受控 A2A (review batch-3 §3.2): a Send-kind BOT
        // target of this routed reply derives through the SAME trusted
        // entry the coordination assign uses — when the replying Bot's run
        // carries a live root lineage, the reply is lineage-bounded
        // derived work (bounded by the parent's window, own turn budget,
        // session/group scope) and the four marks route it through the
        // §5.9 delegate branch; with no lineage (plain groups, bot-self
        // initiated turns) the lookup is a no-op and the row stays
        // ordinary. A refusal leaves the target ordinary as well — the
        // downstream CallerConfigurationDeliveryGate keeps the closed-
        // world behavior for caller-enabled targets instead of re-
        // broadcasting an untrusted A2A. Inject targets never derive:
        // injections never trigger tools/children/runs (§15.38).
        // A rejected recipient never executes and must not consume the
        // parent's nonrefundable invocation budget ahead of valid siblings.
        if rejection.is_none() && target.delivery_type == bcs_domain::DeliveryType::Send
            && target.bot_uuid != event.bot_id
        {
            let invocation = format!("reply:{}:{}", event.run_id, target.bot_uuid);
            match crate::caller_delegation::prepare_assignment(flow, event, &invocation, &target.bot_uuid).await {
                Ok(Some(delegation)) => {
                    let purpose = crate::caller_delegation::target_issuance_purpose(flow, &target.bot_uuid).await;
                    if let serde_json::Value::Object(map) = &mut projection {
                        map.insert("caller_required".into(), serde_json::Value::Bool(true));
                        map.insert(
                            "caller_task".into(),
                            serde_json::Value::String(text.to_string()),
                        );
                        // Trusted ordinary sender facts of the delegating Bot's
                        // reply: same wire-contract reason as the human seam —
                        // the protected send derives the envelope `from` from
                        // these, never from the protected subject.
                        map.insert("caller_channel".into(), serde_json::json!({
                            "actor_id": event.bot_id,
                            "actor_name": sender_name,
                        }));
                        let mut nested = serde_json::Map::new();
                        nested.insert("parent_run_id".to_string(), serde_json::Value::String(delegation.parent_run_id.clone()));
                        nested.insert("parent_attempt".to_string(), serde_json::Value::from(delegation.parent_attempt));
                        nested.insert("parent_bot_id".to_string(), serde_json::Value::String(delegation.parent_bot_id.clone()));
                        nested.insert("invocation_id".to_string(), serde_json::Value::String(delegation.invocation_id.clone()));
                        nested.insert("execution_purpose".to_string(), serde_json::Value::String(purpose.to_string()));
                        map.insert("caller_delegation".into(), serde_json::Value::Object(nested));
                    }
                }
                Ok(None) => {}
                Err(error) => {
                    tracing::warn!(
                        reply_run_id = %event.run_id,
                        from_bot_id = %event.bot_id,
                        target_bot_id = %target.bot_uuid,
                        error = %error,
                        "routed-reply derivation refused; the target keeps its ordinary closed-world handling"
                    );
                }
            }
        }
        targets.push(DeliveryAdmissionTarget { rejection,
            target_bot_id: target.bot_uuid,
            kind: target.delivery_type,
            max_queued: limit,
            semantic_projection_json: projection,
            run_id: None,
        });
    }
    let target_ids = targets.iter().map(|t| t.target_bot_id.clone()).collect();
    let now_ms = chrono::Utc::now().timestamp_millis();
    let message_id = uuid::Uuid::new_v4().to_string();
    let run_id = original
        .as_ref()
        .and_then(|r| r.run_id.clone())
        .unwrap_or_else(|| event.run_id.clone());
    let successful = event.state == bcs_service_api::ChatEventState::Final;
    let failed = event.state == bcs_service_api::ChatEventState::Error;
    let mut content = serde_json::json!({"text":text});
    if let Some(reply) = normalized {
        content["normalization"] = serde_json::json!({"version":1,"method":reply.method,
            "raw_final":reply.raw_final,"source_message_ids":reply.source_ids});
    }
    let owner_bot_id = crate::group_flow::manager_worker_self_owner(
        flow,
        &group.id,
        Some(&session_id),
        &event.bot_id,
    )
    .await;
    let (visibility_domain, audience) = crate::group_flow::persisted_message_visibility(Some(&group), &event.bot_id, SenderType::Bot, "chat", owner_bot_id.as_deref())?;
    let message = NewMessage {
        group_id: group.id.clone(),
        session_id,
        sender_id: event.bot_id.clone(),
        sender_type: SenderType::Bot,
        message_type: if failed { bcs_domain::CHAT_ERROR_MESSAGE_TYPE } else if successful { "run_reply" } else { "chat" }.into(),
        content: if failed { serde_json::Value::String(crate::bot_event::error_display_text(&event.event_payload)) } else { content },
        client_msg_id: Some(if failed { format!("chat-error:{run_id}") } else { format!("run-reply:{run_id}") }),
        visibility_domain,
        audience,
        owner_bot_id,
        created_at: now_ms as u64,
        run_id,
    };
    let display_text = normalized.map(|r| r.display.as_str()).unwrap_or(text);
    let display_message = if (successful || failed) && !display_text.is_empty() {
        let id = uuid::Uuid::new_v4().to_string();
        let mut display = message.clone();
        display.message_type = "chat".into();
        display.content = serde_json::Value::String(display_text.into());
        display.client_msg_id = Some(format!("run-display:{}", display.run_id));
        let event = prepare_message_event(flow, &id, &display)?;
        Some(bcs_service_api::port::repo::message_delivery::DeliveryDisplayMessage { message_id: id, message: display, event })
    } else { None };
    let record = if successful || failed { None } else { prepare_message_event(flow, &message_id, &message)? };
    let reply = AdmitMessageDeliveries {
        display_message,
        message_id,
        message,
        flow_kind: DeliveryFlowKind::Group,
        targets,
        now_ms,
        expire_at_ms: policy.as_ref().map_or(flow.delivery_queue_ttl_ms, |p| p.policy.queue_ttl_ms.map(|v| v as i64))
            .map(|ttl| now_ms.saturating_add(ttl)),
        event: record,
    };
    drop(build_timing);
    let reply_message_id = reply.message_id.clone();
    let mut fresh = true;
    if let Some(mut row) = original {
        use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent;
        use bcs_service_api::{DeliveryTransitionCommand, ManagedDeliveryError};
        let mut committed = false;
        let _timing = crate::reply_timing::Timer::new("final.transition_including_retries");
        for _ in 0..3 {
            let command = DeliveryTransitionCommand { caller_dispatch_commit: None, delivery_id: row.delivery_id.clone(),
            expected_state_version: row.state.state_version, event: match event.state {
                bcs_service_api::ChatEventState::Error => DeliveryLifecycleEvent::Failed,
                bcs_service_api::ChatEventState::Aborted => DeliveryLifecycleEvent::Aborted,
                _ => DeliveryLifecycleEvent::Completed,
            },
            now_ms, request_id: None, actor_id: None, reply: Some(reply.clone()), transport_context_json: None,
            deadline_at_ms: None, caller_cancel: None, caller_terminal: None };
            // Keep reply IDs, normalized text and expected version stable. If
            // commit succeeded but its response was lost, CAS conflicts and the
            // existing reread below confirms terminal without inserting twice.
            match crate::storage_retry::retry(crate::storage_retry::shutdown(flow), "terminal_commit",
                crate::storage_retry::managed_storage, || service.transition(command.clone())).await {
            Ok(_) => { committed = true; break; }
            Err(ManagedDeliveryError::Repository(bcs_service_api::port::repo::message_delivery::MessageDeliveryRepoError::Storage(_))) => return Err(ServiceError::InternalError("queue terminal transaction failed".into())),
            Err(_) => {
                row = find_managed_run(flow, event).await?.ok_or_else(|| ServiceError::InternalError("queue terminal run disappeared".into()))?;
                if matches!(row.state.status, bcs_domain::message_delivery::MessageDeliveryStatus::Completed
                    | bcs_domain::message_delivery::MessageDeliveryStatus::Failed | bcs_domain::message_delivery::MessageDeliveryStatus::Cancelled) {
                    return Ok(Some(QueuedReply { relayed: false, target_ids: decision.targets.iter().map(|t| t.bot_uuid.clone()).collect() }));
                }
            }
        }
        }
        if !committed {
            return Err(ServiceError::InternalError(
                "queue terminal changed concurrently".into(),
            ));
        }
    } else {
        let admitted = service
            .admit(reply)
            .await
            .map_err(|_| ServiceError::InternalError("queue reply admission failed".into()))?;
        fresh = !admitted.duplicate;
    }
    let rows = crate::storage_retry::retry(crate::storage_retry::shutdown(flow), "relay_admission_lookup",
        crate::storage_retry::managed_storage, || service.lookup(bcs_service_api::port::repo::message_delivery::DeliveryLookup::Message(reply_message_id.clone())))
        .await.map_err(|_| ServiceError::InternalError("queue relay admission lookup failed".into()))?;
    if failed {
        tracing::info!(group_id = %group.id, session_id = %command.session_id.as_deref().unwrap_or_default(),
            run_id = %event.run_id, bot_id = %event.bot_id, message_id = %reply_message_id,
            "terminal error projection committed with failed delivery");
    }
    let relayed = fresh && rows.iter().any(|row| !matches!(row.state.status,
        bcs_domain::message_delivery::MessageDeliveryStatus::RejectedCapacity | bcs_domain::message_delivery::MessageDeliveryStatus::Failed));
    // Bot 共享回复同步 (spec §6.4, L243③): a caller row's committed reply
    // enters the SAME-BOT containers' shared streams — every live container
    // of the replying bot, the executing one included, deduplicated by the
    // reply's canonical message id. Review-V P2-4: a transient failure now
    // retries a bounded 3 times with the SAME dedup id (the root dispatch
    // fan-out's discipline — every retry is idempotent) in a detached task;
    // the container's own next trusted ensure + history replay remains the
    // final recovery path beyond that. Shared reply publication is
    // independent of downstream routing success.
    if fresh {
        // Review P1.III.1: the trigger is the COMMITTED CANONICAL REPLY'S
        // OWN shared-stream owner — the Bot that EMITTED the reply (the
        // session is this reply's session, the content classification the
        // reply's flow kind). Never the reply's downstream deliveries (a
        // plain capture-built row never carries the caller mark, so the
        // old scan never fired), and never the DOWNSTREAM Bot's identity:
        // the replying Bot's containers are the ones whose shared stream
        // this reply enters. An ordinary group whose bots never ensured
        // caller containers simply indexes empty and no-ops here — caller
        // containers self-select through the live observe refs alone.
        let Some(observe) = flow.caller_observe.clone() else {
            return Ok(Some(QueuedReply { target_ids, relayed }));
        };
        let bot_id = event.bot_id.clone();
        // A routed group reply classifies as open chat for the shared
        // stream (L225): the group conversation is broadcast-visible to
        // the replying Bot's own containers. `session_id` is the reply
        // commit's resolved session (the caller-row commit resolution
        // a few lines above).
        if !matches!(
            bcs_domain::shared_stream::shared_kind_for_delivery(DeliveryFlowKind::Group),
            Some(bcs_domain::shared_stream::SharedContentKind::OpenChat)
        ) {
            return Ok(Some(QueuedReply { target_ids, relayed }));
        }
        let at_term = observe.current_term();
        let observe_group_id = group.id.clone();
        match flow.registry.resolve_delivery_target(&bot_id).await {
            Ok(target) => {
                let Some(port) = observe.injector_factory.injector_for(&target) else {
                    return Ok(Some(QueuedReply { target_ids, relayed }));
                };
                let credential = match &target {
                    bcs_domain::BotDeliveryTarget::HttpProvider { bcs_to_provider_token, .. } => {
                        bcs_to_provider_token.clone()
                    }
                    _ => bcs_domain::RedactedToken::new("observe"),
                };
                // Review-V P2-4: bounded redelivery of the SAME shared reply
                // (the reply's canonical message id dedups every retry) —
                // detached so a slow transport never stalls the reply commit.
                let index = observe.index.clone();
                let session = sync_session_id.clone();
                let message_id = reply_message_id.clone();
                let payload = text.to_string();
                let reply_bot = bot_id.clone();
                tokio::spawn(async move {
                    let mut attempts_left = 3u32;
                    loop {
                        let qualified = observe.qualified_port(port.clone(), &observe_group_id, &reply_bot, &session, at_term).await;
                        let result = match qualified {
                            Ok(Some(qualified)) => crate::observe_sync::fanout_shared_reply(
                            &index,
                            qualified.as_ref(),
                            &credential,
                            &reply_bot,
                            &session,
                            &message_id,
                            &payload,
                            chrono::Utc::now().timestamp_millis(),
                        )
                        .await,
                            Ok(None) => return,
                            Err(error) => Err(error),
                        };
                        match result {
                            Ok(injected) => {
                                tracing::debug!(
                                    bot_id = %reply_bot,
                                    message_id = %message_id,
                                    injected,
                                    "observe reply sync: shared reply reached the replying Bot's containers"
                                );
                                break;
                            }
                            Err(error) => {
                                let retryable = matches!(
                                    error,
                                    bcs_service_api::port::ObserveInjectError::Unavailable { retryable: true }
                                );
                                attempts_left = attempts_left.saturating_sub(1);
                                if retryable && attempts_left > 0 {
                                    tracing::warn!(
                                        bot_id = %reply_bot,
                                        message_id = %message_id,
                                        %error,
                                        remaining_attempts = attempts_left,
                                        "observe reply sync: transient failure; retrying with the same dedup id"
                                    );
                                    tokio::time::sleep(std::time::Duration::from_millis(200)).await;
                                    continue;
                                }
                                tracing::warn!(
                                    bot_id = %reply_bot,
                                    message_id = %message_id,
                                    %error,
                                    "observe reply sync finally failed; the container's sync pauses until its next trusted ensure"
                                );
                                break;
                            }
                        }
                    }
                });
            }
            Err(error) => {
                tracing::warn!(
                    bot_id = %bot_id,
                    %error,
                    "observe reply sync target resolution failed; the reply stays committed"
                );
            }
        }
    }
    Ok(Some(QueuedReply { target_ids, relayed }))
}

pub(crate) async fn settle_without_relay(
    flow: &BcsMessageFlow,
    command: &bcs_service_api::BotEventCommand,
    text: &str,
    normalized: Option<&crate::run_reply::RunReply>,
) -> ServiceResult<()> {
    let Some(row) = find_managed_run(flow, command).await? else {
        return Ok(());
    };
    let group = flow
        .group
        .get(&row.group_id)
        .await
        .unwrap_or_else(|| Group::new(&row.group_id, &row.target_bot_id, Vec::new()));
    let decision = RoutingDecision {
        targets: Vec::new(),
        mentions: Vec::new(),
        cleaned_message: text.into(),
        hidden_mentions: Vec::new(),
    };
    commit_routed_reply(
        flow,
        &group,
        command,
        text,
        &decision,
        Vec::new(),
        &command.bot_id,
        None,
        None,
        false,
        normalized,
    )
    .await?;
    Ok(())
}

pub async fn prepare_group_admission(
    flow: &BcsMessageFlow,
    group: &Group,
    command: &WebSendCommand,
    decision: &RoutingDecision,
    sender_name: &str,
    sender_owner: Option<String>,
) -> ServiceResult<Option<AdmitMessageDeliveries>> {
    prepare_group_admission_with_message(flow, group, command, decision, sender_name, sender_owner, None, &[]).await
}

pub(crate) async fn prepare_group_admission_with_message(
    flow: &BcsMessageFlow,
    group: &Group,
    command: &WebSendCommand,
    decision: &RoutingDecision,
    sender_name: &str,
    sender_owner: Option<String>,
    canonical_message: Option<(&str, &NewMessage)>,
    caller_admission_targets: &[String],
) -> ServiceResult<Option<AdmitMessageDeliveries>> {
    // State-machine is an independently gated business flow, even when its
    // transport happens to be the group endpoint.
    if group.group_strategy == GroupStrategy::StateMachine {
        return Ok(None);
    }
    guard_legacy_targets(flow, &decision.targets, command.session_id.as_deref()).await?;
    let policy = match &flow.delivery_policy { Some(live) => Some(live.snapshot.read().await.clone()), None => None };
    let mut selected = Vec::new();
    for target in &decision.targets {
        let limit = if let Some(p) = &policy {
            p.policy.manages_group(&target.bot_uuid).then(|| p.policy.bot(&target.bot_uuid).max_queued)
        } else { flow.group_delivery_limits.get(&target.bot_uuid).copied() };
        if let Some(limit) = limit { selected.push((target, limit, false)); }
        else if pending_context_carrier(flow, &target.bot_uuid, target.delivery_type, command.session_id.as_deref()).await? {
            let limit = policy.as_ref().map_or(100, |p| p.policy.bot(&target.bot_uuid).max_queued);
            selected.push((target, limit, true));
        }
        // Forced managed admission (spec §7.5.1, 2026-11-11 prod incident):
        // a caller-enabled target is never deliverable on the ordinary
        // inline transport — CallerConfigurationDeliveryGate refuses it
        // closed there — so the web_send caller seam MUST own these rows
        // regardless of the delivery policy's Enforce defaults. Without
        // this branch a Human's speech toward a caller-enabled bot on a
        // policy-disabled deployment falls to inline and dies at the
        // gate with CALLER_EXECUTION_UNAVAILABLE. Limits come from the
        // policy's per-bot values (mode-independent) with a queue-scale
        // fallback when no live policy is composed.
        else if caller_admission_targets.iter().any(|candidate| candidate == &target.bot_uuid) {
            let limit = policy.as_ref().map_or(20, |p| p.policy.bot(&target.bot_uuid).max_queued);
            selected.push((target, limit, false));
        }
    }
    if selected.is_empty() {
        return Ok(None);
    }
    if flow.managed_deliveries.is_none() || flow.message_repo.is_none() {
        return Err(ServiceError::InternalError(
            "queue admission is not configured".into(),
        ));
    }
    let session_id = command
        .session_id
        .as_deref()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| ServiceError::InvalidOperation {
            message: "queue admission requires the actual canonical Session".into(),
            request_id: None,
        })?;
    let mut targets = Vec::new();
    for (target, limit, drain) in selected {
        let projection = QueuedGroupProjection::capture_target(
            flow,
            group,
            command,
            decision,
            target,
            sender_name.to_owned(),
            sender_owner.clone(),
            caller_admission_targets.contains(&target.bot_uuid),
        )
        .await?;
        let rejection = projection.admission_rejection;
        let mut projection = serde_json::to_value(projection)?;
        projection["drain_context"] = serde_json::json!(drain);
        if let Some(policy) = &policy { projection["policy_version"] = serde_json::json!(policy.version); }
        // F1 (spec §8.2 — R6): pre-assign the canonical run identity
        // BEFORE the durable admission commits, so the sender can
        // install the run's operation binding and frozen producer
        // facts before ANY queue worker can execute the row. Only
        // executable Send targets get one; admission-time rejections
        // never run and stay unassigned.
        let run_id = (target.delivery_type == bcs_domain::DeliveryType::Send && rejection.is_none())
            .then(|| uuid::Uuid::new_v4().to_string());
        targets.push(DeliveryAdmissionTarget { rejection,
            target_bot_id: target.bot_uuid.clone(),
            kind: target.delivery_type,
            max_queued: limit,
            semantic_projection_json: projection,
            run_id,
        });
    }
    let now_ms = chrono::Utc::now().timestamp_millis();
    let (message_id, message) = match canonical_message {
        Some((id, message)) => (id.to_owned(), message.clone()),
        None => {
            let message_id = uuid::Uuid::new_v4().to_string();
            let sender_type = if command.from_actor_id.starts_with("human_") { SenderType::Human } else { SenderType::Bot };
            let (visibility_domain, audience) = crate::group_flow::persisted_message_visibility(Some(group), &command.from_actor_id, sender_type, "chat", None)?;
            let message = NewMessage {
                group_id: group.id.clone(),
                session_id: session_id.into(),
                sender_id: command.from_actor_id.clone(),
                sender_type: if command.from_actor_id.starts_with("human_") {
                    SenderType::Human
                } else {
                    SenderType::Bot
                },
                message_type: "chat".into(),
                content: queued_inbound_content(command),
                client_msg_id: command.idempotency_key.clone(),
                visibility_domain,
                audience,
                owner_bot_id: None,
                created_at: now_ms as u64,
                run_id: String::new(),
            };
            (message_id, message)
        }
    };
    let event = prepare_message_event(flow, &message_id, &message)?;
    Ok(Some(AdmitMessageDeliveries {
        display_message: None,
        message_id,
        message,
        flow_kind: DeliveryFlowKind::Group,
        targets,
        now_ms,
        expire_at_ms: policy.as_ref().map_or(flow.delivery_queue_ttl_ms, |p| p.policy.queue_ttl_ms.map(|v| v as i64))
            .map(|ttl| now_ms.saturating_add(ttl)),
        event,
    }))
}

pub fn prepare_message_event(
    flow: &BcsMessageFlow,
    message_id: &str,
    message: &NewMessage,
) -> ServiceResult<Option<bcs_service_api::port::repo::AppendEventRecord>> {
    use bcs_service_api::port::NewEvent;
    use bcs_service_api::types::{
        EVENT_SCHEMA_VERSION_V1, EventActor, EventActorType, EventScope, EventSubject,
    };
    let Some(factory) = flow.event_record_factory.as_ref() else {
        return Ok(None);
    };
    let mut content = message.content.clone();
    if let Some(attachments) = content
        .get_mut("attachments")
        .and_then(|v| v.as_array_mut())
    {
        for attachment in attachments {
            if let Some(object) = attachment.as_object_mut() {
                object.remove("url");
                object.remove("expires_at");
            }
        }
    }
    // Source attribution is consumed internally for IM reply routing, not
    // copied into public event streams.
    if let Some(object) = content.as_object_mut() {
        object.remove("channel_sender_identity");
        object.remove("source_im_message_id");
        if let Some(display) = object.remove("queue_display_text") {
            object.insert("text".into(), display);
        }
    }
    let (sender_type, actor_type) = match message.sender_type {
        SenderType::Human => ("human", EventActorType::Human),
        SenderType::Bot => ("bot", EventActorType::Bot),
        SenderType::System => ("system", EventActorType::System),
    };
    let mut data = std::collections::BTreeMap::from([
        ("logical_message_id".into(), serde_json::json!(message_id)),
        (
            "message_type".into(),
            serde_json::json!(message.message_type),
        ),
        (
            "sender".into(),
            serde_json::json!({"id":message.sender_id,"type":sender_type}),
        ),
        (
            "content".into(),
            serde_json::json!({"content_type":"application/json", "size_bytes":serde_json::to_vec(&content)?.len(),
            "json":content, "truncated":false}),
        ),
        ("attachments".into(), serde_json::json!([])),
    ]);
    if !message.run_id.is_empty() {
        data.insert("run_id".into(), serde_json::json!(message.run_id));
    }
    factory
        .prepare(NewEvent {
            event_id: format!("evt_{}", uuid::Uuid::new_v4()),
            event_type: "message.created".into(),
            schema_version: EVENT_SCHEMA_VERSION_V1.into(),
            producer: "bcs-message-flow".into(),
            producer_key: format!("message.created:{message_id}"),
            occurred_at: chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true),
            subject: EventSubject {
                subject_type: "message".into(),
                id: message_id.into(),
            },
            scope: EventScope {
                group_id: Some(message.group_id.clone()),
                session_id: Some(message.session_id.clone()),
                ..Default::default()
            },
            stream_key: format!("session:{}", message.session_id),
            actor: Some(EventActor {
                actor_type,
                id: message.sender_id.clone(),
                display_name: None,
            }),
            correlation_id: (!message.run_id.is_empty()).then(|| message.run_id.clone()),
            causation_event_id: None,
            trace_id: None,
            data,
        })
        .map_err(|error| ServiceError::InternalError(error.to_string()))
}

use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status};
use bcs_domain::{DeliveryType, NewMessage, SenderType};
use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
use bcs_message_flow::queued_payload::read_queued_payload;
use bcs_message_store::MemoryMessageRepo;
use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent as Event;
use bcs_service_api::port::repo::message_delivery::*;
use bcs_service_api::{
    DeliveryTransitionCommand, ManagedDeliveryError, ManagedMessageDeliveryService,
};
use std::sync::Arc;

fn admit(id: &str, kind: DeliveryType) -> AdmitMessageDeliveries {
    AdmitMessageDeliveries {
        display_message: None,
        message_id: id.into(),
        flow_kind: DeliveryFlowKind::Group,
        now_ms: 100,
        expire_at_ms: None,
        event: None,
        targets: vec![DeliveryAdmissionTarget { rejection: None,
            target_bot_id: "bot".into(),
            kind,
            max_queued: 20,
            semantic_projection_json: serde_json::json!({"version":1}), run_id: None,}],
        message: NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::Chat, audience: None,
            group_id: "group".into(),
            session_id: "session".into(),
            sender_id: "human".into(),
            sender_type: SenderType::Human,
            message_type: "chat".into(),
            client_msg_id: Some(id.into()),
            owner_bot_id: None,
            created_at: 100,
            run_id: String::new(),
            content: serde_json::json!({"text":id, "attachments":[{
                "attachment_id":id, "type":"file", "file_name":"f.txt", "url":"https://example.invalid/file"
            }]}),
        },
    }
}

fn transition(
    row: &bcs_domain::message_delivery::PersistedMessageDelivery,
    event: Event,
) -> DeliveryTransitionCommand {
    DeliveryTransitionCommand {
        delivery_id: row.delivery_id.clone(),
        expected_state_version: row.state.state_version,
        event,
        now_ms: 200,
        request_id: None,
        actor_id: Some("human".into()),
        reply: None,
        transport_context_json: None,
        deadline_at_ms: None,
    }
}

#[tokio::test]
async fn system_batch_retains_initialization_and_only_real_pending_context_allows_drain() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_config_api::message_delivery::{DeliveryPolicyRecord, BotDeliveryMode};
    let repo = Arc::new(MemoryMessageRepo::new());
    let mut initial = DeliveryPolicyRecord::default();
    initial.policy.flow_enabled.group = true; initial.policy.flow_enabled.system = true;
    initial.policy.defaults.mode = BotDeliveryMode::Enforce; initial.policy.queue_ttl_ms = Some(1);
    let policy = Arc::new(bcs_message_flow::delivery_policy::LiveDeliveryPolicy::new(repo.clone(), initial));
    let service = ManagedMessageDelivery::new(repo.clone()).with_policy(policy.clone());
    let mut context = admit("system-context", DeliveryType::Inject);
    context.flow_kind = DeliveryFlowKind::System;
    context.targets[0].semantic_projection_json["required_context"] = true.into();
    let required = service.admit_batch(vec![context]).await?.remove(0).deliveries.remove(0);
    assert_eq!(required.expire_at_ms, None);
    let version = { let mut p = policy.snapshot.write().await; p.policy.flow_enabled.group = false; p.policy.flow_enabled.system = false; p.version += 1; p.version };
    assert!(service.admit(admit("disabled", DeliveryType::Send)).await.is_err());
    let mut carrier = admit("drain", DeliveryType::Send);
    carrier.targets[0].semantic_projection_json = serde_json::json!({"version":1,"drain_context":true,"policy_version":version-1});
    assert!(service.admit(carrier.clone()).await.is_err());
    carrier.targets[0].semantic_projection_json["policy_version"] = version.into();
    let admitted = service.admit(carrier.clone()).await?.deliveries.remove(0);
    assert_eq!(repo.lookup(DeliveryLookup::Bound(admitted.delivery_id)).await?.len(), 1);
    carrier.message_id = "fake-drain".into(); carrier.message.client_msg_id = Some("fake-drain".into());
    assert!(service.admit(carrier).await.is_err(), "bound contexts cannot authorize additional drain carriers");
    Ok(())
}

#[tokio::test]
async fn send_start_rechecks_cross_session_capacity_under_mutation_lock() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_config_api::message_delivery::{DeliveryPolicyRecord, BotDeliveryMode};
    let repo = Arc::new(MemoryMessageRepo::new());
    let mut initial = DeliveryPolicyRecord::default();
    initial.policy.flow_enabled.group = true; initial.policy.defaults.mode = BotDeliveryMode::Enforce; initial.policy.defaults.max_running = 1;
    let policy = Arc::new(bcs_message_flow::delivery_policy::LiveDeliveryPolicy::new(repo.clone(), initial));
    let service = ManagedMessageDelivery::new(repo).with_policy(policy);
    let mut a = admit("race-a", DeliveryType::Send); a.message.session_id = "a".into();
    let mut b = admit("race-b", DeliveryType::Send); b.message.session_id = "b".into();
    let a = service.admit(a).await?.deliveries.remove(0); let b = service.admit(b).await?.deliveries.remove(0);
    let mut ca = transition(&a, Event::StartSend); ca.transport_context_json = Some(serde_json::json!({"policy_version":0}));
    let mut cb = transition(&b, Event::StartSend); cb.transport_context_json = Some(serde_json::json!({"policy_version":0}));
    let (a,b) = tokio::join!(service.transition(ca), service.transition(cb));
    assert_eq!(usize::from(a.is_ok()) + usize::from(b.is_ok()), 1);
    assert_eq!(service.active_count("bot").await?, 1);
    Ok(())
}

#[tokio::test]
async fn manual_resolution_is_atomic_audited_and_preserves_transport_metadata() -> Result<(), Box<dyn std::error::Error>> {
    for event in [Event::ResolveNotSent, Event::ResolveStopped] {
        let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
        let context = service.admit(admit("context", DeliveryType::Inject)).await?.deliveries.remove(0);
        let row = service.admit(admit("send", DeliveryType::Send)).await?.deliveries.remove(0);
        let mut start = transition(&row, Event::StartSend);
        start.transport_context_json = Some(serde_json::json!({"owner":{"kind":"http_provider"}}));
        let row = service.transition(start).await?;
        let row = service.transition(transition(&row, Event::TransportUnknown)).await?;
        let successor = service.admit(admit("successor", DeliveryType::Send)).await?.deliveries.remove(0);
        assert!(service.lane_blocked(&successor).await?);
        assert!(service.transition(transition(&row, event)).await.is_err(), "audit reason required");
        let mut resolve = transition(&row, event);
        resolve.request_id = row.request_id.clone();
        resolve.transport_context_json = Some(serde_json::json!({"reason":"verified downstream evidence"}));
        let settled = service.transition(resolve.clone()).await?;
        assert!(service.transition(resolve).await.is_err(), "stale manual resolution must conflict");
        assert!(!service.lane_blocked(&successor).await?);
        let metadata = settled.transport_context_json.as_ref().unwrap();
        assert_eq!(metadata["owner"]["kind"], "http_provider");
        assert_eq!(metadata["manual_resolution"]["actor_id"], "human");
        assert_eq!(metadata["manual_resolution"]["reason"], "verified downstream evidence");
        assert!(settled.terminal_at_ms.is_some());
        let context = service.lookup(DeliveryLookup::Id(context.delivery_id)).await?.remove(0);
        if event == Event::ResolveNotSent {
            assert_eq!(context.state.status, Status::Bound);
            assert_eq!(context.bound_to_delivery_id.as_ref(), Some(&successor.delivery_id));
        } else {
            assert_eq!(context.state.status, Status::Consumed);
        }
        let late = service.transition(transition(&settled, Event::Completed)).await?;
        assert_eq!(late.state, settled.state);
        assert_eq!(late.transport_context_json, settled.transport_context_json);
    }
    Ok(())
}

#[tokio::test]
async fn uncertain_attempts_receive_a_fresh_queue_ttl_and_expire_terminally()
-> Result<(), Box<dyn std::error::Error>> {
    use bcs_config_api::message_delivery::{BotDeliveryMode, DeliveryPolicyRecord};
    let repo = Arc::new(MemoryMessageRepo::new());
    let mut initial = DeliveryPolicyRecord::default();
    initial.policy.flow_enabled.group = true;
    initial.policy.defaults.mode = BotDeliveryMode::Enforce;
    initial.policy.queue_ttl_ms = Some(1_000);
    let policy = Arc::new(bcs_message_flow::delivery_policy::LiveDeliveryPolicy::new(repo.clone(), initial));
    let service = ManagedMessageDelivery::new(repo).with_policy(policy);
    let queued = service.admit(admit("unknown-expiry", DeliveryType::Send)).await?.deliveries.remove(0);
    assert_eq!(queued.expire_at_ms, Some(1_100));
    let mut start = transition(&queued, Event::StartSend);
    start.now_ms = 500;
    start.transport_context_json = Some(serde_json::json!({"policy_version":0,"connection_id":"provider-1"}));
    let dispatching = service.transition(start).await?;
    let mut uncertain = transition(&dispatching, Event::TransportUnknown);
    uncertain.now_ms = 600;
    uncertain.request_id = dispatching.request_id.clone();
    let uncertain = service.transition(uncertain).await?;
    assert_eq!(uncertain.state.status, Status::Unknown);
    assert_eq!(uncertain.expire_at_ms, Some(1_600));
    assert_eq!(uncertain.transport_context_json.as_ref().unwrap()["connection_id"], "provider-1");

    let mut expire = transition(&uncertain, Event::QueueExpired);
    expire.now_ms = 1_600;
    let expired = service.transition(expire).await?;
    assert_eq!(expired.state.status, Status::Expired);
    assert!(expired.state.may_have_been_sent);
    assert_eq!(expired.last_error_code.as_deref(), Some("unknown_ttl_expired"));
    assert_eq!(expired.transport_context_json.as_ref().unwrap()["connection_id"], "provider-1");
    let late = service.transition(transition(&expired, Event::Completed)).await?;
    assert_eq!(late.state, expired.state);

    let queued = service.admit(admit("cancel-unknown-expiry", DeliveryType::Send)).await?.deliveries.remove(0);
    let mut start = transition(&queued, Event::StartSend);
    start.now_ms = 700;
    start.transport_context_json = Some(serde_json::json!({"policy_version":0}));
    let dispatching = service.transition(start).await?;
    let mut cancel = transition(&dispatching, Event::CancelRequested);
    cancel.now_ms = 800;
    let cancelling = service.transition(cancel).await?;
    let mut unconfirmed = transition(&cancelling, Event::AbortUnconfirmed);
    unconfirmed.now_ms = 900;
    let cancel_unknown = service.transition(unconfirmed).await?;
    assert_eq!(cancel_unknown.state.status, Status::CancelUnknown);
    assert_eq!(cancel_unknown.expire_at_ms, Some(1_900));
    Ok(())
}

#[tokio::test]
async fn configured_retry_must_not_override_permanent_not_sent() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_config_api::message_delivery::{DeliveryPolicyRecord, BotDeliveryMode, SafeRetryConfig};
    let repo = Arc::new(MemoryMessageRepo::new());
    let mut initial = DeliveryPolicyRecord::default();
    initial.policy.flow_enabled.group = true;
    initial.policy.defaults.mode = BotDeliveryMode::Enforce;
    initial.policy.safe_retry = Some(SafeRetryConfig { max_retries: 3, backoff_ms: 1000 });
    let policy = Arc::new(bcs_message_flow::delivery_policy::LiveDeliveryPolicy::new(repo.clone(), initial));
    let service = ManagedMessageDelivery::new(repo).with_policy(policy);
    let row = service.admit(admit("permanent", DeliveryType::Send)).await?.deliveries.remove(0);
    let mut start = transition(&row, Event::StartSend);
    start.transport_context_json = Some(serde_json::json!({"policy_version":0}));
    let row = service.transition(start).await?;
    let mut failure = transition(&row, Event::DefinitelyNotSent { retry: false });
    failure.request_id = row.request_id.clone();
    let row = service.transition(failure).await?;
    assert_eq!(row.state.status, Status::Failed);
    assert_eq!(row.attempt_no, 1);
    assert!(!row.state.may_have_been_sent);
    Ok(())
}

#[tokio::test]
async fn instrumentation_counts_only_committed_nonduplicate_events() -> Result<(), Box<dyn std::error::Error>> {
    #[derive(Default)] struct Hook(std::sync::Mutex<Vec<&'static str>>);
    impl bcs_service_api::application::message_delivery::DeliveryInstrumentation for Hook {
        fn operation(&self, _: &'static str, _: f64, _: usize, _: bool) {}
        fn event(&self, name: &'static str, _: &bcs_domain::message_delivery::PersistedMessageDelivery) { self.0.lock().unwrap().push(name); }
    }
    let hook = Arc::new(Hook::default());
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())).with_instrumentation(hook.clone());
    let queued = service.admit(admit("metric", DeliveryType::Send)).await?.deliveries.remove(0);
    assert!(service.admit(admit("metric", DeliveryType::Send)).await?.duplicate);
    let running = service.transition(transition(&queued, Event::StartSend)).await?;
    assert!(service.transition(transition(&queued, Event::StartSend)).await.is_err());
    let done = service.transition(transition(&running, Event::Completed)).await?;
    service.transition(transition(&done, Event::Completed)).await?;
    assert_eq!(*hook.0.lock().unwrap(), vec!["admitted", "started", "terminal"]);
    Ok(())
}

#[tokio::test]
async fn bot_terminal_failure_records_a_distinct_error_code() -> Result<(), Box<dyn std::error::Error>> {
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
    let queued = service.admit(admit("bot-terminal-error", DeliveryType::Send)).await?.deliveries.remove(0);
    let running = service.transition(transition(&queued, Event::StartSend)).await?;
    let failed = service.transition(transition(&running, Event::Failed)).await?;

    assert_eq!(failed.state.status, Status::Failed);
    assert_eq!(failed.last_error_code.as_deref(), Some("bot_terminal_error"));
    Ok(())
}

#[tokio::test]
async fn transport_rejection_keeps_generic_failure_classification() -> Result<(), Box<dyn std::error::Error>> {
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
    let queued = service.admit(admit("transport-rejected", DeliveryType::Send)).await?.deliveries.remove(0);
    let running = service.transition(transition(&queued, Event::StartSend)).await?;
    let failed = service.transition(transition(&running, Event::TransportRejected)).await?;

    assert_eq!(failed.state.status, Status::Failed);
    assert_eq!(failed.last_error_code, None);
    Ok(())
}

#[tokio::test]
async fn safe_retry_preserves_identity_and_context_but_rotates_the_attempt()
-> Result<(), Box<dyn std::error::Error>> {
    let service =
        ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())).with_retry_backoff(123);
    service
        .admit(admit("context", DeliveryType::Inject))
        .await?;
    let queued = service
        .admit(admit("send", DeliveryType::Send))
        .await?
        .deliveries
        .remove(0);
    let first = service
        .transition(transition(&queued, Event::StartSend))
        .await?;
    let mut retry = transition(&first, Event::DefinitelyNotSent { retry: true });
    retry.request_id = first.request_id.clone();
    let waiting = service.transition(retry).await?;
    assert_eq!(waiting.available_at_ms, 323);
    assert!(!waiting.state.may_have_been_sent);
    let context = service
        .snapshot(None)
        .await?
        .into_iter()
        .find(|row| row.source_message_id == "context")
        .unwrap();
    assert_eq!(
        context.bound_to_delivery_id.as_deref(),
        Some(queued.delivery_id.as_str())
    );
    assert_eq!(context.state.status, Status::Bound);
    let mut start = transition(&waiting, Event::StartSend);
    start.now_ms = 323;
    let second = service.transition(start).await?;
    assert_eq!(second.run_id, first.run_id);
    assert_eq!(second.idempotency_key, first.idempotency_key);
    assert_ne!(second.request_id, first.request_id);
    assert_eq!(second.attempt_no, 2);
    Ok(())
}

#[tokio::test]
async fn notifications_follow_commits_and_do_not_replay_duplicate_admission() {
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
    let mut changes = service.subscribe();
    let admission = service
        .admit(admit("notification", DeliveryType::Send))
        .await
        .unwrap();
    let row = &admission.deliveries[0];
    assert_eq!(changes.try_recv().unwrap()[0].delivery_id, row.delivery_id);
    assert!(
        service
            .admit(admit("notification", DeliveryType::Send))
            .await
            .unwrap()
            .duplicate
    );
    assert!(changes.try_recv().is_err());
    service
        .update_wait_reasons(
            vec![(
                row.delivery_id.clone(),
                bcs_domain::message_delivery::DeliveryWaitReason::BotOffline,
            )],
            201,
        )
        .await
        .unwrap();
    let changed = changes.try_recv().unwrap().remove(0);
    assert_eq!(changed.state.state_version, row.state.state_version + 1);
    assert_eq!(
        changed.wait_reason,
        Some(bcs_domain::message_delivery::DeliveryWaitReason::BotOffline)
    );
    service
        .update_wait_reasons(
            vec![(
                row.delivery_id.clone(),
                bcs_domain::message_delivery::DeliveryWaitReason::BotOffline,
            )],
            202,
        )
        .await
        .unwrap();
    assert!(changes.try_recv().is_err());
    // Stale updates and disabled admission produce no success notification.
    assert!(
        service
            .transition(transition(row, Event::CancelRequested))
            .await
            .is_err()
    );
    assert!(changes.try_recv().is_err());
    service.set_admission_available(false);
    assert!(
        service
            .admit(admit("disabled", DeliveryType::Send))
            .await
            .is_err()
    );
    assert!(changes.try_recv().is_err());
    let cancelled = service
        .transition(transition(&changed, Event::CancelRequested))
        .await
        .unwrap();
    assert_eq!(cancelled.state.status, Status::Cancelled);
    assert_eq!(
        changes.try_recv().unwrap()[0].state.status,
        Status::Cancelled
    );
}

#[tokio::test]
async fn ack_persists_engine_identity_and_rejects_wrong_bot_and_alias_rebinding() {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = ManagedMessageDelivery::new(repo);
    let row = service
        .admit(admit("ack", DeliveryType::Send))
        .await
        .unwrap()
        .deliveries
        .remove(0);
    let mut start = transition(&row, Event::StartSend);
    start.transport_context_json =
        Some(serde_json::json!({"version":1, "downstream_session_key":"original"}));
    let started = service.transition(start).await.unwrap();
    let request_id = started.request_id.as_deref().unwrap();
    assert!(
        service
            .accept_run(request_id, "other-bot", Some("engine-1"), 300)
            .await
            .is_err()
    );
    assert!(
        service
            .accept_run("unknown-request", "bot", Some("engine-1"), 300)
            .await
            .unwrap()
            .is_none()
    );
    let accepted = service
        .accept_run(request_id, "bot", Some("engine-1"), 300)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(accepted.state.status, Status::Running);
    assert_eq!(accepted.run_id, started.run_id);
    assert_eq!(
        accepted.transport_context_json.as_ref().unwrap()["downstream_run_id"],
        "engine-1"
    );
    let duplicate = service
        .accept_run(request_id, "bot", Some("engine-1"), 301)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(duplicate.state.state_version, accepted.state.state_version);
    assert!(
        service
            .accept_run(request_id, "bot", Some("engine-2"), 302)
            .await
            .is_err()
    );
    let cancelling = service
        .transition(transition(&accepted, Event::CancelRequested))
        .await
        .unwrap();
    let late = service
        .accept_run(request_id, "bot", Some("engine-1"), 303)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(late.state.status, Status::Cancelling);
    assert_eq!(late.state.state_version, cancelling.state.state_version);
    service.recover(400).await.unwrap();
    let recovered = service.snapshot(None).await.unwrap().remove(0);
    assert_eq!(recovered.state.status, Status::CancelUnknown);
    assert_eq!(
        recovered.transport_context_json.unwrap()["downstream_run_id"],
        "engine-1"
    );
}

#[tokio::test]
async fn cancellation_rebinds_to_existing_successor_and_invalidates_prepared_payload()
-> Result<(), Box<dyn std::error::Error>> {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = ManagedMessageDelivery::new(repo.clone());
    service
        .admit(admit("context", DeliveryType::Inject))
        .await?;
    let first = service
        .admit(admit("first", DeliveryType::Send))
        .await?
        .deliveries
        .remove(0);
    let successor = service
        .admit(admit("successor", DeliveryType::Send))
        .await?
        .deliveries
        .remove(0);
    service
        .transition(transition(&first, Event::CancelRequested))
        .await?;
    let rows = service.snapshot(None).await?;
    let context = rows
        .iter()
        .find(|r| r.source_message_id == "context")
        .ok_or("missing context")?;
    let successor = rows
        .iter()
        .find(|r| r.delivery_id == successor.delivery_id)
        .ok_or("missing successor")?;
    assert_eq!(
        context.bound_to_delivery_id.as_ref(),
        Some(&successor.delivery_id)
    );
    assert_eq!(successor.state.state_version, 2);
    let payload =
        read_queued_payload(repo.as_ref(), successor, std::slice::from_ref(context)).await?;
    assert!(payload.text.contains("context"));
    assert!(payload.text.contains("successor"));
    assert!(!payload.text.contains("first"));
    assert_eq!(
        payload.attachments.len(),
        1,
        "Inject files must not gain Send visibility"
    );
    assert_eq!(payload.attachments[0].attachment_id, "successor");
    assert_eq!(payload.state_version, 2);
    Ok(())
}

const PRIVATE_BODY: &str = "[State Machine Run Result]\n{\"run_id\":\"private\"}";

fn private_result() -> AdmitMessageDeliveries {
    let mut command = admit("run-result:private", DeliveryType::Send);
    command.message.sender_id = bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER.into();
    command.message.sender_type = SenderType::System;
    command.message.message_type = "run_result".into();
    command.message.run_id = "private".into();
    command.message.content = serde_json::json!({"text": PRIVATE_BODY});
    command.message.visibility_domain = bcs_domain::MessageVisibilityDomain::StateMachine;
    command.message.audience = Some(bcs_domain::MessageAudience::directed(["bot"]).unwrap());
    command.message.owner_bot_id = Some("bot".into());
    command.targets[0].semantic_projection_json["run_result"] = true.into();
    command
}

fn image_context() -> AdmitMessageDeliveries {
    let mut context = admit("prior-image", DeliveryType::Inject);
    context.message.content["attachments"][0]["type"] = "image".into();
    context
}

async fn assert_history_and_image(
    repo: &MemoryMessageRepo,
    ordinary_id: &str,
) -> Result<(), Box<dyn std::error::Error>> {
    let carrier = repo.get_delivery(ordinary_id).await?.unwrap();
    let contexts = repo.lookup(DeliveryLookup::Bound(ordinary_id.into())).await?;
    assert_eq!(contexts.len(), 1);
    let payload = read_queued_payload(repo, &carrier, &contexts).await?;
    assert!(payload.text.contains("prior-image"));
    assert!(!payload.text.contains(PRIVATE_BODY));
    assert_eq!(payload.attachments.len(), 2);
    assert_eq!(payload.attachments[0].attachment_id, "prior-image");
    assert_eq!(payload.attachments[1].attachment_id, "ordinary");
    Ok(())
}

#[tokio::test]
async fn private_run_result_leaves_pending_history_and_image_for_next_send()
-> Result<(), Box<dyn std::error::Error>> {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = ManagedMessageDelivery::new(repo.clone());
    let context = service.admit(image_context()).await?.deliveries.remove(0);
    let result = service.admit(private_result()).await?.deliveries.remove(0);
    let bound = repo.lookup(DeliveryLookup::Bound(result.delivery_id.clone())).await?;
    assert!(bound.is_empty());
    let payload = read_queued_payload(repo.as_ref(), &result, &bound).await?;
    assert_eq!(payload.text, PRIVATE_BODY);
    assert!(payload.attachments.is_empty());
    let mut start = transition(&result, Event::StartSend);
    start.transport_context_json = Some(serde_json::json!({"context_selection": payload.selection}));
    let started = service.transition(start).await?;
    service.transition(transition(&started, Event::Completed)).await?;
    let pending = repo.get_delivery(&context.delivery_id).await?.unwrap();
    assert_eq!(pending.state.status, Status::PendingContext);
    assert_eq!(pending.state.state_version, context.state.state_version);
    let next = service.admit(admit("ordinary", DeliveryType::Send)).await?.deliveries.remove(0);
    assert_history_and_image(&repo, &next.delivery_id).await
}

#[tokio::test]
async fn cancellation_skips_private_run_result_and_rebinds_history_to_ordinary_send()
-> Result<(), Box<dyn std::error::Error>> {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = ManagedMessageDelivery::new(repo.clone());
    service.admit(image_context()).await?;
    let first = service.admit(admit("first", DeliveryType::Send)).await?.deliveries.remove(0);
    let result = service.admit(private_result()).await?.deliveries.remove(0);
    let next = service.admit(admit("ordinary", DeliveryType::Send)).await?.deliveries.remove(0);
    service.transition(transition(&first, Event::CancelRequested)).await?;
    let bound = repo.lookup(DeliveryLookup::Bound(result.delivery_id.clone())).await?;
    assert!(bound.is_empty());
    let payload = read_queued_payload(repo.as_ref(), &result, &bound).await?;
    assert_eq!(payload.text, PRIVATE_BODY);
    assert!(payload.attachments.is_empty());
    assert_eq!(repo.get_delivery(&result.delivery_id).await?.unwrap().state.state_version, result.state.state_version);
    assert_eq!(repo.get_delivery(&next.delivery_id).await?.unwrap().state.state_version, next.state.state_version + 1);
    assert_history_and_image(&repo, &next.delivery_id).await
}

#[tokio::test]
async fn rebuilt_private_run_result_releases_legacy_binding_without_reading_history()
-> Result<(), Box<dyn std::error::Error>> {
    check_legacy_result(false).await?;
    check_legacy_result(true).await
}

async fn check_legacy_result(safe_retry: bool) -> Result<(), Box<dyn std::error::Error>> {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = ManagedMessageDelivery::new(repo.clone());
    let mut context = service.admit(image_context()).await?.deliveries.remove(0);
    let mut result = service.admit(private_result()).await?.deliveries.remove(0);
    // Recreate the old persisted queue before dispatch or after DefinitelyNotSent.
    let expected_state_version = context.state.state_version;
    context.state.state_version += 1;
    context.state.status = Status::Bound;
    context.bound_to_delivery_id = Some(result.delivery_id.clone());
    if safe_retry {
        let expected_state_version = result.state.state_version;
        result.state.state_version += 1;
        result.attempt_no = 1;
        result.context_selection_json = Some(serde_json::json!({
            "version": 1, "max_messages": 12, "max_bytes": 4096, "bound_count": 1, "history_bytes": 100,
            "selected": [{"delivery_id": context.delivery_id, "state_version": context.state.state_version, "body_start": 0}]
        }));
        repo.commit_transition(vec![DeliveryCompareAndSet { expected_state_version, delivery: result.clone() }], None).await?;
    }
    repo.commit_transition(vec![DeliveryCompareAndSet { expected_state_version, delivery: context }], None).await?;
    let next = service.admit(admit("ordinary", DeliveryType::Send)).await?.deliveries.remove(0);
    let bound = repo.lookup(DeliveryLookup::Bound(result.delivery_id.clone())).await?;
    assert_eq!(bound.len(), 1);
    let payload = bcs_message_flow::queued_payload::read_queued_payload_with_projection(
        repo.as_ref(), &result, &bound, |row, text| {
            assert_eq!(row.delivery_id, result.delivery_id);
            Ok(text.into())
        },
    ).await?;
    assert_eq!(payload.text, PRIVATE_BODY);
    assert!(payload.attachments.is_empty());
    assert!(payload.selection.selected.is_empty());
    assert_eq!(payload.selection.bound_count, 0);
    assert_eq!(payload.selection.history_bytes, 0);
    let mut start = transition(&result, Event::StartSend);
    start.transport_context_json = Some(serde_json::json!({"context_selection": payload.selection}));
    let started = service.transition(start).await?;
    assert_eq!(started.context_selection_json, Some(serde_json::to_value(&payload.selection)?));
    if safe_retry {
        assert_eq!((payload.selection.max_messages, payload.selection.max_bytes), (12, 4096));
    }
    assert!(repo.lookup(DeliveryLookup::Bound(result.delivery_id)).await?.is_empty());
    service.transition(transition(&started, Event::Completed)).await?;
    assert_history_and_image(&repo, &next.delivery_id).await
}

#[tokio::test]
async fn bound_context_cannot_be_withdrawn_after_send_start()
-> Result<(), Box<dyn std::error::Error>> {
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
    service
        .admit(admit("context", DeliveryType::Inject))
        .await?;
    let first = service
        .admit(admit("first", DeliveryType::Send))
        .await?
        .deliveries
        .remove(0);
    let started = service
        .transition(transition(&first, Event::StartSend))
        .await?;
    let rows = service.snapshot(None).await?;
    let context = rows
        .iter()
        .find(|r| r.source_message_id == "context")
        .ok_or("context missing")?;
    assert!(matches!(
        service
            .transition(transition(context, Event::CancelRequested))
            .await,
        Err(ManagedDeliveryError::Conflict)
    ));
    service.recover(300).await?;
    let rows = service.snapshot(None).await?;
    let recovered = rows
        .iter()
        .find(|r| r.delivery_id == started.delivery_id)
        .ok_or("run missing")?;
    assert_eq!(recovered.state.status, Status::Unknown);
    service
        .transition(transition(recovered, Event::Completed))
        .await?;
    let rows = service.snapshot(None).await?;
    assert_eq!(
        rows.iter()
            .find(|r| r.source_message_id == "context")
            .ok_or("context missing")?
            .state
            .status,
        Status::Consumed
    );
    Ok(())
}

#[tokio::test]
async fn pending_and_bound_context_cancellation_do_not_start_a_run()
-> Result<(), Box<dyn std::error::Error>> {
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
    let pending = service
        .admit(admit("pending", DeliveryType::Inject))
        .await?
        .deliveries
        .remove(0);
    let cancelled = service
        .transition(transition(&pending, Event::CancelRequested))
        .await?;
    assert_eq!(cancelled.state.status, Status::Cancelled);
    assert!(cancelled.run_id.is_none());
    service.admit(admit("bound", DeliveryType::Inject)).await?;
    service.admit(admit("carrier", DeliveryType::Send)).await?;
    let rows = service.snapshot(None).await?;
    let bound = rows
        .iter()
        .find(|r| r.source_message_id == "bound")
        .ok_or("missing bound")?;
    service
        .transition(transition(bound, Event::CancelRequested))
        .await?;
    let rows = service.snapshot(None).await?;
    assert_eq!(
        rows.iter()
            .find(|r| r.source_message_id == "carrier")
            .ok_or("missing carrier")?
            .state
            .state_version,
        2
    );
    Ok(())
}

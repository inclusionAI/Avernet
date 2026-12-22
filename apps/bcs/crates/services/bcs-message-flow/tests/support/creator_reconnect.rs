//! Exercise the private Send through the same group delivery fixture.
use super::*;
use bcs_domain::message_delivery::{DeliveryWaitReason, MessageDeliveryStatus as Status};
use bcs_message_flow::{
    delivery_policy::LiveDeliveryPolicy,
    delivery_runtime::{DeliveryRuntime, DeliveryRuntimeConfig},
    managed_delivery::ManagedMessageDelivery,
    queued_group::QueuedGroupPreparation,
};
use bcs_service_api::{
    BotDeliveryCommand, BotDeliveryPort, BotDeliveryResult, BotDeliveryTarget,
    ManagedMessageDeliveryService, RunResultCommand, RunResultOutcome, RunResultPath,
    ServiceError, ServiceResult,
};
use std::{sync::{Mutex, atomic::{AtomicBool, Ordering}}, time::Duration};

#[derive(Clone, Copy, Debug, PartialEq)]
enum Fault { BeforeSend, WriterGone, Rejected, Ambiguous, Timeout, WrongBot, Ttl, RunExpired, Repeated, Revoked, Public }

struct Creator {
    service: Arc<ManagedMessageDelivery>,
    fault: Fault,
    offline: AtomicBool,
    attempts: Mutex<Vec<String>>,
}

#[async_trait::async_trait]
impl BotDeliveryPort for Creator {
    async fn is_available(&self, _: &BotDeliveryTarget) -> bool {
        !self.offline.load(Ordering::SeqCst)
    }

    async fn connection_identity(&self, _: &BotDeliveryTarget) -> Option<String> {
        let row = self.service.snapshot(None).await.unwrap().into_iter().find(|r| r.target_bot_id == "bot-driver").unwrap();
        let replaced = row.attempt_no > 0 && (self.fault == Fault::BeforeSend
            || row.attempt_no > 1 || row.state.status == Status::Queued);
        Some(if replaced { "new" } else { "old" }.into())
    }

    async fn deliver(&self, _: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        panic!("creator delivery must stay pinned")
    }

    async fn deliver_on_connection(&self, cmd: BotDeliveryCommand, id: &str) -> ServiceResult<BotDeliveryResult> {
        let row = self.service.snapshot(None).await.unwrap().into_iter().find(|r| r.target_bot_id == "bot-driver").unwrap();
        assert_eq!(row.run_id.as_ref(), Some(&cmd.run_id));
        assert_eq!(cmd.target_bot_id(), "bot-driver");
        let BcsFrame::Request(frame) = cmd.frame else { panic!("expected chat.send") };
        assert_eq!(row.request_id.as_ref(), Some(&frame.id));
        let channel = &frame.params.unwrap()["channel"];
        assert_eq!(channel["actor_id"], bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER);
        assert_eq!(channel["actor_name"], bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER_NAME);
        self.attempts.lock().unwrap().push(id.into());
        let error = match self.fault {
            Fault::Ambiguous => return Err(ServiceError::InternalError("writer outcome unknown".into())),
            Fault::Timeout => return std::future::pending().await,
            Fault::Rejected => Some(ServiceError::BotNotConnected("bot-driver".into())),
            _ if id == "old" || self.fault == Fault::Repeated => {
                self.offline.store(self.fault == Fault::WriterGone, Ordering::SeqCst);
                Some(ServiceError::DeliveryNotSent { code: "state_machine_send_not_enqueued", retryable: true })
            }
            _ => None,
        };
        let bot = if self.fault == Fault::WrongBot { "other" } else { "bot-driver" };
        Ok(BotDeliveryResult { target_bot_id: bot.into(), delivered: error.is_none(), error })
    }
}

async fn exercise(fault: Fault) {
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let mut group = support.group.get("group-1").await.unwrap();
    let sender = bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER;
    if fault == Fault::Public {
        let name = bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER_NAME;
        support.registry.insert_named_actor(sender, name).await;
        let actor = group.participants.iter_mut().find(|p| p.bot_uuid == "bot-observer").unwrap();
        actor.bot_uuid = sender.into();
        actor.bot_name = Some(name.into());
        support.group.upsert(group.clone()).await.unwrap();
    }
    let session = test_session("group-1:private", "group-1", group.participants);
    let repo = Arc::new(bcs_message_store::MemoryMessageRepo::new());
    let policy = Arc::new(LiveDeliveryPolicy::new(repo.clone(), Default::default()));
    {
        let mut config = policy.snapshot.write().await;
        assert!(config.policy.safe_retry.is_none());
        config.policy.defaults.min_send_interval_ms = 0;
        if fault == Fault::Ttl { config.policy.queue_ttl_ms = Some(250); }
        if fault == Fault::Public {
            use bcs_config_api::message_delivery::{BotDeliveryMode, SafeRetryConfig};
            config.policy.flow_enabled.group = true;
            config.policy.flow_enabled.system = true;
            config.policy.defaults.mode = BotDeliveryMode::Enforce;
            config.policy.safe_retry = Some(SafeRetryConfig { max_retries: 2, backoff_ms: 10 });
        }
    }
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()).with_policy(policy.clone()));
    let creator = Arc::new(Creator { service: service.clone(), fault, offline: false.into(), attempts: Default::default() });
    let flow = Arc::new(BcsMessageFlow::new(support.group.clone(), support.routing, support.registry,
        creator.clone(), support.frontend_delivery)
        .with_message_repo(repo).with_managed_deliveries(service.clone())
        .with_group_delivery_limits(std::collections::BTreeMap::from([("bot-driver".into(), 10), (sender.into(), 10)]))
        .with_bot_run_context(Arc::new(MemoryBotRunContextStore::new()))
        .with_session_management(Arc::new(StaticSessionManagement::new(session.clone()))));
    let notice = RunResultCommand {
        session_id: session.id, group_id: session.group_id, creator_bot_id: "bot-driver".into(),
        run_id: "private".into(), content: "[State Machine Run Result]\n{\"run_id\":\"private\"}".into(),
        created_at_ms: 1,
    };
    if fault == Fault::Public {
        flow.publish_state_machine_result(bcs_service_api::StateMachineResultPublishCommand {
            session_id: notice.session_id, group_id: notice.group_id, sender_bot_id: sender.into(),
            run_id: "ordinary".into(), content: notice.content, created_at_ms: 1,
        }).await.unwrap();
    } else {
        assert!(matches!(flow.publish_run_result(notice, RunResultPath::Managed, false).await.unwrap(),
            RunResultOutcome::Queued { .. }));
    }
    let worker = DeliveryRuntime {
        service: service.clone(), policy: Some(policy), transport: creator.clone(),
        preparation: Arc::new(QueuedGroupPreparation { flow: Arc::downgrade(&flow), deliveries: service.clone() }),
        config: DeliveryRuntimeConfig {
            max_safe_retries: 0, pause_dispatch: false, bots: Default::default(),
            tick: Duration::from_millis(2), expiry_tick: Duration::from_millis(5),
            io_timeout: Duration::from_secs(1),
            run_timeout: if fault == Fault::RunExpired { Duration::from_millis(250) } else { Duration::from_secs(30) },
            cancel_timeout: Duration::from_secs(1), startup_recovery_grace: Duration::ZERO,
            max_tasks: 1, max_abort_tasks: 1,
        },
    };
    let mut changes = service.subscribe();
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    let mut first = None;
    let mut requeued = false;
    let row = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            let Some(row) = changes.recv().await.unwrap().into_iter().find(|r| r.target_bot_id == "bot-driver") else { continue; };
            if row.state.status == Status::Dispatching && row.attempt_no == 1 && first.is_none() {
                first = Some(row.clone());
            }
            if row.state.status == Status::Queued && row.wait_reason == Some(DeliveryWaitReason::RetryBackoff) {
                // The offline check may change the wait reason during backoff.
                assert_ne!(fault, Fault::Public, "a matching wire sender cannot authorize a retry");
                requeued = true;
                let original = first.as_ref().unwrap();
                assert_eq!(row.attempt_no, 1);
                assert_eq!(row.request_id, original.request_id);
                let cutoff = (original.created_at_ms + 15_000).min(original.run_deadline_at_ms.unwrap())
                    .min(original.expire_at_ms.unwrap_or(i64::MAX));
                assert_eq!(row.expire_at_ms, Some(cutoff));
                assert_eq!(row.run_deadline_at_ms, original.run_deadline_at_ms);
                assert!(row.transport_context_json.is_none());
                assert!(!row.state.may_have_been_sent);
                if fault == Fault::Revoked {
                    support.group.remove_participant_from_master("group-1", "bot-driver").await;
                }
            }
            if row.wait_reason == Some(DeliveryWaitReason::BotOffline) {
                assert!(!row.state.may_have_been_sent);
                assert_eq!(service.active_count("bot-driver").await.unwrap(), 0);
                creator.offline.store(false, Ordering::SeqCst);
            }
            if row.submitted_at_ms.is_some() || matches!(row.state.status, Status::Unknown | Status::Failed | Status::Expired) {
                break row;
            }
        }
    }).await.unwrap();
    stop.send(true).unwrap();
    task.await.unwrap().unwrap();
    let first = first.unwrap();
    let (status, attempts, pins): (_, _, &[&str]) = match fault {
        Fault::BeforeSend => (Status::Dispatching, 2, &["new"]),
        Fault::WriterGone => (Status::Dispatching, 2, &["old", "new"]),
        Fault::Rejected | Fault::Revoked | Fault::Public => (Status::Failed, 1, &["old"]),
        Fault::Ambiguous | Fault::Timeout | Fault::WrongBot => (Status::Unknown, 1, &["old"]),
        Fault::Ttl | Fault::RunExpired => (Status::Expired, 1, &["old"]),
        Fault::Repeated => (Status::Failed, 2, &["old", "new"]),
    };
    assert_eq!(row.state.status, status, "{fault:?}");
    assert_eq!(requeued, !matches!(fault, Fault::Ambiguous | Fault::Timeout | Fault::WrongBot | Fault::Rejected | Fault::Public));
    if fault == Fault::Public {
        assert!(row.semantic_projection_json.get("run_result").is_none());
        assert!(row.state.may_have_been_sent);
    }
    assert_eq!(row.attempt_no, attempts);
    assert_eq!(creator.attempts.lock().unwrap().as_slice(), pins);
    assert_eq!(row.delivery_id, first.delivery_id);
    assert_eq!(row.run_id, first.run_id);
    assert_eq!(row.idempotency_key, first.idempotency_key);
    if attempts == 2 {
        assert_ne!(row.request_id, first.request_id);
        assert_eq!(row.run_deadline_at_ms, first.run_deadline_at_ms);
        assert_eq!(row.context_selection_json, first.context_selection_json);
    }
    if fault == Fault::Ttl { assert_eq!(row.expire_at_ms, first.expire_at_ms); }
    assert_eq!(service.snapshot(None).await.unwrap().iter().filter(|r| r.target_bot_id == "bot-driver").count(), 1);
}

#[tokio::test]
async fn public_result_with_matching_sender_id_and_name_keeps_ordinary_rejection() {
    exercise(Fault::Public).await;
}

#[tokio::test]
async fn creator_replaced_after_start_before_registration() { exercise(Fault::BeforeSend).await; }

#[tokio::test]
async fn creator_writer_gone_then_reconnected() { exercise(Fault::WriterGone).await; }

#[tokio::test]
async fn creator_retry_respects_expiry_and_budget() {
    exercise(Fault::Ttl).await;
    exercise(Fault::RunExpired).await;
    exercise(Fault::Repeated).await;
}

#[tokio::test]
async fn creator_rejection_or_ambiguous_result_never_replays() {
    exercise(Fault::Rejected).await;
    exercise(Fault::Ambiguous).await;
    exercise(Fault::Timeout).await;
    exercise(Fault::WrongBot).await;
}

#[tokio::test]
async fn creator_removal_during_backoff_prevents_resend() { exercise(Fault::Revoked).await; }

#[tokio::test]
async fn direct_creator_uses_original_socket_or_defers_without_unpinned_fallback() {
    #[derive(Clone, Copy, Debug, PartialEq)]
    enum Socket { Replaced, Unknown, Legacy, Provider }
    struct Direct {
        socket: Socket,
        attempts: Mutex<Vec<(String, Option<String>)>>,
    }
    #[async_trait::async_trait]
    impl BotDeliveryPort for Direct {
        async fn is_available(&self, _: &BotDeliveryTarget) -> bool { true }

        async fn connection_identity(&self, target: &BotDeliveryTarget) -> Option<String> {
            assert!(!target.is_http_provider());
            if self.socket == Socket::Legacy { return None; }
            Some(if self.attempts.lock().unwrap().is_empty() { "original" } else { "new" }.into())
        }

        async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
            assert_eq!(cmd.target.is_http_provider(), self.socket == Socket::Provider);
            self.attempts.lock().unwrap().push((cmd.run_id.clone(), None));
            let accepted = matches!(self.socket, Socket::Legacy | Socket::Provider);
            Ok(BotDeliveryResult {
                target_bot_id: cmd.target_bot_id().into(), delivered: accepted,
                error: (!accepted).then(|| ServiceError::BotNotConnected(cmd.target_bot_id().into())),
            })
        }

        async fn deliver_on_connection(&self, cmd: BotDeliveryCommand, pin: &str) -> ServiceResult<BotDeliveryResult> {
            self.attempts.lock().unwrap().push((cmd.run_id.clone(), Some(pin.into())));
            if self.socket == Socket::Unknown { return Err(ServiceError::InternalError("uncertain send".into())); }
            Ok(BotDeliveryResult {
                target_bot_id: cmd.target_bot_id().into(), delivered: pin == "new",
                error: (pin == "original").then_some(ServiceError::DeliveryNotSent { code: "state_machine_send_not_enqueued", retryable: true }),
            })
        }
    }

    for socket in [Socket::Replaced, Socket::Unknown, Socket::Legacy, Socket::Provider] {
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        if socket == Socket::Provider {
            support.registry.set_delivery_target("bot-driver", support::FakeRegistryService::provider_target("bot-driver")).await;
        }
        let group = support.group.get("group-1").await.unwrap();
        let session = test_session("group-1:direct", "group-1", group.participants);
        let creator = Arc::new(Direct { socket, attempts: Default::default() });
        let runs = Arc::new(MemoryBotRunContextStore::new());
        let flow = BcsMessageFlow::new(support.group, support.routing, support.registry,
            creator.clone(), support.frontend_delivery)
            .with_bot_run_context(runs.clone())
            .with_session_management(Arc::new(StaticSessionManagement::new(session.clone())));
        let notice = RunResultCommand {
            session_id: session.id, group_id: session.group_id, creator_bot_id: "bot-driver".into(),
            run_id: "private".into(), content: "[State Machine Run Result]\n{\"run_id\":\"private\"}".into(),
            created_at_ms: 1,
        };
        let expected = match socket {
            Socket::Replaced => RunResultOutcome::Deferred,
            Socket::Unknown => RunResultOutcome::Unknown,
            Socket::Legacy | Socket::Provider => RunResultOutcome::Delivered,
        };
        assert_eq!(flow.publish_run_result(notice.clone(), RunResultPath::Direct, false).await.unwrap(), expected, "{socket:?}");
        let first = creator.attempts.lock().unwrap().clone();
        assert_eq!(first.len(), 1);
        assert_eq!(first[0].1.as_deref(), matches!(socket, Socket::Replaced | Socket::Unknown).then_some("original"));
        assert_eq!(runs.find_active_run(&first[0].0).await.unwrap().is_none(), socket == Socket::Replaced);
        if socket == Socket::Replaced {
            // Only a subsequent checkpoint attempt may use the replacement.
            assert_eq!(flow.publish_run_result(notice, RunResultPath::Direct, false).await.unwrap(), RunResultOutcome::Delivered);
            let attempts = creator.attempts.lock().unwrap();
            assert_eq!(attempts.len(), 2);
            assert_eq!(attempts[1].1.as_deref(), Some("new"));
        }
    }
}

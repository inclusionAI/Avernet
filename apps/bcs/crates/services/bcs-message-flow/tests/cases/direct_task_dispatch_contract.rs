use super::*;
use bcs_service_api::{DirectTaskDispatchCommand, GroupStrategy, ParticipantRole, ServiceError};

use bcs_service_api::interceptor::{
    BlockReason, InterceptorDecision, MessageInterceptor, OutboundMessage,
};

struct PolicyBlock;
#[async_trait::async_trait]
impl MessageInterceptor for PolicyBlock {
    async fn on_outbound(&self, _: &mut OutboundMessage) -> InterceptorDecision {
        InterceptorDecision::Block(BlockReason {
            interceptor_id: "test".into(),
            code: "blocked".into(),
            message: "policy blocked dispatch".into(),
            user_visible: true,
        })
    }
}

struct NoTaskEvents;

#[async_trait::async_trait]
impl bcs_service_api::port::EventRecorderPort for NoTaskEvents {
    async fn record(
        &self,
        event: bcs_service_api::port::NewEvent,
    ) -> Result<bcs_service_api::port::EventRecordResult, bcs_service_api::port::EventRecordError>
    {
        panic!("rejected direct dispatch emitted {}", event.event_type)
    }
}

#[tokio::test]
async fn uuid_precedes_backfilled_alias_for_both_caller_gate_and_delivery() {
    for caller_target in [Some("worker-a"), Some("bot-observer"), None] {
        let unavailable = caller_target.is_none();
        let db = if unavailable {
            // An empty test database makes the configuration read fail.
            Arc::new(LocalSqliteDbPlugin::new().unwrap()) as Arc<dyn DbPlugin>
        } else {
            let db = sqlite_db().await;
            seed_caller_enabled_bearer_bot(db.as_ref(), caller_target.unwrap()).await;
            db
        };
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        let mut group = support.group.get("group-1").await.unwrap();
        group.group_strategy = GroupStrategy::ManagerWorker;
        for participant in &mut group.participants {
            participant.role = if participant.bot_uuid == "bot-driver" {
                ParticipantRole::Manager
            } else {
                ParticipantRole::Worker
            };
        }
        support.registry.insert_named_actor("worker-a", "bot-observer").await;
        let a = bcs_service_api::Participant::bot("worker-a", ParticipantRole::Worker);
        assert!(a.bot_name.is_none());
        group.participants.insert(0, a);
        let session = test_session("group-1:s", "group-1", group.participants.clone());
        support.group.upsert(group).await.unwrap();
        let managed = Arc::new(ManagedMessageDelivery::new(Arc::new(
            MemoryMessageRepo::new(),
        )));
        let providers = Arc::new(MemoryProviderStore::default());
        let mut flow = BcsMessageFlow::new(
            support.group.clone(),
            support.routing.clone(),
            support.registry.clone(),
            support.bot_delivery.clone(),
            support.frontend_delivery.clone(),
        )
        .with_session_management(Arc::new(StaticSessionManagement::new(session)))
        .with_managed_deliveries(managed.clone());
        if caller_target != Some("worker-a") { flow = flow.with_event_recorder(Arc::new(NoTaskEvents)); }
        flow.caller_admission = Some(Arc::new(CallerAdmissionDeps {
            handoff: Arc::new(HumanCallerDeliveryHandoff::new(16)),
            admission: managed.clone(),
            reserve_ttl_ms: 1000,
            control_plane: Arc::new(BotControlPlaneCore::new(
                Arc::new(PersistentBotRepo::new(db)),
                providers.clone(),
                providers,
            )),
        }));
        let cmd = DirectTaskDispatchCommand {
            session_id: "group-1:s".into(),
            message: "test".into(),
            target_bot: "bot-observer".into(),
            response_mode: None,
            timeout_s: None,
            caller_actor_id: None,
        };
        if caller_target == Some("worker-a") {
            let outcome = flow.dispatch_session_task(cmd).await.unwrap();
            assert_eq!(outcome.status, "dispatched");
            let targets = support.bot_delivery.targets().await;
            assert_eq!(targets.len(), 1);
            assert_eq!(targets[0].bot_id(), "bot-observer");
            continue;
        }
        let err = flow.dispatch_session_task(cmd.clone()).await.unwrap_err();
        if unavailable {
            assert!(matches!(err, ServiceError::InternalError(_)));
        } else {
            assert!(
                matches!(err, ServiceError::Forbidden(reason) if reason.starts_with(bcs_service_api::CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER))
            );
        }
        assert!(matches!(
            flow.dispatch_session_task(DirectTaskDispatchCommand {
                target_bot: "missing".into(),
                ..cmd.clone()
            })
            .await,
            Err(ServiceError::BotNotFound(_))
        ));
        assert!(matches!(
            flow.dispatch_session_task(DirectTaskDispatchCommand {
                caller_actor_id: Some("wrong".into()),
                ..cmd
            })
            .await,
            Err(ServiceError::Unauthorized(_))
        ));
        assert!(
            managed
                .snapshot(Some("group-1:s"))
                .await
                .unwrap()
                .is_empty()
        );
        assert!(support.bot_delivery.frames().await.is_empty());
    }
}

#[tokio::test]
async fn validates_session_snapshot_before_legacy_dispatch() {
    use bcs_service_api::{ParticipantMode, SessionStatus};
    for case in [
        "legacy",
        "ended",
        "missing",
        "bare",
        "no_manager",
        "two_managers",
        "muted",
        "nonworker",
        "blocked",
        "chat",
    ] {
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        let mut group = support.group.get("group-1").await.unwrap();
        group.group_strategy = if case == "chat" {
            GroupStrategy::Chat
        } else {
            GroupStrategy::ManagerWorker
        };
        group.service_mode = None;
        for p in &mut group.participants {
            p.role =
                if (case != "no_manager" && p.bot_uuid == "bot-driver") || case == "two_managers" {
                    ParticipantRole::Manager
                } else {
                    ParticipantRole::Worker
                };
            if case == "muted" && p.bot_uuid == "bot-observer" {
                p.mode = Some(ParticipantMode::Muted);
            }
        }
        let mut session = test_session(
            if case == "bare" {
                "group-1"
            } else {
                "group-1:s"
            },
            "group-1",
            group.participants.clone(),
        );
        if case == "ended" {
            session.status = SessionStatus::Completed;
        }
        let session_id = if case == "missing" {
            "other".into()
        } else {
            session.id.clone()
        };
        support.group.upsert(group).await.unwrap();
        let flow = BcsMessageFlow::new(
            support.group.clone(),
            support.routing.clone(),
            support.registry.clone(),
            support.bot_delivery.clone(),
            support.frontend_delivery.clone(),
        )
        .with_session_management(Arc::new(StaticSessionManagement::new(session)));
        let flow = if case == "blocked" {
            flow.with_interceptor(PolicyBlock)
        } else {
            flow
        };
        let result = flow
            .dispatch_session_task(DirectTaskDispatchCommand {
                session_id,
                target_bot: if case == "nonworker" {
                    "bot-driver"
                } else {
                    "bot-observer"
                }
                .into(),
                message: "test".into(),
                response_mode: None,
                timeout_s: None,
                caller_actor_id: None,
            })
            .await;
        match case {
            "blocked" => assert!(
                matches!(result, Err(ServiceError::Forbidden(reason)) if reason == "policy blocked dispatch")
            ),
            "legacy" => assert_eq!(result.unwrap().status, "dispatched"),
            "missing" | "bare" => assert!(
                matches!(result, Err(ServiceError::SessionNotFound(_))),
                "{case}: {result:?}"
            ),
            _ => assert!(
                matches!(result, Err(ServiceError::InvalidOperation { .. })),
                "{case}: {result:?}"
            ),
        }
    }
}

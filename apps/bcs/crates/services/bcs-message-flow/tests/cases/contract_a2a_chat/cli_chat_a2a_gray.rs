use std::sync::{Arc, Mutex as StdMutex};

use async_trait::async_trait;
use bcs_message_flow::CliChatA2aGrayDeliveryDecorator;
use bcs_service_api::{
    A2aChatService, BotEventOutcome, A2aGrayScene, DirectChatA2aGrayDispatchCommand,
    DirectChatA2aGrayPort, DirectChatA2aGrayTarget, ProviderEventIngestCommand,
    ProviderEventIngestService, ServiceError, ServiceResult,
};
use serde_json::{Value, json};

use super::*;

#[derive(Default)]
struct FakeA2aGrayInvoker {
    dispatched: StdMutex<Vec<(String, String, String, String)>>,
    active: StdMutex<HashSet<String>>,
    cancelled: StdMutex<Vec<String>>,
    cancel_events: StdMutex<std::sync::Weak<A2aChat>>,
    reject_reason: Option<String>,
}

#[async_trait]
impl DirectChatA2aGrayPort for FakeA2aGrayInvoker {
    fn prepare_target(&self, agent_card_json: &str) -> Result<DirectChatA2aGrayTarget, String> {
        if let Some(reason) = &self.reject_reason {
            return Err(reason.clone());
        }
        let value: Value = serde_json::from_str(agent_card_json).map_err(|e| e.to_string())?;
        let url = value
            .pointer("/supportedInterfaces/0/url")
            .and_then(Value::as_str)
            .ok_or_else(|| "no_bcn_http_interface".to_string())?;
        if !url.starts_with("https://gateway.example.test") {
            return Err("no_bcn_http_interface".to_string());
        }
        Ok(DirectChatA2aGrayTarget {
            selected_url: url.to_string(),
            protocol_binding: "JSONRPC".to_string(),
            filtered_card_json: agent_card_json.to_string(),
        })
    }

    async fn dispatch(&self, cmd: DirectChatA2aGrayDispatchCommand) -> ServiceResult<()> {
        assert_eq!(cmd.text_parts, ["hello"]);
        assert_eq!(cmd.to_bot_tags, ["release", "release", "beta"]);
        assert!(cmd.group_id.is_empty());
        self.active.lock().unwrap().insert(cmd.run_id.clone());
        self.dispatched.lock().unwrap().push((
            cmd.run_id,
            cmd.from_bot_id,
            cmd.target_bot_id,
            cmd.target.selected_url,
        ));
        Ok(())
    }

    async fn cancel_scoped(&self, run_id: &str, scope: &bcs_service_api::BotRunScope) -> bool {
        assert_eq!(scope.bot_id, "bot-target");
        assert_eq!(scope.session_id, "session-1");
        assert!(scope.group_id.is_empty());
        assert!(self.active.lock().unwrap().remove(run_id));
        self.cancelled.lock().unwrap().push(run_id.to_string());
        let events = self.cancel_events.lock().unwrap().upgrade();
        if let Some(events) = events {
            let aborted = json!({"type":"event", "event":"chat.event", "payload":{"state":"aborted"}});
            events.record_run_event(run_id, &aborted.to_string()).await.unwrap();
        }
        true
    }
}

#[derive(Default)]
struct NoopIngest;

#[async_trait]
impl ProviderEventIngestService for NoopIngest {
    async fn ingest_provider_event(
        &self,
        _: ProviderEventIngestCommand,
    ) -> ServiceResult<BotEventOutcome> {
        Ok(BotEventOutcome {
            bot_deliveries: Vec::new(),
            frontend_deliveries: Vec::new(),
            unregistered_run_ids: Vec::new(),
            mentions: Vec::new(),
            delivered_count: 1,
            failed_count: 0,
            delivery_results: Vec::new(),
        })
    }
}

fn cli_chat_command(target_bot_id: &str) -> A2aChatCommand {
    A2aChatCommand {
        client: Some("bcs-cli/1.0.0".to_string()),
        ..chat_command(target_bot_id)
    }
}

#[tokio::test]
async fn cli_chat_hitting_gray_routes_to_a2a_even_when_ws_disconnected_and_cancels() {
    let inner_delivery = Arc::new(RecordingDelivery::new(false));
    let invoker = Arc::new(FakeA2aGrayInvoker::default());
    let ingest: Arc<dyn ProviderEventIngestService> = Arc::new(NoopIngest);
    let contexts = Arc::new(bcs_message_flow::MemoryBotRunContextStore::new());
    let decorator = Arc::new(CliChatA2aGrayDeliveryDecorator::new(
        inner_delivery.clone(),
        invoker.clone(),
        Some(contexts.clone()),
    ));
    decorator.set_provider_event_ingest(&ingest);

    let registry = Arc::new(MemoryRegistry::default());
    registry
        .insert("bot-source", "public", Some("owner-1"))
        .await;
    registry.insert("bot-target", "public", None).await;
    registry.direct_targets.write().await.insert("bot-target".into(), support::FakeRegistryService::sdk_target("bot-target"));

    let service = Arc::new(A2aChat::new(
        decorator.clone(),
        Arc::new(ChatRunStore::new()),
        30_000,
        registry,
        friend_edge_store(vec![]).await,
        "dev".to_string(),
    )
    .with_bot_run_context(contexts)
    .with_bot_authority_hook(Some(staff_authority_default()))
    .with_a2a_sdk_invoker(Some(invoker.clone())));
    *invoker.cancel_events.lock().unwrap() = Arc::downgrade(&service);

    let outcome = service
        .chat(A2aChatCommand { tags: vec!["release".into(), "release".into(), "beta".into()],
            caller_wait_mode: Some("detach".into()), ..cli_chat_command("bot-target") })
        .await
        .expect("gray A2A should succeed without WS connection");
    assert_eq!(outcome.run_id, "run-1");
    assert_eq!(outcome.status, "running");

    // Legacy WS/HTTP provider delivery must NOT have been called
    assert!(inner_delivery.frames.read().await.is_empty());
    let dispatched = invoker.dispatched.lock().unwrap().clone();
    assert_eq!(dispatched.len(), 1);
    assert_eq!(dispatched[0].0, "run-1");
    assert_eq!(dispatched[0].1, "bot-source");
    assert_eq!(dispatched[0].2, "bot-target");

    // Cancel propagates to the A2A gray invoker
    let caller = CallerContext::Bot(BotActor {
        bot_uuid: "bot-source".to_string(),
    });
    let other_replica = A2aChat::new(
        inner_delivery.clone(), service.run_store(), 30_000, Arc::new(MemoryRegistry::default()),
        friend_edge_store(vec![]).await, "dev".into(),
    );
    let foreign = A2aChatService::cancel_run(&other_replica, caller.clone(), "run-1").await.unwrap();
    assert_eq!(foreign.response.as_ref().unwrap()["cancelled"], false);
    assert_eq!(foreign.response.as_ref().unwrap()["state"], "running");
    let stopped = A2aChatService::cancel_run(service.as_ref(), caller, "run-1").await.unwrap();
    assert_eq!(stopped.response.as_ref().unwrap()["cancelled"], true);
    assert_eq!(stopped.status, "cancelled");
    assert_eq!(invoker.cancelled.lock().unwrap().as_slice(), ["run-1"]);

    // Verify decorator holds Weak<ProviderEventIngestService> (no strong cycle)
    assert_eq!(Arc::strong_count(&ingest), 1);
}

#[tokio::test]
async fn cli_chat_uses_resolved_fallback_target() {
    let delivery = Arc::new(RecordingDelivery::new(true));
    let registry = Arc::new(MemoryRegistry::default());
    registry.insert("bot-source", "public", Some("owner-1")).await;
    registry.insert("bot-target", "public", None).await;
    let service = A2aChat::new(delivery.clone(), Arc::new(ChatRunStore::new()), 30_000,
        registry, friend_edge_store(vec![]).await, "dev".into())
        .with_bot_authority_hook(Some(staff_authority_default()));
    assert_eq!(service.chat(cli_chat_command("bot-target")).await.unwrap().status, "running");
    assert_eq!(delivery.frames.read().await.len(), 1);
}

#[tokio::test]
async fn non_cli_client_never_hits_a2a_gray_and_auth_runs_before_gray() {
    let inner_delivery = Arc::new(RecordingDelivery::new(true));
    let invoker = Arc::new(FakeA2aGrayInvoker::default());
    let ingest: Arc<dyn ProviderEventIngestService> = Arc::new(NoopIngest);
    let decorator = Arc::new(CliChatA2aGrayDeliveryDecorator::new(
        inner_delivery.clone(),
        invoker.clone(),
        None,
    ));
    decorator.set_provider_event_ingest(&ingest);

    let registry = Arc::new(MemoryRegistry::default());
    registry
        .insert("bot-source", "public", Some("owner-1"))
        .await;
    registry.insert("bot-target", "private", None).await;
    registry.direct_targets.write().await.insert("bot-target".into(), support::FakeRegistryService::sdk_target("bot-target"));
    let service = A2aChat::new(
        decorator,
        Arc::new(ChatRunStore::new()),
        30_000,
        registry,
        friend_edge_store(vec![]).await,
        "dev".to_string(),
    )
    .with_bot_authority_hook(Some(staff_authority_default()))
    .with_a2a_sdk_invoker(Some(invoker.clone()));

    // Unauthorized private bot (no friendship) MUST fail before A2A gray runs
    let err = service
        .chat(cli_chat_command("bot-target"))
        .await
        .unwrap_err();
    assert!(matches!(err, ServiceError::BotNotFound(_)), "got {err:?}");
    assert!(invoker.dispatched.lock().unwrap().is_empty());

    // Non-bcs-cli client goes straight to legacy delivery even in `mode = all`
    let pub_inner = Arc::new(RecordingDelivery::new(true));
    let pub_invoker = Arc::new(FakeA2aGrayInvoker::default());
    let pub_decorator = Arc::new(CliChatA2aGrayDeliveryDecorator::new(
        pub_inner.clone(),
        pub_invoker.clone(),
        None,
    ));
    pub_decorator.set_provider_event_ingest(&ingest);

    let pub_registry = Arc::new(MemoryRegistry::default());
    pub_registry
        .insert("bot-source", "public", Some("owner-1"))
        .await;
    pub_registry.insert("bot-target", "public", None).await;
    pub_registry.direct_targets.write().await.insert("bot-target".into(), support::FakeRegistryService::sdk_target("bot-target"));
    let pub_service = A2aChat::new(
        pub_decorator,
        Arc::new(ChatRunStore::new()),
        30_000,
        pub_registry,
        friend_edge_store(vec![]).await,
        "dev".to_string(),
    )
    .with_bot_authority_hook(Some(staff_authority_default()))
    .with_a2a_sdk_invoker(Some(pub_invoker.clone()));

    let _ = pub_service.chat(chat_command("bot-target")).await.unwrap();
    assert!(pub_invoker.dispatched.lock().unwrap().is_empty());
    assert_eq!(pub_inner.frames.read().await.len(), 1);
    assert!(inner_delivery.frames.read().await.is_empty());
}

#[derive(Default)]
struct RunChannelFrontendBridge {
    senders: RwLock<HashMap<String, mpsc::Sender<String>>>,
}

#[async_trait]
impl bcs_service_api::FrontendDeliveryPort for RunChannelFrontendBridge {
    async fn publish(
        &self,
        cmd: bcs_service_api::FrontendDeliveryCommand,
    ) -> ServiceResult<bcs_service_api::FrontendDeliveryResult> {
        let mut delivered = 0;
        if let Some(fallback) = cmd.run_fallback {
            if let Some(tx) = self.senders.read().await.get(&fallback.run_id).cloned() {
                if tx.send(fallback.event_json).await.is_ok() {
                    delivered = 1;
                }
            }
        }
        Ok(bcs_service_api::FrontendDeliveryResult {
            target: cmd.target,
            delivered,
        })
    }

    async fn unregister_run(&self, run_id: &str) -> ServiceResult<()> {
        self.senders.write().await.remove(run_id);
        Ok(())
    }
}

#[async_trait]
impl ChatRunEventPort for RunChannelFrontendBridge {
    async fn register(
        &self,
        run_id: String,
        _session_key: String,
        sender: mpsc::Sender<String>,
        _source: Option<String>,
        _from: Option<String>,
    ) {
        self.senders.write().await.insert(run_id, sender);
    }

    async fn unregister(&self, run_id: &str) {
        self.senders.write().await.remove(run_id);
    }
}

#[async_trait]
impl ChatRunCleanupPort for RunChannelFrontendBridge {
    async fn unregister(&self, run_id: &str) {
        self.senders.write().await.remove(run_id);
    }
}

struct MessageFlowIngestBridge {
    flow: Arc<bcs_message_flow::BcsMessageFlow>,
}

#[async_trait]
impl ProviderEventIngestService for MessageFlowIngestBridge {
    async fn ingest_provider_event(
        &self,
        command: ProviderEventIngestCommand,
    ) -> ServiceResult<BotEventOutcome> {
        bcs_service_api::MessageFlowService::handle_bot_event(self.flow.as_ref(), command.event)
            .await
    }
}

struct StreamingFakeA2aGrayInvoker {
    emit_error: bool,
    saw_run_context: std::sync::atomic::AtomicBool,
    dispatched: StdMutex<Vec<String>>,
}

impl StreamingFakeA2aGrayInvoker {
    fn new(emit_error: bool) -> Self {
        Self {
            emit_error,
            saw_run_context: std::sync::atomic::AtomicBool::new(false),
            dispatched: StdMutex::new(Vec::new()),
        }
    }
}

#[async_trait]
impl DirectChatA2aGrayPort for StreamingFakeA2aGrayInvoker {
    fn prepare_target(&self, agent_card_json: &str) -> Result<DirectChatA2aGrayTarget, String> {
        let value: Value = serde_json::from_str(agent_card_json).map_err(|e| e.to_string())?;
        let url = value
            .pointer("/supportedInterfaces/0/url")
            .and_then(Value::as_str)
            .ok_or_else(|| "no_bcn_http_interface".to_string())?;
        Ok(DirectChatA2aGrayTarget {
            selected_url: url.to_string(),
            protocol_binding: "JSONRPC".to_string(),
            filtered_card_json: agent_card_json.to_string(),
        })
    }

    async fn dispatch(&self, cmd: DirectChatA2aGrayDispatchCommand) -> ServiceResult<()> {
        if cmd.bot_run_context.is_some() {
            self.saw_run_context
                .store(true, std::sync::atomic::Ordering::SeqCst);
        }
        self.dispatched.lock().unwrap().push(cmd.run_id.clone());
        let emit_error = self.emit_error;
        tokio::spawn(async move {
            let make_cmd = |event_type: &str, state: bcs_service_api::ChatEventState, payload: Value| {
                ProviderEventIngestCommand {
                    source: bcs_service_api::ProviderEventSource::A2a {
                        binding: bcs_domain::a2a::A2aBinding::JsonRpc,
                        update_mode: bcs_domain::a2a::A2aUpdateMode::Stream,
                    },
                    event: bcs_service_api::BotEventCommand {
                        bot_id: cmd.target_bot_id.clone(),
                        run_id: cmd.run_id.clone(),
                        group_id: cmd.group_id.clone(),
                        event_type: event_type.to_string(),
                        state,
                        event_payload: payload,
                        bcs_session_id: Some(cmd.session_key.clone()),
                    },
                }
            };
            if emit_error {
                let _ = cmd
                    .event_sink
                    .ingest_provider_event(make_cmd(
                        "chat.event",
                        bcs_service_api::ChatEventState::Error,
                        json!({
                            "state": "error",
                            "run_id": cmd.run_id,
                            "error": "upstream gateway unavailable",
                            "message": {
                                "role": "assistant",
                                "content": [{ "type": "text", "text": "upstream gateway unavailable" }]
                            }
                        }),
                    ))
                    .await;
                return;
            }
            let _ = cmd
                .event_sink
                .ingest_provider_event(make_cmd(
                    "chat.event",
                    bcs_service_api::ChatEventState::Delta,
                    json!({
                        "state": "delta",
                        "run_id": cmd.run_id,
                        "delta_text": "thinking before tool "
                    }),
                ))
                .await;
            let _ = cmd
                .event_sink
                .ingest_provider_event(make_cmd(
                    "agent",
                    bcs_service_api::ChatEventState::ToolCallStart,
                    json!({
                        "state": "tool_call_start",
                        "stream": "tool",
                        "run_id": cmd.run_id,
                        "data": { "phase": "start", "name": "lookup", "toolCallId": "tc-1" }
                    }),
                ))
                .await;
            let _ = cmd
                .event_sink
                .ingest_provider_event(make_cmd(
                    "chat.event",
                    bcs_service_api::ChatEventState::Delta,
                    json!({
                        "state": "delta",
                        "run_id": cmd.run_id,
                        "delta_text": "final answer"
                    }),
                ))
                .await;
            let _ = cmd
                .event_sink
                .ingest_provider_event(make_cmd(
                    "chat.event",
                    bcs_service_api::ChatEventState::Final,
                    json!({
                        "state": "final",
                        "run_id": cmd.run_id,
                        "message": {
                            "role": "assistant",
                            "content": [{ "type": "text", "text": "final answer" }]
                        }
                    }),
                ))
                .await;
        });
        Ok(())
    }

}

#[tokio::test]
async fn cli_chat_a2a_gray_non_queued_end_to_end_flows_through_message_flow_to_chat_run_store() {
    for (emit_error, response_mode, expected_state, expected_text) in [
        (
            false,
            ChatResponseMode::AfterLastToolCall,
            "completed",
            "final answer",
        ),
        (
            true,
            ChatResponseMode::Full,
            "failed",
            "upstream gateway unavailable",
        ),
    ] {
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        support
            .registry
            .set_visibility("bot-observer", "public")
            .await;
        let run_bridge = Arc::new(RunChannelFrontendBridge::default());
        let contexts = Arc::new(bcs_message_flow::MemoryBotRunContextStore::new());
        let invoker = Arc::new(StreamingFakeA2aGrayInvoker::new(emit_error));
        let inner_delivery = Arc::new(RecordingDelivery::new(false));
        let decorator = Arc::new(CliChatA2aGrayDeliveryDecorator::new(
            inner_delivery.clone(),
            invoker.clone(),
            Some(contexts.clone()),
        ));

        support.registry.set_scene_target("bot-observer", A2aGrayScene::DirectA2a, support::FakeRegistryService::sdk_target("bot-observer")).await;

        let run_store = Arc::new(ChatRunStore::new());
        let service = Arc::new(
            A2aChat::new_with_run_ports(
                decorator.clone(),
                run_store.clone(),
                30_000,
                support.registry.clone(),
                friend_edge_store(vec![]).await,
                "dev".to_string(),
                run_bridge.clone(),
                run_bridge.clone(),
            )
            .with_bot_run_context(contexts.clone())
            .with_a2a_sdk_invoker(Some(invoker.clone())),
        );
        let flow = Arc::new(
            bcs_message_flow::BcsMessageFlow::new(
                support.group.clone(),
                support.routing.clone(),
                support.registry.clone(),
                decorator.clone(),
                run_bridge.clone(),
            )
            .with_bot_run_context(contexts.clone())
            .with_direct_chat(service.clone()),
        );
        let ingest: Arc<dyn ProviderEventIngestService> =
            Arc::new(MessageFlowIngestBridge { flow: flow.clone() });
        decorator.set_provider_event_ingest(&ingest);

        let caller = CallerContext::Bot(BotActor {
            bot_uuid: "bot-driver".to_string(),
        });
        let accepted = service
            .start_async_chat(AsyncA2aChatCommand {
                a2a_test_user: None,
                caller: caller.clone(),
                target_bot_id: "bot-observer".into(),
                message: "hello".into(),
                from_actor_id: Some("api-user".into()),
                run_channel_from: None,
                authenticated_staff_id: None,
                run_id: format!("e2e-run-{expected_state}"),
                session_key: format!("direct:e2e-{expected_state}"),
                timeout_ms: 10_000,
                client: Some("bcs-cli/1.0.0".into()),
                tags: vec![],
                response_mode,
                caller_wait_mode: None,
                organization_code: None,
                provider_bypass_headers: vec![],
            })
            .await
            .unwrap();
        assert_eq!(accepted.status, "running");
        let snapshot = tokio::time::timeout(Duration::from_secs(3), async {
            loop {
                let res = A2aChatService::get_run(service.as_ref(), caller.clone(), &accepted.run_id)
                    .await
                    .unwrap()
                    .response
                    .unwrap();
                let st = res["state"].as_str().unwrap_or("");
                if st == "completed" || st == "failed" {
                    break res;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("run should reach terminal state via BcsMessageFlow");

        assert_eq!(snapshot["state"], expected_state);
        if emit_error {
            assert_eq!(snapshot["error_message"], expected_text);
        } else {
            assert_eq!(snapshot["content"], expected_text);
        }
        assert!(invoker.saw_run_context.load(std::sync::atomic::Ordering::SeqCst));
        assert!(inner_delivery.frames.read().await.is_empty());
        assert_eq!(Arc::strong_count(&ingest), 1);
    }
}

#[tokio::test]
async fn cli_chat_a2a_gray_queued_mode_dispatches_via_runtime_and_guards_drain()
{
    use bcs_domain::message_delivery::MessageDeliveryStatus;
    use bcs_message_flow::delivery_policy::LiveDeliveryPolicy;
    use bcs_message_flow::delivery_runtime::{DeliveryRuntime, DeliveryRuntimeConfig};
    use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
    use bcs_message_flow::queued_group::QueuedGroupPreparation;
    use bcs_service_api::port::repo::message_delivery::DeliveryLookup;
    use bcs_service_api::ManagedMessageDeliveryService;

    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    support
        .registry
        .set_visibility("bot-observer", "public")
        .await;
    let sessions = Arc::new(bcs_session_store::MemorySessionRepo::new());
    let messages = Arc::new(
        bcs_message_store::MemoryMessageRepo::new()
            .with_environment("dev".into())
            .with_session_registry(sessions.session_registry()),
    );
    let session_service = Arc::new(bcs_session::SessionManagementServiceImpl::new(
        sessions.clone(),
        Arc::new(bcs_group_store::MemoryGroupRepo::new()),
    ));
    let delivery_policy = Arc::new(LiveDeliveryPolicy::new(messages.clone(), Default::default()));
    {
        let mut snapshot = delivery_policy.snapshot.write().await;
        snapshot.policy.flow_enabled.direct_a2a = true;
        snapshot.policy.defaults.mode =
            bcs_config_api::message_delivery::BotDeliveryMode::Enforce;
        snapshot.policy.defaults.max_running = 1;
        snapshot.policy.defaults.max_queued = 8;
    }
    delivery_policy
        .scheduler_available
        .store(true, std::sync::atomic::Ordering::SeqCst);
    let managed_service = Arc::new(
        ManagedMessageDelivery::new(messages.clone()).with_policy(delivery_policy.clone()),
    );

    // Underlying WebSocket delivery is OFFLINE (`connected = false`)
    let inner_delivery = Arc::new(RecordingDelivery::new(false));
    let invoker = Arc::new(StreamingFakeA2aGrayInvoker::new(false));
    let contexts = Arc::new(bcs_message_flow::MemoryBotRunContextStore::new());
    let decorator = Arc::new(CliChatA2aGrayDeliveryDecorator::new(
        inner_delivery.clone(),
        invoker.clone(),
        Some(contexts.clone()),
    ));

    support.registry.set_scene_target("bot-observer", A2aGrayScene::DirectA2a, support::FakeRegistryService::sdk_target("bot-observer")).await;

    let run_bridge = Arc::new(RunChannelFrontendBridge::default());
    let runs = Arc::new(bcs_chat_run_store::MemoryChatRunRepo::new());
    let direct = Arc::new(
        A2aChat::new_with_run_ports(
            decorator.clone(),
            Arc::new(ChatRunStore::with_repo(runs)),
            60_000,
            support.registry.clone(),
            Arc::new(bcs_test_support::NoopEdgeGrantRepo),
            "dev".to_string(),
            run_bridge.clone(),
            run_bridge.clone(),
        )
        .with_bot_run_context(contexts.clone())
        .with_session_management(session_service.clone())
        .with_a2a_sdk_invoker(Some(invoker.clone())),
    );
    let mut flow = bcs_message_flow::BcsMessageFlow::new(
        support.group.clone(),
        support.routing.clone(),
        support.registry.clone(),
        decorator.clone(),
        support.frontend_delivery.clone(),
    )
    .with_message_repo(messages.clone())
    .with_managed_deliveries(managed_service.clone())
    .with_session_management(session_service)
    .with_bot_run_context(contexts.clone())
    .with_direct_chat(direct.clone());
    flow.delivery_policy = Some(delivery_policy.clone());
    let flow = Arc::new(flow);
    flow.retain_terminal_events();
    let ingest: Arc<dyn ProviderEventIngestService> =
        Arc::new(MessageFlowIngestBridge { flow: flow.clone() });
    decorator.set_provider_event_ingest(&ingest);

    let caller = CallerContext::Bot(BotActor {
        bot_uuid: "bot-driver".to_string(),
    });
    // 1. Queued direct chat enters durable queue (does NOT bypass queue)
    let accepted = direct
        .start_async_chat(AsyncA2aChatCommand {
            a2a_test_user: None,
            caller: caller.clone(),
            target_bot_id: "bot-observer".into(),
            message: "queued gray request".into(),
            from_actor_id: None,
            run_channel_from: None,
            authenticated_staff_id: None,
            run_id: "queued-gray-1".into(),
            session_key: "direct:gray-session".into(),
            timeout_ms: 60_000,
            client: Some("bcs-cli/1.0.0".into()),
            tags: vec![],
            response_mode: ChatResponseMode::AfterLastToolCall,
            caller_wait_mode: Some("detach".into()),
            organization_code: None,
            provider_bypass_headers: vec![],
        })
        .await
        .unwrap();
    assert_eq!(accepted.status, "pending");
    assert!(invoker.dispatched.lock().unwrap().is_empty());

    // 2. Drain protection: disabling direct_a2a while row is pending blocks
    //    non-queued gray requests with Conflict("queue_draining")
    delivery_policy
        .snapshot
        .write()
        .await
        .policy
        .flow_enabled
        .direct_a2a = false;
    let drain_err = direct
        .start_async_chat(AsyncA2aChatCommand {
            a2a_test_user: None,
            caller: caller.clone(),
            target_bot_id: "bot-observer".into(),
            message: "should not bypass drain".into(),
            from_actor_id: None,
            run_channel_from: None,
            authenticated_staff_id: None,
            run_id: "bypass-attempt".into(),
            session_key: "direct:gray-session".into(),
            timeout_ms: 60_000,
            client: Some("bcs-cli/1.0.0".into()),
            tags: vec![],
            response_mode: ChatResponseMode::Full,
            caller_wait_mode: None,
            organization_code: None,
            provider_bypass_headers: vec![],
        })
        .await
        .unwrap_err();
    assert!(
        matches!(drain_err, ServiceError::Conflict(_)),
        "expected queue_draining conflict, got {drain_err:?}"
    );

    // 3. Re-enable and run DeliveryRuntime while WS is offline:
    //    DirectA2a gray row dispatches via A2A gray and completes end-to-end.
    delivery_policy
        .snapshot
        .write()
        .await
        .policy
        .flow_enabled
        .direct_a2a = true;
    let runtime = DeliveryRuntime {
        policy: Some(delivery_policy.clone()),
        service: managed_service.clone(),
        preparation: Arc::new(QueuedGroupPreparation {
            flow: Arc::downgrade(&flow),
            deliveries: managed_service.clone(),
        }),
        transport: decorator.clone(),
        config: DeliveryRuntimeConfig {
            max_safe_retries: 0,
            pause_dispatch: false,
            bots: Default::default(),
            tick: Duration::from_millis(10),
            expiry_tick: Duration::from_millis(20),
            io_timeout: Duration::from_secs(1),
            run_timeout: Duration::from_secs(30),
            cancel_timeout: Duration::from_secs(1),
            startup_recovery_grace: Duration::ZERO,
            max_tasks: 4,
            max_abort_tasks: 1,
        },
        caller_dispatch: None,
    };
    let (stop_tx, stop_rx) = tokio::sync::watch::channel(false);
    let worker = tokio::spawn(runtime.run(stop_rx));

    let snapshot = tokio::time::timeout(Duration::from_secs(3), async {
        loop {
            let res = A2aChatService::get_run(direct.as_ref(), caller.clone(), "queued-gray-1")
                .await
                .unwrap()
                .response
                .unwrap();
            if res["state"] == "completed" {
                break res;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("queued gray run should complete through DeliveryRuntime");

    assert_eq!(snapshot["content"], "final answer");
    let row = managed_service
        .lookup(DeliveryLookup::Id("queued-gray-1".into()))
        .await
        .unwrap()
        .remove(0);
    assert_eq!(row.state.status, MessageDeliveryStatus::Completed);
    assert_eq!(row.transport_context_json.as_ref().unwrap()["owner"], json!({
        "kind": "a2a", "provider_id": "sdk-provider", "provider_bot_ref": "bot-observer"
    }));
    assert_eq!(invoker.dispatched.lock().unwrap().as_slice(), ["queued-gray-1"]);
    assert!(inner_delivery.frames.read().await.is_empty());

    // Ordinary WS targets keep their own availability.
    let ws_target = BotDeliveryTarget::WebSocket {
        bot_id: "bot-observer".into(),
    };
    assert!(!decorator.is_available(&ws_target).await);

    stop_tx.send(true).unwrap();
    worker.await.unwrap().unwrap();
}

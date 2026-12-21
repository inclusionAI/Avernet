use super::*;
use bcs_a2a_binding_api::{Events, delivery::{DEDUP_EXTENSION, HttpCallTarget, HttpDeliveryPeer}};
use bcs_message_flow::a2a_delivery::A2aDeliveryCoreServiceImpl;
use bcs_service_api::{
    ServiceError,
    port::{SecretAccessError, SecretAccessPort, SecretRecord},
    types::{a2a::ChatGatewayConfig, a2a_auth::CHAT_GATEWAY, a2a_bot::A2aExtensionDeclaration},
};

struct GatewaySecrets { available: bool }

#[async_trait]
impl SecretAccessPort for GatewaySecrets {
    async fn get_secret(&self, name: &str) -> Result<SecretRecord, SecretAccessError> {
        assert_eq!(name, "gateway-key");
        if !self.available {
            return Err(SecretAccessError::Unavailable("private backend message".into()));
        }
        Ok(SecretRecord { name: name.into(), user: String::new(), value: "gateway-fixture".into() })
    }
}

#[derive(Default)]
struct Gateway {
    requests: Mutex<Vec<Value>>,
    poll_targets: Mutex<Vec<A2aInterface>>,
    subscribed: tokio::sync::Notify,
}

fn check_target(target: &HttpCallTarget) {
    assert!(target.chat_gateway);
    if target.interface.url == "https://gateway.example.test/rpc" {
        assert_eq!(target.interface.tenant.as_deref(), Some("bot"));
    }
    assert!(target.identity.is_none());
    assert_eq!(target.bearer.as_ref().unwrap().expose_secret(), "gateway-fixture");
}

fn task(state: &str) -> a2a::Task {
    serde_json::from_value(json!({"id":"remote", "contextId":"context", "status":{"state":state}})).unwrap()
}

#[async_trait]
impl HttpDeliveryPeer for Gateway {
    fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()> {
        check_target(target);
        Ok(())
    }
    async fn send_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        check_target(target);
        self.requests.lock().unwrap().push(json!(request));
        self.poll_targets.lock().unwrap().push(target.interface.clone());
        Ok(a2a::SendMessageResponse::Task(task("TASK_STATE_COMPLETED")))
    }
    async fn send_streaming_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        check_target(target);
        let mut requests = self.requests.lock().unwrap();
        requests.push(json!(request));
        if requests.len() == 1 {
            return Ok(Box::pin(stream::empty()));
        }
        Ok(Box::pin(stream::iter([Ok(a2a::StreamResponse::Task(task("TASK_STATE_WORKING")))])))
    }
    async fn get_task(&self, target: &HttpCallTarget, _: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        check_target(target);
        Ok(task("TASK_STATE_WORKING"))
    }
    async fn subscribe_to_task(&self, target: &HttpCallTarget, _: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        check_target(target);
        self.subscribed.notify_one();
        Ok(Box::pin(stream::pending()))
    }
    async fn cancel_task(&self, target: &HttpCallTarget, _: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        check_target(target);
        Ok(task("TASK_STATE_CANCELED"))
    }
}

async fn gateway_fixture(mode: A2aUpdateMode) -> (Fixture, Arc<Gateway>) {
    gateway_with_secrets(mode, true).await
}

async fn gateway_with_secrets(mode: A2aUpdateMode, available: bool) -> (Fixture, Arc<Gateway>) {
    let mut fixture = fixture(Mode::Wait).await;
    let peer = Arc::new(Gateway::default());
    let core = A2aDeliveryCoreServiceImpl::new(fixture.runs.clone(),
        Arc::new(bcs_message_flow::a2a_chat::ChatRunStore::with_repo(fixture.runs.clone())))
        .with_chat_gateway(ChatGatewayConfig {
            base_url: "https://gateway.example.test".into(), token_secret: "gateway-key".into(),
            ..Default::default()
        }, Arc::new(GatewaySecrets { available }));
    fixture.transport = A2aTaskDriver::new(Arc::new(core))
        .with_http_peer(peer.clone()).unwrap();
    fixture.transport.set_ingest(fixture.ingest.clone(), fixture.contexts.clone(), fixture.managed.clone()).unwrap();
    let BotDeliveryTarget::A2a { interface, credential_kind, extensions, .. } = &mut fixture.target else { unreachable!() };
    interface.binding = A2aBinding::JsonRpc;
    interface.url = "https://gateway.example.test/a2a/agents/bot".into();
    interface.update_mode = mode;
    *credential_kind = CHAT_GATEWAY.into();
    extensions.push(A2aExtensionDeclaration { uri: DEDUP_EXTENSION.into(), required: None, params: Value::Null });
    (fixture, peer)
}

fn tagged(mut command: BotDeliveryCommand, tags: Value) -> BotDeliveryCommand {
    let BcsFrame::Request(frame) = &mut command.frame else { unreachable!() };
    frame.params.as_mut().unwrap()["tags"] = tags;
    command
}

#[tokio::test]
async fn gateway_only_requires_direct_chat_and_correlates_replay_and_cancel_by_run() {
    let (fixture, peer) = gateway_fixture(A2aUpdateMode::Stream).await;
    let driver = &fixture.transport;
    let repo = &fixture.runs;
    let submission = command(&fixture, "direct").await;
    let mut context = fixture.contexts.get_context("direct").await.unwrap();
    context.group_id = "group".into();
    fixture.contexts.put_context(context.clone()).await;
    assert!(driver.deliver(submission.clone()).await.unwrap_err().to_string().contains("scope mismatch"));
    context.group_id.clear();
    fixture.contexts.put_context(context).await;
    let mut card = submission.clone();
    let BotDeliveryTarget::A2a { credential_kind, .. } = &mut card.target else { unreachable!() };
    *credential_kind = bcs_service_api::types::a2a_auth::PROVIDER_BEARER.into();
    assert!(driver.deliver(card).await.is_err());
    assert!(repo.gateway_run("direct").await.unwrap().unwrap().remote_task_id.is_none());
    assert!(peer.requests.lock().unwrap().is_empty());
    assert!(driver.deliver(submission.clone()).await.unwrap().delivered);
    tokio::time::timeout(Duration::from_secs(3), peer.subscribed.notified()).await.unwrap();
    assert!(driver.deliver(submission.clone()).await.unwrap().delivered);
    let changed = driver.deliver(tagged(submission, json!(["changed"]))).await.unwrap_err();
    assert!(changed.to_string().contains("Run identity conflict"));
    assert_eq!(peer.requests.lock().unwrap().len(), 2);
    let mut abort = BotAbortDeliveryCommand {
        target: fixture.target, command_id: "cancel".into(), run_id: None,
        group_id: String::new(), session_id: "session".into(), timeout_ms: 1000, provider_bypass_headers: vec![],
    };
    assert!(driver.abort(abort.clone()).await.is_err());
    abort.run_id = Some("direct".into());
    assert_eq!(driver.abort(abort).await.unwrap().aborted_run_ids, ["direct"]);
    assert_eq!(repo.gateway_run("direct").await.unwrap().unwrap().state, A2aRunState::Canceled);
}

#[tokio::test]
async fn stream_retry_recovery_and_cancel_keep_gateway_credentials_and_tag_identity() {
    let (fixture, peer) = gateway_fixture(A2aUpdateMode::Stream).await;
    let original = command(&fixture, "tagged").await;
    let tags = json!(["debug", "test", "debug"]);
    let submission = tagged(original.clone(), json!([" debug ", " ", "test", "debug"]));
    assert!(fixture.transport.deliver(submission).await.unwrap().delivered);
    tokio::time::timeout(Duration::from_secs(3), peer.subscribed.notified()).await.unwrap();
    assert!(fixture.transport.deliver(tagged(original.clone(), tags.clone())).await.unwrap().delivered);
    for changed in [json!(["test", "debug", "debug"]), json!(["debug", "test"]), json!([])] {
        let result = fixture.transport.deliver(tagged(original.clone(), changed)).await;
        assert!(result.unwrap_err().to_string().contains("Run identity conflict"));
    }
    {
        let requests = peer.requests.lock().unwrap();
        assert_eq!(requests.len(), 2);
        assert_eq!(requests[0], requests[1]);
        assert_eq!(requests[0]["message"]["metadata"], json!({"tags":tags}));
        assert!(requests[0].get("metadata").is_none());
        assert_eq!(requests[0]["message"]["parts"], json!([{"text":"测试"}]));
    }
    let result = fixture.transport.abort(BotAbortDeliveryCommand {
        target: fixture.target.clone(), command_id: "cancel".into(), run_id: Some("tagged".into()),
        group_id: String::new(), session_id: "session".into(), timeout_ms: 1000, provider_bypass_headers: vec![],
    }).await.unwrap();
    assert_eq!(result.aborted_run_ids, ["tagged"]);
}

#[tokio::test]
async fn rpc_gateway_carries_the_bot_tenant_to_the_http_peer() {
    let (mut fixture, peer) = gateway_fixture(A2aUpdateMode::Poll).await;
    let BotDeliveryTarget::A2a { interface, .. } = &mut fixture.target else { unreachable!() };
    interface.url = "https://gateway.example.test/rpc".into();
    interface.tenant = Some("bot".into());
    assert!(fixture.transport.deliver(command(&fixture, "rpc").await).await.unwrap().delivered);
    let record = fixture.runs.gateway_run("rpc").await.unwrap().unwrap();
    assert_eq!(record.remote_task_id.as_deref(), Some("remote"));
    let targets = peer.poll_targets.lock().unwrap();
    assert_eq!(targets[0].url, "https://gateway.example.test/rpc");
    assert_eq!(targets[0].tenant.as_deref(), Some("bot"));
    assert_eq!(peer.requests.lock().unwrap().len(), 1);
}

#[tokio::test]
async fn poll_sends_only_nonempty_gateway_tags_as_message_metadata() {
    for (tags, expected) in [
        (Some(json!(["first", "second"])), Some(json!({"tags":["first","second"]}))),
        (Some(json!([])), None),
        (Some(json!([" "])), None),
        (None, None),
    ] {
        let (fixture, peer) = gateway_fixture(A2aUpdateMode::Poll).await;
        let mut submission = command(&fixture, "poll").await;
        if let Some(tags) = tags {
            submission = tagged(submission, tags);
        }
        assert!(fixture.transport.deliver(submission).await.unwrap().delivered);
        let requests = peer.requests.lock().unwrap();
        assert_eq!(requests[0]["message"].get("metadata"), expected.as_ref());
        assert!(requests[0].get("metadata").is_none());
    }
}

#[tokio::test]
async fn gateway_secret_failure_is_definitely_not_sent() {
    let (fixture, peer) = gateway_with_secrets(A2aUpdateMode::Stream, false).await;
    let result = fixture.transport.deliver(command(&fixture, "unavailable").await).await;
    assert!(matches!(result, Err(ServiceError::DeliveryNotSent { retryable: true, .. })));
    assert!(fixture.runs.gateway_run("unavailable").await.unwrap().unwrap().remote_task_id.is_none());
    assert!(peer.requests.lock().unwrap().is_empty());
}

#[tokio::test]
async fn malformed_gateway_tags_are_rejected_before_reservation() {
    let (fixture, peer) = gateway_fixture(A2aUpdateMode::Poll).await;
    for invalid in [json!("unexpected"), json!(["first", 1])] {
        let submission = tagged(command(&fixture, "invalid-tags").await, invalid);
        let result = fixture.transport.deliver(submission).await.unwrap();
        assert!(!result.delivered);
        assert!(result.error.is_some());
        assert!(fixture.runs.gateway_run("invalid-tags").await.unwrap().unwrap().remote_task_id.is_none());
    }
    assert!(peer.requests.lock().unwrap().is_empty());
}

#[tokio::test]
async fn direct_agent_card_credentials_are_rejected_before_reservation() {
    let fixture = fixture(Mode::Message).await;
    let mut submission = command(&fixture, "legacy").await;
    let BotDeliveryTarget::A2a { credential_kind, .. } = &mut submission.target else { unreachable!() };
    *credential_kind = bcs_service_api::types::a2a_auth::ANONYMOUS.into();
    assert!(!fixture.transport.is_available(&submission.target).await);
    assert!(fixture.transport.deliver(submission).await.is_err());
    assert!(fixture.runs.gateway_run("legacy").await.unwrap().unwrap().remote_task_id.is_none());
    assert!(fixture.agent.requests.lock().unwrap().is_empty());
}

#[tokio::test]
async fn caller_provided_gateway_sends_session_context_and_mode_on_every_turn() {
    use bcs_service_api::types::a2a::ChatGatewayContextMode;
    #[derive(Default)]
    struct EchoGateway {
        requests: Mutex<Vec<Value>>,
        mismatched: Mutex<bool>,
        cancels: Mutex<Vec<String>>,
    }
    impl EchoGateway {
        fn reply(&self, request: &a2a::SendMessageRequest, state: &str) -> a2a::Task {
            let context = if *self.mismatched.lock().unwrap() {
                "unexpected-context".to_owned()
            } else {
                request.message.context_id.clone().expect("caller_provided must send contextId")
            };
            serde_json::from_value(json!({
                "id": format!("task-{}", request.message.message_id),
                "contextId": context,
                "status": {"state": state}
            })).unwrap()
        }
    }
    #[async_trait]
    impl HttpDeliveryPeer for EchoGateway {
        fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()> {
            check_target(target);
            Ok(())
        }
        async fn send_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest)
            -> Result<a2a::SendMessageResponse, a2a::A2AError> {
            check_target(target);
            self.requests.lock().unwrap().push(json!(request));
            Ok(a2a::SendMessageResponse::Task(self.reply(request, "TASK_STATE_COMPLETED")))
        }
        async fn send_streaming_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest)
            -> Result<Events, a2a::A2AError> {
            check_target(target);
            self.requests.lock().unwrap().push(json!(request));
            let state = if request.message.message_id == "cancel-run" { "TASK_STATE_WORKING" } else { "TASK_STATE_COMPLETED" };
            let task = self.reply(request, state);
            if state == "TASK_STATE_WORKING" {
                Ok(Box::pin(futures::StreamExt::chain(stream::iter([Ok(a2a::StreamResponse::Task(task))]), stream::pending())))
            } else {
                Ok(Box::pin(stream::iter([Ok(a2a::StreamResponse::Task(task))])))
            }
        }
        async fn get_task(&self, target: &HttpCallTarget, request: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
            check_target(target);
            Ok(serde_json::from_value(json!({"id": request.id, "contextId": "session", "status": {"state": "TASK_STATE_WORKING"}})).unwrap())
        }
        async fn subscribe_to_task(&self, target: &HttpCallTarget, _: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
            check_target(target);
            Ok(Box::pin(stream::pending()))
        }
        async fn cancel_task(&self, target: &HttpCallTarget, request: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
            check_target(target);
            self.cancels.lock().unwrap().push(request.id.clone());
            Ok(serde_json::from_value(json!({"id": request.id, "contextId": "session", "status": {"state": "TASK_STATE_CANCELED"}})).unwrap())
        }
    }

    for mode in [A2aUpdateMode::Stream, A2aUpdateMode::Poll] {
        let mut fixture = fixture(Mode::Wait).await;
        let peer = Arc::new(EchoGateway::default());
        let core = A2aDeliveryCoreServiceImpl::new(
            fixture.runs.clone(),
            Arc::new(bcs_message_flow::a2a_chat::ChatRunStore::with_repo(fixture.runs.clone())),
        )
        .with_chat_gateway(ChatGatewayConfig {
            base_url: "https://gateway.example.test".into(),
            token_secret: "gateway-key".into(),
            context_mode: ChatGatewayContextMode::CallerProvided,
        }, Arc::new(GatewaySecrets { available: true }));
        fixture.transport = A2aTaskDriver::new(Arc::new(core)).with_http_peer(peer.clone()).unwrap();
        fixture.transport.set_ingest(fixture.ingest.clone(), fixture.contexts.clone(), fixture.managed.clone()).unwrap();
        let BotDeliveryTarget::A2a { interface, credential_kind, .. } = &mut fixture.target else { unreachable!() };
        interface.binding = A2aBinding::JsonRpc;
        interface.url = "https://gateway.example.test/a2a/agents/bot".into();
        interface.update_mode = mode;
        *credential_kind = CHAT_GATEWAY.into();

        // Turn 1 and Turn 2 both pass contextId == session and metadata.contextMode == caller_provided.
        for run in ["turn-1", "turn-2"] {
            let cmd = tagged(command(&fixture, run).await, json!(["cli"]));
            assert!(fixture.transport.deliver(cmd).await.unwrap().delivered);
        }
        {
            let requests = peer.requests.lock().unwrap();
            assert_eq!(requests.len(), 2);
            for request in requests.iter() {
                assert_eq!(request["message"]["contextId"], "session");
                assert_eq!(request["message"]["metadata"], json!({"tags": ["cli"]}));
                assert_eq!(request["metadata"], json!({"contextMode": "caller_provided"}));
            }
        }
        if mode == A2aUpdateMode::Stream {
            assert!(fixture.transport.deliver(command(&fixture, "cancel-run").await).await.unwrap().delivered);
            let aborted = fixture.transport.abort(BotAbortDeliveryCommand {
                target: fixture.target.clone(), command_id: "cancel".into(), run_id: Some("cancel-run".into()),
                group_id: String::new(), session_id: "session".into(), timeout_ms: 1000, provider_bypass_headers: vec![],
            }).await.unwrap();
            assert_eq!(aborted.aborted_run_ids, ["cancel-run"]);
            assert_eq!(*peer.cancels.lock().unwrap(), ["task-cancel-run"]);
        }
        // A gateway that ignores caller_provided and returns a different contextId fails closed.
        *peer.mismatched.lock().unwrap() = true;
        assert!(fixture.transport.deliver(command(&fixture, "mismatch").await).await.is_err());
    }
}

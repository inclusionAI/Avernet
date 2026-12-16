use super::*;
use bcs_a2a_binding_api::{Events, delivery::{DEDUP_EXTENSION, HttpCallTarget, HttpDeliveryPeer}};
use bcs_app_identity_api::{CredentialError, OutboundAppIdentity, OutboundTarget, SensitiveHeader};
use bcs_message_flow::a2a_delivery::A2aDeliveryCoreServiceImpl;
use bcs_service_api::{
    ServiceError,
    port::{SecretAccessError, SecretAccessPort, SecretRecord},
    types::{a2a::ChatGatewayConfig, a2a_auth::CHAT_GATEWAY, a2a_bot::A2aExtensionDeclaration},
};
use sha2::{Digest, Sha256};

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

struct Identity;
impl OutboundAppIdentity for Identity {
    fn credential_for(&self, _: &OutboundTarget<'_>) -> Result<Option<SensitiveHeader>, CredentialError> {
        panic!("gateway must not resolve application credentials")
    }
}

#[derive(Default)]
struct Gateway {
    requests: Mutex<Vec<Value>>,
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
    let core = A2aDeliveryCoreServiceImpl::new(fixture.runs.clone(), Arc::new(MemoryProviderStore::new()))
        .with_chat_gateway(ChatGatewayConfig {
            base_url: "https://gateway.example.test".into(), token_secret: "gateway-key".into(),
        }, Arc::new(GatewaySecrets { available }));
    fixture.transport = A2aTaskDriver::new(Arc::new(core))
        .with_http_peer(peer.clone()).unwrap().with_app_identity(Arc::new(Identity)).unwrap();
    fixture.transport.set_ingest(fixture.ingest.clone(), fixture.contexts.clone()).unwrap();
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
        group_id: "group".into(), session_id: "session".into(), timeout_ms: 1000, provider_bypass_headers: vec![],
    }).await.unwrap();
    assert_eq!(result.aborted_run_ids, ["tagged"]);
}

#[tokio::test]
async fn rpc_gateway_carries_the_bot_tenant_to_storage_and_the_http_peer() {
    let (mut fixture, peer) = gateway_fixture(A2aUpdateMode::Poll).await;
    let BotDeliveryTarget::A2a { interface, .. } = &mut fixture.target else { unreachable!() };
    interface.url = "https://gateway.example.test/rpc".into();
    interface.tenant = Some("bot".into());
    assert!(fixture.transport.deliver(command(&fixture, "rpc").await).await.unwrap().delivered);
    let record = fixture.runs.get("rpc").await.unwrap().unwrap();
    assert_eq!(record.scope.interface_url, "https://gateway.example.test/rpc");
    assert_eq!(record.scope.tenant.as_deref(), Some("bot"));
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
    assert!(fixture.runs.get("unavailable").await.unwrap().is_none());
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
        assert!(fixture.runs.get("invalid-tags").await.unwrap().is_none());
    }
    assert!(peer.requests.lock().unwrap().is_empty());
}

#[tokio::test]
async fn provider_tags_do_not_change_legacy_payload_or_digest() {
    let fixture = fixture(Mode::Message).await;
    let submission = tagged(command(&fixture, "legacy").await, json!(["private"]));
    assert!(fixture.transport.deliver(submission).await.unwrap().delivered);
    let record = fixture.runs.get("legacy").await.unwrap().unwrap();
    assert_eq!(record.request_digest, hex::encode(Sha256::digest(r#"[{"text":"测试"}]"#.as_bytes())));
    assert!(fixture.agent.requests.lock().unwrap()[0]["message"].get("metadata").is_none());
}

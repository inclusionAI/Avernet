use std::{collections::HashMap, sync::{Arc, Mutex, atomic::{AtomicUsize, Ordering}}, time::{Duration, SystemTime, UNIX_EPOCH}};
use async_trait::async_trait;
use bcs_a2a_binding_api::{Events, delivery::{HttpCallTarget, HttpDeliveryPeer}};
use bcs_a2a_client_support::HttpCallHeaders;
use futures::stream;
use bcs_app_a2a_delivery::delivery::A2aTaskDriver;
use bcs_chat_run_store::{ChatRunRecord, ChatRunRepoPort, ChatRunCompletionPolicy, ChatRunState, MemoryChatRunRepo};
use bcs_service_api::{ChatResponseMode, port::repo::chat_run::ChatGatewayRepoPort};
use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
use bcs_message_store::MemoryMessageRepo;
use bcs_message_flow::MemoryBotRunContextStore;
use bcs_protocol::{BcsFrame, RequestFrame};
use bcs_service_api::{BotAbortDeliveryCommand, BotDeliveryCommand, BotDeliveryKind, BotDeliveryPort,
    BotDeliveryTarget, BotEventCommand, BotEventOutcome, BotRunContext, BotRunContextPort,
    ChatEventState, ProviderEventIngestCommand,
    ProviderEventIngestService, ProviderEventSource, RedactedToken, ServiceResult};
use bcs_service_api::types::a2a_delivery::A2aRunState;
use bcs_service_api::types::a2a_bot::{A2aBinding, A2aInterface, A2aUpdateMode};
use serde_json::{json, Value};

#[path="support/terminal_publication.rs"]
mod terminal_publication;
#[path="support/message_context.rs"]
mod message_context;
#[path="support/poll_delivery.rs"]
mod poll_delivery;
#[path="support/chat_gateway.rs"]
mod chat_gateway;

#[derive(Clone, Copy)]
enum Mode { Complete, Wait, MissingInitialTask, RecoverGet, DedupRetry, HttpError(u16), Terminal(&'static str), Message, MessageContext { first: &'static str, next: Option<&'static str> }, CancelDenied, RecoverState, UnspecifiedFlood, Flapping, EmptyRecoveries }
struct Agent {
    mode: Mode, sequence: AtomicUsize, requests: Mutex<Vec<Value>>, tasks: Mutex<HashMap<String, Value>>,
    cancels: Mutex<Vec<String>>,
    queries: AtomicUsize, subscriptions: AtomicUsize,
}

fn http_protocol_error(status: u16, code: i32, reason: &str) -> a2a::A2AError {
    let mut err = a2a::A2AError::new(code, format!("A2A HTTP {status}"));
    err.details = Some(vec![a2a::TypedDetail {
        type_url: "type.googleapis.com/google.rpc.ErrorInfo".into(),
        value: HashMap::from([("reason".into(), json!(reason)), ("domain".into(), json!("a2a-protocol.org"))]),
    }]);
    err
}

impl Agent {
    fn check_headers(&self, target: &HttpCallTarget) -> Result<axum::http::HeaderMap, a2a::A2AError> {
        let url = url::Url::parse(&target.interface.url).map_err(|_| bcs_a2a_binding_api::delivery::not_sent())?;
        target.request_headers(&url)
    }

    fn handle_stream(&self, bearer: Option<&str>, extensions: &str, request: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        assert_eq!(bearer, Some("test-a2a-bearer"));
        let body = serde_json::to_value(request).unwrap();
        self.requests.lock().unwrap().push(body);
        let sequence = self.sequence.fetch_add(1, Ordering::SeqCst) + 1;
        if let Mode::HttpError(status) = self.mode {
            return Err(http_protocol_error(status, a2a::error_code::CONTENT_TYPE_NOT_SUPPORTED, "CONTENT_TYPE_NOT_SUPPORTED"));
        }
        let id = format!("remote-{}", if matches!(self.mode, Mode::DedupRetry) { 1 } else { sequence });
        let final_state = match self.mode { Mode::Terminal(state) => state, Mode::Complete | Mode::RecoverGet | Mode::DedupRetry | Mode::RecoverState => "TASK_STATE_COMPLETED", _ => "TASK_STATE_WORKING" };
        let final_task = json!({"id":id,"contextId":"remote-context", "status":{"state":final_state},
            "artifacts":[{"artifactId":"answer","parts":[{"text":"你好世界"}]}]});
        self.tasks.lock().unwrap().insert(id.clone(), final_task.clone());
        let mut events = vec![json!({"task":{"id":id,"contextId":"remote-context", "status":{"state":"TASK_STATE_SUBMITTED"}}})];
        if matches!(self.mode, Mode::Message | Mode::MessageContext {..}) {
            events = vec![json!({"message":{"messageId":"standalone","role":"ROLE_AGENT","parts":[{"text":"无任务回复"}]}})];
            if let Mode::MessageContext { first, next } = self.mode {
                if let Some(context) = if sequence == 1 { Some(first) } else { next } {
                    events[0]["message"]["contextId"] = json!(context);
                }
            }
        } else if let Mode::Terminal(state) = self.mode {
            events.push(json!({"statusUpdate":{"taskId":id,"contextId":"remote-context","status":{"state":state}}}));
        } else if matches!(self.mode, Mode::DedupRetry) {
            assert_eq!(extensions, bcs_a2a_binding_api::delivery::DEDUP_EXTENSION);
            events = if sequence == 1 { vec![] } else { vec![json!({"task":final_task})] };
        } else if matches!(self.mode, Mode::MissingInitialTask) {
            events = vec![json!({"statusUpdate":{"taskId":id,"contextId":"remote-context","status":{"state":"TASK_STATE_WORKING"}}})];
        } else if matches!(self.mode, Mode::Complete) {
            events.push(json!({"artifactUpdate":{"taskId":id,"contextId":"remote-context","artifact":{"artifactId":"answer","parts":[{"text":"你好"}]},"append":false}}));
            events.push(json!({"artifactUpdate":{"taskId":id,"contextId":"remote-context","artifact":{"artifactId":"answer","parts":[{"text":"世界"}]},"append":true}}));
            events.push(json!({"statusUpdate":{"taskId":id,"contextId":"remote-context","status":{"state":"TASK_STATE_COMPLETED"}}}));
        } else if matches!(self.mode, Mode::RecoverGet | Mode::RecoverState | Mode::UnspecifiedFlood) {
            events.push(json!({"artifactUpdate":{"taskId":id,"contextId":"remote-context","artifact":{"artifactId":"answer",
                "parts":[{"text":"你好"}]},"append":false}}));
            if matches!(self.mode, Mode::RecoverState | Mode::UnspecifiedFlood) {
                for _ in 0..if matches!(self.mode, Mode::UnspecifiedFlood) { 4 } else { 1 } {
                    events.push(json!({"statusUpdate":{"taskId":id,"contextId":"remote-context","status":{"state":"TASK_STATE_UNSPECIFIED"}}}));
                }
            }
        }
        let items: Vec<Result<a2a::StreamResponse, a2a::A2AError>> = events.into_iter().map(|event| Ok(serde_json::from_value(event).unwrap())).collect();
        if matches!(self.mode, Mode::Wait | Mode::CancelDenied) {
            Ok(Box::pin(futures::StreamExt::chain(stream::iter(items), stream::pending())))
        } else {
            Ok(Box::pin(stream::iter(items)))
        }
    }

    fn handle_get(&self, bearer: Option<&str>, id: &str) -> Result<a2a::Task, a2a::A2AError> {
        assert_eq!(bearer, Some("test-a2a-bearer"));
        let query = self.queries.fetch_add(1, Ordering::SeqCst);
        if matches!(self.mode, Mode::HttpError(_)) { return Err(a2a::A2AError::internal("A2A HTTP 503")); }
        if matches!(self.mode, Mode::RecoverGet) && query == 0 { return Err(a2a::A2AError::internal("A2A HTTP 503")); }
        Ok(serde_json::from_value(self.tasks.lock().unwrap().get(id).unwrap().clone()).unwrap())
    }

    fn handle_cancel(&self, id: &str) -> Result<a2a::Task, a2a::A2AError> {
        self.cancels.lock().unwrap().push(id.to_owned());
        if matches!(self.mode, Mode::CancelDenied) {
            return Err(http_protocol_error(409, a2a::error_code::TASK_NOT_CANCELABLE, "TASK_NOT_CANCELABLE"));
        }
        let mut tasks = self.tasks.lock().unwrap();
        let task = tasks.get_mut(id).unwrap();
        task["status"]["state"] = json!("TASK_STATE_CANCELED");
        Ok(serde_json::from_value(task.clone()).unwrap())
    }

    fn handle_subscribe(&self, bearer: Option<&str>, task_id: &str) -> Result<Events, a2a::A2AError> {
        assert_eq!(bearer, Some("test-a2a-bearer"));
        let subscription = self.subscriptions.fetch_add(1, Ordering::SeqCst) + 1;
        let events = if matches!(self.mode, Mode::EmptyRecoveries) { vec![] } else {
            assert!(matches!(self.mode, Mode::Flapping));
            let state = if subscription >= 5 { "TASK_STATE_COMPLETED" } else { "TASK_STATE_WORKING" };
            self.tasks.lock().unwrap().get_mut(task_id).unwrap()["status"]["state"] = json!(state);
            vec![json!({"statusUpdate":{"taskId":task_id,"contextId":"remote-context","status":{"state":state}}})]
        };
        let items: Vec<Result<a2a::StreamResponse, a2a::A2AError>> = events.into_iter().map(|event| Ok(serde_json::from_value(event).unwrap())).collect();
        Ok(Box::pin(stream::iter(items)))
    }
}

#[async_trait]
impl HttpDeliveryPeer for Agent {
    fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()> {
        assert!(target.chat_gateway && target.identity.is_none());
        target.validate_headers()
    }
    async fn send_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        let headers = self.check_headers(target)?;
        poll_delivery::send(self, &headers, request)
    }
    async fn send_streaming_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        let headers = self.check_headers(target)?;
        assert!(!headers.contains_key("x-bcs-secret"));
        assert_eq!(serde_json::to_value(request).unwrap()["configuration"]["acceptedOutputModes"], json!(["text/plain"]));
        self.handle_stream(target.bearer.as_ref().map(RedactedToken::expose_secret), &target.extensions, request)
    }
    async fn get_task(&self, target: &HttpCallTarget, request: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        let _ = self.check_headers(target)?;
        self.handle_get(target.bearer.as_ref().map(RedactedToken::expose_secret), &request.id)
    }
    async fn cancel_task(&self, target: &HttpCallTarget, request: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        let _ = self.check_headers(target)?;
        self.handle_cancel(&request.id)
    }
    async fn subscribe_to_task(&self, target: &HttpCallTarget, request: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        let _ = self.check_headers(target)?;
        self.handle_subscribe(target.bearer.as_ref().map(RedactedToken::expose_secret), &request.id)
    }
}

struct Ingest { events: Mutex<Vec<BotEventCommand>>, runs: Arc<MemoryChatRunRepo> }
#[async_trait]
impl ProviderEventIngestService for Ingest {
    async fn ingest_provider_event(&self, command: ProviderEventIngestCommand) -> ServiceResult<BotEventOutcome> {
        assert!(matches!(command.source, ProviderEventSource::A2a { .. }));
        let terminal = match command.event.state {
            ChatEventState::Final => Some(ChatRunState::Completed),
            ChatEventState::Error => Some(ChatRunState::Failed),
            ChatEventState::Aborted => Some(ChatRunState::Cancelled),
            _ => None,
        };
        if let Some(state) = terminal {
            let id = &command.event.run_id;
            let mut row = self.runs.get(id).await.unwrap().unwrap();
            row.state = state;
            self.runs.compare_and_set_terminal(id, row.version, row).await.unwrap();
        }
        self.events.lock().unwrap().push(command.event);
        Ok(BotEventOutcome { bot_deliveries: vec![], frontend_deliveries: vec![], unregistered_run_ids: vec![],
            mentions: vec![], delivered_count: 0, failed_count: 0, delivery_results: vec![] })
    }
}

struct Fixture {
    transport: A2aTaskDriver, target: BotDeliveryTarget, runs: Arc<MemoryChatRunRepo>, contexts: Arc<MemoryBotRunContextStore>,
    ingest: Arc<Ingest>, agent: Arc<Agent>, managed: Arc<ManagedMessageDelivery>,
}
fn now() -> u64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as u64 }
async fn fixture(mode: Mode) -> Fixture {
    fixture_with_auth(mode, "test-a2a-bearer").await
}

struct Secrets(String);
#[async_trait]
impl bcs_service_api::port::SecretAccessPort for Secrets {
    async fn get_secret(&self, name: &str) -> Result<bcs_service_api::port::SecretRecord, bcs_service_api::port::SecretAccessError> {
        assert_eq!(name, "gateway-key");
        Ok(bcs_service_api::port::SecretRecord { name: name.into(), user: String::new(), value: self.0.clone() })
    }
}

async fn fixture_with_auth(mode: Mode, bearer: &str) -> Fixture {
    let agent = Arc::new(Agent { mode, sequence: AtomicUsize::new(0), requests: Mutex::new(vec![]), tasks: Mutex::new(HashMap::new()), cancels: Mutex::new(vec![]), queries:AtomicUsize::new(0), subscriptions:AtomicUsize::new(0) });
    let config = bcs_service_api::types::a2a::ChatGatewayConfig {
        base_url: "https://gateway.example.test".into(), token_secret: "gateway-key".into(),
        ..Default::default()
    };
    let base = config.endpoint("bot");
    let runs = Arc::new(MemoryChatRunRepo::new());
    let core = bcs_message_flow::a2a_delivery::A2aDeliveryCoreServiceImpl::new(
        runs.clone(), Arc::new(bcs_message_flow::a2a_chat::ChatRunStore::with_repo(runs.clone())))
        .with_chat_gateway(config, Arc::new(Secrets(bearer.into())));
    let transport = A2aTaskDriver::new(Arc::new(core)).with_http_peer(agent.clone()).unwrap();
    let contexts = Arc::new(MemoryBotRunContextStore::new());
    let ingest = Arc::new(Ingest { events: Default::default(), runs: runs.clone() });
    let managed = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())));
    transport.set_ingest(ingest.clone(), contexts.clone(), managed.clone()).unwrap();
    let target = BotDeliveryTarget::A2a { bot_id:"bot".into(), provider_id:"provider".into(), provider_bot_ref:"demo".into(),
        interface:A2aInterface { url:base, tenant:None, protocol_version:"1.0".into(), binding:A2aBinding::JsonRpc, update_mode:A2aUpdateMode::Stream },
        credential_kind:bcs_service_api::types::a2a_auth::CHAT_GATEWAY.into(), bearer:RedactedToken::new(""), card_revision:1, extensions:vec![] };
    Fixture { transport,target,runs,contexts,ingest,agent,managed }
}
async fn command(f: &Fixture, run: &str) -> BotDeliveryCommand {
    registered_command(f, run, None).await
}
async fn registered_command(f: &Fixture, run: &str, delivery_id: Option<String>) -> BotDeliveryCommand {
    if f.runs.get(run).await.unwrap().is_none() {
        let mut chat = ChatRunRecord::new(run.into(), "bot".into(), "sender".into(), "session".into(),
            now(), now()+60_000, None, ChatResponseMode::Full, ChatRunCompletionPolicy::WaitForFinal);
        chat.delivery_id = delivery_id;
        f.runs.create(chat).await.unwrap();
    }
    f.contexts.put_context(BotRunContext { run_id:run.into(),bot_id:"bot".into(),group_id:String::new(),bcs_session_id:Some("session".into()),deadline_ms:now()+60_000,terminal:false }).await;
    BotDeliveryCommand { target:f.target.clone(), run_id:run.into(), frame:BcsFrame::Request(RequestFrame::new("attempt", "chat.send",Some(json!({
        "session_key":"session","bcs_session_id":"session","bcs_group_id":"", "message":{"role":"assistant","content":[{"type":"text","text":"测试"}],"timestamp":1}})))),
        delivery_kind:BotDeliveryKind::Send,provider_transport:Default::default(),provider_bypass_headers:vec![("authorization".into(),"untrusted".into()),("x-bcs-secret".into(),"untrusted".into())] }
}
async fn completed(f: &Fixture, run: &str) {
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if f.runs.gateway_run(run).await.unwrap().is_some_and(|r|r.state==A2aRunState::Completed)
                && f.contexts.get_provider_transport(run).await==Some(bcs_service_api::ProviderRunTransport::Terminal) { break; }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    }).await.unwrap();
}

#[tokio::test]
async fn invalid_gateway_secret_fails_before_run_reservation() {
    let f = fixture_with_auth(Mode::Complete, "test-private\ninvalid").await;
    let error = f.transport.deliver(command(&f, "invalid-header").await).await.unwrap_err();
    assert!(!error.to_string().contains("test-private"));
    assert!(f.runs.gateway_run("invalid-header").await.unwrap().unwrap().remote_task_id.is_none());
    assert!(f.ingest.events.lock().unwrap().is_empty());
    assert!(f.agent.requests.lock().unwrap().is_empty());
}

#[tokio::test]
async fn unsupported_input_is_a_definite_rejection_before_submission() {
    let f=fixture(Mode::Complete).await;
    for (index,patch) in [
        json!({"attachments":[{"name":"fixture.txt"}]}),
        json!({"message":{"role":"user","content":[{"type":"image","url":"https://example.invalid/image.png"}],"timestamp":1}}),
        json!({"message":{"role":"user","content":[{"type":"text"}],"timestamp":1}}),
    ].into_iter().enumerate() {
        let run=format!("unsupported-input-{index}");let mut cmd=command(&f,&run).await;
        let BcsFrame::Request(frame)=&mut cmd.frame else {panic!("request");};
        for (key,value) in patch.as_object().unwrap() {frame.params.as_mut().unwrap()[key]=value.clone();}
        let result=f.transport.deliver(cmd).await.unwrap();
        assert!(!result.delivered);assert!(result.error.is_some());
        assert!(f.runs.gateway_run(&run).await.unwrap().unwrap().remote_task_id.is_none());
    }
    assert_eq!(f.agent.sequence.load(Ordering::SeqCst),0);
    assert!(f.ingest.events.lock().unwrap().is_empty());
}

#[tokio::test]
async fn repeated_unspecified_status_cannot_create_unbounded_queries() {
    let f=fixture(Mode::UnspecifiedFlood).await;
    f.transport.deliver(command(&f,"state-flood").await).await.unwrap();
    tokio::time::timeout(Duration::from_secs(4),async {
        loop {
            let emitted=f.ingest.events.lock().unwrap().iter().any(|event|event.state==ChatEventState::Error);
            if emitted && f.contexts.get_provider_transport("state-flood").await
                ==Some(bcs_service_api::ProviderRunTransport::Terminal) {break;}
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    }).await.unwrap();
    assert_eq!(f.agent.queries.load(Ordering::SeqCst),3);
    assert_eq!(f.agent.cancels.lock().unwrap().as_slice(),["remote-1"]);
    assert_eq!(f.runs.gateway_run("state-flood").await.unwrap().unwrap().state,A2aRunState::Failed);
    assert_eq!(f.contexts.get_provider_transport("state-flood").await,
        Some(bcs_service_api::ProviderRunTransport::Terminal));
    assert!(!f.ingest.events.lock().unwrap().iter().any(|event|event.state==ChatEventState::Final));
}

#[tokio::test]
async fn unspecified_status_queries_before_cancellation_and_preserves_accepted_prefix() {
    let f=fixture(Mode::RecoverState).await;
    f.transport.deliver(command(&f,"recover-state").await).await.unwrap();
    completed(&f,"recover-state").await;
    assert_eq!(f.agent.queries.load(Ordering::SeqCst),1);
    assert!(f.agent.cancels.lock().unwrap().is_empty());
    let events=f.ingest.events.lock().unwrap();
    let text:String=events.iter().filter_map(|event|event.event_payload["delta_text"].as_str()).collect();
    assert_eq!(text,"你好世界");
    assert_eq!(events.iter().filter(|event|event.state==ChatEventState::Final).count(),1);
}

#[tokio::test]
async fn cancel_error_retains_protocol_reason_without_a_false_task_terminal() {
    let f=fixture(Mode::CancelDenied).await;
    f.transport.deliver(command(&f,"cancel-denied").await).await.unwrap();
    let error=f.transport.abort(BotAbortDeliveryCommand {command_id:"cancel-denied".into(),target:f.target.clone(),
        run_id:Some("cancel-denied".into()),group_id:String::new(),session_id:"session".into(),timeout_ms:1000,provider_bypass_headers:vec![]}).await.unwrap_err();
    let diagnostic=error.to_string();
    assert!(diagnostic.contains("TASK_NOT_CANCELABLE"));assert!(diagnostic.contains("409"));
    assert!(!diagnostic.contains("DO_NOT_FORWARD"));
    assert_eq!(f.runs.gateway_run("cancel-denied").await.unwrap().unwrap().state,A2aRunState::Running);
    assert!(f.ingest.events.lock().unwrap().is_empty());
    assert_eq!(f.agent.cancels.lock().unwrap().as_slice(),["remote-1"]);
    f.agent.tasks.lock().unwrap().get_mut("remote-1").unwrap()["status"]["state"]=json!("TASK_STATE_COMPLETED");
    let raced=f.transport.abort(BotAbortDeliveryCommand {command_id:"completion-race".into(),target:f.target.clone(),
        run_id:Some("cancel-denied".into()),group_id:String::new(),session_id:"session".into(),timeout_ms:1000,provider_bypass_headers:vec![]}).await.unwrap();
    assert!(raced.aborted_run_ids.is_empty(),"completion is never reported as cancellation");
    assert!(f.ingest.events.lock().unwrap().is_empty(),"cancel does not fabricate a Final without text calibration");
}

#[tokio::test]
async fn remote_terminal_and_unsupported_wait_states_never_fabricate_success() {
    use bcs_service_api::ChatEventState as State;
    for (remote,expected,stored) in [
        ("TASK_STATE_COMPLETED",State::Final,A2aRunState::Completed),
        ("TASK_STATE_FAILED",State::Error,A2aRunState::Failed),
        ("TASK_STATE_REJECTED",State::Error,A2aRunState::Failed),
        ("TASK_STATE_CANCELED",State::Aborted,A2aRunState::Canceled),
        ("TASK_STATE_AUTH_REQUIRED",State::Error,A2aRunState::Failed),
        ("TASK_STATE_INPUT_REQUIRED",State::Error,A2aRunState::Failed),
        ("TASK_STATE_UNSPECIFIED",State::Error,A2aRunState::Failed),
    ] {
        let f=fixture(Mode::Terminal(remote)).await;
        f.transport.deliver(command(&f,"state-mapping").await).await.unwrap();
        tokio::time::timeout(Duration::from_secs(4),async {
            loop {
                let persisted=f.runs.gateway_run("state-mapping").await.unwrap().unwrap().state.is_terminal();
                let published=f.ingest.events.lock().unwrap().iter().any(|event|matches!(event.state,State::Final | State::Error | State::Aborted));
                if persisted && published {break;}
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        }).await.unwrap();
        assert_eq!(f.runs.gateway_run("state-mapping").await.unwrap().unwrap().state,stored,"{remote}");
        let events=f.ingest.events.lock().unwrap();
        let terminals:Vec<_>=events.iter().filter(|event|matches!(event.state,State::Final | State::Error | State::Aborted)).collect();
        assert_eq!(terminals.len(),1,"{remote}");assert_eq!(terminals[0].state,expected,"{remote}");
        if !matches!(remote,"TASK_STATE_COMPLETED" | "TASK_STATE_FAILED" | "TASK_STATE_REJECTED" | "TASK_STATE_CANCELED") {
            assert_eq!(f.agent.cancels.lock().unwrap().as_slice(),["remote-1"],"unsupported wait/status cancels the actual Task");
        }
    }
}

#[tokio::test]
async fn standalone_agent_message_finishes_but_cannot_invent_a_cancelable_task() {
    let f=fixture(Mode::Message).await;
    assert!(f.transport.deliver(command(&f,"message-only").await).await.unwrap().delivered);
    let row=f.runs.gateway_run("message-only").await.unwrap().unwrap();
    assert_eq!(row.state,A2aRunState::Completed);assert!(row.remote_task_id.is_none());
    let events=f.ingest.events.lock().unwrap();
    assert_eq!(events.len(),2);assert_eq!(events[0].event_payload["delta_text"],"无任务回复");
    assert_eq!(events[1].state,ChatEventState::Final);drop(events);
    let result=f.transport.abort(BotAbortDeliveryCommand {command_id:"cannot-cancel-message".into(),target:f.target.clone(),
        run_id:Some("message-only".into()),group_id:String::new(),session_id:"session".into(),timeout_ms:1000,provider_bypass_headers:vec![]}).await;
    assert!(result.unwrap().aborted_run_ids.is_empty());assert!(f.agent.cancels.lock().unwrap().is_empty());
}

#[tokio::test]
async fn initial_http_rejection_preserves_safe_error_fields_but_server_errors_remain_unknown() {
    use bcs_service_api::types::a2a_bot::A2aExtensionDeclaration;
    for status in [400,401,403,408,409,429,503] {
        let rejected=matches!(status,400 | 401 | 403);
        let mut f=fixture(Mode::HttpError(status)).await;
        if let BotDeliveryTarget::A2a {extensions,..}=&mut f.target {
            extensions.push(A2aExtensionDeclaration {uri:bcs_a2a_binding_api::delivery::DEDUP_EXTENSION.into(),required:None,params:Value::Null});
        }
        let result=f.transport.deliver(command(&f,"http-error").await).await;
        let row=f.runs.gateway_run("http-error").await.unwrap().unwrap();
        if rejected {
            assert!(!result.unwrap().delivered);assert_eq!(row.state,A2aRunState::Failed);
            assert_eq!(f.agent.sequence.load(Ordering::SeqCst),1,"a complete rejection is never retried");
            let events=f.ingest.events.lock().unwrap();assert_eq!(events.len(),1);
            let payload=&events[0].event_payload;
            assert_eq!(payload["errorKind"],"a2a_protocol");assert_eq!(payload["errorCode"],"CONTENT_TYPE_NOT_SUPPORTED");
            let diagnostic:Value=serde_json::from_str(payload["errorMessage"].as_str().unwrap()).unwrap();
            assert_eq!(diagnostic["httpStatus"],status);
            assert_eq!(diagnostic["details"][0]["reason"],"CONTENT_TYPE_NOT_SUPPORTED");
            assert!(!payload.to_string().contains("DO_NOT_FORWARD"));
        } else {
            assert!(result.is_err());assert_eq!(row.state,A2aRunState::Submitting);
            assert_eq!(f.agent.sequence.load(Ordering::SeqCst),2,"only negotiated identical retry is allowed");
            assert!(f.ingest.events.lock().unwrap().is_empty(),"uncertain work has no false terminal");
        }
        assert!(row.remote_task_id.is_none());
    }
}

#[tokio::test]
async fn streams_under_local_identity_and_reuses_durable_context_on_next_round() {
    let f=fixture(Mode::Complete).await;
    assert!(f.transport.deliver(command(&f,"local-1").await).await.unwrap().delivered);
    assert_eq!(f.runs.gateway_run("local-1").await.unwrap().unwrap().remote_task_id.as_deref(),Some("remote-1"));
    completed(&f,"local-1").await;
    assert!(f.transport.deliver(command(&f,"local-2").await).await.unwrap().delivered);
    completed(&f,"local-2").await;
    let requests=f.agent.requests.lock().unwrap();
    assert_eq!(requests[0]["message"]["messageId"],"local-1");
    assert_eq!(requests[0]["message"]["role"],"ROLE_USER");
    assert!(requests[0]["message"].get("contextId").is_none());
    assert_eq!(requests[1]["message"]["contextId"],"remote-context");
    assert!(!requests[0].to_string().contains("bcs_group_id"));
    let events=f.ingest.events.lock().unwrap();
    for run in ["local-1","local-2"] {
        let run_events=events.iter().filter(|event|event.run_id==run).collect::<Vec<_>>();
        assert!(run_events.iter().all(|e|e.bot_id=="bot" && e.group_id.is_empty() && e.bcs_session_id.as_deref()==Some("session")));
        let text=run_events.iter().filter_map(|event|event.event_payload.get("delta_text").and_then(Value::as_str)).collect::<String>();
        assert_eq!(text,"你好世界");
        assert_eq!(run_events.iter().filter(|e|e.state==ChatEventState::Final).count(),1);
    }
}

#[tokio::test]
async fn abort_uses_remote_task_id_and_rejects_foreign_scope_before_rpc() {
    let f=fixture(Mode::Wait).await;
    assert!(f.transport.deliver(command(&f,"local-run").await).await.unwrap().delivered);
    let mut abort=BotAbortDeliveryCommand { target:f.target.clone(),command_id:"abort".into(),group_id:String::new(),session_id:"wrong-session".into(),
        run_id:Some("local-run".into()),provider_bypass_headers:vec![],timeout_ms:1000 };
    assert!(f.transport.abort(abort.clone()).await.is_err());
    assert!(f.agent.cancels.lock().unwrap().is_empty());
    abort.session_id="session".into();
    if let BotDeliveryTarget::A2a {interface,..}=&mut abort.target {
        interface.url="http://127.0.0.1:1/new-unavailable-route".into();
    }
    assert!(f.transport.abort(abort.clone()).await.is_err());
    assert!(f.agent.cancels.lock().unwrap().is_empty());
    abort.target = f.target.clone();
    assert_eq!(f.transport.abort(abort.clone()).await.unwrap().aborted_run_ids,vec!["local-run"]);
    assert_eq!(f.transport.abort(abort).await.unwrap().aborted_run_ids,vec!["local-run"]);
    assert_eq!(*f.agent.cancels.lock().unwrap(),vec!["remote-1"]);
    assert_eq!(f.runs.gateway_run("local-run").await.unwrap().unwrap().state,A2aRunState::Canceled);
}

#[tokio::test]
async fn first_task_loss_is_unknown_and_never_resubmits_without_dedup_negotiation() {
    let f=fixture(Mode::MissingInitialTask).await;
    assert!(f.transport.deliver(command(&f,"local-run").await).await.is_err());
    assert_eq!(f.runs.gateway_run("local-run").await.unwrap().unwrap().state,A2aRunState::Submitting);
    assert!(f.transport.deliver(command(&f,"local-run").await).await.is_err());
    assert_eq!(f.agent.requests.lock().unwrap().len(),1);
    assert!(f.agent.cancels.lock().unwrap().is_empty());
}

#[tokio::test]
async fn disconnected_stream_retries_transient_query_and_calibrates_final_suffix() {
    let f=fixture(Mode::RecoverGet).await;
    f.transport.deliver(command(&f,"recover-run").await).await.unwrap();
    completed(&f,"recover-run").await;
    assert_eq!(f.agent.queries.load(Ordering::SeqCst),2);
    assert_eq!(f.agent.requests.lock().unwrap().len(),1);
    let events=f.ingest.events.lock().unwrap();
    let text=events.iter().filter_map(|event|event.event_payload.get("delta_text").and_then(Value::as_str)).collect::<String>();
    assert_eq!(text,"你好世界");
    assert_eq!(events.iter().filter(|event|event.state==ChatEventState::Final).count(),1);
}

#[tokio::test]
async fn shared_a2a_delivery_port_conformance() {
    let f=fixture(Mode::Wait).await;
    let abort=BotAbortDeliveryCommand { target:f.target.clone(),command_id:"abort".into(),group_id:String::new(),
        session_id:"session".into(),run_id:Some("contract-run".into()),provider_bypass_headers:vec![],timeout_ms:1000 };
    bcs_test_support::contract::port::a2a_delivery::bot_delivery_port_contract_tests(
        &f.transport,command(&f,"contract-run").await,abort).await;
    assert_eq!(f.agent.requests.lock().unwrap().len(),1);
    assert_eq!(*f.agent.cancels.lock().unwrap(),vec!["remote-1"]);
}

#[tokio::test]
async fn first_task_loss_retries_identical_submission_only_with_negotiated_dedup() {
    let mut f=fixture(Mode::DedupRetry).await;
    if let BotDeliveryTarget::A2a { extensions, .. }=&mut f.target {
        extensions.push(bcs_service_api::types::a2a_bot::A2aExtensionDeclaration {
            uri:bcs_a2a_binding_api::delivery::DEDUP_EXTENSION.into(),required:Some(false),params:Value::Null });
    }
    assert!(f.transport.deliver(command(&f,"retry-run").await).await.unwrap().delivered);
    completed(&f,"retry-run").await;
    let requests=f.agent.requests.lock().unwrap();
    assert_eq!(requests.len(),2);assert_eq!(requests[0],requests[1]);
    assert_eq!(requests[0]["message"]["messageId"],"retry-run");
    assert_eq!(f.runs.gateway_run("retry-run").await.unwrap().unwrap().remote_task_id.as_deref(),Some("remote-1"));
    let events=f.ingest.events.lock().unwrap();
    assert_eq!(events.iter().filter_map(|event|event.event_payload.get("delta_text").and_then(Value::as_str)).collect::<String>(),"你好世界");
}

#[tokio::test]
async fn valid_recovered_events_reset_disconnect_budget_for_long_tasks() {
    let f=fixture(Mode::Flapping).await;
    f.transport.deliver(command(&f,"flapping").await).await.unwrap();
    completed(&f,"flapping").await;
    assert_eq!(f.agent.subscriptions.load(Ordering::SeqCst),5);
    assert_eq!(f.agent.sequence.load(Ordering::SeqCst),1,"recovery never resubmits work");
    assert!(f.agent.cancels.lock().unwrap().is_empty());
    let events=f.ingest.events.lock().unwrap();
    let text:String=events.iter().filter_map(|e|e.event_payload["delta_text"].as_str()).collect();
    assert_eq!(text,"你好世界");
    assert_eq!(events.iter().filter(|e|e.state==ChatEventState::Final).count(),1);
}

#[tokio::test]
async fn empty_successful_subscriptions_do_not_reset_consecutive_failure_budget() {
    let f=fixture(Mode::EmptyRecoveries).await;
    f.transport.deliver(command(&f,"empty-recoveries").await).await.unwrap();
    tokio::time::timeout(Duration::from_secs(5),async {
        while f.contexts.get_provider_transport("empty-recoveries").await
            !=Some(bcs_service_api::ProviderRunTransport::Terminal) {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    }).await.unwrap();
    assert_eq!(f.agent.subscriptions.load(Ordering::SeqCst),3);
    assert_eq!(f.agent.sequence.load(Ordering::SeqCst),1);
    assert_eq!(f.agent.cancels.lock().unwrap().as_slice(),["remote-1"]);
    assert_eq!(f.runs.gateway_run("empty-recoveries").await.unwrap().unwrap().state,A2aRunState::Failed);
    assert_eq!(f.ingest.events.lock().unwrap().iter().filter(|e|e.state==ChatEventState::Error).count(),1);
}

#[path="support/custom_binding.rs"]
mod custom_binding;

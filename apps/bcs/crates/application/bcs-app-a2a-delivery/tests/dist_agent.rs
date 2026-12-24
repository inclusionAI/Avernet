//! The distributed agent client against a scripted in-memory A2A peer.
use async_trait::async_trait;
use bcs_a2a_binding_api::{
    Events,
    delivery::{ADDRESS_REJECTED, HttpCallTarget, HttpDeliveryPeer, not_sent},
    dist::{DistAgentResolver, ResolvedAgent},
};
use bcs_a2a_client_support::HttpCallHeaders;
use bcs_app_a2a_delivery::dist_agent::A2aDistAgentClient;
use bcs_dist_model::*;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::ServiceResult;
use bcs_service_api::port::dist_agent::*;
use bcs_service_api::types::a2a::A2aUpdateMode;
use bcs_service_api::types::a2a_bot::{A2aBinding, A2aInterface};
use futures::{StreamExt, stream};
use serde_json::{Value, json};
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

#[path = "support/dist_context.rs"]
mod dist_context;

/// One scripted answer of the fake agent.
#[derive(Clone)]
enum Answer {
    /// A server-sent event stream of these results.
    Sse(Vec<Value>),
    Result(Value),
    /// A JSON-RPC error answer with this code.
    Rpc(i32),
    /// HTTP 200 and an event stream whose first event is a JSON-RPC error.
    SseError(i32),
    /// A bare HTTP status.
    Http(u16),
    /// Connection refused before reaching the peer.
    NotConnected,
    /// Transport interrupted after sending.
    Transport,
}

#[derive(Default)]
struct Agent {
    script: Mutex<HashMap<String, VecDeque<Answer>>>,
    calls: Mutex<Vec<(Value, Option<String>, Option<String>)>>,
}

impl Agent {
    fn on(&self, method: &str, answer: Answer) {
        self.script.lock().unwrap().entry(method.into()).or_default().push_back(answer);
    }
    fn call(&self, n: usize) -> Value {
        self.calls.lock().unwrap()[n].0.clone()
    }
    fn count(&self) -> usize {
        self.calls.lock().unwrap().len()
    }
}

struct ScriptedPeer {
    agent: Arc<Agent>,
    guard: OutboundUrlGuard,
}

impl ScriptedPeer {
    fn new(agent: Arc<Agent>, guard: OutboundUrlGuard) -> Self {
        Self { agent, guard }
    }

    fn take(&self, method: &str, target: &HttpCallTarget, params: Value) -> Result<Answer, a2a::A2AError> {
        if self.guard.validate_configured_http_url(&target.interface.url).is_err() {
            return Err(a2a::A2AError::internal(ADDRESS_REJECTED));
        }
        let answer = self.agent.script.lock().unwrap().get_mut(method).and_then(VecDeque::pop_front);
        if matches!(answer, Some(Answer::NotConnected)) {
            return Err(not_sent());
        }
        let authorization = target.bearer.as_ref().map(|b| format!("Bearer {}", b.expose_secret()));
        let extensions = (!target.extensions.is_empty()).then(|| target.extensions.clone());
        let request = json!({"jsonrpc": "2.0", "id": "1", "method": method, "params": params});
        self.agent.calls.lock().unwrap().push((request, authorization, extensions));
        Ok(answer.unwrap_or(Answer::Http(500)))
    }
}

#[async_trait]
impl HttpDeliveryPeer for ScriptedPeer {
    fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()> {
        target.validate_headers()
    }
    async fn send_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        match self.take("SendMessage", target, serde_json::to_value(request).unwrap())? {
            Answer::Result(val) => Ok(serde_json::from_value(val).unwrap()),
            Answer::Rpc(code) => Err(a2a::A2AError::new(code, "A2A JSON-RPC failure")),
            Answer::Http(_status) => Err(a2a::A2AError::new(a2a::error_code::INVALID_AGENT_RESPONSE, "invalid JSON-RPC response")),
            Answer::NotConnected => Err(not_sent()),
            Answer::Transport | Answer::Sse(_) | Answer::SseError(_) => Err(a2a::A2AError::internal("A2A transport error")),
        }
    }
    async fn send_streaming_message(&self, target: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        match self.take("SendStreamingMessage", target, serde_json::to_value(request).unwrap())? {
            Answer::Sse(results) => {
                let items: Vec<Result<a2a::StreamResponse, a2a::A2AError>> = results.into_iter().map(|v| Ok(serde_json::from_value(v).unwrap())).collect();
                Ok(Box::pin(stream::iter(items)))
            }
            Answer::SseError(code) => Ok(Box::pin(stream::iter(vec![Err(a2a::A2AError::new(code, "A2A JSON-RPC failure"))]))),
            Answer::Rpc(code) => Err(a2a::A2AError::new(code, "A2A JSON-RPC failure")),
            Answer::Http(status) => Err(a2a::A2AError::internal(format!("A2A HTTP {status}"))),
            Answer::NotConnected => Err(not_sent()),
            Answer::Transport | Answer::Result(_) => Err(a2a::A2AError::internal("A2A transport error")),
        }
    }
    async fn get_task(&self, target: &HttpCallTarget, request: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        match self.take("GetTask", target, serde_json::to_value(request).unwrap())? {
            Answer::Result(val) => Ok(serde_json::from_value(val).unwrap()),
            Answer::Rpc(code) => Err(a2a::A2AError::new(code, "A2A JSON-RPC failure")),
            Answer::Http(_status) => Err(a2a::A2AError::new(a2a::error_code::INVALID_AGENT_RESPONSE, "invalid JSON-RPC response")),
            Answer::NotConnected => Err(not_sent()),
            Answer::Transport | Answer::Sse(_) | Answer::SseError(_) => Err(a2a::A2AError::internal("A2A transport error")),
        }
    }
    async fn cancel_task(&self, target: &HttpCallTarget, request: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        match self.take("CancelTask", target, serde_json::to_value(request).unwrap())? {
            Answer::Result(val) => Ok(serde_json::from_value(val).unwrap()),
            Answer::Rpc(code) => Err(a2a::A2AError::new(code, "A2A JSON-RPC failure")),
            Answer::Http(_status) => Err(a2a::A2AError::new(a2a::error_code::INVALID_AGENT_RESPONSE, "invalid JSON-RPC response")),
            Answer::NotConnected => Err(not_sent()),
            Answer::Transport | Answer::Sse(_) | Answer::SseError(_) => Err(a2a::A2AError::internal("A2A transport error")),
        }
    }
    async fn subscribe_to_task(&self, target: &HttpCallTarget, request: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        match self.take("SubscribeToTask", target, serde_json::to_value(request).unwrap())? {
            Answer::Sse(results) => {
                let items: Vec<Result<a2a::StreamResponse, a2a::A2AError>> = results.into_iter().map(|v| Ok(serde_json::from_value(v).unwrap())).collect();
                Ok(Box::pin(stream::iter(items)))
            }
            Answer::SseError(code) => Ok(Box::pin(stream::iter(vec![Err(a2a::A2AError::new(code, "A2A JSON-RPC failure"))]))),
            Answer::Rpc(code) => Err(a2a::A2AError::new(code, "A2A JSON-RPC failure")),
            Answer::Http(status) => Err(a2a::A2AError::internal(format!("A2A HTTP {status}"))),
            Answer::NotConnected => Err(not_sent()),
            Answer::Transport | Answer::Result(_) => Err(a2a::A2AError::internal("A2A transport error")),
        }
    }
}

struct Fixed {
    url: String,
    extensions: Vec<String>,
    /// Fail this many resolutions first.
    failures: Mutex<usize>,
}

#[async_trait]
impl DistAgentResolver for Fixed {
    async fn resolve(&self, target: &AgentId) -> Result<ResolvedAgent, String> {
        assert_eq!(target.0, "agent-analyst");
        let mut failures = self.failures.lock().unwrap();
        if *failures > 0 {
            *failures -= 1;
            return Err("target_unresolved".into());
        }
        Ok(ResolvedAgent {
            required_extensions: vec![],
            interface: A2aInterface {
                url: self.url.clone(),
                tenant: None,
                protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: A2aUpdateMode::Stream,
            },
            bearer: Some("test-fixture-token".into()),
            extensions: self.extensions.clone(),
        })
    }
}

fn target() -> AgentId {
    AgentId("agent-analyst".into())
}

fn client_for_agent(url: String, extensions: Vec<String>, failures: usize, agent: Arc<Agent>) -> A2aDistAgentClient {
    let resolver = Fixed { url, extensions, failures: Mutex::new(failures) };
    A2aDistAgentClient::new(Arc::new(resolver), Arc::new(ScriptedPeer::new(agent, OutboundUrlGuard::new(false, true))))
}

fn client_for(url: String, extensions: Vec<String>, failures: usize) -> A2aDistAgentClient {
    client_for_agent(url, extensions, failures, Arc::new(Agent::default()))
}

async fn fixture() -> (A2aDistAgentClient, Arc<Agent>) {
    fixture_with(Vec::new()).await
}

async fn fixture_with(extensions: Vec<String>) -> (A2aDistAgentClient, Arc<Agent>) {
    let agent = Arc::new(Agent::default());
    (client_for_agent("http://127.0.0.1:9000/rpc".into(), extensions, 0, agent.clone()), agent)
}

fn request(id: &str) -> StableSendRequest {
    StableSendRequest {
        request_id: RequestId(id.into()),
        context_id: None,
        payload: Payload::Inline(json!({"parts": [{"text": "compare the quarters"}]})),
    }
}

fn request_with_metadata(id: &str, metadata: Value) -> StableSendRequest {
    StableSendRequest {
        request_id: RequestId(id.into()),
        context_id: None,
        payload: Payload::Inline(json!({
            "parts": [{"text": "compare the quarters"}],
            "metadata": metadata,
            "tags": ["outside-metadata"]
        })),
    }
}

fn remote() -> RemoteTaskRef {
    RemoteTaskRef { hitl: false, task_id: "rt-1".into(), context_id: Some("ctx-1".into()) }
}

fn task(state: &str) -> Value {
    json!({"id": "rt-1", "contextId": "ctx-1", "status": {"state": state}})
}

fn status(state: &str, message: Option<Value>) -> Value {
    let mut status = json!({"state": state});
    if let Some(message) = message {
        status["message"] = message;
    }
    json!({"statusUpdate": {"taskId": "rt-1", "contextId": "ctx-1", "status": status}})
}

fn agent_message(text: &str) -> Value {
    json!({"messageId": "m-1", "role": "ROLE_AGENT", "parts": [{"text": text}]})
}

async fn collect(stream: RemoteEventStream) -> Vec<Result<RemoteEvent, AgentReadError>> {
    stream.collect().await
}

fn kinds(events: &[Result<RemoteEvent, AgentReadError>]) -> Vec<&'static str> {
    events
        .iter()
        .map(|event| match event {
            Ok(event) => match event.kind {
                AgentEventKind::ArtifactDelta => "delta",
                AgentEventKind::Stream => {
                    let Payload::Inline(frame) = &event.payload else { panic!() };
                    if frame.get("task").is_some() { "snapshot" }
                    else { match frame.pointer("/statusUpdate/status/message/extensions/0").and_then(Value::as_str) {
                        Some(THINKING_V1) => "thinking",
                        Some(TOOLS_V2) => "tool",
                        _ => "progress",
                    } }
                }
                AgentEventKind::ContextBound { .. } => "context_bound",
                AgentEventKind::Waiting { status: TaskStatus::InputRequired } => "input_required",
                AgentEventKind::Waiting { status: TaskStatus::AuthRequired } => "auth_required",
                AgentEventKind::Terminal { status: TerminalStatus::Completed } => "final",
                AgentEventKind::Terminal { .. } => "error",
                AgentEventKind::Waiting { .. } => panic!("invalid wait"),
            },
            Err(_) => "read_error",
        })
        .collect()
}

fn payload(event: &Result<RemoteEvent, AgentReadError>) -> Value {
    match &event.as_ref().unwrap().payload {
        Payload::Inline(value) => value.clone(),
        Payload::Ref(_) => panic!("reference"),
    }
}

fn name(outcome: &SendOutcome) -> String {
    match outcome {
        SendOutcome::Accepted { .. } => "accepted".into(),
        SendOutcome::Completed { .. } => "completed".into(),
        SendOutcome::Rejected { code } => format!("rejected:{code}"),
        SendOutcome::NotSent { code } => format!("not_sent:{code}"),
        SendOutcome::OutcomeUnknown { code } => format!("unknown:{code}"),
    }
}

#[tokio::test]
async fn a_start_is_sent_once_with_a_stable_message_id_and_mapped_to_events() {
    let (client, agent) = fixture().await;
    agent.on(
        "SendStreamingMessage",
        Answer::Sse(vec![
            json!({"task": task("TASK_STATE_WORKING")}),
            json!({"artifactUpdate": {"taskId": "rt-1", "contextId": "ctx-1",
                "artifact": {"artifactId": "a-1", "parts": [{"text": "Q3 grew"}]}, "append": true}}),
            status("TASK_STATE_WORKING", Some(agent_message("comparing"))),
            status("TASK_STATE_WORKING", None),
            status("TASK_STATE_COMPLETED", None),
        ]),
    );
    let mut initial = request("s0042.d1:start");
    initial.context_id = Some("s0042.7f3a9c:0".into());
    let outcome = client.start(&target(), initial).await;
    let SendOutcome::Accepted { remote: accepted, events } = outcome else {
        panic!("{}", name(&outcome));
    };
    assert_eq!(accepted, remote());
    let sent = agent.call(0);
    assert_eq!(sent["method"], "SendStreamingMessage");
    assert!(sent["params"]["configuration"].get("acceptedOutputModes").is_none());
    assert_eq!(sent["params"]["message"]["messageId"], "s0042.d1:start");
    assert_eq!(sent["params"]["message"]["role"], "ROLE_USER");
    assert_eq!(sent["params"]["message"]["contextId"], "s0042.7f3a9c:0");
    assert_eq!(sent["params"]["message"]["parts"][0]["text"], "compare the quarters");
    assert!(sent["params"]["message"].get("taskId").is_none());
    let (_, authorization, extensions) = agent.calls.lock().unwrap()[0].clone();
    assert_eq!(authorization.as_deref(), Some("Bearer test-fixture-token"));
    assert_eq!(extensions, None);

    let events = collect(events.unwrap()).await;
    // An empty progress update clears the preceding description.
    assert_eq!(kinds(&events), vec!["snapshot", "delta", "progress", "progress", "final"]);
    assert_eq!(payload(&events[0])["task"]["id"], "rt-1");
    assert_eq!(payload(&events[1])["artifactUpdate"]["artifact"]["artifactId"], "a-1");
    assert_eq!(payload(&events[1])["artifactUpdate"]["append"], true);
    assert_eq!(payload(&events[1])["artifactUpdate"]["lastChunk"], false);
    assert_eq!(payload(&events[2])["statusUpdate"]["status"]["message"]["parts"][0]["text"], "comparing");
    assert_eq!(payload(&events[3])["statusUpdate"]["status"], json!({"state":"TASK_STATE_WORKING"}));
    assert_eq!(payload(&events[4])["statusUpdate"]["status"], json!({"state":"TASK_STATE_COMPLETED"}));
    let first = events[0].as_ref().unwrap();
    assert_eq!((first.remote.clone(), &first.event_id, &first.cursor), (remote(), &None, &None));
    assert_eq!(agent.count(), 1, "no retry inside the adapter");
}

#[tokio::test]
async fn message_tags_are_opt_in_and_only_tags_reach_the_agent() {
    let (client, agent) = fixture().await;
    let metadata = json!({"tags": ["test", "debug", "test"], "private": {"key": "internal"}});
    agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message": agent_message("42")})]));
    let initial = request_with_metadata("default", metadata.clone());
    assert_eq!(name(&client.start(&target(), initial).await), "completed");
    assert!(agent.call(0)["params"]["message"].get("metadata").is_none());

    let client = client.with_message_tag_forwarding();
    for index in 1..=2 {
        agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message": agent_message("42")})]));
        let tagged = request_with_metadata("tagged", metadata.clone());
        assert_eq!(name(&client.start(&target(), tagged).await), "completed");
        let sent = agent.call(index);
        assert_eq!(sent["params"]["message"]["metadata"], json!({"tags": ["test", "debug", "test"]}));
        assert!(sent["params"].get("metadata").is_none());
    }

    agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message": agent_message("42")})]));
    assert_eq!(name(&client.start(&target(), request("untagged")).await), "completed");
    assert!(agent.call(3)["params"]["message"].get("metadata").is_none());
}

#[tokio::test]
async fn message_tags_omit_missing_empty_or_invalid_arrays_without_rejecting_the_send() {
    let (client, agent) = fixture().await;
    let client = client.with_message_tag_forwarding();
    let cases = [
        json!({"private": true}),
        json!({"tags": null}),
        json!({"tags": []}),
        json!({"tags": "test"}),
        json!({"tags": ["test", 7]}),
        json!({"tags": ["test", ""]}),
        json!({"tags": ["  "]}),
    ];
    for (index, metadata) in cases.into_iter().enumerate() {
        agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message": agent_message("42")})]));
        let input = request_with_metadata(&format!("invalid-{index}"), metadata);
        assert_eq!(name(&client.start(&target(), input).await), "completed");
        assert!(agent.call(index)["params"]["message"].get("metadata").is_none());
    }
}

#[tokio::test]
async fn a_direct_message_answer_completes_the_call() {
    let dedup = bcs_a2a_binding_api::delivery::DEDUP_EXTENSION;
    let (client, agent) = fixture_with(vec![dedup.into()]).await;
    let caps = client.capabilities(&target()).await.unwrap();
    assert!(caps.idempotent_start && caps.subscribe);
    assert!(!caps.idempotent_input);
    agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message": agent_message("42")})]));
    let outcome = client.start(&target(), request("r-1")).await;
    let SendOutcome::Completed { context_id: None, result: Payload::Inline(result) } = outcome else {
        panic!("{}", name(&outcome));
    };
    assert!(result.get("state").is_none());
    assert_eq!(result["message"]["parts"][0]["text"], "42");
    assert_eq!(agent.calls.lock().unwrap()[0].2.as_deref(), Some(dedup));
}

/// Resolves to an interface of an agent that declares no streaming.
struct Unary {
    url: String,
    bearer: Mutex<Option<String>>,
}

#[async_trait]
impl DistAgentResolver for Unary {
    async fn resolve(&self, _: &AgentId) -> Result<ResolvedAgent, String> {
        Ok(ResolvedAgent {
            required_extensions: vec![],
            interface: A2aInterface {
                url: self.url.clone(),
                tenant: None,
                protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: A2aUpdateMode::Poll,
            },
            bearer: self.bearer.lock().unwrap().clone(),
            extensions: Vec::new(),
        })
    }
}

#[tokio::test]
async fn a_non_streaming_interface_is_sent_to_with_the_unary_operation() {
    let agent = Arc::new(Agent::default());
    let resolver = Arc::new(Unary {
        url: "http://127.0.0.1:9000/rpc".into(),
        bearer: Mutex::new(Some("test-original".into())),
    });
    let client = A2aDistAgentClient::new(resolver.clone(), Arc::new(ScriptedPeer::new(agent.clone(), OutboundUrlGuard::new(false, true))));

    let caps = client.capabilities(&target()).await.unwrap();
    assert!(caps.query_by_task && caps.cancel);
    assert!(!caps.idempotent_start && !caps.subscribe && !caps.query_by_request);
    agent.on("SendMessage", Answer::Result(json!({"task": task("TASK_STATE_WORKING")})));
    let outcome = client.start(&target(), request("s0042.d1:start")).await;
    let SendOutcome::Accepted { remote: accepted, events } = outcome else {
        panic!("{}", name(&outcome));
    };
    assert_eq!(accepted, remote());
    let sent = agent.call(0);
    assert_eq!(sent["method"], "SendMessage");
    assert!(sent["params"]["message"].get("contextId").is_none());
    assert_eq!(sent["params"]["message"]["messageId"], "s0042.d1:start");
    assert_eq!(sent["params"]["configuration"]["returnImmediately"], true);
    assert!(sent["params"]["configuration"].get("acceptedOutputModes").is_none());
    assert_eq!(agent.calls.lock().unwrap()[0].1.as_deref(), Some("Bearer test-original"));
    // The answer's task is the only event; the caller follows the task.
    assert_eq!(kinds(&collect(events.unwrap()).await), vec!["snapshot"]);

    *resolver.bearer.lock().unwrap() = Some("test-rotated".into());
    let client = client.with_message_tag_forwarding();
    agent.on("SendMessage", Answer::Result(json!({"message": agent_message("42")})));
    let reply = request_with_metadata("s0042.d1:in:1", json!({"tags": ["reply"], "private": true}));
    let outcome = client.send_input(&target(), &remote(), reply).await;
    assert_eq!(agent.call(1)["params"]["message"]["taskId"], "rt-1");
    assert_eq!(agent.call(1)["params"]["message"]["metadata"], json!({"tags": ["reply"]}));
    assert_eq!(agent.calls.lock().unwrap()[1].1.as_deref(), Some("Bearer test-rotated"));
    assert!(matches!(outcome, SendOutcome::Completed { .. }), "{}", name(&outcome));

    agent.on("SendMessage", Answer::Rpc(-32601));
    assert_eq!(name(&client.start(&target(), request("r-3")).await), "rejected:a2a_method_not_found");
    agent.on("SendMessage", Answer::Http(503));
    assert!(name(&client.start(&target(), request("r-4")).await).starts_with("unknown:"));
    assert_eq!(agent.count(), 4, "no retry inside the adapter");
}

#[tokio::test]
async fn an_input_continues_the_remote_task() {
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Sse(vec![status("TASK_STATE_WORKING", None), status("TASK_STATE_COMPLETED", None)]));
    let outcome = client.send_input(&target(), &remote(), request("s0042.d1:in:1")).await;
    let SendOutcome::Accepted { remote: accepted, events } = outcome else {
        panic!("{}", name(&outcome));
    };
    assert_eq!(accepted, remote());
    let message = &agent.call(0)["params"]["message"];
    assert_eq!(message["messageId"], "s0042.d1:in:1");
    assert_eq!(message["taskId"], "rt-1");
    assert_eq!(message["contextId"], "ctx-1");
    assert_eq!(kinds(&collect(events.unwrap()).await), vec!["progress", "final"]);
}

#[tokio::test]
async fn terminal_and_question_states_carry_our_state_word() {
    let (client, agent) = fixture().await;
    let cases = [
        ("TASK_STATE_FAILED", "error", json!({"state": "failed", "code": "agent_failed"})),
        ("TASK_STATE_CANCELED", "error", json!({"state": "canceled", "code": "agent_canceled"})),
        ("TASK_STATE_REJECTED", "error", json!({"state": "rejected", "code": "agent_rejected"})),
        ("TASK_STATE_INPUT_REQUIRED", "input_required", json!({"state": "input_required"})),
        ("TASK_STATE_AUTH_REQUIRED", "auth_required", json!({"state": "auth_required"})),
    ];
    for (state, kind, expected) in cases {
        agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"task": task("TASK_STATE_SUBMITTED")}), status(state, None)]));
        let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
            panic!("not accepted");
        };
        let events = collect(events.unwrap()).await;
        assert_eq!(kinds(&events), vec!["snapshot", kind], "{state}");
        assert_eq!(payload(&events[1])["statusUpdate"]["status"], json!({"state":state}));
        assert_eq!(events[1].as_ref().unwrap().kind.state_word(), expected["state"]);
    }
    // A question keeps the agent's message.
    agent.on(
        "SendStreamingMessage",
        Answer::Sse(vec![status("TASK_STATE_INPUT_REQUIRED", Some(agent_message("A or B?")))]),
    );
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    let events = collect(events.unwrap()).await;
    assert_eq!(payload(&events[0])["statusUpdate"]["status"]["message"]["parts"][0]["text"], "A or B?");
}

#[tokio::test]
async fn tool_observations_precede_their_task_state_without_becoming_answers() {
    let extension = bcs_a2a_binding_api::tools::EXTENSION_V2;
    let record = |phase| json!({"messageId":phase,"role":"ROLE_AGENT","extensions":[extension],
        "parts":[{"data":{"phase":phase,"toolCallId":"lookup","name":"search"}}]});
    let mut working = task("TASK_STATE_WORKING");
    working["status"]["message"] = record("start");
    let mut completed = task("TASK_STATE_COMPLETED");
    completed["status"]["message"] = record("result");
    completed["artifacts"] = json!([{"artifactId":"answer","parts":[{"text":"found"}]}]);
    for final_frame in [status("TASK_STATE_COMPLETED", Some(record("result"))), json!({"task":completed})] {
        let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
        agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"task":working}), final_frame.clone()]));
        let SendOutcome::Accepted { events: Some(stream), .. } = client.start(&target(), request("r")).await else {
            panic!("not accepted");
        };
        let events = collect(stream).await;
        assert_eq!(kinds(&events), ["snapshot", "final"]);
        assert_eq!(payload(&events[0])["task"]["status"], working["status"]);
        let key = if final_frame.get("task").is_some() { "task" } else { "statusUpdate" };
        assert_eq!(payload(&events[1])[key]["status"], final_frame[key]["status"]);
        assert_eq!(payload(&events[1])[key]["artifacts"], final_frame[key]["artifacts"]);
    }
    let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
    agent.on("GetTask", Answer::Result(completed.clone()));
    let QueryOutcome::Found { status: TaskStatus::Completed, snapshot: Payload::Inline(snapshot), .. }
        = client.query(&target(), RemoteQuery::ByTask(remote())).await else { panic!("not found") };
    assert_eq!(snapshot["task"]["status"], completed["status"]);
    assert_eq!(snapshot["task"]["artifacts"], completed["artifacts"]);

    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Sse(vec![status("TASK_STATE_COMPLETED", Some(record("result")))]));
    let SendOutcome::Accepted { events: Some(stream), .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    let events = collect(stream).await;
    assert_eq!(kinds(&events), ["final"]);
    assert_eq!(payload(&events[0])["statusUpdate"]["status"], json!({"state":"TASK_STATE_COMPLETED"}));
}

#[tokio::test]
async fn tool_records_need_the_negotiated_extension() {
    let extension = bcs_a2a_binding_api::tools::EXTENSION;
    let record = json!({"messageId": "m-2", "role": "ROLE_AGENT",
        "metadata": {extension: {"version": "1"}},
        "parts": [{"data": {"phase": "start", "toolCallId": "call-3", "name": "search", "args": {"q": "x"}}}]});
    let stream = vec![json!({"task": task("TASK_STATE_WORKING")}), status("TASK_STATE_WORKING", Some(record))];

    let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
    agent.on("SendStreamingMessage", Answer::Sse(stream.clone()));
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    let events = collect(events.unwrap()).await;
    assert_eq!(kinds(&events), vec!["snapshot", "tool"]);
    assert_eq!(payload(&events[1])["statusUpdate"]["status"]["message"]["parts"][0]["data"], json!({"phase": "start", "toolCallId": "call-3", "name": "search", "args": {"q": "x"}}));
    assert_eq!(agent.calls.lock().unwrap()[0].2.as_deref(), Some(extension));

    // The agent repeats the same record (a retransmission): no second tool
    // event, and never a "thinking" event carrying tool payload.
    let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
    let mut repeated = stream.clone();
    repeated.push(repeated[1].clone());
    agent.on("SendStreamingMessage", Answer::Sse(repeated));
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    assert_eq!(kinds(&collect(events.unwrap()).await), vec!["snapshot", "tool"]);

    // Not negotiated: the record is dropped, not relayed as thinking.
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Sse(stream));
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    assert_eq!(kinds(&collect(events.unwrap()).await), vec!["snapshot"]);
}

#[tokio::test]
async fn tool_v2_records_need_the_negotiated_extension() {
    let extension = bcs_a2a_binding_api::tools::EXTENSION_V2;
    let record = json!({"messageId": "m-v2", "role": "ROLE_AGENT",
        "extensions": [extension],
        "parts": [{"data": {"phase": "start", "toolCallId": "call-v2", "name": "search"}}]});
    let stream = vec![json!({"task": task("TASK_STATE_WORKING")}), status("TASK_STATE_WORKING", Some(record))];

    let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
    agent.on("SendStreamingMessage", Answer::Sse(stream.clone()));
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    let events = collect(events.unwrap()).await;
    assert_eq!(kinds(&events), vec!["snapshot", "tool"]);
    assert_eq!(payload(&events[1])["statusUpdate"]["status"]["message"]["parts"][0]["data"], json!({"phase": "start", "toolCallId": "call-v2", "name": "search"}));
    assert_eq!(agent.calls.lock().unwrap()[0].2.as_deref(), Some(extension));

    let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
    let mut repeated = stream.clone();
    repeated.push(repeated[1].clone());
    agent.on("SendStreamingMessage", Answer::Sse(repeated));
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    assert_eq!(kinds(&collect(events.unwrap()).await), vec!["snapshot", "tool"]);

    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Sse(stream));
    let SendOutcome::Accepted { events, .. } = client.start(&target(), request("r")).await else {
        panic!("not accepted");
    };
    assert_eq!(kinds(&collect(events.unwrap()).await), vec!["snapshot"]);
}

#[tokio::test]
async fn complete_rejections_are_distinct_from_uncertain_outcomes() {
    let (client, agent) = fixture().await;
    let cases = [
        (Answer::Http(400), "rejected:http_400"),
        (Answer::Http(401), "rejected:http_401"),
        (Answer::Http(422), "rejected:http_422"),
        (Answer::Rpc(-32602), "rejected:a2a_invalid_params"),
        (Answer::Rpc(-32601), "rejected:a2a_method_not_found"),
        // A server-defined code ("overloaded", "timeout") proves nothing.
        (Answer::Rpc(-32000), "unknown:a2a_internal_error"),
        (Answer::Rpc(-32099), "unknown:a2a_internal_error"),
        // An error as the first stream event: the task may already exist.
        (Answer::SseError(-32602), "unknown:a2a_invalid_params"),
        // A task that could never be addressed again.
        (Answer::Sse(vec![json!({"task": {"id": "", "contextId": "c", "status": {"state": "TASK_STATE_WORKING"}}})]),
            "unknown:invalid_agent_response"),
        (Answer::Http(408), "unknown:http_408"),
        (Answer::Http(429), "unknown:http_429"),
        (Answer::Http(503), "unknown:http_503"),
        // A JSON-RPC internal error is like a 5xx: the agent may have started.
        (Answer::Rpc(-32603), "unknown:transport"),
        (Answer::Sse(Vec::new()), "unknown:stream_ended_before_first_event"),
    ];
    for (answer, expected) in cases {
        agent.on("SendStreamingMessage", answer);
        assert_eq!(name(&client.start(&target(), request("r")).await), expected);
    }
    assert_eq!(agent.count(), 14, "one request per send: never retried");
}

#[tokio::test]
async fn a_send_that_never_left_the_process_is_not_sent() {
    // The target cannot be resolved.
    let (_, agent) = fixture().await;
    let unresolved = client_for("http://127.0.0.1:9/rpc".into(), Vec::new(), 1);
    assert_eq!(name(&unresolved.start(&target(), request("r")).await), "not_sent:target_unresolved");

    // The address is refused by the outbound policy.
    let resolver = Fixed { url: "http://127.0.0.1:9/rpc".into(), extensions: Vec::new(), failures: Mutex::new(0) };
    let blocked = A2aDistAgentClient::new(Arc::new(resolver), Arc::new(ScriptedPeer::new(agent.clone(), OutboundUrlGuard::new(true, false))));
    assert_eq!(name(&blocked.start(&target(), request("r")).await), "not_sent:address_rejected");

    // Connection not established: the peer never saw the request.
    agent.on("SendStreamingMessage", Answer::NotConnected);
    agent.on("SendStreamingMessage", Answer::NotConnected);
    let refused = client_for_agent("http://127.0.0.1:9000/rpc".into(), Vec::new(), 0, agent.clone());
    assert_eq!(name(&refused.start(&target(), request("r")).await), "not_sent:not_connected");
    assert_eq!(name(&refused.send_input(&target(), &remote(), request("r")).await), "not_sent:not_connected");
    assert_eq!(agent.count(), 0);
}

#[tokio::test]
async fn a_server_that_closes_after_reading_the_request_is_unknown() {
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Transport);
    assert_eq!(name(&client.start(&target(), request("r")).await), "unknown:transport");
}

#[tokio::test]
async fn a_request_that_cannot_be_expressed_is_rejected_without_a_call() {
    let (client, agent) = fixture().await;
    let mut by_reference = request("r");
    by_reference.payload = Payload::Ref(BlobRef { key: "k".into(), digest: Digest("d".into()) });
    assert_eq!(name(&client.start(&target(), by_reference).await), "rejected:request_by_reference");
    let mut number = request("r");
    number.payload = Payload::Inline(json!(7));
    assert_eq!(name(&client.start(&target(), number).await), "rejected:request_invalid");
    // Plain text is accepted as one text part.
    let mut text = request("r");
    text.payload = Payload::Inline(json!("hello"));
    agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"task": task("TASK_STATE_WORKING")})]));
    assert_eq!(name(&client.start(&target(), text).await), "accepted");
    assert_eq!(agent.call(0)["params"]["message"]["parts"], json!([{"text": "hello"}]));
    assert_eq!(agent.count(), 1);
}

#[tokio::test]
async fn unspecified_state_is_not_evidence_that_a_wait_has_ended() {
    let (client, agent) = fixture().await;
    agent.on("SubscribeToTask", Answer::Sse(vec![
        json!({"task":task("TASK_STATE_INPUT_REQUIRED")}),
        status("TASK_STATE_UNSPECIFIED", None),
        status("TASK_STATE_UNSPECIFIED", Some(agent_message("unknown"))),
        status("TASK_STATE_WORKING", None),
    ]));
    let events = client.subscribe(&target(), &remote(), None).await.unwrap();
    assert_eq!(kinds(&collect(events).await), ["input_required", "progress"]);
    agent.on("GetTask", Answer::Result(task("TASK_STATE_UNSPECIFIED")));
    assert!(matches!(client.query(&target(), RemoteQuery::ByTask(remote())).await,
        QueryOutcome::Unavailable { code } if code == "task_state_unspecified"));
}

#[tokio::test]
async fn a_task_query_returns_the_state_and_the_payload_it_stands_for() {
    let (client, agent) = fixture().await;
    agent.on("GetTask", Answer::Result(task("TASK_STATE_WORKING")));
    let mut done = task("TASK_STATE_COMPLETED");
    done["artifacts"] = json!([{"artifactId": "a-1", "parts": [{"text": "Q3 grew 12%"}]}]);
    done["history"] = json!([agent_message("old")]);
    agent.on("GetTask", Answer::Result(done));
    agent.on("GetTask", Answer::Rpc(-32001));
    agent.on("GetTask", Answer::Http(503));

    let by_task = || RemoteQuery::ByTask(remote());
    let QueryOutcome::Found { remote: found, status, snapshot: Payload::Inline(snapshot), .. } = client.query(&target(), by_task()).await else {
        panic!("not found");
    };
    assert_eq!((found, status), (remote(), TaskStatus::Working));
    assert_eq!(snapshot["task"]["id"], "rt-1");
    assert_eq!(agent.call(0)["params"]["id"], "rt-1");

    let QueryOutcome::Found { status, snapshot: Payload::Inline(snapshot), .. } = client.query(&target(), by_task()).await else {
        panic!("not found");
    };
    assert_eq!(status, TaskStatus::Completed);
    assert_eq!(snapshot["task"]["status"]["state"], "TASK_STATE_COMPLETED");
    assert_eq!(snapshot["task"]["artifacts"][0]["artifactId"], "a-1", "a whole task carries the complete result");

    assert_eq!(client.query(&target(), by_task()).await, QueryOutcome::NotFound);
    // A bare HTTP failure of a JSON-RPC call is not an agent answer at all.
    assert_eq!(
        client.query(&target(), by_task()).await,
        QueryOutcome::Unavailable { code: "a2a_invalid_agent_response".into() }
    );
    // A2A cannot look a task up by message id.
    assert_eq!(
        client.query(&target(), RemoteQuery::ByRequest(RequestId("r".into()))).await,
        QueryOutcome::Unsupported
    );
    assert_eq!(agent.count(), 4);
}

#[tokio::test]
async fn subscribe_follows_the_task_and_reports_read_failures_by_code() {
    let (client, agent) = fixture().await;
    agent.on("SubscribeToTask", Answer::Sse(vec![json!({"task": task("TASK_STATE_WORKING")}), status("TASK_STATE_COMPLETED", None)]));
    let events = collect(client.subscribe(&target(), &remote(), None).await.unwrap()).await;
    assert_eq!(kinds(&events), vec!["snapshot", "final"]);
    assert_eq!(agent.call(0)["params"]["id"], "rt-1");

    agent.on("SubscribeToTask", Answer::Http(503));
    let error = client.subscribe(&target(), &remote(), None).await.err().unwrap();
    assert_eq!(error.code, "http_503");
    assert!(!error.is_task_not_found());

    // Only the typed A2A error proves the task is gone; a bare 404 may come
    // from a proxy or a route.
    agent.on("SubscribeToTask", Answer::Rpc(-32001));
    let error = match client.subscribe(&target(), &remote(), None).await {
        Ok(mut stream) => stream.next().await.unwrap().err().unwrap(),
        Err(error) => error,
    };
    assert!(error.is_task_not_found(), "{}", error.code);
    agent.on("SubscribeToTask", Answer::Http(404));
    let error = client.subscribe(&target(), &remote(), None).await.err().unwrap();
    assert_eq!(error.code, "http_404");
    assert!(!error.is_task_not_found());
    let unresolved = client_for("http://127.0.0.1:9/rpc".into(), Vec::new(), 1);
    assert_eq!(unresolved.subscribe(&target(), &remote(), None).await.err().unwrap().code, "target_unresolved");
}

#[tokio::test]
async fn cancel_keeps_accepted_confirmed_finished_and_unknown_apart() {
    let (client, agent) = fixture().await;
    let cancel = || async { client.cancel(&target(), &remote(), RequestId("cancel-1".into())).await };

    agent.on("CancelTask", Answer::Result(task("TASK_STATE_CANCELED")));
    assert_eq!(cancel().await, CancelOutcome::ConfirmedCanceled { remote: remote() });
    agent.on("CancelTask", Answer::Result(task("TASK_STATE_WORKING")));
    assert_eq!(cancel().await, CancelOutcome::RequestAccepted { remote: remote() });
    agent.on("CancelTask", Answer::Result(task("TASK_STATE_COMPLETED")));
    assert_eq!(cancel().await, CancelOutcome::AlreadyFinished { remote: remote(), outcome: FinalDispatchOutcome::Completed });
    agent.on("CancelTask", Answer::Result(task("TASK_STATE_FAILED")));
    assert_eq!(cancel().await, CancelOutcome::AlreadyFinished { remote: remote(), outcome: FinalDispatchOutcome::Failed });

    // "Not cancelable": one read tells a finished task from a refusal.
    agent.on("CancelTask", Answer::Rpc(-32002));
    agent.on("GetTask", Answer::Result(task("TASK_STATE_COMPLETED")));
    assert_eq!(cancel().await, CancelOutcome::AlreadyFinished { remote: remote(), outcome: FinalDispatchOutcome::Completed });
    agent.on("CancelTask", Answer::Rpc(-32002));
    agent.on("GetTask", Answer::Result(task("TASK_STATE_WORKING")));
    assert_eq!(cancel().await, CancelOutcome::Rejected { code: "task_not_cancelable".into(), remote: Some(remote()) });
    agent.on("CancelTask", Answer::Rpc(-32002));
    agent.on("GetTask", Answer::Http(503));
    assert_eq!(cancel().await, CancelOutcome::OutcomeUnknown { code: "a2a_invalid_agent_response".into() });

    // A protocol error answer is a refusal; no answer at all is unknown.
    agent.on("CancelTask", Answer::Rpc(-32601));
    assert_eq!(cancel().await, CancelOutcome::Rejected { code: "a2a_method_not_found".into(), remote: None });
    agent.on("CancelTask", Answer::Http(503));
    assert_eq!(cancel().await, CancelOutcome::OutcomeUnknown { code: "a2a_invalid_agent_response".into() });
    assert_eq!(agent.call(0)["params"]["id"], "rt-1");
}

#[tokio::test]
async fn the_credential_is_not_in_debug_output() {
    let resolved = Fixed { url: "http://127.0.0.1:9/rpc".into(), extensions: Vec::new(), failures: Mutex::new(0) }
        .resolve(&target())
        .await
        .unwrap();
    let debug = format!("{resolved:?}");
    assert!(!debug.contains("test-fixture-token"), "{debug}");
    assert!(debug.contains("<redacted>"));
}

/// Captures the client's log lines, formatted like the Connector's text logs.
#[derive(Clone, Default)]
struct Logs(Arc<Mutex<Vec<u8>>>);

impl std::io::Write for Logs {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl Logs {
    // Scoped subscribers still share tracing's process-wide callsite cache.
    // Run each log assertion with its own global subscriber in a fresh process.
    fn isolated() -> Option<Self> {
        const CHILD: &str = "BCS_DIST_AGENT_LOG_TEST_CHILD";
        let thread = std::thread::current();
        let name = thread.name().expect("libtest test name");
        if std::env::var(CHILD).as_deref() != Ok(name) {
            let output = std::process::Command::new(std::env::current_exe().unwrap())
                .args(["--exact", name, "--nocapture"])
                .env(CHILD, name)
                .output()
                .unwrap();
            assert!(output.status.success(), "isolated log test failed ({}):\n{}\n{}",
                output.status, String::from_utf8_lossy(&output.stdout), String::from_utf8_lossy(&output.stderr));
            return None;
        }
        let logs = Self::default();
        let writer = logs.clone();
        let subscriber = tracing_subscriber::fmt()
            .with_ansi(false)
            .with_target(false)
            .without_time()
            .with_max_level(tracing::Level::INFO)
            .with_writer(move || writer.clone())
            .finish();
        tracing::subscriber::set_global_default(subscriber).unwrap();
        Some(logs)
    }
    /// The client's own lines (not the HTTP client's), printed for review.
    fn lines(&self) -> Vec<String> {
        let text = String::from_utf8(self.0.lock().unwrap().clone()).unwrap();
        let lines: Vec<String> = text.lines().filter(|line| line.contains("A2A send")).map(str::to_owned).collect();
        for line in &lines {
            println!("{line}");
        }
        lines
    }
}

/// Nothing a log line may carry: body, path, credential, peer text.
fn assert_safe(lines: &[String]) {
    for line in lines {
        for (n, forbidden) in ["compare the quarters", "test-fixture-token", "Bearer", "/rpc", "private diagnostic", "http://", "ctx-gw-7", "ctx-1", "rt-1"]
            .iter()
            .enumerate()
        {
            // Name the case by index: the forbidden text itself is never printed.
            assert!(!line.contains(forbidden), "forbidden text #{n} in a log line");
        }
    }
}

#[tokio::test]
async fn an_empty_stream_logs_the_route_and_the_eof_before_any_event() {
    let Some(logs) = Logs::isolated() else { return };
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Sse(Vec::new()));
    let mut send = request("s0042.d1:start");
    send.context_id = Some("ctx-gw-7".into());
    let outcome = client.start(&target(), send).await;
    assert_eq!(name(&outcome), "unknown:stream_ended_before_first_event");

    let lines = logs.lines();
    assert_eq!(lines.len(), 2, "one line at the call, one for the first result");
    let started = &lines[0];
    assert!(started.contains("A2A send started"), "{started}");
    for field in ["agent=agent-analyst", "request_id=s0042.d1:start", "context_present=true",
        "binding=JSONRPC", "method=\"SendStreamingMessage\"", "destination=\"127.0.0.1:"] {
        assert!(started.contains(field), "{field} missing: {started}");
    }
    let first = &lines[1];
    assert!(first.starts_with(" WARN") && first.contains("A2A send first result"), "{first}");
    for field in ["agent=agent-analyst", "request_id=s0042.d1:start", "method=\"SendStreamingMessage\"",
        "first=\"eof_before_first_event\"", "outcome=\"outcome_unknown\"",
        "code=\"stream_ended_before_first_event\"", "elapsed_ms="] {
        assert!(first.contains(field), "{field} missing: {first}");
    }
    assert!(!first.contains("remote_task_id"), "{first}");
    assert_safe(&lines);
}

#[tokio::test]
async fn a_unary_task_reply_logs_the_method_and_the_remote_task() {
    let Some(logs) = Logs::isolated() else { return };
    let agent = Arc::new(Agent::default());
    let resolver = Arc::new(Unary { url: "http://127.0.0.1:9000/rpc".into(), bearer: Mutex::new(None) });
    let client = A2aDistAgentClient::new(resolver, Arc::new(ScriptedPeer::new(agent.clone(), OutboundUrlGuard::new(false, true))));

    agent.on("SendMessage", Answer::Result(json!({"task": task("TASK_STATE_WORKING")})));
    let outcome = client.start(&target(), request("s0042.d1:start")).await;
    assert_eq!(name(&outcome), "accepted");
    agent.on("SendMessage", Answer::Result(json!({"message": agent_message("42")})));
    let outcome = client.send_input(&target(), &remote(), request("s0042.d1:in:1")).await;
    assert_eq!(name(&outcome), "completed");
    agent.on("SendMessage", Answer::Http(503));
    let failed = name(&client.start(&target(), request("s0043.d1:start")).await);
    assert!(failed.starts_with("unknown:"), "{failed}");

    let lines = logs.lines();
    assert_eq!(lines.len(), 6);
    assert!(lines[0].contains("method=\"SendMessage\"") && lines[0].contains("binding=JSONRPC"), "{}", lines[0]);
    for field in ["first=\"task_reply\"", "remote_task_present=true", "outcome=\"accepted\"", "elapsed_ms="] {
        assert!(lines[1].starts_with(" INFO") && lines[1].contains(field), "{field}: {}", lines[1]);
    }
    // A reply names the remote task and its context.
    assert!(lines[2].contains("task_present=true") && lines[2].contains("context_present=true"), "{}", lines[2]);
    assert!(lines[3].contains("first=\"message_reply\"") && lines[3].contains("outcome=\"completed\""), "{}", lines[3]);
    let code = format!("code=\"{}\"", failed.trim_start_matches("unknown:"));
    for field in ["first=\"call_error\"", "outcome=\"outcome_unknown\"", code.as_str()] {
        assert!(lines[5].contains(field), "{field}: {}", lines[5]);
    }
    assert_safe(&lines);
}

#[tokio::test]
async fn sends_that_fail_early_or_on_the_first_event_keep_agent_and_request_id() {
    let Some(logs) = Logs::isolated() else { return };
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::SseError(-32602));
    assert_eq!(name(&client.start(&target(), request("d-err:start")).await), "unknown:a2a_invalid_params");
    let unresolvable = client_for("http://127.0.0.1:9/rpc".into(), Vec::new(), 1);
    assert_eq!(name(&unresolvable.start(&target(), request("d-res:start")).await), "not_sent:target_unresolved");
    let mut by_ref = request("d-ref:start");
    by_ref.payload = Payload::Ref(BlobRef { key: "k".into(), digest: Digest("d".into()) });
    let outcome = client.start(&target(), by_ref).await;
    assert_eq!(name(&outcome), "rejected:request_by_reference");

    let lines = logs.lines();
    assert!(lines[1].contains("first=\"first_event_error\"") && lines[1].contains("code=\"a2a_invalid_params\""), "{}", lines[1]);
    for (line, id, code) in [(&lines[2], "d-res:start", "target_unresolved"), (&lines[3], "d-ref:start", "request_by_reference")] {
        assert!(line.contains("A2A send not attempted") && line.contains("agent=agent-analyst"), "{line}");
        assert!(line.contains(&format!("request_id={id}")) && line.contains(code), "{line}");
    }
    assert!(lines[3].contains("binding=\"JSONRPC\""), "{}", lines[3]);
    assert_safe(&lines);
}

#[tokio::test]
async fn duplicate_parts_do_not_shift_tool_result_metadata() {
    let extension = bcs_a2a_binding_api::tools::EXTENSION_V2;
    let start = json!({"data":{"phase":"start","toolCallId":"lookup","name":"search"},"metadata":{"index":"start"}});
    let result = json!({"data":{"phase":"result","toolCallId":"lookup","name":"search"},"metadata":{"index":"result"}});
    let msg = json!({"messageId":"multi","role":"ROLE_AGENT","extensions":[extension],"parts":[start,start,result]});
    let (client, agent) = fixture_with(vec![extension.to_owned()]).await;
    agent.on("SendStreamingMessage", Answer::Sse(vec![status("TASK_STATE_WORKING", Some(msg))]));
    let SendOutcome::Accepted { events: Some(stream), .. } = client.start(&target(), request("r")).await else { panic!() };
    let events = collect(stream).await;
    assert_eq!(kinds(&events), ["tool"]);
    assert_eq!(payload(&events[0])["statusUpdate"]["status"]["message"]["parts"][0], start);
    assert_eq!(payload(&events[0])["statusUpdate"]["status"]["message"]["parts"][1], result);
}

#[tokio::test]
async fn thinking_budget_closes_only_started_segments_and_resets_on_each_stream() {
    let thought = |phase, text: &str| {
        let mut data = json!({"thinkingId":"thought","phase":phase});
        if phase == "delta" { data["text"] = json!(text); }
        status("TASK_STATE_WORKING", Some(json!({"role":"ROLE_AGENT","messageId":phase,
            "extensions":[THINKING_V1],"parts":[{"data":data}]})))
    };
    let (client, agent) = fixture_with(vec![THINKING_V1.into()]).await;
    let client = client.with_thinking_budget_bytes(512);
    for first in [true, false, true] {
        let mut frames = vec![json!({"task":task("TASK_STATE_WORKING")}),thought("end", "")];
        if first { frames.push(thought("delta", "tiny")); }
        frames.extend([thought("delta", &"x".repeat(1024)), thought("end", ""),
            status("TASK_STATE_WORKING", Some(agent_message("progress"))),status("TASK_STATE_COMPLETED", None)]);
        agent.on("SendStreamingMessage", Answer::Sse(frames));
        let SendOutcome::Accepted { events: Some(stream), .. } = client.start(&target(), request("r")).await else { panic!() };
        let events = collect(stream).await;
        if first {
            assert_eq!(kinds(&events), ["snapshot","thinking","thinking","progress","final"]);
            let end = &payload(&events[2])["statusUpdate"]["status"]["message"]["parts"][0];
            assert_eq!(end["data"], json!({"thinkingId":"thought","phase":"end"}));
            assert_eq!(end["metadata"]["truncated"], true);
        } else { assert_eq!(kinds(&events), ["snapshot","progress","final"]); }
    }
}

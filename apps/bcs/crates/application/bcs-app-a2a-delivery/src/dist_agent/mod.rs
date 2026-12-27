//! The distributed Connector's agent client: the provider of
//! `DistAgentClientPort` (the port the Connector's call actor uses to talk to
//! a remote agent), built on host-provided A2A bindings.
//!
//! Where it sits: a Worker writes a dispatch, a Connector claims it, and the
//! Connector's actor for that call uses this client to start the remote task,
//! send the human's replies to it, follow it (subscribe or query) and cancel
//! it. This module only speaks A2A; every decision (when to send, whether a
//! failed send may be repeated, what to report) is the Connector's.
//!
//! Bindings (the wire protocol an agent declares in its card), chosen by the
//! resolved interface:
//! - HTTP+JSON (`Rest`) and JSON-RPC: delegated to the host-installed
//!   `HttpDeliveryPeer`, which enforces `OutboundUrlGuard` (see SSRF below).
//! - Custom (including deployment-owned mesh/gRPC plugins): a binding installed
//!   by a plugin in `bcs_a2a_binding_api`'s process-wide registry, which picks
//!   the binding from the URL.
//!
//! SSRF (server-side request forgery): agent URLs come from outside (agent
//! cards, registrations). Without a check, a URL could make this server call
//! its own internal network. `OutboundUrlGuard` resolves the host, refuses
//! addresses its policy forbids (loopback, and non-public ranges in strict
//! mode), and the checked addresses are pinned into the HTTP client so DNS
//! cannot change them between the check and the connection.
//!
//! Glossary:
//! - send: one message to the agent, either the first one (`start`, creates the
//!   remote task) or a human reply (`send_input`, continues the same remote
//!   task, B12). The request id is the A2A message id.
//! - first event: the first response the agent produces for a send. It decides
//!   whether the agent accepted the message (see the table).
//! - unary vs streaming: an interface resolved with the `Poll` update mode
//!   (the agent declares no streaming) gets the unary `SendMessage` with
//!   `returnImmediately`: one answer, then the Connector follows the task by
//!   query or subscribe. Every other interface gets `SendStreamingMessage`:
//!   the first event, then the rest of the stream as remote events.
//!
//! It adds no retry: a send, query, subscribe or cancel is attempted once and
//! the outcome goes back to the Connector, which owns retry and backoff.
//! A send has exactly one of these outcomes:
//!
//! | What happened | Outcome |
//! | --- | --- |
//! | target not resolvable, address refused by policy, client not buildable | `NotSent` |
//! | no connection was established (DNS, refused, connect timeout) | `NotSent` |
//! | the request cannot be expressed as an A2A message (see `build_message`) | `Rejected` |
//! | HTTP 400/401/403/404/405/406/415/422, gRPC 3/5/7/12/16, or a JSON-RPC error on the initial response that says the request itself was refused (parse error, invalid request, method not found, invalid params, unsupported operation, content type / extension / version not supported) | `Rejected` |
//! | first stream event (or the unary answer) carries a task | `Accepted` |
//! | first stream event (or the unary answer) is the agent's direct message | `Completed` |
//! | anything else once the request was handed to the transport | `OutcomeUnknown` |
//!
//! Why three failure kinds: `NotSent` is proof the agent never saw the
//! request, so the Connector may send it again without risking a duplicate.
//! `Rejected` is proof the agent refused the request as a whole and created
//! nothing, so sending it again would only be refused again. `OutcomeUnknown`
//! means the agent may or may not have started work; the Connector must not
//! resend blindly and treats the send as uncertain. When in doubt this module
//! answers `OutcomeUnknown`, the safe side. Whether no connection was
//! established is reported by the binding.

mod events;
mod send_log;

use crate::binding_client::BindingClient;
use a2a::A2AError;
use async_trait::async_trait;
use bcs_a2a_client_support::outbound::{OutboundContext, OutboundObserver, OutboundStart};
use bcs_a2a_binding_api::{
    delivery::{A2aCallContext, HttpCallTarget, HttpDeliveryPeer, ADDRESS_REJECTED, NOT_CONNECTED},
    dist::DistAgentResolver,
};
use bcs_dist_model::*;
use bcs_service_api::RedactedToken;
use bcs_service_api::port::dist_agent::*;
use bcs_service_api::types::a2a_bot::{A2aBinding, A2aInterface, A2aUpdateMode};
use events::Mapper;
use send_log::{First, Route, SendLog};
use futures::StreamExt;
use futures::stream::BoxStream;
use serde_json::{Value, json};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Longest wait for the first event of a send (or for the unary answer). It is
/// also the timeout handed to a custom binding's client. When it expires the
/// request is already with the transport, so the send is `OutcomeUnknown`.
/// Later events of a stream have no timeout here.
const FIRST_EVENT_TIMEOUT: Duration = Duration::from_secs(120);
/// The request `metadata` key that carries the caller context to the agent.
const CALLER_KEY: &str = "bcn_caller";

/// The `DistAgentClientPort` provider. Holds no per-call state: every
/// operation resolves the target. Clients are shared only for matching routes and credentials.
pub struct A2aDistAgentClient {
    resolver: Arc<dyn DistAgentResolver>,
    observer: Option<OutboundObserver>,
    on_start: Option<OutboundStart>,
    forward_message_tags: bool,
    disabled: Vec<&'static str>,
    thinking_budget: usize,
    custom: std::sync::Mutex<std::collections::VecDeque<([u8; 32], Arc<dyn bcs_a2a_binding_api::Client>)>>,
    http: Arc<dyn HttpDeliveryPeer>,
}

#[derive(Clone, Copy)]
struct StreamPolicy {
    tools: bool,
    thinking_budget_bytes: usize,
}

/// The agent's responses as the bindings return them.
type Responses = BoxStream<'static, Result<a2a::StreamResponse, A2AError>>;

/// Why a send did not produce a task. Each variant carries a machine code.
enum SendFailure {
    /// No connection was established: the agent never saw the request.
    NotSent(String),
    /// The agent's initial answer refused the request itself.
    Rejected(String),
    /// Anything else: the agent may have started work.
    Unknown(String),
}

/// A machine code for an error; never the peer's text. The `A2A HTTP <status>`
/// and `A2A gRPC <code>` messages are written by this crate's decoders, not
/// copied from the peer, so they are safe to read: `http_<status>`,
/// `grpc_<code>`, `a2a_<reason>` for a typed A2A error, else `transport`.
fn code_of(error: &A2AError) -> String {
    if error.message == ADDRESS_REJECTED {
        return "address_rejected".to_owned();
    }
    if error.message == NOT_CONNECTED {
        return "not_connected".to_owned();
    }
    if let Some(status) = error.message.strip_prefix("A2A HTTP ").and_then(|value| value.parse::<u16>().ok()) {
        return format!("http_{status}");
    }
    if let Some(code) = error.message.strip_prefix("A2A gRPC ").and_then(|value| value.parse::<i32>().ok()) {
        return format!("grpc_{code}");
    }
    if error.code != a2a::error_code::INTERNAL_ERROR {
        return format!("a2a_{}", a2a::error_reason(error.code).to_ascii_lowercase());
    }
    "transport".to_owned()
}

/// The error of a subscribe or a stream read. Only the typed A2A "task not
/// found" error says the task is gone (as in `query`); a bare HTTP 404 or
/// gRPC 5 keeps its transport code and proves nothing.
fn read_error(error: &A2AError) -> AgentReadError {
    if error.code == a2a::error_code::TASK_NOT_FOUND {
        return AgentReadError::task_not_found();
    }
    AgentReadError { code: code_of(error) }
}

/// Sorts a send error: provably not sent, a complete rejection, or unknown.
/// Only for the error of the initial request (the send call itself, or the
/// cancel call); an error that arrives later as a stream event is always
/// unknown (see `send`). gRPC codes: 3 invalid argument, 5 not found,
/// 7 permission denied, 12 unimplemented, 16 unauthenticated.
fn classify(error: &A2AError) -> SendFailure {
    if error.message == bcs_a2a_binding_api::delivery::REQUEST_INVALID {
        return SendFailure::Rejected("request_invalid".into());
    }
    if matches!(error.message.as_str(), NOT_CONNECTED | ADDRESS_REJECTED) {
        return SendFailure::NotSent(code_of(error));
    }
    let http = error.message.strip_prefix("A2A HTTP ").and_then(|v| v.parse::<u16>().ok());
    let grpc = error.message.strip_prefix("A2A gRPC ").and_then(|v| v.parse::<i32>().ok());
    // The same table as the existing delivery's initial rejection: 408, 409,
    // 429 and every 5xx stay uncertain.
    let rejected = http.is_some_and(|status| matches!(status, 400 | 401 | 403 | 404 | 405 | 406 | 415 | 422))
        || grpc.is_some_and(|code| matches!(code, 3 | 5 | 7 | 12 | 16))
        // A JSON-RPC error that says the request itself was refused. Any
        // other code (internal error, a server-defined "overloaded" or
        // "timeout") says nothing about whether the agent started work.
        || (error.message == "A2A JSON-RPC failure" && request_refused(error.code));
    if rejected {
        SendFailure::Rejected(code_of(error))
    } else {
        SendFailure::Unknown(code_of(error))
    }
}

/// JSON-RPC and A2A codes that mean the request was not taken at all
/// (malformed, unknown method, bad parameters, or a version / extension /
/// content type / operation the agent does not support).
fn request_refused(code: i32) -> bool {
    use a2a::error_code::*;
    matches!(
        code,
        PARSE_ERROR
            | INVALID_REQUEST
            | METHOD_NOT_FOUND
            | INVALID_PARAMS
            | UNSUPPORTED_OPERATION
            | CONTENT_TYPE_NOT_SUPPORTED
            | EXTENSION_SUPPORT_REQUIRED
            | VERSION_NOT_SUPPORTED
    )
}

impl A2aDistAgentClient {
    pub fn new(
        resolver: Arc<dyn DistAgentResolver>,
        http: Arc<dyn HttpDeliveryPeer>,
    ) -> Self {
        Self { resolver, observer: None, on_start: None, forward_message_tags: false, thinking_budget: 4 << 20, disabled: Vec::new(), custom: Default::default(), http }
    }

    /// Bound temporary content before writing Inbox and TaskFeed. The server
    /// applies its own encoded wire budget independently for each subscriber.
    pub fn with_thinking_budget_bytes(mut self, bytes: usize) -> Self {
        self.thinking_budget = bytes;
        self
    }

    pub fn with_extensions(mut self, thinking: bool, tools: bool, hitl: bool) -> Self {
        if !thinking { self.disabled.push(THINKING_V1); }
        if !tools { self.disabled.push(TOOLS_V2); }
        if !hitl { self.disabled.push(HITL_V1); }
        self
    }

    pub fn with_outbound_start(mut self, start: OutboundStart) -> Self {
        self.on_start = Some(start);
        self
    }

    pub fn with_outbound_observer(
        mut self,
        observer: impl Fn(Instant, Instant, Option<u64>, Option<u64>) + Send + Sync + 'static,
    ) -> Self {
        self.observer = Some(Arc::new(observer));
        self
    }

    fn outbound(&self, target: &AgentId, request_id: Option<&str>, mode: A2aUpdateMode, required: &[String]) -> OutboundContext {
        let mut context = OutboundContext::new(&target.0, request_id, mode);
        context.required_extensions = required.to_vec();
        context.observer = self.observer.clone();
        context.on_start = self.on_start;
        context
    }

    pub fn with_message_tag_forwarding(mut self) -> Self {
        self.forward_message_tags = true;
        self
    }

    /// Builds the binding client of a target. An error means nothing was sent.
    /// StreamPolicy controls Tools v2 and the per-stream Thinking budget.
    /// Resolves the target, then builds the client of its binding; the error
    /// is a machine code (`custom_client_unavailable`, `grpc_not_configured`,
    /// `grpc_route_unavailable`, `credential_invalid`, `extensions_invalid`,
    /// `address_rejected`, or the resolver's own code). Building an HTTP or
    /// gRPC client sends nothing to the agent: the gRPC channel connects
    /// lazily on the first request, and the HTTP check only resolves DNS.
    async fn client_and_mode(
        &self,
        target: &AgentId,
        hitl: bool,
    ) -> Result<(BindingClient, StreamPolicy, A2aUpdateMode, Route, Vec<String>), String> {
        let mut agent = self.resolver.resolve(target).await?;
        // Custom resolvers may still supply the legacy URI. Never offer it to a binding.
        agent.extensions.retain(|uri| uri.trim() != crate::tools::EXTENSION
            && (hitl || uri != HITL_V1) && !self.disabled.contains(&uri.as_str()));
        if agent.required_extensions.iter().any(|uri| !agent.extensions.contains(uri)) {
            return Err("EXTENSION_SUPPORT_REQUIRED".into());
        }
        let policy = StreamPolicy {
            tools: agent.extensions.iter().any(|uri| uri == TOOLS_V2),
            thinking_budget_bytes: if agent.extensions.iter().any(|uri| uri == THINKING_V1) { self.thinking_budget } else { 0 },
        };
        let extensions = agent.extensions.join(",");
        let interface = &agent.interface;
        let route = route_of(interface);
        let client = match interface.binding {
            A2aBinding::Custom => {
                use sha2::Digest;
                // Resolve on every call to honor credential rotation. Cache only
                // bounded, process-private clients, scoped by route and policy.
                let key: [u8; 32] = sha2::Sha256::digest(serde_json::to_vec(&(
                    &interface.url, &interface.tenant, &agent.bearer, &extensions, &agent.required_extensions,
                )).map_err(|_| "custom_client_key")?).into();
                let cached = self.custom.lock().map_err(|_| "custom_client_lock")?.iter()
                    .find(|(k, _)| k == &key).map(|(_, client)| client.clone());
                let peer = if let Some(client) = cached { client } else {
                    let peer = self.outbound(target, None, interface.update_mode, &agent.required_extensions)
                        .scope(async { bcs_a2a_binding_api::registry().client(
                            &interface.url, interface.tenant.as_deref(), agent.bearer.as_deref(), &extensions, FIRST_EVENT_TIMEOUT,
                        ) }).await.map_err(|_| "custom_client_unavailable".to_owned())?;
                    let mut cache = self.custom.lock().map_err(|_| "custom_client_lock")?;
                    if cache.len() >= 128 { cache.pop_front(); }
                    cache.push_back((key, peer.clone()));
                    peer
                };
                BindingClient::Binding(peer)
            }
            A2aBinding::Grpc => return Err("grpc_not_configured".to_owned()),
            A2aBinding::HttpJson | A2aBinding::JsonRpc => {
                let mut call = HttpCallTarget {
                    chat_gateway: false,
                    interface: interface.clone(),
                    context: A2aCallContext {
                        provider_id: target.0.clone(),
                        bot_id: target.0.clone(),
                        ..Default::default()
                    },
                    deadline_ms: u64::MAX,
                    bearer: agent.bearer.map(RedactedToken::new),
                    extensions,
                    identity: None,
                };
                if self.http.validate_target(&call).is_err() {
                    call.extensions.clear();
                    return Err(if self.http.validate_target(&call).is_ok() {
                        "extensions_invalid"
                    } else {
                        "credential_invalid"
                    }.into());
                }
                BindingClient::Hosted(self.http.clone(), Arc::new(call))
            }
        };
        Ok((client, policy, interface.update_mode, route, agent.required_extensions))
    }

    /// One send (start or continue-input); never repeated here.
    ///
    /// Steps: build the client (failure: `NotSent`), build the message
    /// (failure: `Rejected`, see `build_message`), hand it to the transport,
    /// wait up to `FIRST_EVENT_TIMEOUT` for the first event, then map that
    /// event as in the module table. `remote` is `Some` for a reply: the
    /// message then names the stored remote task.
    async fn send(
        &self,
        target: &AgentId,
        remote: Option<&RemoteTaskRef>,
        request: StableSendRequest,
    ) -> SendOutcome {
        let hitl = remote.map_or_else(|| matches!(&request.payload, Payload::Inline(v) if v["requestHitl"] == true), |r| r.hitl);
        let (client, policy, mode, route, required) = match self.client_and_mode(target, hitl).await {
            Err(code) if code == "EXTENSION_SUPPORT_REQUIRED" => return SendOutcome::Rejected { code },
            Ok(client) => client,
            Err(code) => {
                let outcome = SendOutcome::NotSent { code };
                send_log::not_attempted(target, &request.request_id, None, &outcome);
                return outcome;
            }
        };
        let unary = mode == A2aUpdateMode::Poll;
        let message = match build_message(remote, &request, unary, self.forward_message_tags) {
            Ok(message) => message,
            // A request that cannot be expressed can never be sent.
            Err(code) => {
                let outcome = SendOutcome::Rejected { code: code.to_owned() };
                send_log::not_attempted(target, &request.request_id, Some(&route), &outcome);
                return outcome;
            }
        };
        let context_id = request
            .context_id
            .as_deref()
            .or_else(|| remote.and_then(|remote| remote.context_id.as_deref()));
        let task_id = remote.map(|remote| remote.task_id.as_str());
        let log = SendLog::started(target, &request.request_id, context_id, task_id, &route, unary);
        let context = self.outbound(target, Some(&request.request_id.0), mode, &required);
        let (mut outcome, first, remote_task_id) = context.scope(exchange(&client, &message, unary, policy)).await;
        if let SendOutcome::Accepted { remote, .. } = &mut outcome { remote.hitl = hitl; }
        log.first(first, remote_task_id.as_deref(), &outcome);
        outcome
    }

    /// One `GetTask` read of a remote task.
    async fn task(&self, client: &BindingClient, task_id: &str) -> Result<a2a::Task, A2AError> {
        let request = serde_json::from_value(json!({ "id": task_id }))
            .map_err(|_| A2AError::invalid_params("task id"))?;
        client.get_task(&request).await
    }
}

/// The loggable route of an interface: its binding and a safe destination.
/// Never the URL itself: a custom URL encodes the binding's routing key, and
/// an HTTP URL's path or query may carry tenant data.
fn route_of(interface: &A2aInterface) -> Route {
    match interface.binding {
        A2aBinding::HttpJson | A2aBinding::JsonRpc => {
            let (host, _) = bcs_a2a_client_support::digest::split_host_and_path(&interface.url);
            let binding = if interface.binding == A2aBinding::JsonRpc { "JSONRPC" } else { "HTTP+JSON" };
            Route { binding: binding.into(), destination: Some(host).filter(|host| !host.is_empty()) }
        }
        A2aBinding::Grpc => Route {
            binding: "GRPC".into(),
            destination: None,
        },
        // The binding that owns the URL names itself and, if it wants, a
        // destination; its routing stays inside that adapter.
        A2aBinding::Custom => match bcs_a2a_binding_api::registry().describe(&interface.url) {
            Some((binding, destination)) => Route { binding, destination },
            None => Route { binding: "CUSTOM".into(), destination: None },
        },
    }
}

/// The send itself, once the message is built: hand it to the transport, wait
/// up to `FIRST_EVENT_TIMEOUT` for the first event (or the unary answer) and
/// map it as in the module table. Also returns what was first observed and
/// the remote task id the answer named, for the outbound call log.
async fn exchange(
    client: &BindingClient,
    message: &a2a::SendMessageRequest,
    unary: bool,
    policy: StreamPolicy,
) -> (SendOutcome, First, Option<String>) {
    let failed = |error: &A2AError| match classify(error) {
        SendFailure::NotSent(code) => SendOutcome::NotSent { code },
        SendFailure::Rejected(code) => SendOutcome::Rejected { code },
        SendFailure::Unknown(code) => SendOutcome::OutcomeUnknown { code },
    };
    let unknown = |code: &str| SendOutcome::OutcomeUnknown { code: code.into() };
    let (mut responses, unary_first): (Responses, Option<First>) = if unary {
        // The agent declares no streaming: one answer, then the task is
        // followed by the caller (query or subscribe, as declared).
        let mut sending = std::pin::pin!(client.send_message(message));
        let (answer, first) = match tokio::time::timeout(FIRST_EVENT_TIMEOUT, &mut sending).await {
            Ok(Ok(a2a::SendMessageResponse::Task(task))) => (a2a::StreamResponse::Task(task), First::TaskReply),
            Ok(Ok(a2a::SendMessageResponse::Message(answer))) => {
                (a2a::StreamResponse::Message(answer), First::MessageReply)
            }
            Ok(Err(error)) => return (failed(&error), First::CallError, None),
            Err(_) => {
                OutboundContext::mark_first_event_timeout();
                return (unknown("first_event_timeout"), First::Timeout, None);
            }
        };
        (futures::stream::once(async move { Ok(answer) }).boxed(), Some(first))
    } else {
        match client.send_streaming_message(message).await {
            Ok(responses) => (responses, None),
            Err(error) => return (failed(&error), First::CallError, None),
        }
    };
    // The request is with the transport: from here nothing is "not sent".
    // Every failure below is `OutcomeUnknown`; only the first event can
    // show whether the agent accepted the message.
    let first = match tokio::time::timeout(FIRST_EVENT_TIMEOUT, responses.next()).await {
        Ok(Some(Ok(first))) => first,
        // An error as the first stream event: the agent answered 200 and
        // may already have created the task, so this is never a rejection.
        Ok(Some(Err(error))) => {
            return (SendOutcome::OutcomeUnknown { code: code_of(&error) }, First::FirstEventError, None);
        }
        // The stream ended empty. That is all the Connector observed: whether
        // the agent received or ran the request stays unknown.
        Ok(None) => return (unknown("stream_ended_before_first_event"), First::EofBeforeFirstEvent, None),
        Err(_) => {
            OutboundContext::mark_first_event_timeout();
            return (unknown("first_event_timeout"), First::Timeout, None);
        }
    };
    let (remote, kind) = match &first {
        a2a::StreamResponse::Task(task) => (events::remote_of(&task.id, &task.context_id), "task"),
        a2a::StreamResponse::StatusUpdate(update) => {
            (events::remote_of(&update.task_id, &update.context_id), "status_update")
        }
        a2a::StreamResponse::ArtifactUpdate(update) => {
            (events::remote_of(&update.task_id, &update.context_id), "artifact_update")
        }
        // A direct answer without a task: the call is complete.
        a2a::StreamResponse::Message(answer) => {
            let remote_task_id = answer.task_id.clone().filter(|id| !id.is_empty());
            if events::unsupported_tool(&answer) {
                return (unknown("invalid_agent_response"), First::Event("message"), remote_task_id);
            }
            let result = events::frame_payload(json!({"message":answer}));
            let outcome = SendOutcome::Completed {
                context_id: answer.context_id.clone(),
                result,
            };
            return (outcome, unary_first.unwrap_or(First::Event("message")), remote_task_id);
        }
    };
    let observed = unary_first.unwrap_or(First::Event(kind));
    // A task, status update or artifact update: the agent accepted the
    // message and the task id is the one to store. A task that cannot be
    // addressed later must not be recorded as accepted.
    if remote.task_id.is_empty() {
        return (unknown("invalid_agent_response"), observed, None);
    }
    let remote_task_id = Some(remote.task_id.clone());
    // The first event is put back in front, so the caller reports it too.
    // For a unary send the stream holds only that answer.
    let rest = futures::stream::once(async move { Ok(first) }).chain(responses).boxed();
    let outcome = SendOutcome::Accepted {
        events: Some(remote_events(rest, policy, remote.context_id.clone())),
        remote,
    };
    (outcome, observed, remote_task_id)
}

fn message_tags(payload: &Value) -> Option<&[Value]> {
    let tags = payload.get("metadata")?.get("tags")?.as_array()?;
    if tags.is_empty() || !tags.iter().all(|tag| tag.as_str().is_some_and(|text| !text.trim().is_empty())) {
        return None;
    }
    Some(tags)
}

/// The caller's request-level metadata, which a gateway host stores in the
/// inline payload under `requestMetadata`. Absent or empty means none; a
/// value that is not an object is an error. Key names are not checked here:
/// every key, whatever its name, is supplied by the caller, and rules about
/// names belong to the A2A client that sends the request. The content is
/// business data: it is neither logged nor put into an error.
fn request_metadata(payload: &Value) -> Result<Option<&serde_json::Map<String, Value>>, ()> {
    payload_object(payload, "requestMetadata")
}

/// The caller context, which a gateway host stores in the inline payload
/// under `caller`, for example `{"userId": "...", "agentId": "..."}`. Absent
/// or empty means none; a value that is not an object is an error. It is
/// supplied by the client and passed on as received: nothing here verifies
/// it, so it proves no identity and grants no permission. Like the request
/// metadata, it is neither logged nor put into an error.
fn caller_context(payload: &Value) -> Result<Option<&serde_json::Map<String, Value>>, ()> {
    payload_object(payload, "caller")
}

fn payload_object<'a>(payload: &'a Value, key: &str) -> Result<Option<&'a serde_json::Map<String, Value>>, ()> {
    match payload.get(key) {
        None => Ok(None),
        Some(Value::Object(fields)) => Ok(Some(fields).filter(|fields| !fields.is_empty())),
        Some(_) => Err(()),
    }
}

/// The outgoing request's own `metadata`: the fields of the stored request
/// metadata (see `request_metadata`), plus the caller context under
/// `bcn_caller`. The top-level `caller` replaces a `bcn_caller` key among
/// those fields; without a `caller` that key passes through like any other.
/// `None` when both are absent or empty.
fn outgoing_metadata(payload: &Value) -> Result<Option<serde_json::Map<String, Value>>, ()> {
    let mut metadata = request_metadata(payload)?.cloned();
    if let Some(caller) = caller_context(payload)? {
        metadata.get_or_insert_default().insert(CALLER_KEY.into(), Value::Object(caller.clone()));
    }
    Ok(metadata)
}

/// The A2A message of a send: the request id is the message id, so a resend
/// is recognisable by an agent that de-duplicates.
///
/// The payload must be inline: a payload stored by reference (`Payload::Ref`,
/// a blob elsewhere) is not fetched by this adapter, so such a request can
/// never be sent (`request_by_reference`). Accepted inline shapes, anything
/// else is `request_invalid`:
///
/// ```text
/// {"parts": [{"text": "hello"}]}    A2A parts, used as they are
/// "hello"                            one text part
/// ```
///
/// A non-empty `requestMetadata` object in the payload becomes the request's
/// own `metadata`, unchanged, on every send (see `request_metadata`). It is
/// separate from the message's `metadata`, of which only `tags` can be
/// forwarded, and only when the host opted in. A non-empty `caller` object in
/// the payload is written unchanged to that request `metadata` under
/// `bcn_caller` (see `outgoing_metadata`).
///
/// The context id is the request's, else the stored remote task's; a reply
/// also names the remote task (`taskId`). `return_immediately` asks a unary
/// send to answer at once with the task instead of waiting for its end.
fn build_message(
    remote: Option<&RemoteTaskRef>,
    request: &StableSendRequest,
    return_immediately: bool,
    forward_message_tags: bool,
) -> Result<a2a::SendMessageRequest, &'static str> {
    let Payload::Inline(payload) = &request.payload else {
        return Err("request_by_reference");
    };
    let parts = match payload {
        Value::Object(object) => object.get("parts").filter(|parts| parts.as_array().is_some_and(|parts| !parts.is_empty())).cloned(),
        Value::String(text) => Some(json!([{ "text": text }])),
        _ => None,
    }
    .ok_or("request_invalid")?;
    let mut message = json!({ "messageId": request.request_id.0, "role": "ROLE_USER", "parts": parts });
    if forward_message_tags && let Some(tags) = message_tags(payload) {
        message["metadata"] = json!({ "tags": tags });
    }
    if let Some(ids) = payload.get("referenceTaskIds") { message["referenceTaskIds"] = ids.clone(); }
    let context = request
        .context_id
        .clone()
        .or_else(|| remote.and_then(|remote| remote.context_id.clone()));
    if let Some(context) = context {
        message["contextId"] = json!(context);
    }
    if let Some(remote) = remote {
        message["taskId"] = json!(remote.task_id);
        if payload["extensions"].as_array().is_some_and(|uris| uris.iter().any(|uri| uri == HITL_V1)) {
            if !remote.hitl { return Err("request_invalid"); }
            message["extensions"] = json!([HITL_V1]);
        }
    }
    // Direct delivery accepts text, data, files and mixed parts. Restricting
    // acceptedOutputModes here would reject valid structured answers upstream.
    let mut configuration = json!({});
    if return_immediately {
        configuration["returnImmediately"] = json!(true);
    }
    let mut send = json!({ "message": message, "configuration": configuration });
    if let Some(metadata) = outgoing_metadata(payload).map_err(|()| "request_invalid")? {
        send["metadata"] = Value::Object(metadata);
    }
    serde_json::from_value(send).map_err(|_| "request_invalid")
}

/// Maps a response stream into remote events; a read failure carries a code only.
/// Each stream has its own Thinking budget and adjacent tool replay check.
fn remote_events(responses: Responses, policy: StreamPolicy, context_id: Option<String>) -> RemoteEventStream {
    let mut mapper = Mapper::new(policy);
    mapper.context_id = context_id;
    responses.filter_map(move |response| futures::future::ready(match response {
        Ok(frame) => mapper.map(frame).map(Ok),
        Err(error) => Some(Err(read_error(&error))),
    })).boxed()
}

/// The end of a call a terminal task state stands for; `None` while running
/// or waiting for input. A `rejected` task counts as failed.
fn finished(state: &a2a::TaskState) -> Option<FinalDispatchOutcome> {
    match state {
        a2a::TaskState::Completed => Some(FinalDispatchOutcome::Completed),
        a2a::TaskState::Failed | a2a::TaskState::Rejected => Some(FinalDispatchOutcome::Failed),
        a2a::TaskState::Canceled => Some(FinalDispatchOutcome::Canceled),
        _ => None,
    }
}

/// A cancel response and its fallback read both describe a concrete Task.
/// Preserve the returned identity for the holder to check before accepting it.
fn cancel_task_result(task: a2a::Task, accepted: bool) -> CancelOutcome {
    let remote = events::remote_of(&task.id, &task.context_id);
    match finished(&task.status.state) {
        Some(FinalDispatchOutcome::Canceled) => CancelOutcome::ConfirmedCanceled { remote },
        Some(outcome) => CancelOutcome::AlreadyFinished { remote, outcome },
        None if accepted => CancelOutcome::RequestAccepted { remote },
        None => CancelOutcome::Rejected { code: "task_not_cancelable".into(), remote: Some(remote) },
    }
}

#[async_trait]
impl DistAgentClientPort for A2aDistAgentClient {
    async fn capabilities(&self, target: &AgentId) -> Result<DownstreamCapabilities, AgentReadError> {
        let agent = self.resolver.resolve(target).await.map_err(|code| AgentReadError { code })?;
        Ok(DownstreamCapabilities {
            idempotent_start: agent.extensions.iter().any(|uri| uri == bcs_a2a_binding_api::delivery::DEDUP_EXTENSION),
            idempotent_input: false,
            query_by_request: false,
            query_by_task: true,
            subscribe: agent.interface.update_mode == A2aUpdateMode::Stream,
            resume_events: false,
            cancel: true,
        })
    }

    /// Sends the first message of a call; creates the remote task.
    async fn start(&self, target: &AgentId, request: StableSendRequest) -> SendOutcome {
        self.send(target, None, request).await
    }

    /// Sends a human reply to the same remote task (B12). Classified exactly
    /// like `start`; an `Accepted` answer may carry a new event stream.
    async fn send_input(
        &self,
        target: &AgentId,
        remote: &RemoteTaskRef,
        request: StableSendRequest,
    ) -> SendOutcome {
        self.send(target, Some(remote), request).await
    }

    /// Reads a remote task once. `NotFound` only for the typed A2A "task not
    /// found" error (a bare HTTP 404 or gRPC 5 is `Unavailable`): a missing
    /// task must be proven, not guessed. The snapshot is the payload of the
    /// same Task frame as in a live stream.
    async fn query(&self, target: &AgentId, query: RemoteQuery) -> QueryOutcome {
        let remote = match query {
            // A2A has no lookup by message id.
            RemoteQuery::ByRequest(_) => return QueryOutcome::Unsupported,
            RemoteQuery::ByTask(remote) => remote,
        };
        let (client, policy, mode, _, required) = match self.client_and_mode(target, remote.hitl).await {
            Ok(resolved) => resolved,
            Err(code) => return QueryOutcome::Unavailable { code },
        };
        let context = self.outbound(target, None, mode, &required);
        match context.scope(self.task(&client, &remote.task_id)).await {
            Ok(task) => {
                // A default state cannot acknowledge an uncertain reply or end a wait.
                let Some(status) = events::status_of(&task.status.state) else {
                    return QueryOutcome::Unavailable { code: "task_state_unspecified".into() };
                };
                let Some(event) = Mapper::new(policy).map(a2a::StreamResponse::Task(task)) else {
                    return QueryOutcome::Unavailable { code: "task_frame_invalid".into() };
                };
                QueryOutcome::Found {
                    remote: RemoteTaskRef { hitl: remote.hitl, ..event.remote },
                    status,
                    snapshot: event.payload,
                }
            }
            Err(error) if error.code == a2a::error_code::TASK_NOT_FOUND => QueryOutcome::NotFound,
            Err(error) => QueryOutcome::Unavailable { code: code_of(&error) },
        }
    }

    /// Opens a new event stream for an existing remote task, e.g. after a
    /// takeover or a resume. Events may repeat what was already reported.
    async fn subscribe(
        &self,
        target: &AgentId,
        remote: &RemoteTaskRef,
        _after: Option<ReplayToken>,
    ) -> Result<RemoteEventStream, AgentReadError> {
        // The bindings expose no replay position, so `after` cannot be used:
        // the stream starts wherever the agent starts it.
        let (client, policy, mode, _, required) = self.client_and_mode(target, remote.hitl).await.map_err(|code| AgentReadError { code })?;
        let request = serde_json::from_value(json!({ "id": remote.task_id }))
            .map_err(|_| AgentReadError { code: "task_id_invalid".into() })?;
        let responses = self.outbound(target, None, mode, &required)
            .scope(client.subscribe_to_task(&request))
            .await
            .map_err(|error| read_error(&error))?;
        Ok(remote_events(responses, policy, remote.context_id.clone()))
    }

    /// Asks the agent to cancel a remote task. A2A cancel carries no message
    /// id, so the request ID is only used for local correlation. Outcomes:
    /// - `ConfirmedCanceled`: the task is `canceled`.
    /// - `AlreadyFinished`: it ended otherwise first.
    /// - `RequestAccepted`: the agent took the request, the task still runs;
    ///   not a confirmation.
    /// - `Rejected`: refused (request-refusal codes, "not cancelable" while
    ///   the task is still running, or a task id that cannot be expressed).
    /// - `OutcomeUnknown`: anything else, including a client that could not be
    ///   built or no connection: the port has no "not sent" for a cancel, and
    ///   the Connector keeps an unknown cancel supervised.
    async fn cancel(&self, target: &AgentId, remote: &RemoteTaskRef, request_id: RequestId) -> CancelOutcome {
        let unknown = |code: String| CancelOutcome::OutcomeUnknown { code };
        let (client, _, mode, _, required) = match self.client_and_mode(target, remote.hitl).await {
            Ok(resolved) => resolved,
            Err(code) => return unknown(code),
        };
        let Ok(request) = serde_json::from_value(json!({ "id": remote.task_id })) else {
            return CancelOutcome::Rejected { code: "task_id_invalid".into(), remote: None };
        };
        let context = self.outbound(target, Some(&request_id.0), mode, &required);
        match context.scope(client.cancel_task(&request)).await {
            Ok(task) => cancel_task_result(task, true),
            // "Not cancelable" is either a task that already finished or a
            // refusal: one read tells them apart.
            Err(error) if error.code == a2a::error_code::TASK_NOT_CANCELABLE => {
                let context = self.outbound(target, None, mode, &required);
                match context.scope(self.task(&client, &remote.task_id)).await {
                    Ok(task) => cancel_task_result(task, false),
                    Err(error) => unknown(code_of(&error)),
                }
            }
            Err(error) => match classify(&error) {
                SendFailure::Rejected(code) => CancelOutcome::Rejected { code, remote: None },
                SendFailure::NotSent(code) | SendFailure::Unknown(code) => unknown(code),
            },
        }
    }
}

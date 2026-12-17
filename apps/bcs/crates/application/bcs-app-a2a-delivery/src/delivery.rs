//! BCS outbound delivery using standard A2A Tasks and trusted local correlation.
use std::{collections::HashMap, sync::{Arc, Mutex, RwLock, Weak}, time::{Duration, SystemTime, UNIX_EPOCH}};
use async_trait::async_trait;
use a2a::{StreamResponse, TaskState};
use futures::{stream::BoxStream, StreamExt};
use bcs_protocol::{BcsFrame, MessageContent};
use bcs_service_api::{BotAbortDeliveryCommand, BotAbortDeliveryResult, BotDeliveryCommand, BotDeliveryPort,
    BotDeliveryResult, BotDeliveryTarget, BotEventCommand, BotRunContextPort, ChatEventState,
    BotRunScope, ManagedMessageDeliveryService, ProviderEventIngestCommand, ProviderEventIngestService, ProviderEventSource,
    ProviderRunTransport, ServiceError, ServiceResult};
use bcs_service_api::core::a2a_delivery::{A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus};
use bcs_service_api::types::a2a_auth::CHAT_GATEWAY;
use bcs_service_api::types::a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState};
use bcs_service_api::types::a2a_bot::A2aBinding;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use bcs_a2a_binding_api::delivery::{A2aCallContext, HttpCallTarget, HttpDeliveryPeer, NOT_CONNECTED};
use crate::{binding_client::BindingClient, projection::{Output, Projection}};

#[path = "delivery_driver.rs"]
mod driver;
#[path = "delivery_poll.rs"]
mod poll;
#[path = "delivery_error.rs"]
mod delivery_error;

pub use bcs_a2a_binding_api::delivery::DEDUP_EXTENSION;

#[derive(Clone)]
struct Runtime {
    ingest: Weak<dyn ProviderEventIngestService>,
    contexts: Arc<dyn BotRunContextPort>,
    deliveries: Weak<dyn ManagedMessageDeliveryService>,
}

struct ActiveRun {
    scope: A2aContextScope,
    digest: String,
    stop: tokio::sync::watch::Sender<bool>,
}

struct Inner {
    http: Option<Arc<dyn HttpDeliveryPeer>>,
    core: Arc<dyn A2aDeliveryCoreService>,
    runtime: RwLock<Option<Runtime>>,
    active: Mutex<HashMap<String, ActiveRun>>,
    slots: Arc<tokio::sync::Semaphore>,
}

#[derive(Clone)]
pub struct A2aTaskDriver { inner: Arc<Inner> }

struct Lease { inner: Arc<Inner>, run_id: String, _slot: tokio::sync::OwnedSemaphorePermit }
impl Drop for Lease {
    fn drop(&mut self) {
        if let Ok(mut active) = self.inner.active.lock() { active.remove(&self.run_id); }
    }
}

fn http_unconfigured() -> ServiceError {
    ServiceError::InvalidOperation { message: "A2A transport is not configured".into(), request_id: None }
}

fn invalid(message: &str) -> ServiceError {
    ServiceError::InvalidOperation { message: format!("A2A: {message}"), request_id: None }
}

fn rejected_input(bot_id:&str,message:&str)->BotDeliveryResult {
    BotDeliveryResult {target_bot_id:bot_id.into(),delivered:false,error:Some(invalid(message))}
}
fn now_ms() -> u64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64 }

impl A2aTaskDriver {
    pub fn new(core: Arc<dyn A2aDeliveryCoreService>) -> Self {
        Self { inner: Arc::new(Inner { http: None, core, runtime: RwLock::new(None),
            active: Mutex::new(HashMap::new()), slots: Arc::new(tokio::sync::Semaphore::new(256)) }) }
    }

    /// Install the embedding host's standard HTTP operations before sharing the driver.
    pub fn with_http_peer(mut self, peer: Arc<dyn HttpDeliveryPeer>) -> ServiceResult<Self> {
        Arc::get_mut(&mut self.inner).ok_or_else(||invalid("configure HTTP peer before sharing driver"))?.http = Some(peer);
        Ok(self)
    }

    pub fn set_ingest(&self, ingest: Arc<dyn ProviderEventIngestService>, contexts: Arc<dyn BotRunContextPort>,
        deliveries: Arc<dyn ManagedMessageDeliveryService>) -> ServiceResult<()> {
        *self.inner.runtime.write().map_err(|_|invalid("runtime lock failed"))? = Some(Runtime {
            ingest: Arc::downgrade(&ingest), contexts, deliveries: Arc::downgrade(&deliveries),
        });
        Ok(())
    }

    async fn tracking_lost(&self, record: &A2aRunRecord) -> ServiceResult<()> {
        let deliveries = self.runtime()?.deliveries.upgrade().ok_or_else(||invalid("delivery queue unavailable"))?;
        let scope = BotRunScope {
            bot_id: record.scope.bot_id.clone(), group_id: String::new(), session_id: record.scope.session_id.clone(),
        };
        deliveries.mark_run_transport_unknown(&scope, &record.run_id, now_ms()).await
            .map_err(|_|invalid("uncertain Run persistence failed"))
    }

    fn runtime(&self) -> ServiceResult<Runtime> {
        self.inner.runtime.read().map_err(|_|invalid("runtime lock failed"))?.clone()
            .ok_or_else(||invalid("event ingestion not configured"))
    }

    async fn client(&self, record: &A2aRunRecord) -> ServiceResult<BindingClient> {
        let bearer = self.inner.core.bearer(record).await?;
        let peer = self.inner.http.as_ref().ok_or_else(http_unconfigured)?;
        let target = HttpCallTarget {
            chat_gateway: true,
            interface: record.interface.clone(), context: A2aCallContext {
                provider_id: record.scope.provider_id.clone(), run_id: record.run_id.clone(), bot_id: record.scope.bot_id.clone(),
            },
            deadline_ms: record.deadline_ms, bearer: Some(bearer), extensions: record.extensions.join(","),
            identity: None,
        };
        peer.validate_target(&target)?;
        Ok(BindingClient::Hosted(peer.clone(), Arc::new(target)))
    }

    async fn emit(&self, record: &A2aRunRecord, state: ChatEventState, delta: Option<String>, error: Option<&str>) -> ServiceResult<()> {
        let mut payload = json!({"state":state});
        if let Some(delta) = delta {
            payload["message"] = json!({"role":"assistant", "content":[{"type":"text","text":delta}],"timestamp":now_ms()});
            payload["delta_text"] = json!(delta);
        }
        if let Some(error) = error {
            payload["errorKind"] = json!("a2a_adapter"); payload["errorCode"] = json!(error);
            payload["errorMessage"] = json!(format!("A2A delivery failed: {error}"));
        }
        self.emit_payload(record, state, payload).await
    }

    async fn emit_payload(&self, record: &A2aRunRecord, state: ChatEventState, mut payload: Value) -> ServiceResult<()> {
        let terminal=matches!(state,ChatEventState::Final | ChatEventState::Error | ChatEventState::Aborted);
        if terminal && !record.state.is_terminal() {return Err(invalid("terminal correlation must be committed before ingestion"));}
        let runtime = self.runtime()?;
        let ingest = runtime.ingest.upgrade().ok_or_else(||invalid("event ingestion stopped"))?;
        payload["run_id"] = json!(record.run_id);
        payload["bcs_group_id"] = json!("");
        payload["bcs_session_id"] = json!(record.scope.session_id);
        let event_type = if matches!(state, ChatEventState::ToolCallStart | ChatEventState::ToolCallEnd) {
            payload["ts"] = json!(now_ms()); "agent"
        } else { "chat.event" };
        let command=ProviderEventIngestCommand {
            source: ProviderEventSource::A2a { binding: record.interface.binding, update_mode: record.interface.update_mode },
            event: BotEventCommand { bot_id: record.scope.bot_id.clone(), run_id: record.run_id.clone(),
                group_id: String::new(), bcs_session_id: Some(record.scope.session_id.clone()),
                event_type: event_type.into(), event_payload: payload, state },
        };
        if !terminal {ingest.ingest_provider_event(command).await?;return Ok(());}
        // Managed ingestion fences duplicate terminals by Run. Retry this same
        // terminal only: never replay its text, rewrite its confirmed state or
        // resubmit/cancel remote work after a local publication failure.
        for attempt in 0..3 {
            match ingest.ingest_provider_event(command.clone()).await {
                Ok(_) => return Ok(()),
                Err(error) if attempt==2 => {
                    tracing::error!(run_id=%record.run_id,"A2A terminal notification exhausted ingestion retries; local completion unconfirmed");
                    if self.tracking_lost(record).await.is_err() {
                        tracing::error!(run_id=%record.run_id,"A2A terminal ingestion failure could not preserve local tracking state");
                    }
                    return Err(error);
                }
                Err(_) => tokio::time::sleep(Duration::from_millis(250)).await,
            }
        }
        unreachable!("terminal ingestion loop returns on its final attempt")
    }
}

#[async_trait]
impl BotDeliveryPort for A2aTaskDriver {
    async fn is_available(&self, target: &BotDeliveryTarget) -> bool {
        matches!(target, BotDeliveryTarget::A2a { credential_kind, interface, .. }
            if credential_kind == CHAT_GATEWAY && interface.binding == A2aBinding::JsonRpc && interface.protocol_version == "1.0")
            && self.inner.http.is_some() && self.runtime().is_ok_and(|runtime| runtime.ingest.upgrade().is_some())
    }

    async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        let BotDeliveryTarget::A2a { bot_id, provider_id, provider_bot_ref, interface, credential_kind, extensions, .. } = &cmd.target else {
            return Err(invalid("incorrect delivery target"));
        };
        if credential_kind != CHAT_GATEWAY || cmd.delivery_kind != bcs_service_api::BotDeliveryKind::Send
            || interface.binding != A2aBinding::JsonRpc || interface.protocol_version != "1.0" {
            return Err(invalid("only direct chat gateway delivery is enabled"));
        }
        if self.inner.http.is_none() {
            return Err(http_unconfigured());
        }
        let BcsFrame::Request(frame) = &cmd.frame else { return Err(invalid("request frame required")); };
        if frame.method != "chat.send" {
            return Ok(BotDeliveryResult { target_bot_id: bot_id.clone(), delivered: false,
                error: Some(ServiceError::BotMethodUnsupported { bot_id: bot_id.clone(), method: frame.method.clone() }) });
        }
        let params = frame.params.as_ref().ok_or_else(||invalid("missing request parameters"))?;
        if params.get("attachments").and_then(Value::as_array).is_some_and(|a|!a.is_empty()) { return Ok(rejected_input(bot_id,"nontext attachments unsupported")); }
        let message: MessageContent = serde_json::from_value(params.get("message").cloned().ok_or_else(||invalid("message required"))?)?;
        let mut tags = Vec::new();
        if let Some(raw) = params.get("tags") {
            let Some(values) = raw.as_array() else { return Ok(rejected_input(bot_id, "tags must be a string array")); };
            for value in values {
                let Some(tag) = value.as_str().map(str::trim) else { return Ok(rejected_input(bot_id, "tags must be strings")); };
                if !tag.is_empty() { tags.push(tag); }
            }
        }
        let mut parts = Vec::new();
        for block in message.content {
            if block.block_type != "text" || block.url.is_some() { return Ok(rejected_input(bot_id,"nontext input unsupported")); }
            let Some(text)=block.text else {return Ok(rejected_input(bot_id,"text block missing text"));};
            parts.push(json!({"text":text}));
        }
        let session = params.get("bcs_session_id").or_else(||params.get("session_key")).and_then(Value::as_str)
            .filter(|v|!v.is_empty()).ok_or_else(||invalid("trusted session required"))?;
        let runtime = self.runtime()?;
        let context = runtime.contexts.get_context(&cmd.run_id).await.ok_or_else(||invalid("trusted local Run not registered"))?;
        if context.bot_id != *bot_id || context.bcs_session_id.as_deref() != Some(session) || context.terminal
            || !context.group_id.is_empty() {
            return Err(invalid("local Run scope mismatch"));
        }
        let scope = A2aContextScope { bot_id: bot_id.clone(), session_id: session.into(), provider_id: provider_id.clone(),
            provider_bot_ref: provider_bot_ref.clone(), interface_url: interface.url.clone(), tenant: interface.tenant.clone() };
        let digest = hex::encode(Sha256::digest(if tags.is_empty() {
            serde_json::to_vec(&parts)?
        } else {
            serde_json::to_vec(&(&parts, &tags))?
        }));
        let negotiated = extensions.iter().filter(|declaration| declaration.uri == DEDUP_EXTENSION)
            .map(|declaration| declaration.uri.clone()).collect();
        let mut record = self.inner.core.prepare(A2aSubmission {
            run_id: cmd.run_id.clone(), scope, group_id: context.group_id, interface: interface.clone(),
            credential_kind: credential_kind.clone(), extensions: negotiated,
            deadline_ms: context.deadline_ms,
        })?;
        let client = self.client(&record).await
            .map_err(|error| ServiceError::DeliveryNotSent {
                code: "a2a_chat_gateway_preflight",
                retryable: matches!(error, ServiceError::InternalError(_)),
            })?;
        if let SubmissionStatus::ExistingTask = self.inner.core.reserve(&mut record).await? {
            let active = self.inner.active.lock().map_err(|_|invalid("active map lock failed"))?;
            let owner = active.get(&cmd.run_id).ok_or_else(||invalid("submission already exists; query outcome before retry"))?;
            if owner.scope != record.scope || owner.digest != digest {
                return Err(invalid("Run identity conflict"));
            }
            return Ok(BotDeliveryResult { target_bot_id: bot_id.clone(), delivered: true, error: None });
        }
        let first = record.context_id.is_none().then(|| record.clone());
        let outcome = self.submit(record, client, parts, tags, digest).await;
        if let Some(first) = first {
            if self.inner.core.release_first_session(&first).await.is_err() {
                tracing::warn!(run_id = %first.run_id, "first gateway session claim will expire");
            }
        }
        outcome
    }

    async fn abort(&self, cmd: BotAbortDeliveryCommand) -> ServiceResult<BotAbortDeliveryResult> {
        if !cmd.group_id.is_empty() || !matches!(&cmd.target, BotDeliveryTarget::A2a { credential_kind, interface, .. }
            if credential_kind == CHAT_GATEWAY && interface.binding == A2aBinding::JsonRpc && interface.protocol_version == "1.0") {
            return Err(invalid("only direct chat gateway cancellation is enabled"));
        }
        if self.inner.http.is_none() { return Err(http_unconfigured()); }
        self.cancel(cmd).await
    }
}

impl A2aTaskDriver {
    async fn submit(
        &self, mut record: A2aRunRecord, client: BindingClient, parts: Vec<Value>, tags: Vec<&str>, digest: String,
    ) -> ServiceResult<BotDeliveryResult> {
        let runtime = self.runtime()?;
        let bot_id = record.scope.bot_id.clone();
        let slot = self.inner.slots.clone().try_acquire_owned()
            .map_err(|_|ServiceError::DeliveryNotSent { code: "a2a_capacity", retryable: true })?;
        if !runtime.contexts.begin_provider_transport(&record.run_id, record.deadline_ms).await
            || !runtime.contexts.bind_provider_transport(&record.run_id, ProviderRunTransport::A2a { binding: record.interface.binding, update_mode: record.interface.update_mode }).await {
            self.inner.core.transition(&mut record, A2aRunChange::Failed).await?;
            return Err(invalid("Run event source conflict"));
        }
        let (stop, receiver) = tokio::sync::watch::channel(false);
        self.inner.active.lock().map_err(|_|invalid("active map lock failed"))?.insert(
            record.run_id.clone(), ActiveRun { scope: record.scope.clone(), digest, stop });
        let lease = Lease { inner: self.inner.clone(), run_id: record.run_id.clone(), _slot: slot };
        let mut message = json!({"messageId":record.run_id,"role":"ROLE_USER","parts":parts});
        if !tags.is_empty() { message["metadata"] = json!({"tags":tags}); }
        if let Some(context) = &record.context_id { message["contextId"] = json!(context); }
        let mut configuration=json!({"acceptedOutputModes":["text/plain"]});
        if record.interface.update_mode==bcs_service_api::types::a2a::A2aUpdateMode::Poll { configuration["returnImmediately"]=json!(true); }
        let request = serde_json::from_value(json!({"message":message,"configuration":configuration}))?;
        let attempts = if record.extensions.iter().any(|uri|uri == DEDUP_EXTENSION) { 2 } else { 1 };
        let mut received = None;
        for attempt in 0..attempts {
            let budget = record.deadline_ms.saturating_sub(now_ms()).min(15_000);
            if budget == 0 { break; }
            let first = async {
                if record.interface.update_mode==bcs_service_api::types::a2a::A2aUpdateMode::Poll {
                    let event=match client.send_message(&request).await? {
                        a2a::SendMessageResponse::Task(task)=>StreamResponse::Task(task),
                        a2a::SendMessageResponse::Message(message)=>StreamResponse::Message(message),
                    };
                    let stream:BoxStream<'static,Result<StreamResponse,a2a::A2AError>>=Box::pin(futures::stream::empty());
                    return Ok((stream,event));
                }
                let mut stream = client.send_streaming_message(&request).await?;
                let event = stream.next().await.ok_or_else(||a2a::A2AError::internal("submission ended before first Task"))??;
                Ok::<_, a2a::A2AError>((stream, event))
            };
            let first_result = tokio::time::timeout(Duration::from_millis(budget), first).await;
            match first_result {
                Ok(Ok(value)) => { received = Some(value); break; }
                Ok(Err(error)) => {
                    if error.message == NOT_CONNECTED {
                        if attempt == 0 {
                            let payload = json!({"state":"error", "errorKind":"a2a_transport", "errorCode":"A2A_NOT_SENT", "errorMessage":error.message});
                            return self.rejected(&mut record, payload, "request did not reach the peer").await;
                        }
                        break;
                    }
                    if let Some(payload)=delivery_error::initial_rejection(&error) {
                        if attempt > 0 { break; }
                        return self.rejected(&mut record, payload, "remote request rejected before Task creation").await;
                    }
                }
                Err(_) => {}
            }
        }
        let (stream, event) = match received {
            Some(value) => value,
            None => {
                self.inner.core.transition(&mut record, A2aRunChange::Unknown).await?;
                return Err(invalid("submission outcome unknown, remote execution unconfirmed after first response attempts"));
            }
        };
        let mut projection = Projection::default();
        let finished = match self.apply(&mut record, &mut projection, event).await {
            Ok(value) => value,
            Err(error) => { self.tracking_failed(&mut record).await; return Err(error); }
        };
        if !finished {
            let transport = self.clone();
            let request_id = bcs_observability::current_request_id();
            tokio::spawn(bcs_observability::with_request_id(request_id, bcs_tracing_api::in_current_context(async move {
                let _lease = lease;
                let result=if record.interface.update_mode==bcs_service_api::types::a2a::A2aUpdateMode::Poll {
                    transport.drive_poll(&mut record,&mut projection,receiver).await
                } else {transport.drive(&mut record, &mut projection, stream, receiver).await};
                if result.is_err() {
                    transport.tracking_failed(&mut record).await;
                }
            })));
        }
        Ok(BotDeliveryResult { target_bot_id: bot_id, delivered: true, error: None })
    }
}

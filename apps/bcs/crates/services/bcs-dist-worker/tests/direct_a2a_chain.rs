//! GW admission through a real Worker, Connector and loopback A2A agent.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "integration assertions")]
mod processor_support;
mod lifecycle_support;
mod support;

use async_trait::async_trait;
use axum::{
    Router,
    body::Body,
    extract::Extension,
    http::Request,
};
use bcs_a2a_binding_api::{
    Events,
    delivery::{HttpCallTarget, HttpDeliveryPeer},
    dist::{DistAgentResolver, ResolvedAgent},
};
use bcs_app_a2a_delivery::dist_agent::A2aDistAgentClient;
use bcs_direct_a2a_runner::DirectA2aRunner;
use bcs_dist_connector::{
    ConnectorConfig, ConnectorEngine, ConnectorPorts, rules::DistConnectorRules,
};
use bcs_dist_model::*;
use bcs_dist_worker::{RunnerRegistry, WorkerOutputReader, WorkerTaskAdmission};
use bcs_service_api::{
    application::{
        dist_gateway::GatewayCaller,
        principal::{BotActor, CallerContext},
    },
    port::{dist_agent::*, dist_runtime::DistRuntimeControlPort},
    types::{
        a2a::A2aUpdateMode,
        a2a_bot::{A2aBinding, A2aInterface},
    },
};
use futures::{StreamExt, stream};
use processor_support::Fixture;
use serde_json::{Value, json};
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
use tower::ServiceExt;

struct Directory(AtomicBool);

#[async_trait]
impl DistSessionDirectoryPort for Directory {
    async fn authorize(
        &self,
        scope: &TaskScope,
        target: &SessionTarget,
    ) -> Result<(), DirectoryError> {
        assert_eq!(scope.principal.0, "bot:caller");
        assert_eq!(target, &SessionTarget::DirectAgent { agent: AgentId("analyst".into()) });
        self.0.load(Ordering::SeqCst).then_some(()).ok_or(DirectoryError::AccessDenied)
    }

    async fn resolve(
        &self,
        _: &TaskScope,
        target: &SessionTarget,
    ) -> Result<FrozenSessionProposal, DirectoryError> {
        let SessionTarget::DirectAgent { agent } = target else {
            return Err(DirectoryError::NotFound);
        };
        let config = json!({"agent": agent});
        Ok(FrozenSessionProposal {
            external_session: None,
            target: target.clone(),
            authorized_agents: vec![AuthorizedAgent {
                agent: agent.clone(),
            }],
            mode_envelope: ModeConfigEnvelope {
                mode: CollaborationMode::DirectA2a,
                mode_version: 1,
                revision: "1".into(),
                digest: bcs_dist_encoding::digest_json(&config),
                payload: Payload::Inline(config),
            },
            limits: processor_support::spec().limits,
        })
    }
}

fn gateway(f: &Fixture, directory: Arc<Directory>) -> Router {
    gateway_with_ttl(f, directory, 0)
}

fn gateway_service(f: &Fixture, directory: Arc<Directory>, seconds: u32) -> bcs_app_dist_gateway::DistGateway {
    let clock = f.clock.clone();
    let admission = WorkerTaskAdmission::new(
        f.inbox.clone(),
        Arc::new(move || bcs_dist_store::inbox::Clock::now(clock.as_ref())),
    ).with_direct_a2a_session_ttl(seconds);
    let output = WorkerOutputReader::new(
        f.feed.clone(),
        f.archive.clone(),
        Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
    );
    let core = bcs_dist_gateway::DistGatewayCore::new(
        Arc::new(admission),
        Arc::new(output),
        f.coordination.clone(),
    );
    bcs_app_dist_gateway::DistGateway::new(
        Arc::new(core),
        directory,
        bcs_app_dist_gateway::DistGatewayConfig::new(1),
    )
    .unwrap().with_clock({
        let clock = f.clock.clone();
        Arc::new(move || bcs_dist_store::inbox::Clock::now(clock.as_ref()))
    })
}

fn gateway_with_ttl(f: &Fixture, directory: Arc<Directory>, seconds: u32) -> Router {
    bcs_dist_gateway_http::router(
        Arc::new(gateway_service(f, directory, seconds)),
        bcs_dist_gateway_http::GatewayHttpConfig::new("http://localhost"),
    )
    .layer(Extension(GatewayCaller {
        tenant: TenantId("t".into()),
        caller: CallerContext::Bot(BotActor { bot_uuid: "caller".into() }),
    }))
}

async fn rpc(app: &Router, method: &str, params: Value) -> Value {
    let request = Request::post("/a2a/agents/analyst")
        .header("content-type", "application/json")
        .body(Body::from(
            json!({"jsonrpc":"2.0","id":"client","method":method,"params":params}).to_string(),
        ))
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    let bytes = axum::body::to_bytes(response.into_body(), 1_000_000).await.unwrap();
    serde_json::from_slice(&bytes).unwrap()
}

async fn send(app: &Router, text: &str, context: Option<&str>, task: Option<&str>) -> Value {
    let mut message = json!({"messageId":text, "role":"ROLE_USER", "parts":[{"text":text}]});
    if let Some(sid) = context {
        message["contextId"] = json!(sid);
    }
    if let Some(tid) = task {
        message["taskId"] = json!(tid);
    }
    rpc(app, "SendMessage", json!({"message":message, "configuration":{"returnImmediately":true}}))
        .await
}

async fn wait_for(app: &Router, worker: &Fixture, tid: &str, state: &str) -> Value {
    let mut observed = Value::Null;
    let pending = tokio::time::timeout(Duration::from_secs(15), async {
        loop {
            worker.step().await.unwrap();
            let result = rpc(app, "GetTask", json!({"id":tid})).await;
            let task = &result["result"];
            assert_ne!(task["status"]["state"], "TASK_STATE_FAILED", "{result}");
            if task["status"]["state"] == state {
                return task.clone();
            }
            observed = result;
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await;
    pending.unwrap_or_else(|_| panic!("task {tid} never reached {state}, last GetTask {observed}"))
}

struct AgentRoute(String);
#[async_trait]
impl DistAgentResolver for AgentRoute {
    async fn resolve(&self, target: &AgentId) -> Result<ResolvedAgent, String> {
        assert_eq!(target.0, "analyst");
        Ok(ResolvedAgent {
            interface: A2aInterface {
                url: self.0.clone(),
                tenant: None,
                protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: A2aUpdateMode::Stream,
            },
            bearer: None,
            extensions: vec![],
        })
    }
}

type Calls = Arc<Mutex<Vec<Value>>>;
const ASSIGNED: &str = "remote/context-会话";

#[path = "direct_a2a_chain/context.rs"]
mod context;

#[path = "direct_a2a_chain/output.rs"]
mod output_cases;

// Scripted in-memory A2A responses. The asking stream stays live until the reply
// arrives, just like an agent that waits for a user before sending its result.
struct DownstreamPeer(Calls);

#[async_trait]
impl HttpDeliveryPeer for DownstreamPeer {
    fn validate_target(&self, _: &HttpCallTarget) -> bcs_service_api::ServiceResult<()> { Ok(()) }
    async fn send_message(&self, _: &HttpCallTarget, _: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected unary send"))
    }
    async fn send_streaming_message(&self, _: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        let message = serde_json::to_value(&request.message).unwrap();
        self.0.lock().unwrap().push(message.clone());
        let context = message.get("contextId").and_then(Value::as_str).unwrap_or(ASSIGNED);
        let text = message["parts"][0]["text"].as_str().unwrap();
        if text == "message" {
            let reply = json!({"message":{
                "role":"ROLE_AGENT", "messageId":"reply", "contextId":context,
                "parts":[{"text":"answered"}],
            }});
            return Ok(Box::pin(stream::iter([Ok(serde_json::from_value(reply).unwrap())])));
        }
        let task_id = if text == "first" { "remote1" } else { "remote2" };
        let delta = |s: &str, append: bool, last: bool| {
            json!({"artifactUpdate":{"taskId":task_id,"contextId":context,
            "artifact":{"artifactId":"out", "parts":[{"text":s}]},"append":append,"lastChunk":last}})
        };
        let mut events = vec![
            json!({"task":{"id":task_id,"contextId":context,"status":{"state":"TASK_STATE_WORKING"}}}),
        ];
        match text {
            "first" => events.extend([delta("stale", false, false), delta("hello", false, false), delta("!", true, true)]),
            "second" => {
                events.push(json!({"statusUpdate":{"taskId":task_id,"contextId":context,"status":{
                "state":"TASK_STATE_INPUT_REQUIRED",
                "message":{"role":"ROLE_AGENT","messageId":"prompt","parts":[{"text":"Continue?"}]}}}}))
            }
            "yes" => events.push(delta("done", false, true)),
            _ => panic!("unexpected downstream send {text}"),
        }
        if text != "second" {
            events.push(json!({"statusUpdate":{"taskId":task_id,"contextId":context,"status":{"state":"TASK_STATE_COMPLETED"}}}));
        }
        let items: Vec<Result<a2a::StreamResponse, a2a::A2AError>> = events
            .into_iter()
            .map(|value| Ok(serde_json::from_value(value).unwrap()))
            .collect();
        if text == "second" {
            Ok(Box::pin(stream::iter(items).chain(stream::pending())))
        } else {
            Ok(Box::pin(stream::iter(items)))
        }
    }
    async fn get_task(&self, _: &HttpCallTarget, _: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected get_task"))
    }
    async fn cancel_task(&self, _: &HttpCallTarget, _: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected cancel_task"))
    }
    async fn subscribe_to_task(&self, _: &HttpCallTarget, _: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected subscribe_to_task"))
    }
}

#[tokio::test]
async fn direct_rounds_stream_and_resume_on_the_original_downstream_context() {
    direct_rounds(0).await;
}

#[tokio::test]
async fn direct_session_expires_as_one_unit_across_roles_and_rounds() {
    direct_rounds(120).await;
}

#[tokio::test]
async fn interrupted_first_admission_freezes_expiry_before_the_session_spec_exists() {
    let fixture = Fixture::with_shards(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)), 64, 128, 256, vec![ShardId(0)],
    ).await;
    let directory = Arc::new(Directory(AtomicBool::new(true)));
    let short = gateway_with_ttl(&fixture, directory.clone(), 59);
    let rejected = send(&short, "budget", None, None).await;
    assert!(rejected.get("error").is_some(), "{rejected}");
    assert!(fixture.model.key_deadlines().is_empty());
    let first = gateway_with_ttl(&fixture, directory.clone(), 60);
    fixture.model.lose_next_response();
    let interrupted = send(&first, "first", None, None).await;
    assert!(interrupted.get("error").is_some(), "{interrupted}");
    let deadlines = fixture.model.key_deadlines();
    assert_eq!(deadlines.len(), 1);
    assert!(deadlines.iter().all(|(key, at)| key.contains(":admission:") && *at == Some(61_000)));
    fixture.clock.0.store(2000, Ordering::SeqCst);
    fixture.model.advance(Duration::from_millis(2000));
    let restarted = gateway_with_ttl(&fixture, directory, 0);
    let retried = send(&restarted, "first", None, None).await;
    assert!(retried["result"]["task"]["id"].is_string(), "{retried}");
    for (key, deadline) in fixture.model.key_deadlines() {
        if !key.ends_with(":wake") {
            assert_eq!(deadline, Some(61_000), "{key}");
        }
    }
}

#[tokio::test(start_paused = true)]
async fn expired_work_is_removed_from_discovery_dispatch_and_held_indexes() {
    use bcs_service_api::port::repo::distributed::{
        common::PageRequest, dispatch::*, inbox::InboxConsumerPort,
    };
    use bcs_store_api::zset::{ZSetRange, ZSetStorePlugin};
    use std::{num::NonZeroU32, ops::Bound};
    let shard = ShardId(0);
    let fixture = Fixture::with_shards(Arc::new(RunnerRegistry::new(DirectA2aRunner)), 64, 128, 256, vec![shard]).await;
    let app = gateway_with_ttl(&fixture, Arc::new(Directory(AtomicBool::new(true))), 120);
    let response = send(&app, "start", None, None).await;
    let task = response["result"]["task"]["id"].as_str().unwrap();
    fixture.warm().await;
    wait_for(&app, &fixture, task, "TASK_STATE_WORKING").await;
    let did = Did(format!("{task}.agent.1"));
    let pool = PoolId("pool".into());
    let request = DispatchClaimRequest {
        did: did.clone(),
        me: Instance { node: "connector".into(), incarnation: "one".into() },
        request_id: RequestId("claim".into()),
        partition: None,
    };
    assert!(matches!(fixture.queue.claim(request).await.unwrap(), ClaimOutcome::Acquired(_)));
    let limit = NonZeroU32::new(128).unwrap();
    let range = ZSetRange { min: Bound::Unbounded, max: Bound::Unbounded, after: None, limit };
    let indexes = [
        fixture.layout.active(shard), fixture.layout.sched(shard),
        fixture.layout.partition_held(&pool, 0).unwrap(),
    ];
    for key in &indexes {
        assert!(!fixture.model.range(key, &range).await.unwrap().is_empty(), "{key}");
    }
    let page = || PageRequest { after: None, limit };
    tokio::time::advance(Duration::from_secs(1)).await;
    assert_eq!(fixture.dispatch.scan_due(shard, TimestampMillis(i64::MAX), page()).await.unwrap().items, [did]);
    fixture.clock.0.store(121_000, Ordering::SeqCst);
    fixture.model.advance(Duration::from_millis(121_000));
    tokio::time::advance(Duration::from_secs(1)).await;
    assert!(fixture.inbox.enumerate_pending(shard, page()).await.unwrap().items.is_empty());
    assert!(fixture.dispatch.scan_due(shard, TimestampMillis(121_000), page()).await.unwrap().items.is_empty());
    assert!(fixture.queue.held_in(&pool, 0, limit).await.unwrap().is_empty());
    for key in indexes {
        assert!(fixture.model.range(&key, &range).await.unwrap().is_empty(), "{key}");
    }
}

fn connector(f: &Fixture, calls: &Calls) -> ConnectorEngine {
    let client = A2aDistAgentClient::new(
        Arc::new(AgentRoute("http://127.0.0.1:9000/rpc".into())),
        Arc::new(DownstreamPeer(calls.clone())),
    );
    let mut config = ConnectorConfig::new(
        Instance { node: "connector".into(), incarnation: "1".into() },
        PoolId("pool".into()),
    );
    config.poll_interval = Duration::from_millis(30);
    config.receive_timeout = Duration::from_millis(30);
    config.control_address = "http://connector.example.test".into();
    ConnectorEngine::new(
        config,
        ConnectorPorts {
            now: {
                let clock = f.clock.clone();
                Arc::new(move || bcs_dist_store::inbox::Clock::now(clock.as_ref()))
            },
            queue: Arc::new(f.queue.clone()),
            inbox: f.inbox.clone(),
            agent: Arc::new(client),
            membership: f.coordination.clone(),
            partitions: f.partitions.clone(),
            peers: Arc::new(NoConnectorPeers),
            blobs: f.archive.clone(),
            rules: Arc::new(DistConnectorRules),
        },
    )
    .unwrap()
}

async fn direct_rounds(seconds: u32) {
    let f = Fixture::with_shards(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)),
        64,
        128,
        256,
        vec![ShardId(0)],
    )
    .await;
    let directory = Arc::new(Directory(AtomicBool::new(true)));
    let app = gateway_with_ttl(&f, directory.clone(), seconds);
    let first = bcs_observability::with_trace_id(
        Some("trace-first".into()), send(&app, "first", None, None),
    ).await;
    let tid = first["result"]["task"]["id"].as_str().expect("first task");
    let sid = first["result"]["task"]["contextId"].as_str().expect("first session");
    f.clock.0.store(1010, Ordering::SeqCst);
    directory.0.store(false, Ordering::SeqCst);
    assert!(send(&app, "denied", Some(sid), None).await.get("error").is_some());

    let calls = Calls::default();
    let connector = connector(&f, &calls);
    let running = connector.clone();
    let process = tokio::spawn(async move { running.run().await });
    f.warm().await;
    let task = wait_for(&app, &f, tid, "TASK_STATE_COMPLETED").await;
    assert_eq!(task["artifacts"][0]["parts"][0]["text"], "hello!");
    assert_eq!(task["contextId"], sid);
    assert_ne!(sid, ASSIGNED);
    output_cases::assert_chain_hops(&f, &Sid(sid.into()), &Tid(tid.into())).await;

    directory.0.store(true, Ordering::SeqCst);
    let next = send(&app, "second", Some(sid), None).await;
    let next_tid = next["result"]["task"]["id"].as_str().unwrap();
    let asking = wait_for(&app, &f, next_tid, "TASK_STATE_INPUT_REQUIRED").await;
    assert_eq!(asking["status"]["message"]["parts"][0]["text"], "Continue?");
    let reply = send(&app, "yes", Some(sid), Some(next_tid)).await;
    assert!(reply.get("error").is_none(), "{reply}");
    let task = wait_for(&app, &f, next_tid, "TASK_STATE_COMPLETED").await;
    assert_eq!(task["artifacts"][0]["parts"][0]["text"], "done");
    connector.drain(Duration::from_secs(3)).await.unwrap();
    process.await.unwrap().unwrap();
    let deadlines = f.model.key_deadlines();
    let expected = (seconds != 0).then_some(1000 + u64::from(seconds) * 1000);
    for kind in ["spec", "schedule", "inbox", "admission", "task", "ckpt", "disp", "ev", "task-terminal-append"] {
        assert!(deadlines.keys().any(|key| key.contains(&format!(":{kind}:"))), "{kind}");
    }
    for (key, deadline) in &deadlines {
        if key.ends_with(":owner") || key.ends_with(":wake") || key.ends_with(":dispatch-scan")
            || key.starts_with("bcn:v1:cmd:")
        {
            assert_eq!(*deadline, None, "{key}");
        } else {
            assert_eq!(*deadline, expected, "{key}");
        }
    }
    if let Some(deadline) = expected {
        let restarted = gateway_with_ttl(&f, directory.clone(), 0);
        f.clock.0.store(deadline as i64 - 1, Ordering::SeqCst);
        let retry = send(&restarted, "first", None, None).await;
        assert_eq!(retry["result"]["task"]["id"], tid, "{retry}");
        let rejected = send(&restarted, "too late", Some(sid), None).await;
        assert!(rejected.get("error").is_some(), "{rejected}");
        assert_eq!(f.model.key_deadlines(), deadlines);
        use bcs_service_api::port::repo::distributed::task_feed::*;
        f.model.advance(Duration::from_millis(deadline - 1));
        let session = Sid(sid.into());
        let events = f.model.range(&f.layout.ev(&session).unwrap(), std::ops::Bound::Unbounded,
            std::ops::Bound::Unbounded, std::num::NonZeroU32::new(2).unwrap(), false).await.unwrap();
        let second: OutputEvent = serde_json::from_slice(&events.entries[1].fields["event"]).unwrap();
        let request = RetentionRequest { sid: session, keep_from: second.id };
        assert_eq!(f.feed.trim(request).await.unwrap(), TrimOutcome::Trimmed);
        let deadlines = f.model.key_deadlines();
        for kind in ["task-retention", "output-trim"] {
            assert!(deadlines.keys().any(|key| key.contains(&format!(":{kind}:"))), "{kind}");
            assert!(deadlines.iter().filter(|(key, _)| key.contains(&format!(":{kind}:")))
                .all(|(_, at)| *at == expected), "{kind}");
        }
        f.model.advance(Duration::from_millis(1));
        f.clock.0.store(deadline as i64, Ordering::SeqCst);
        assert!(rpc(&app, "GetTask", json!({"id":tid})).await.get("error").is_some());
        assert!(send(&app, "expired", Some(sid), None).await.get("error").is_some());
        use bcs_store_api::{document::DocumentStorePlugin, stream::StreamStorePlugin};
        for (key, value) in deadlines {
            if value.is_none() { continue; }
            if key.contains(":inbox:") || key.contains(":ev:") {
                let page = f.model.range(&key, std::ops::Bound::Unbounded, std::ops::Bound::Unbounded,
                    std::num::NonZeroU32::MIN, false).await.unwrap();
                assert!(page.entries.is_empty(), "{key}");
            } else {
                assert!(f.model.read_document(&key).await.unwrap().is_none(), "{key}");
            }
        }
    }
    let calls = calls.lock().unwrap();
    assert_eq!(calls.len(), 3);
    assert!(calls[0].get("contextId").is_none(), "{}", calls[0]);
    for call in &calls[1..] {
        assert_eq!(call["contextId"], ASSIGNED);
    }
    assert_eq!(calls[2]["taskId"], "remote2");
    assert_eq!(calls[2]["messageId"], format!("{next_tid}.agent.1:in:1"));
}

// Hold the Connector at its reliable Inbox boundary so the test controls the
// exact ordering of the remote terminal event and the Worker's grace timer.
#[tokio::test(start_paused = true)]
async fn cancellation_releases_the_queue_on_confirmation_or_grace_without_changing_context() {
    use bcs_service_api::core::dist_connector::{DistConnectorCoreService, Report, ReportCursor};
    use bcs_service_api::port::repo::distributed::{
        dispatch::DispatchControlPort, inbox::InboxProducerPort, session::SessionStorePort,
    };

    #[derive(Clone, Copy, PartialEq)]
    enum Assignment { BeforeCancel, DuringGrace, AtDeadline, TooLate, AfterRelease }
    use Assignment::*;
    for (terminal_kind, grace_due, assignment) in [
        (None, true, AtDeadline),
        (None, true, TooLate),
        (Some(AgentEventKind::Error), false, DuringGrace),
        (None, true, DuringGrace),
        (Some(AgentEventKind::Error), false, BeforeCancel),
        (Some(AgentEventKind::Error), true, BeforeCancel),
        (Some(AgentEventKind::Final), true, BeforeCancel),
        (None, true, BeforeCancel),
        (None, true, AfterRelease),
        (Some(AgentEventKind::Final), false, AfterRelease),
    ] {
        let f = Fixture::with_shards(
            Arc::new(RunnerRegistry::new(DirectA2aRunner)),
            64,
            128,
            256,
            vec![ShardId(0)],
        )
        .await;
        let app = gateway_with_ttl(&f, Arc::new(Directory(AtomicBool::new(true))), 120);
        let submitted = send(&app, "old", None, None).await;
        let sid = Sid(submitted["result"]["task"]["contextId"].as_str().unwrap().to_owned());
        let old_tid = submitted["result"]["task"]["id"].as_str().unwrap();
        let old_did = Did(format!("{old_tid}.agent.1"));
        f.warm().await;
        wait_for(&app, &f, old_tid, "TASK_STATE_WORKING").await;
        let mut in_flight = Some(context::begin(&f, &old_did).await);
        if assignment == BeforeCancel {
            context::accepted(in_flight.take().unwrap(), ASSIGNED).await;
            context::bind(&f, &Tid(old_tid.into()), ASSIGNED, 1, 1).await;
        }
        let queued = send(&app, "next", Some(&sid.0), None).await;
        let next_tid = queued["result"]["task"]["id"].as_str().unwrap();
        let (cancel, _) = tokio::join!(
            rpc(&app, "CancelTask", json!({"id":old_tid})),
            wait_for(&app, &f, old_tid, "TASK_STATE_CANCELED"),
        );
        assert_eq!(cancel["result"]["status"]["state"], "TASK_STATE_CANCELED", "{cancel}");
        assert!(f.model.key_deadlines().iter().filter(|(key, _)| key.contains(":admission:"))
            .all(|(_, deadline)| *deadline == Some(121_000)));
        if let Some(held) = in_flight {
            context::accepted(held, ASSIGNED).await;
        }
        let old = f.dispatch.get(&old_did).await.unwrap().unwrap();
        assert!(old.view.spec.downstream_context.is_none());
        if assignment == DuringGrace {
            context::bind(&f, &Tid(old_tid.into()), ASSIGNED, 1, 1).await;
        }
        for _ in 0..12 {
            f.step().await.unwrap();
        }
        let cp = f.coordination.load(&sid).await.unwrap().unwrap().checkpoint;
        assert_eq!(cp.pending_cancel_did.as_ref(), Some(&old_did));
        let already_bound = matches!(assignment, BeforeCancel | DuringGrace).then_some(ASSIGNED);
        assert_eq!(cp.downstream_contexts.get(&old.view.spec.agent).map(String::as_str), already_bound);
        let expected = matches!(assignment, BeforeCancel | DuringGrace | AtDeadline).then_some(ASSIGNED);
        let next_did = Did(format!("{next_tid}.agent.1"));
        assert!(f.dispatch.get(&next_did).await.unwrap().is_none());
        let timeout = terminal_kind.is_none();
        if let Some(kind) = terminal_kind {
            let state = if kind == AgentEventKind::Final { "completed" } else { "canceled" };
            let Report::Key(terminal) = DistConnectorRules.report(
                &old.view,
                &mut ReportCursor { enqueued_at_ms: 3000, holder_epoch: HolderEpoch(1), last_seq: InputSeq(1) },
                kind,
                None,
                Payload::Inline(json!({"state":state})),
            ) else {
                panic!("expected reliable terminal event")
            };
            f.inbox.admit_connector(terminal).await.unwrap();
        }
        if grace_due {
            // The next Worker visit sees both the queued input and the due deadline.
            let deadline = cp
                .deadlines
                .iter()
                .find(|d| matches!(d.kind, DeadlineKind::CancelGrace { .. }))
                .unwrap();
            let now = deadline.at.0 + i64::from(assignment == TooLate);
            f.clock.0.store(now, Ordering::SeqCst);
            if matches!(assignment, AtDeadline | TooLate) {
                context::bind_at(&f, &old_did, ASSIGNED, 1, 1, now).await;
            }
        }
        let (_, logs) = bcs_test_support::capture_request_logs("cancel-grace",
            wait_for(&app, &f, next_tid, "TASK_STATE_WORKING")).await;
        let warnings = logs.iter().filter(|event| event["level"] == "WARN"
            && event["fields"]["did"] == old_did.0
            && event["fields"]["message"].as_str().is_some_and(|m| m.contains("Cancel grace expired")));
        assert_eq!(warnings.count(), usize::from(timeout));
        assert_eq!(f.processor.observations().await.unwrap().cancel_grace_expirations, u64::from(timeout));
        let next = f.dispatch.get(&next_did).await.unwrap().unwrap();
        assert_eq!(next.view.spec.downstream_context.as_deref(), expected);
        let cp = f.coordination.load(&sid).await.unwrap().unwrap().checkpoint;
        assert_eq!(cp.downstream_contexts.get(&old.view.spec.agent).map(String::as_str), expected);
        assert!(cp.pending_cancel_did.is_none());
        assert!(!cp.dispatch_seq.contains_key(&old_did));
        if assignment == AfterRelease {
            context::bind(&f, &Tid(old_tid.into()), ASSIGNED, 1, 1).await;
            for _ in 0..12 {
                f.step().await.unwrap();
            }
            let after = f.coordination.load(&sid).await.unwrap().unwrap().checkpoint;
            assert_ne!(after.consumed, cp.consumed);
            assert!(after.downstream_contexts.is_empty());
        }
    }
}

/// The test's only Connector has no peer to hand partitions to.
struct NoConnectorPeers;
#[async_trait]
impl bcs_service_api::port::dist_runtime::DistPeerPort for NoConnectorPeers {
    async fn handoff(
        &self,
        _: &bcs_service_api::port::repo::distributed::ownership::MemberRecord,
        _: bcs_service_api::port::repo::distributed::ownership::HandoffRequest,
    ) -> Result<
        bcs_service_api::port::repo::distributed::ownership::HandoffOutcome,
        bcs_service_api::types::dist_runtime::RuntimeError,
    > {
        Err(bcs_service_api::types::dist_runtime::RuntimeError { code: "peer_offline".into() })
    }
}

#[path = "direct_a2a_chain/stream_io_probe.rs"]
mod stream_io_probe;

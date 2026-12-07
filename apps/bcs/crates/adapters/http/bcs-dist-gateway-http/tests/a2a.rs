//! The A2A endpoint over every layer: adapter → application → core → store
//! providers on the in-memory store model, with a fake Worker.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

#[path = "../../../../services/bcs-dist-gateway-store/tests/common/mod.rs"]
mod common;

use a2a::{Message, Part, Role};
use async_trait::async_trait;
use axum::Router;
use axum::body::Body;
use axum::extract::Extension;
use axum::http::{Request, StatusCode};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use bcs_app_dist_gateway::{DistGateway, DistGatewayConfig};
use bcs_dist_gateway::DistGatewayCore;
use bcs_dist_gateway_http::{GatewayCaller, GatewayHttpConfig, cursor, router};
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::application::principal::{BotActor, CallerContext};
use bcs_service_api::port::dist_agent::*;
use bcs_store_api::stream::StreamStorePlugin;
use common::{Ports, eid, ports, question, snapshot, status_event};
use futures::StreamExt;
use serde_json::{Value, json};
use std::num::NonZeroU32;
use std::ops::Bound;
use std::sync::Arc;
use std::time::Duration;
use tower::ServiceExt;

struct Groups;
#[async_trait]
impl DistSessionDirectoryPort for Groups {
    async fn authorize(&self, _: &TaskScope, _: &SessionTarget) -> Result<(), DirectoryError> {
        Ok(())
    }

    async fn resolve(&self, _scope: &TaskScope, target: &SessionTarget) -> Result<FrozenSessionProposal, DirectoryError> {
        Ok(FrozenSessionProposal {
            target: target.clone(),
            mode_envelope: ModeConfigEnvelope {
                mode: CollaborationMode::StateMachine,
                mode_version: 1,
                payload: Payload::Inline(serde_json::json!({})),
                revision: "7".into(),
                digest: Digest("sha256:ab12".into()),
            },
            authorized_agents: vec![],
            limits: SessionLimits {
                max_queued_tasks: 16,
                task_timeout_millis: 1_800_000,
                max_inline_bytes: 65_536,
            },
        })
    }

}

fn caller() -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("t-ant".into()),
        caller: CallerContext::Bot(BotActor {
            bot_uuid: "pa-001".into(),
        }),
    }
}

fn app_over(gateway: Arc<dyn DistGatewayService>) -> Router {
    let mut config = GatewayHttpConfig::new("https://gw.example");
    config.blocking_send_wait = Duration::from_secs(5);
    config.cancel_wait = Duration::from_millis(100);
    router(gateway, config).layer(Extension(caller()))
}

fn app(p: &Ports) -> Router {
    let core = gateway_core(p);
    let mut config = DistGatewayConfig::new(64);
    config.snapshot_cover_retry = Duration::from_millis(10);
    config.snapshot_cover_limit = Duration::from_millis(300);
    let gateway = DistGateway::new(Arc::new(core), Arc::new(Groups), config).unwrap();
    app_over(Arc::new(gateway))
}

fn gateway_core(p: &Ports) -> DistGatewayCore {
    let admission = bcs_dist_worker::WorkerTaskAdmission::new(
        p.inbox.clone(), Arc::new(|| TimestampMillis(common::NOW)),
    );
    DistGatewayCore::new(
        Arc::new(admission), Arc::new(bcs_dist_worker::WorkerOutputReader::new(
            p.tasks.clone(), p.blobs.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        )), p.sessions.clone(),
    )
}

fn rpc(method: &str, params: Value) -> Request<Body> {
    rpc_with(method, params, &[])
}

fn rpc_with(method: &str, params: Value, headers: &[(&str, &str)]) -> Request<Body> {
    let body = json!({ "jsonrpc": "2.0", "id": "r1", "method": method, "params": params });
    let mut request = Request::post("/a2a/grp-research-01")
        .header("content-type", "application/json")
        .header("a2a-version", "1.0");
    for (name, value) in headers {
        request = request.header(*name, *value);
    }
    request.body(Body::from(body.to_string())).unwrap()
}

async fn json_of(app: &Router, request: Request<Body>) -> Value {
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let bytes = axum::body::to_bytes(response.into_body(), 1 << 20).await.unwrap();
    serde_json::from_slice(&bytes).unwrap()
}

fn error_code(response: &Value) -> i64 {
    response["error"]["code"].as_i64().unwrap_or_else(|| panic!("no error in {response}"))
}

fn user_message(id: &str, text: &str, context: Option<&str>, task: Option<&str>) -> Value {
    let mut message = Message::new(Role::User, vec![Part::text(text)]);
    message.message_id = id.into();
    message.context_id = context.map(str::to_owned);
    message.task_id = task.map(str::to_owned);
    serde_json::to_value(message).unwrap()
}

fn send(id: &str, text: &str, context: Option<&str>, task: Option<&str>, immediately: bool) -> Request<Body> {
    rpc(
        "SendMessage",
        json!({
            "message": user_message(id, text, context, task),
            "configuration": { "returnImmediately": immediately },
        }),
    )
}

/// One parsed SSE frame: its `id:` and the JSON of its `data:`.
#[derive(Debug)]
struct Frame {
    id: Option<String>,
    data: Value,
}

fn parse_frames(text: &str) -> Vec<Frame> {
    text.split("\n\n")
        .filter_map(|block| {
            let mut id = None;
            let mut data = None;
            for line in block.lines() {
                if let Some(value) = line.strip_prefix("id:") {
                    id = Some(value.trim().to_owned());
                } else if let Some(value) = line.strip_prefix("data:") {
                    data = serde_json::from_str(value.trim()).ok();
                }
            }
            data.map(|data| Frame { id, data })
        })
        .collect()
}

/// Reads SSE frames until `count` arrived or the stream ended.
async fn read_frames(response: axum::response::Response, count: usize) -> Vec<Frame> {
    assert_eq!(response.status(), StatusCode::OK);
    assert!(
        response.headers()["content-type"].to_str().unwrap().starts_with("text/event-stream"),
        "a stream answers with SSE"
    );
    let mut body = response.into_body().into_data_stream();
    let mut text = String::new();
    loop {
        let frames = parse_frames(&text);
        if frames.len() >= count {
            return frames;
        }
        match tokio::time::timeout(Duration::from_secs(5), body.next()).await {
            Ok(Some(Ok(chunk))) => text.push_str(std::str::from_utf8(&chunk).unwrap()),
            Ok(_) => return parse_frames(&text),
            Err(_) => panic!("timed out after frames: {:?}", parse_frames(&text)),
        }
    }
}

fn artifact_event(tid: &str, id: EventId, text: &str) -> OutputEvent {
    OutputEvent {
        id,
        tid: Tid(tid.into()),
        body: OutputBody::Artifact {
            source: CorrelationKey("n1".into()),
            artifact_id: ArtifactId("a-1".into()),
            class: OutputClass::Output,
            update: ArtifactUpdate::AppendText { delta: Payload::Inline(json!(text)) },
        },
    }
}

async fn publish(p: &Ports, tid: &str, status: TaskStatus, covered: Option<EventId>, questions: &[&str]) {
    let mut task = snapshot(tid, status, covered, common::NOW);
    task.sid = Sid(tid.rsplit_once('.').unwrap().0.to_owned());
    task.scope = TaskScope {
        tenant: TenantId("t-ant".into()),
        principal: PrincipalId("bot:pa-001".into()),
    };
    task.content.interactions = questions.iter().map(|id| question(id)).collect();
    p.worker.publish(&task).await;
}

async fn stream_len(p: &Ports, key: &str) -> usize {
    StreamStorePlugin::range(
        p.model.as_ref(),
        key,
        Bound::Unbounded,
        Bound::Unbounded,
        NonZeroU32::new(1000).unwrap(),
        false,
    )
    .await
    .unwrap()
    .entries
    .len()
}

/// Writes the superseded version 2 wire form for compatibility tests.
fn encode_v2(cursor: &TaskCursor) -> String {
    let body = serde_json::to_vec(&json!({
        "tid": &cursor.tid.0,
        "backend": &cursor.token.backend.0,
        "generation": &cursor.token.generation.0,
        "value": &cursor.token.value,
    }))
    .unwrap();
    format!("2.{}", URL_SAFE_NO_PAD.encode(body))
}

#[tokio::test]
async fn send_get_and_list_return_the_stored_task() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let task = &sent["result"]["task"];
    assert_eq!(task["status"]["state"], "TASK_STATE_SUBMITTED");
    let tid = task["id"].as_str().unwrap().to_owned();
    let sid = task["contextId"].as_str().unwrap().to_owned();
    assert!(tid.starts_with(&format!("{sid}.")));

    // The same message again is the same task; changed content is refused.
    let again = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    assert_eq!(again["result"]["task"]["id"], tid.as_str());
    // A retry that adds the context id it learned is still the same request.
    let with_context = json_of(&app, send("msg-1", "hello", Some(&sid), None, true)).await;
    assert_eq!(with_context["result"]["task"]["id"], tid.as_str());
    assert_eq!(error_code(&json_of(&app, send("msg-1", "bye", None, None, true)).await), -32602);

    let got = json_of(&app, rpc("GetTask", json!({ "id": tid }))).await;
    assert_eq!(got["result"]["id"], tid.as_str());
    assert_eq!(error_code(&json_of(&app, rpc("GetTask", json!({ "id": format!("{sid}.none") }))).await), -32001);

    json_of(&app, send("msg-2", "next", Some(&sid), None, true)).await;
    let listed = json_of(&app, rpc("ListTasks", json!({ "contextId": sid, "pageSize": 1 }))).await;
    assert_eq!(listed["result"]["tasks"].as_array().unwrap().len(), 1);
    let token = listed["result"]["nextPageToken"].as_str().unwrap().to_owned();
    assert!(!token.is_empty());
    let rest = json_of(&app, rpc("ListTasks", json!({ "contextId": sid, "pageSize": 1, "pageToken": token }))).await;
    assert_eq!(rest["result"]["tasks"].as_array().unwrap().len(), 1);
    assert_eq!(error_code(&json_of(&app, rpc("ListTasks", json!({}))).await), -32602);
}

#[tokio::test]
async fn neutral_worker_output_reaches_get_task_and_sse_with_matching_ids() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    let mut task = snapshot(&tid, TaskStatus::Working, Some(eid(1, 1)), common::NOW);
    task.sid = Sid(tid.rsplit_once('.').unwrap().0.to_owned());
    task.scope = TaskScope { tenant: TenantId("t-ant".into()), principal: PrincipalId("bot:pa-001".into()) };
    task.content.snapshot = Payload::Inline(json!({ "format_version": 1, "units": [
        { "source": "n1", "artifact_id": "a-1", "class": "output", "content_format": "json", "content": "Hello" },
        { "source": "n2", "artifact_id": "a-1", "class": "tool", "content_format": "json", "content": { "answer": 42 } }
    ] }));
    p.worker.publish(&task).await;
    let got = json_of(&app, rpc("GetTask", json!({ "id": tid }))).await;
    let artifacts = got["result"]["artifacts"].as_array().unwrap();
    assert_eq!(artifacts[0]["parts"], json!([{ "text": "Hello" }]));
    assert_eq!(artifacts[1]["parts"], json!([{ "data": { "answer": 42 } }]));
    assert_ne!(artifacts[0]["artifactId"], artifacts[1]["artifactId"]);
    assert!(got["result"].get("history").is_none());
    assert!(got["result"]["status"].get("message").is_none());

    p.worker.append(&artifact_event(&tid, eid(2, 1), " world")).await;
    let mut replace = artifact_event(&tid, eid(3, 1), "unused");
    if let OutputBody::Artifact { update, .. } = &mut replace.body {
        *update = ArtifactUpdate::Upsert { content: Payload::Inline(json!("Replacement")) };
    }
    p.worker.append(&replace).await;
    p.worker.append(&status_event(&tid, eid(4, 1), TaskStatus::InputRequired)).await;
    let frames = read_frames(app.clone().oneshot(rpc("SubscribeToTask", json!({ "id": tid }))).await.unwrap(), 10).await;
    assert_eq!(frames.len(), 4, "{frames:?}");
    assert_eq!(frames[0].data["result"]["task"]["artifacts"], got["result"]["artifacts"]);
    let append = &frames[1].data["result"]["artifactUpdate"];
    assert_eq!(append["artifact"]["artifactId"], artifacts[0]["artifactId"]);
    assert_eq!(append["artifact"]["parts"], json!([{ "text": " world" }]));
    assert_eq!(append["append"], true);
    let upsert = &frames[2].data["result"]["artifactUpdate"];
    assert_eq!(upsert["artifact"]["artifactId"], artifacts[0]["artifactId"]);
    assert_eq!(upsert["artifact"]["parts"], json!([{ "text": "Replacement" }]));
    assert_eq!(upsert["append"], false);
}

#[tokio::test]
async fn admission_always_writes_wake_while_the_listener_contract_is_stubbed() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let sid = sent["result"]["task"]["contextId"].as_str().unwrap().to_owned();
    json_of(&app, send("msg-2", "next", Some(&sid), None, true)).await;
    json_of(&app, send("msg-3", "more", Some(&sid), None, true)).await;
    let shard = sid.split_once('.').unwrap().0;
    let prefix = format!("bcn:v1:c01:main:{shard}");
    assert_eq!(stream_len(&p, &format!("{prefix}:inbox:{sid}")).await, 3);
    // D1: without a listener read, every admitted input also wakes the shard.
    assert_eq!(stream_len(&p, &format!("{prefix}:wake")).await, 3);
}

#[tokio::test]
async fn a_streaming_send_sends_the_task_first_then_events_with_cursor_ids() {
    let p = Arc::new(ports());
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    let worker = {
        let p = p.clone();
        let tid = tid.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(50)).await;
            p.worker.append(&status_event(&tid, eid(1, 1), TaskStatus::Working)).await;
            p.worker.append(&artifact_event(&tid, eid(2, 1), "Q3 revenue grew ")).await;
            p.worker.append(&status_event(&tid, eid(3, 1), TaskStatus::InputRequired)).await;
        })
    };
    // The same message as a stream: admission answers from the first attempt.
    let request = rpc("SendStreamingMessage", json!({ "message": user_message("msg-1", "hello", None, None) }));
    let frames = read_frames(app.clone().oneshot(request).await.unwrap(), 10).await;
    worker.await.unwrap();
    assert_eq!(frames.len(), 4, "task, status, artifact, input-required, then the stream ends: {frames:?}");
    assert_eq!(frames[0].data["result"]["task"]["id"], tid.as_str());
    assert_eq!(frames[0].data["id"], "r1");
    assert_eq!(frames[1].data["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_WORKING");
    assert_eq!(frames[2].data["result"]["artifactUpdate"]["artifact"]["artifactId"], "dist:output:2:n1:a-1");
    assert_eq!(frames[2].data["result"]["artifactUpdate"]["append"], true);
    assert_eq!(frames[3].data["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");

    // Every event id is an opaque cursor of this task at that event.
    let positions: Vec<String> = frames[1..]
        .iter()
        .map(|frame| {
            let id = frame.id.as_ref().expect("event frames carry an id");
            assert!(id.starts_with("3."));
            let decoded = cursor::decode(id).unwrap();
            assert_eq!(decoded.tid.0, tid);
            decoded.token.value
        })
        .collect();
    assert_eq!(positions, ["1-1", "2-1", "3-1"]);
}

#[tokio::test]
async fn last_event_id_resumes_without_a_snapshot_and_a_bad_one_gets_the_task_first() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    for n in 1..=2 {
        p.worker.append(&artifact_event(&tid, eid(n, 1), "x")).await;
    }
    p.worker.append(&status_event(&tid, eid(3, 1), TaskStatus::InputRequired)).await;
    publish(&p, &tid, TaskStatus::Working, Some(eid(1, 1)), &[]).await;

    let resume_at = cursor::encode(&TaskCursor {
        sid: Sid(tid.rsplit_once('.').unwrap().0.to_owned()),
        tid: Tid(tid.clone()),
        token: ReplayToken {
            backend: BackendId("tbase".into()),
            generation: LogGeneration("1".into()),
            value: "2-1".into(),
        },
    })
    .unwrap();
    let request = rpc_with("SubscribeToTask", json!({ "id": tid }), &[("last-event-id", &resume_at)]);
    let frames = read_frames(app.clone().oneshot(request).await.unwrap(), 10).await;
    assert_eq!(frames.len(), 1, "only what was missed: {frames:?}");
    assert_eq!(frames[0].data["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");

    // No usable id: the stored task first, then the events after its coverage.
    let retired_id = format!("1.{}", URL_SAFE_NO_PAD.encode(format!("{tid}:2-1")));
    for header in [None, Some("garbage"), Some(retired_id.as_str())] {
        let headers: Vec<(&str, &str)> = header.map(|h| ("last-event-id", h)).into_iter().collect();
        let request = rpc_with("SubscribeToTask", json!({ "id": tid }), &headers);
        let frames = read_frames(app.clone().oneshot(request).await.unwrap(), 10).await;
        assert_eq!(frames.len(), 3, "{frames:?}");
        assert_eq!(frames[0].data["result"]["task"]["status"]["state"], "TASK_STATE_WORKING");
        assert_eq!(cursor::decode(frames[0].id.as_ref().unwrap()).unwrap().token.value, "1-1");
        assert!(frames[1].data["result"]["artifactUpdate"].is_object());
    }
}

#[tokio::test]
async fn the_task_feed_cursor_round_trips_through_sse_and_resumes_after_the_last_event() {
    use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedStores};
    use bcs_store_api::stream::{AppendId, StreamId};
    use std::collections::BTreeMap;

    let p = ports();
    let layout = common::layout();
    let feed = Arc::new(StoreTaskFeed::new(
        TaskFeedStores {
            documents: p.model.clone(),
            streams: p.stream.clone(),
            index: p.model.clone(),
            blobs: p.blobs.clone(),
            results: p.results.clone(),
        },
        Arc::new(bcs_dist_projection::OutputProjectionService),
        layout.clone(),
        Default::default(),
    ).unwrap());
    let core = DistGatewayCore::new(
        Arc::new(bcs_dist_worker::WorkerTaskAdmission::new(
            p.inbox.clone(), Arc::new(|| TimestampMillis(common::NOW)),
        )),
        Arc::new(bcs_dist_worker::WorkerOutputReader::new(
            feed, p.blobs.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        )),
        p.sessions.clone(),
    );
    let gateway = DistGateway::new(
        Arc::new(core), Arc::new(Groups), DistGatewayConfig::new(64).with_session_id_prefix("test-a"),
    ).unwrap();
    let app = app_over(Arc::new(gateway));

    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap();
    let sid = Sid(sent["result"]["task"]["contextId"].as_str().unwrap().into());
    let stream = layout.ev(&sid).unwrap();
    let append = async |event: OutputEvent| {
        let id = StreamId { major: event.id.commit.0, minor: event.id.index.get().into() };
        let effect = EffectId { sid: sid.clone(), commit: event.id.commit, index: event.id.index };
        let fields = BTreeMap::from([
            ("event".into(), serde_json::to_vec(&event).unwrap()),
            ("effect".into(), serde_json::to_vec(&effect).unwrap()),
        ]);
        p.model.append(&stream, AppendId::Explicit(id), &fields).await.unwrap();
    };

    let response = app.clone().oneshot(rpc(
        "SendStreamingMessage", json!({ "message": user_message("msg-1", "hello", None, None) }),
    )).await.unwrap();
    append(artifact_event(tid, eid(1, 1), "first")).await;
    let frames = read_frames(response, 2).await;
    assert!(frames[0].data["result"]["task"].is_object());
    assert!(frames[0].id.as_deref().is_some_and(|id| id.starts_with("3.")), "snapshot has a cursor");
    assert!(frames[1].data["result"]["artifactUpdate"].is_object());
    let last = frames[1].id.as_deref().expect("artifact has a cursor");
    let decoded = cursor::decode(last).unwrap();
    assert_eq!(decoded.sid, sid);
    assert_eq!(decoded.tid.0, tid);
    assert_eq!(decoded.token.backend.0, "bcs-task-feed-v1");
    let token: Value = serde_json::from_str(&decoded.token.value).unwrap();
    assert_eq!(token["after"], serde_json::to_value(eid(1, 1)).unwrap());

    append(artifact_event(tid, eid(2, 1), "second")).await;
    append(status_event(tid, eid(3, 1), TaskStatus::InputRequired)).await;
    let request = rpc_with("SubscribeToTask", json!({ "id": tid }), &[("last-event-id", last)]);
    let frames = read_frames(app.clone().oneshot(request).await.unwrap(), 3).await;
    assert_eq!(frames.len(), 2);
    assert_eq!(frames[0].data["result"]["artifactUpdate"]["artifact"]["parts"], json!([{ "text": "second" }]));
    assert_eq!(frames[1].data["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");

    // A cursor minted by an older gateway (version 2) still resumes unchanged
    // after a rolling upgrade.
    let v2_last = encode_v2(&decoded);
    let request = rpc_with("SubscribeToTask", json!({ "id": tid }), &[("last-event-id", v2_last.as_str())]);
    let frames = read_frames(app.clone().oneshot(request).await.unwrap(), 2).await;
    assert_eq!(frames.len(), 2);
    assert_eq!(frames[0].data["result"]["artifactUpdate"]["artifact"]["parts"], json!([{ "text": "second" }]));
    assert_eq!(frames[1].data["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");

    let other = json_of(&app, send("msg-2", "another task", None, None, true)).await;
    let tid = &other["result"]["task"]["id"];
    let request = rpc_with("SubscribeToTask", json!({ "id": tid }), &[("last-event-id", last)]);
    let frames = read_frames(app.oneshot(request).await.unwrap(), 1).await;
    assert_eq!(&frames[0].data["result"]["task"]["id"], tid);
}

#[tokio::test]
async fn a_blocking_reply_returns_the_task_once_it_finished() {
    let p = Arc::new(ports());
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    p.worker.append(&status_event(&tid, eid(7, 1), TaskStatus::InputRequired)).await;
    publish(&p, &tid, TaskStatus::InputRequired, Some(eid(7, 1)), &["i-3"]).await;

    // A blocking send on a task that waits for input returns that state at once.
    let waiting = json_of(&app, rpc("GetTask", json!({ "id": tid }))).await;
    assert_eq!(waiting["result"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");

    let worker = {
        let p = p.clone();
        let tid = tid.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(80)).await;
            p.worker.append(&status_event(&tid, eid(8, 1), TaskStatus::Working)).await;
            p.worker.append(&status_event(&tid, eid(9, 1), TaskStatus::Completed)).await;
            publish(&p, &tid, TaskStatus::Completed, Some(eid(9, 1)), &[]).await;
        })
    };
    // The answer: a message with the task id, blocking by default.
    let reply = rpc("SendMessage", json!({ "message": user_message("msg-2", "B", None, Some(&tid)) }));
    let replied = json_of(&app, reply).await;
    worker.await.unwrap();
    assert_eq!(replied["result"]["task"]["status"]["state"], "TASK_STATE_COMPLETED");

    // Finished: no cancel, no subscription; GetTask still answers.
    assert_eq!(error_code(&json_of(&app, rpc("CancelTask", json!({ "id": tid }))).await), -32002);
    assert_eq!(error_code(&json_of(&app, rpc("SubscribeToTask", json!({ "id": tid }))).await), -32004);
    let got = json_of(&app, rpc("GetTask", json!({ "id": tid }))).await;
    assert_eq!(got["result"]["status"]["state"], "TASK_STATE_COMPLETED");
    // A retried streaming send that finds its task finished gets the task and a closed stream.
    let retry = rpc("SendStreamingMessage", json!({ "message": user_message("msg-1", "hello", None, None) }));
    let frames = read_frames(app.clone().oneshot(retry).await.unwrap(), 10).await;
    assert_eq!(frames.len(), 1);
    assert_eq!(frames[0].data["result"]["task"]["status"]["state"], "TASK_STATE_COMPLETED");
}

#[tokio::test]
async fn cancel_returns_the_final_task_or_the_current_one_at_its_timeout() {
    let p = Arc::new(ports());
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    // Nobody processes the cancel: after the bounded wait the current task is returned.
    let pending = json_of(&app, rpc("CancelTask", json!({ "id": tid }))).await;
    assert_eq!(pending["result"]["status"]["state"], "TASK_STATE_SUBMITTED");

    let worker = {
        let p = p.clone();
        let tid = tid.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(30)).await;
            p.worker.append(&status_event(&tid, eid(4, 1), TaskStatus::Canceled)).await;
            publish(&p, &tid, TaskStatus::Canceled, Some(eid(4, 1)), &[]).await;
        })
    };
    let canceled = json_of(&app, rpc("CancelTask", json!({ "id": tid }))).await;
    worker.await.unwrap();
    assert_eq!(canceled["result"]["status"]["state"], "TASK_STATE_CANCELED");
}

#[tokio::test]
async fn push_notifications_are_declared_and_answered_as_unsupported() {
    let p = ports();
    let app = app(&p);
    for method in [
        "CreateTaskPushNotificationConfig",
        "GetTaskPushNotificationConfig",
        "ListTaskPushNotificationConfigs",
        "DeleteTaskPushNotificationConfig",
    ] {
        assert_eq!(error_code(&json_of(&app, rpc(method, json!({}))).await), -32003, "{method}");
    }
    let with_webhook = rpc(
        "SendMessage",
        json!({
            "message": user_message("msg-1", "hello", None, None),
            "configuration": { "taskPushNotificationConfig": { "url": "https://client.example/hook" } },
        }),
    );
    assert_eq!(error_code(&json_of(&app, with_webhook).await), -32003);

    let card = app
        .clone()
        .oneshot(Request::get("/a2a/grp-research-01/.well-known/agent-card.json").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(card.status(), StatusCode::OK);
    let card: Value = serde_json::from_slice(&axum::body::to_bytes(card.into_body(), 1 << 20).await.unwrap()).unwrap();
    assert_eq!(card["capabilities"]["pushNotifications"], false);
    assert_eq!(card["capabilities"]["streaming"], true);
    assert_eq!(card["supportedInterfaces"][0]["url"], "https://gw.example/a2a/grp-research-01");
}

#[tokio::test]
async fn protocol_errors_are_reported_as_json_rpc_errors() {
    let p = ports();
    let app = app(&p);
    assert_eq!(error_code(&json_of(&app, rpc("tasks/get", json!({ "id": "x" }))).await), -32601);
    assert_eq!(error_code(&json_of(&app, rpc("GetTask", json!({ "nope": 1 }))).await), -32602);
    let old = rpc_with("GetTask", json!({ "id": "x" }), &[]);
    let (mut parts, body) = old.into_parts();
    parts.headers.insert("a2a-version", "0.3".parse().unwrap());
    assert_eq!(error_code(&json_of(&app, Request::from_parts(parts, body)).await), -32009);
    let broken = Request::post("/a2a/grp-research-01")
        .header("content-type", "application/json")
        .body(Body::from("{"))
        .unwrap();
    assert_eq!(error_code(&json_of(&app, broken).await), -32700);

    // Without a resolved caller the request is refused.
    let core = gateway_core(&p);
    let gateway = DistGateway::new(Arc::new(core), Arc::new(Groups), DistGatewayConfig::new(64)).unwrap();
    let bare = router(Arc::new(gateway), GatewayHttpConfig::new("https://gw.example"));
    let response = bare.oneshot(rpc("GetTask", json!({ "id": 7 }))).await.unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn methods_accept_only_their_named_a2a_arguments_and_keep_the_rpc_id() {
    let app = app_over(Arc::new(Failing(GatewayError::NotFound)));
    for (method, params) in [
        ("SendMessage", json!({ "id": "s0001.abc.def" })),
        ("SendStreamingMessage", json!({ "message": false })),
        ("GetTask", json!(["s0001.abc.def"])),
        ("SubscribeToTask", json!({ "id": 7 })),
        ("CancelTask", Value::Null),
        ("ListTasks", json!({ "pageSize": "five" })),
    ] {
        let response = json_of(&app, rpc(method, params)).await;
        assert_eq!(response["id"], "r1");
        assert_eq!(error_code(&response), -32602, "{method}");
    }
    let raw = |json| Request::post("/a2a/grp-research-01")
        .header("content-type", "application/json")
        .body(Body::from(json)).unwrap();
    let missing = json_of(&app, raw(r#"{"id":17,"jsonrpc":"2.0","method":"GetTask"}"#)).await;
    assert_eq!(missing["id"], 17);
    assert_eq!(error_code(&missing), -32602);

    // JSON field order does not affect dispatch. Valid params reach the service.
    let ordered = json_of(&app, raw(r#"{"params":{"id":"s0001.abc.def"},"method":"GetTask","id":17,"jsonrpc":"2.0"}"#)).await;
    assert_eq!(ordered["id"], 17);
    assert_eq!(error_code(&ordered), -32001);
}

/// A Gateway whose every use case fails with one error.
struct Failing(GatewayError);
#[async_trait]
impl DistGatewayService for Failing {
    async fn submit(&self, _: &GatewayCaller, _: SubmitInput) -> Result<AdmissionReceipt, GatewayError> {
        Err(self.0.clone())
    }
    async fn get_task(&self, _: &GatewayCaller, _: &SessionTarget, _: &Tid) -> Result<TaskView, GatewayError> {
        Err(self.0.clone())
    }
    async fn subscribe(&self, _: &GatewayCaller, _: SubscribeTask) -> Result<TaskSubscription, GatewayError> {
        Err(self.0.clone())
    }
    async fn wait_task(&self, _: &GatewayCaller, _: WaitTask) -> Result<TaskView, GatewayError> {
        Err(self.0.clone())
    }
    async fn cancel(&self, _: &GatewayCaller, _: CancelTask) -> Result<AdmissionReceipt, GatewayError> {
        Err(self.0.clone())
    }
    async fn list_tasks(&self, _: &GatewayCaller, _: ListTasks) -> Result<TaskPage, GatewayError> {
        Err(self.0.clone())
    }
}

#[tokio::test]
async fn every_gateway_error_maps_to_its_code() {
    let unavailable = GatewayError::Unavailable { code: "store_not_applied".into() };
    let unknown = GatewayError::OutcomeUnknown { request_id: RequestId("msg-1".into()) };
    let cases = [
        (GatewayError::NotFound, -32001, false),
        (GatewayError::NotCancelable, -32002, false),
        (GatewayError::AccessDenied, -32600, false),
        (GatewayError::Conflict, -32602, false),
        (GatewayError::Invalid { code: "interaction_not_open".into() }, -32602, false),
        (GatewayError::Quarantined, -32603, false),
        (unavailable, -32603, true),
        (unknown, -32603, true),
    ];
    for (error, code, retryable) in cases {
        let app = app_over(Arc::new(Failing(error.clone())));
        for request in [rpc("GetTask", json!({ "id": "s0001.a.b" })), send("msg-1", "hi", None, None, true)] {
            let response = json_of(&app, request).await;
            assert_eq!(error_code(&response), code, "{error:?}");
            let details = response["error"]["data"].as_array().cloned().unwrap_or_default();
            assert_eq!(details.iter().any(|d| d["retryable"] == true), retryable, "{error:?}: {response}");
        }
    }
    let quarantined = json_of(&app_over(Arc::new(Failing(GatewayError::Quarantined))), rpc("GetTask", json!({ "id": "x" }))).await;
    assert_eq!(quarantined["error"]["message"], "session unavailable");
}

#[test]
fn a_cursor_round_trips_and_other_formats_are_rejected() {
    let at = TaskCursor {
        sid: Sid("s0042.7f3a9c".into()),
        tid: Tid("s0042.7f3a9c.b21e".into()),
        token: ReplayToken {
            backend: BackendId("tbase".into()),
            generation: LogGeneration("1".into()),
            value: "12-1".into(),
        },
    };
    let id = cursor::encode(&at).unwrap();
    assert!(id.starts_with("3."));
    assert_eq!(cursor::decode(&id), Some(at.clone()));
    let v2 = encode_v2(&at);
    assert_eq!(cursor::decode(&v2), Some(at.clone()));
    assert!(id.len() < v2.len(), "v3 {} v2 {}", id.len(), v2.len());

    for bad in [
        "",
        "12-1",
        "1.czAwNDIuN2YzYTljLmIyMWU6MTItMQ",
        "2.czAwNDIuN2YzYTljLmIyMWU6MTItMQ",
        "2.!!!",
    ] {
        assert_eq!(cursor::decode(bad), None, "{bad}");
    }
    let mut other = at.clone();
    other.token.backend = BackendId("other".into());
    other.token.value = "opaque\nUTF-8: 你好".into();
    let mut rebuilt = at.clone();
    rebuilt.token.generation = LogGeneration("2".into());
    let mut opaque = at;
    opaque.token.value = "opaque offset".into();
    for cursor in [other, rebuilt, opaque] {
        let wire = cursor::encode(&cursor).unwrap();
        assert!(wire.starts_with("3."));
        assert_eq!(cursor::decode(&wire), Some(cursor));
    }
}

#[test]
fn version_two_requires_well_formed_fields_and_a_bounded_task_binding() {
    let encode_wire = |json: &str| format!("2.{}", URL_SAFE_NO_PAD.encode(json));
    let valid = r#"{"tid":"s0001.test-a_a.b","backend":"provider","generation":"gen-1","value":"p"}"#;
    let wire = encode_wire(valid);
    let original = cursor::decode(&wire).unwrap();
    assert_eq!(original.sid.0, "s0001.test-a_a");
    let reencoded = cursor::encode(&original).unwrap();
    assert!(reencoded.starts_with("3."));
    assert!(reencoded.len() < wire.len());
    assert_eq!(cursor::decode(&reencoded), Some(original.clone()));
    for invalid in [
        valid.replace("s0001.test-a_a.b", "s0001..b"),
        valid.replace("s0001.test-a_a.b", "s0001.test-a_a.b.c"),
        valid.replace("provider", ""),
        valid.replace("gen-1", ""),
        valid.replace(r#""value":"p""#, r#""value":1"#),
        valid.replace(r#""value":"p""#, r#""value":"p","value":"another""#),
        valid.replace(r#""value":"p""#, r#""value":"p","extra":false"#),
        valid.replace(r#","value":"p""#, ""),
        valid.replace(r#""p""#, &format!(r#""{}""#, "z".repeat(1024))),
    ] {
        assert!(cursor::decode(&encode_wire(&invalid)).is_none(), "{invalid}");
    }

    let mut wrong_session = original.clone();
    wrong_session.sid = Sid("s0001.other".into());
    assert!(cursor::encode(&wrong_session).is_none());
    let mut oversized = original;
    oversized.token.value = "z".repeat(1024);
    assert!(cursor::encode(&oversized).is_none());
}

#[test]
fn version_three_is_strictly_shorter_than_version_two() {
    let generation = "0123456789abcdef".repeat(4);
    let typical_tid = "s0042.7f3a9c.b21e".to_owned();
    let long_tid = format!("s0042.{}.{}", "a".repeat(96), "b".repeat(64));
    for (label, tid) in [("typical", typical_tid), ("long-task-id", long_tid)] {
        let sid = Sid(tid.rsplit_once('.').unwrap().0.to_owned());
        let value = format!(r#"{{"tid":"{tid}","after":{{"commit":12,"index":1}}}}"#);
        let cursor = TaskCursor {
            sid,
            tid: Tid(tid),
            token: ReplayToken {
                backend: BackendId("bcs-task-feed-v1".into()),
                generation: LogGeneration(generation.clone()),
                value,
            },
        };
        let v2 = encode_v2(&cursor);
        let v3 = cursor::encode(&cursor).expect("version 3 encodes");
        assert!(v3.starts_with("3."));
        assert_eq!(cursor::decode(&v3), Some(cursor.clone()));
        assert_eq!(cursor::decode(&v2), Some(cursor));
        assert!(v3.len() < v2.len(), "{label}: v2={} v3={}", v2.len(), v3.len());
        println!("{label}: v2={} bytes, v3={} bytes, saved={}", v2.len(), v3.len(), v2.len() - v3.len());
    }
}

#[test]
fn version_three_rejects_malformed_frames_and_invalid_encodes() {
    let at = TaskCursor {
        sid: Sid("s0042.7f3a9c".into()),
        tid: Tid("s0042.7f3a9c.b21e".into()),
        token: ReplayToken {
            backend: BackendId("tbase".into()),
            generation: LogGeneration("0123456789abcdef".repeat(4)),
            value: "2-1".into(),
        },
    };
    let wire = cursor::encode(&at).unwrap();
    let body = URL_SAFE_NO_PAD.decode(wire.strip_prefix("3.").unwrap()).unwrap();
    let with_body = |body: &[u8]| format!("3.{}", URL_SAFE_NO_PAD.encode(body));

    let mut unknown_flags = body.clone();
    unknown_flags[0] = 0x80;
    assert_eq!(cursor::decode(&with_body(&unknown_flags)), None);

    let mut trailing = body.clone();
    trailing.push(0);
    assert_eq!(cursor::decode(&with_body(&trailing)), None);
    assert_eq!(cursor::decode(&with_body(&body[..body.len() - 1])), None);

    let invalid_utf8 = [0, 1, 0xff];
    assert_eq!(cursor::decode(&with_body(&invalid_utf8)), None);

    let mut runaway_length = vec![0];
    runaway_length.extend(std::iter::repeat(0x80).take(12));
    assert_eq!(cursor::decode(&with_body(&runaway_length)), None);

    assert_eq!(cursor::decode(&format!("3.{}", "A".repeat(2048))), None);
    assert_eq!(cursor::decode("4.abc"), None);

    let mut no_backend = at.clone();
    no_backend.token.backend = BackendId(String::new());
    assert_eq!(cursor::encode(&no_backend), None);
    let mut no_generation = at.clone();
    no_generation.token.generation = LogGeneration(" ".into());
    assert_eq!(cursor::encode(&no_generation), None);
    let mut bad_tid = at.clone();
    bad_tid.tid = Tid("no-dot".into());
    assert_eq!(cursor::encode(&bad_tid), None);
    let mut oversized_body = at;
    oversized_body.token.backend = BackendId("b".repeat(500));
    oversized_body.token.value = "v".repeat(400);
    assert_eq!(cursor::encode(&oversized_body), None);
}

#[tokio::test]
async fn a_v3_cursor_from_one_gateway_resumes_on_another_without_replay_or_gap() {
    let p = Arc::new(ports());
    let first = app(&p);
    let sent = json_of(&first, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    p.worker.append(&artifact_event(&tid, eid(1, 1), "one")).await;
    p.worker.append(&artifact_event(&tid, eid(2, 1), "two")).await;
    publish(&p, &tid, TaskStatus::Working, Some(eid(2, 1)), &[]).await;

    let request = rpc("SubscribeToTask", json!({ "id": tid }));
    let frames = read_frames(first.clone().oneshot(request).await.unwrap(), 1).await;
    let cursor_at_two = frames[0].id.as_deref().expect("snapshot carries a cursor").to_owned();
    assert!(cursor_at_two.starts_with("3."), "{cursor_at_two}");

    p.worker.append(&artifact_event(&tid, eid(3, 1), "three")).await;
    p.worker.append(&artifact_event(&tid, eid(4, 1), "four")).await;

    let second = app(&p);
    let request = rpc_with("SubscribeToTask", json!({ "id": tid }), &[("last-event-id", cursor_at_two.as_str())]);
    let frames = read_frames(second.oneshot(request).await.unwrap(), 2).await;
    assert_eq!(frames.len(), 2, "{frames:?}");
    assert_eq!(frames[0].data["result"]["artifactUpdate"]["artifact"]["parts"], json!([{ "text": "three" }]));
    assert_eq!(frames[1].data["result"]["artifactUpdate"]["artifact"]["parts"], json!([{ "text": "four" }]));
}

#[tokio::test]
async fn a_stream_on_a_task_that_already_waits_for_input_is_the_task_and_ends() {
    let p = Arc::new(ports());
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    p.worker.append(&status_event(&tid, eid(7, 1), TaskStatus::InputRequired)).await;
    publish(&p, &tid, TaskStatus::InputRequired, Some(eid(7, 1)), &["i-3"]).await;

    // Subscribing, or retrying the send as a stream: one Task frame, then the end.
    let subscribe = rpc("SubscribeToTask", json!({ "id": tid }));
    let retry = rpc("SendStreamingMessage", json!({ "message": user_message("msg-1", "hello", None, None) }));
    for request in [subscribe, retry] {
        let frames = read_frames(app.clone().oneshot(request).await.unwrap(), 10).await;
        assert_eq!(frames.len(), 1, "{frames:?}");
        assert_eq!(frames[0].data["result"]["task"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");
    }

    // The reply as a stream stays open past the question it answers.
    let worker = {
        let p = p.clone();
        let tid = tid.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(80)).await;
            p.worker.append(&status_event(&tid, eid(8, 1), TaskStatus::Working)).await;
            p.worker.append(&status_event(&tid, eid(9, 1), TaskStatus::Completed)).await;
        })
    };
    let reply = rpc("SendStreamingMessage", json!({ "message": user_message("msg-2", "B", None, Some(&tid)) }));
    let frames = read_frames(app.clone().oneshot(reply).await.unwrap(), 10).await;
    worker.await.unwrap();
    assert_eq!(frames.len(), 3, "{frames:?}");
    assert_eq!(frames[0].data["result"]["task"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");
    assert_eq!(frames[2].data["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_COMPLETED");
}

#[tokio::test]
async fn a_malformed_page_token_is_an_invalid_params_error() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let sid = sent["result"]["task"]["contextId"].as_str().unwrap().to_owned();
    let listed = json_of(&app, rpc("ListTasks", json!({ "contextId": sid, "pageToken": "garbage" }))).await;
    assert_eq!(error_code(&listed), -32602);
}

#[tokio::test]
async fn another_groups_url_does_not_reach_the_session() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    let sid = sent["result"]["task"]["contextId"].as_str().unwrap().to_owned();
    let via_other = |method: &str, params: Value| {
        let body = json!({ "jsonrpc": "2.0", "id": "r1", "method": method, "params": params });
        Request::post("/a2a/grp-legal-01")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap()
    };
    let new_task = json!({
        "message": user_message("msg-2", "next", Some(&sid), None),
        "configuration": { "returnImmediately": true },
    });
    for (method, params) in [
        ("GetTask", json!({ "id": tid })),
        ("CancelTask", json!({ "id": tid })),
        ("SubscribeToTask", json!({ "id": tid })),
        ("ListTasks", json!({ "contextId": sid })),
        ("SendMessage", new_task.clone()),
        ("SendStreamingMessage", new_task.clone()),
    ] {
        assert_eq!(error_code(&json_of(&app, via_other(method, params)).await), -32001, "{method}");
    }
    // Through its own group's URL the task is there, untouched.
    let got = json_of(&app, rpc("GetTask", json!({ "id": tid }))).await;
    assert_eq!(got["result"]["status"]["state"], "TASK_STATE_SUBMITTED");
    let listed = json_of(&app, rpc("ListTasks", json!({ "contextId": sid }))).await;
    assert_eq!(listed["result"]["tasks"].as_array().unwrap().len(), 1);
}

#[tokio::test]
async fn a_question_that_arrives_in_a_resent_snapshot_ends_the_stream() {
    let p = ports();
    let app = app(&p);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap().to_owned();
    p.worker.append(&status_event(&tid, eid(5, 1), TaskStatus::Working)).await;
    publish(&p, &tid, TaskStatus::Working, Some(eid(5, 1)), &[]).await;

    let response = app.clone().oneshot(rpc("SubscribeToTask", json!({ "id": tid }))).await.unwrap();
    let mut body = response.into_body().into_data_stream();
    let mut text = String::new();
    // The first frame: the task as stored, still working.
    while parse_frames(&text).is_empty() {
        let chunk = tokio::time::timeout(Duration::from_secs(5), body.next()).await.unwrap().unwrap().unwrap();
        text.push_str(std::str::from_utf8(&chunk).unwrap());
    }
    assert_eq!(parse_frames(&text)[0].data["result"]["task"]["status"]["state"], "TASK_STATE_WORKING");

    // Before the stream follows, the Worker asks a question and publishes a
    // snapshot that already covers it: the old position is a gap.
    p.worker.append(&status_event(&tid, eid(6, 1), TaskStatus::InputRequired)).await;
    publish(&p, &tid, TaskStatus::InputRequired, Some(eid(6, 1)), &["i-1"]).await;

    // The stream re-sends the task with the question and ends; it must not
    // stay open on keep-alives.
    loop {
        match tokio::time::timeout(Duration::from_secs(5), body.next()).await {
            Ok(Some(Ok(chunk))) => text.push_str(std::str::from_utf8(&chunk).unwrap()),
            Ok(_) => break,
            Err(_) => panic!("the stream stayed open: {:?}", parse_frames(&text)),
        }
    }
    let frames = parse_frames(&text);
    assert_eq!(frames.len(), 2, "{frames:?}");
    assert_eq!(frames[1].data["result"]["task"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");
}

#[tokio::test]
async fn direct_agent_and_group_with_the_same_name_have_separate_routes_and_sessions() {
    let p = ports();
    let app = app(&p);
    let direct_url = "/a2a/agents/grp-research-01";
    let card = Request::get(format!("{direct_url}/.well-known/agent-card.json")).body(Body::empty()).unwrap();
    assert_eq!(json_of(&app, card).await["supportedInterfaces"][0]["url"],
        format!("https://gw.example{direct_url}"));
    let group = json_of(&app, send("first", "hello", None, None, true)).await;
    let mut direct = send("first", "hello", None, None, true);
    *direct.uri_mut() = direct_url.parse().unwrap();
    let direct = json_of(&app, direct).await;
    let direct_task = &direct["result"]["task"];
    assert!(direct_task["id"].is_string(), "{direct}");
    assert_ne!(direct_task["contextId"], group["result"]["task"]["contextId"]);
    let read_via_group = rpc("GetTask", json!({ "id": direct_task["id"] }));
    assert_eq!(error_code(&json_of(&app, read_via_group).await), -32001);
}

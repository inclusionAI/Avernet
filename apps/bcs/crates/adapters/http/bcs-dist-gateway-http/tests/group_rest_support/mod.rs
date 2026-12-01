//! The scripted harness of the strict group REST adapter tests: a fake of the
//! two application services whose every answer the test scripts, the request
//! builders, and the SSE frame reader — everything the table-driven test
//! files share. Production code is only ever reached through the public
//! `group_router`.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test support")]

#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

use a2a::{Message, Part, Role};
use async_trait::async_trait;
use axum::Router;
use axum::body::Body;
use axum::extract::Extension;
use axum::http::{Request, StatusCode};
pub use bcs_dist_gateway_http::{GatewayCaller, GatewayHttpConfig, GROUPS_PREFIX, cursor, group_router};
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::application::principal::{BotActor, CallerContext};
use bcs_service_api::port::repo::distributed::group_listing::{GroupIndexPage, GroupIndexRow};
use futures::StreamExt;
use serde_json::{Value, json};
use std::num::NonZeroU32;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tower::ServiceExt;

pub const G: &str = "grp-rest-01";
pub const TID: &str = "s0001.g00112233445566ff.t-1";
pub const OTHER_TID: &str = "s0002.g00ffeedccbba9987.t-2";

pub fn caller() -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("t-ant".into()),
        caller: CallerContext::Bot(BotActor {
            bot_uuid: "pa-001".into(),
        }),
    }
}

pub fn message(id: &str, text: &str) -> Value {
    let mut m = Message::new(Role::User, vec![Part::text(text)]);
    m.message_id = id.into();
    serde_json::to_value(m).unwrap()
}

pub fn send_body(id: &str, text: &str, configuration: Value) -> Value {
    json!({ "message": message(id, text), "configuration": configuration })
}

pub fn post(uri: &str, body: Value) -> Request<Body> {
    Request::post(format!("{GROUPS_PREFIX}{uri}"))
        .header("content-type", "application/json")
        .body(Body::from(body.to_string()))
        .unwrap()
}

pub fn post_raw(uri: &str, bytes: Vec<u8>, content_type: Option<&str>) -> Request<Body> {
    let mut request = Request::post(format!("{GROUPS_PREFIX}{uri}"));
    if let Some(content_type) = content_type {
        request = request.header("content-type", content_type);
    }
    request.body(Body::from(bytes)).unwrap()
}

pub fn get(uri: &str) -> Request<Body> {
    Request::get(format!("{GROUPS_PREFIX}{uri}")).body(Body::empty()).unwrap()
}

/// One parsed SSE frame: its `id:` and the JSON of its `data:`.
#[derive(Debug)]
pub struct Frame {
    pub id: Option<String>,
    pub data: Value,
}

pub fn parse_frames(text: &str) -> Vec<Frame> {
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

/// Reads the whole SSE response to its end.
pub async fn sse_of(app: &Router, request: Request<Body>) -> Vec<Frame> {
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), StatusCode::OK, "a stream answers 200");
    assert!(
        response.headers()["content-type"].to_str().unwrap().starts_with("text/event-stream"),
        "a stream answers with SSE"
    );
    let mut body = response.into_body().into_data_stream();
    let mut text = String::new();
    loop {
        match tokio::time::timeout(Duration::from_secs(5), body.next()).await {
            Ok(Some(Ok(chunk))) => text.push_str(std::str::from_utf8(&chunk).unwrap()),
            Ok(_) => return parse_frames(&text),
            Err(_) => panic!("the stream stayed open: {:?}", parse_frames(&text)),
        }
    }
}

pub async fn answer_of(app: &Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = axum::body::to_bytes(response.into_body(), 1 << 24).await.unwrap();
    let body = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, body)
}

// ---- the scripted application service ----

pub type Script = Vec<Result<TaskStreamItem, GatewayError>>;

pub struct Fake {
    pub send: Result<AdmissionReceipt, GatewayError>,
    pub task: Result<TaskView, GatewayError>,
    pub wait: Result<(TaskView, bool), GatewayError>,
    pub cancel: Result<AdmissionReceipt, GatewayError>,
    pub subscribe: Result<Script, GatewayError>,
    pub list: Result<GroupIndexPage, GatewayError>,
    pub card: Result<GroupCard, GatewayError>,
    pub calls: Mutex<Vec<&'static str>>,
    pub last_input: Mutex<Option<SubmitInput>>,
    pub last_wait: Mutex<Option<WaitTask>>,
    pub last_cancel: Mutex<Option<CancelTask>>,
    pub last_mode: Mutex<Option<SubscribeMode>>,
    pub last_list: Mutex<Option<GroupTaskList>>,
}

pub fn task_view(sid: &str, tid: &str, status: TaskStatus, history: usize) -> TaskView {
    let mut m = Message::new(Role::Agent, vec![Part::text("the current answer")]);
    m.message_id = "a-1".into();
    let history: Vec<Value> = (0..history)
        .map(|n| {
            let mut h = Message::new(Role::User, vec![Part::text(format!("turn {n}"))]);
            h.message_id = format!("h-{n}");
            serde_json::to_value(h).unwrap()
        })
        .collect();
    TaskView {
        scope: TaskScope {
            tenant: TenantId("t-ant".into()),
            principal: PrincipalId("bot:pa-001".into()),
        },
        sid: Sid(sid.into()),
        tid: Tid(tid.into()),
        content: TaskContent {
            status,
            interactions: vec![],
            snapshot: Payload::Inline(json!({
                "artifacts": [{ "artifactId": "a-1", "name": "answer",
                                "parts": [{ "text": "the final answer" }] }],
                "history": history,
            })),
            result_ref: None,
        },
        covered_through: None,
    }
}

pub fn a_cursor(sid: &str, tid: &str, value: &str, backend: &str, generation: &str) -> TaskCursor {
    TaskCursor {
        sid: Sid(sid.into()),
        tid: Tid(tid.into()),
        token: ReplayToken {
            backend: BackendId(backend.into()),
            generation: LogGeneration(generation.into()),
            value: value.into(),
        },
    }
}

pub fn light_row(tid: &str, sid: &str, status: TaskStatus, at: i64) -> GroupIndexRow {
    GroupIndexRow {
        tid: Tid(tid.into()),
        sid: Sid(sid.into()),
        status,
        status_updated_at: TimestampMillis(at),
        view: None,
    }
}

pub fn a_page(rows: Vec<GroupIndexRow>, total: u64, next: Option<&str>) -> GroupIndexPage {
    GroupIndexPage {
        rows,
        total,
        cut: "cut-9f".into(),
        next: next.map(|token| PageToken(token.into())),
    }
}

pub fn happy() -> Fake {
    let receipt = AdmissionReceipt {
        sid: Sid("s0001.g00112233445566ff".into()),
        tid: Tid(TID.into()),
        input_id: InputId("in-1".into()),
        business_digest: Digest("sha256:one".into()),
    };
    let view = task_view(TID.rsplit_once('.').unwrap().0, TID, TaskStatus::Completed, 2);
    Fake {
        send: Ok(receipt.clone()),
        task: Ok(task_view(OTHER_TID.rsplit_once('.').unwrap().0, OTHER_TID, TaskStatus::Working, 1)),
        wait: Ok((view.clone(), false)),
        cancel: Ok(receipt),
        subscribe: Ok(vec![Ok(TaskStreamItem::Snapshot {
            view: view,
            cursor: Some(a_cursor("s0001.g00112233445566ff", TID, "12-1", "tbase", "1")),
        })]),
        list: Ok(a_page(vec![light_row(TID, "s0001.g00112233445566ff", TaskStatus::Completed, 20)], 1, None)),
        card: Ok(GroupCard {
            group: GroupId(G.into()),
            streaming: true,
            push_notifications: false,
            extensions: vec!["https://ext.example/x".into()],
            input_modes: vec!["text/plain".into()],
            output_modes: vec!["text/plain".into()],
        }),
        calls: Mutex::new(Vec::new()),
        last_input: Mutex::new(None),
        last_wait: Mutex::new(None),
        last_cancel: Mutex::new(None),
        last_mode: Mutex::new(None),
        last_list: Mutex::new(None),
    }
}

pub fn failing(error: GatewayError) -> Fake {
    Fake {
        send: Err(error.clone()),
        task: Err(error.clone()),
        wait: Err(error.clone()),
        cancel: Err(error.clone()),
        subscribe: Err(error.clone()),
        list: Err(error.clone()),
        card: Err(error),
        ..happy()
    }
}

#[async_trait]
impl GroupGatewayService for Fake {
    async fn group_send(&self, _: &GatewayCaller, input: SubmitInput, wait: Duration) -> Result<GroupSendReceipt, GatewayError> {
        self.calls.lock().unwrap().push("send");
        *self.last_input.lock().unwrap() = Some(input);
        self.send.clone().map(|receipt| GroupSendReceipt { receipt, wait })
    }
    async fn get_task(&self, _: &GatewayCaller, _: &GroupId, _: &Tid) -> Result<TaskView, GatewayError> {
        self.calls.lock().unwrap().push("get");
        self.task.clone()
    }
    async fn subscribe(&self, _: &GatewayCaller, request: SubscribeTask) -> Result<TaskSubscription, GatewayError> {
        self.calls.lock().unwrap().push("subscribe");
        *self.last_mode.lock().unwrap() = Some(request.mode);
        self.subscribe.clone().map(|items| futures::stream::iter(items).boxed())
    }
    async fn cancel(&self, _: &GatewayCaller, request: CancelTask) -> Result<AdmissionReceipt, GatewayError> {
        self.calls.lock().unwrap().push("cancel");
        *self.last_cancel.lock().unwrap() = Some(request);
        self.cancel.clone()
    }
    async fn group_wait_task(&self, _: &GatewayCaller, request: WaitTask) -> Result<(TaskView, bool), GatewayError> {
        self.calls.lock().unwrap().push("wait");
        *self.last_wait.lock().unwrap() = Some(request);
        self.wait.clone()
    }
    async fn group_list_tasks(&self, _: &GatewayCaller, request: GroupTaskList) -> Result<GroupIndexPage, GatewayError> {
        self.calls.lock().unwrap().push("list");
        *self.last_list.lock().unwrap() = Some(request);
        self.list.clone()
    }
}

#[async_trait]
impl GroupDiscoveryService for Fake {
    async fn card(&self, _: &GatewayCaller, _: &GroupId) -> Result<GroupCard, GatewayError> {
        self.calls.lock().unwrap().push("card");
        self.card.clone()
    }
}

pub fn app(fake: &Arc<Fake>) -> Router {
    config_app(fake, 20)
}

pub fn config_app(fake: &Arc<Fake>, default_page_size: u32) -> Router {
    let mut config = GatewayHttpConfig::new("https://gw.example");
    config.default_page_size = default_page_size;
    config.blocking_send_wait = Duration::from_secs(60);
    config.cancel_wait = Duration::from_millis(50);
    group_router(fake.clone(), fake.clone(), config).layer(Extension(caller()))
}

pub fn status_event(tid: &str, at: u64, index: u32, status: TaskStatus) -> TaskStreamItem {
    TaskStreamItem::Events {
        events: vec![FormattedOutputEvent {
            id: EventId { commit: CommitSeq(at), index: NonZeroU32::new(index).unwrap() },
            tid: Tid(tid.into()),
            body: FormattedOutputBody::Status { status, interactions: vec![] },
        }],
        cursor: a_cursor("s0001.g00112233445566ff", tid, "12-1", "tbase", "1"),
    }
}

pub fn artifact_event(tid: &str, at: u64, index: u32, content: Value) -> FormattedOutputEvent {
    FormattedOutputEvent {
        id: EventId { commit: CommitSeq(at), index: NonZeroU32::new(index).unwrap() },
        tid: Tid(tid.into()),
        body: FormattedOutputBody::Artifact { content },
    }
}

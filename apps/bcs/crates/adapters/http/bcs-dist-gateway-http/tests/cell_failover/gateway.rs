#![allow(clippy::unwrap_used, reason = "test assertions")]

use async_trait::async_trait;
use axum::{
    Extension, Router,
    body::{Body, Bytes, to_bytes},
    extract::{OriginalUri, Request},
    http::{HeaderMap, HeaderName, HeaderValue, StatusCode, header},
    routing::post,
};
use bcs_cell_runtime::{
    CellDispatch, CellDispatcher, CellDispatcherConfig, CellGrant, CellHint, CellService, Hop,
    RoutingPolicy, RoutingSnapshot, RoutingState, RoutingUpdate,
};
use bcs_dist_gateway_http::{
    CellForwarder, CellGatewayConfig, ForwardA2a, ForwardedA2a, ForwardingConfig, GatewayCaller,
    GatewayHttpConfig, HomeCellResolver, TrustedHomeCell, cell_router,
};
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::application::principal::{BotActor, CallerContext};
use futures::StreamExt;
use serde_json::json;
use std::{
    collections::BTreeMap,
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{
    net::TcpListener,
    sync::{Notify, watch},
    time::Instant,
};
use tower::ServiceExt;
use url::Url;

const KEY: &str = "test-forward-secret";
const FROM: &str = "x-test-forwarded-from";
const FORWARDED_TOKEN_HEADER: HeaderName = HeaderName::from_static("x-test-forwarded-token");
const ORIGIN: &str = "x-test-origin";
const TASK_A: &str = "s0042.cell-a_7f3a9c1234567890.a1b2c3d4e5f60708";

fn forwarding() -> ForwardingConfig {
    ForwardingConfig::new(
        HeaderName::from_static(FROM),
        FORWARDED_TOKEN_HEADER,
        KEY,
    )
    .unwrap()
}

#[derive(Debug)]
struct Home;

impl HomeCellResolver for Home {
    fn take_trusted_origin(
        &self,
        headers: &mut HeaderMap,
        trusted_peer: bool,
    ) -> Option<TrustedHomeCell> {
        // The peer credential is consumed before the resolver runs.
        assert!(!headers.contains_key(FROM));
        assert!(!headers.contains_key(FORWARDED_TOKEN_HEADER));
        let origin = headers.remove(ORIGIN)?;
        let authenticated = headers.remove("x-test-ingress-auth");
        if !trusted_peer && !authenticated.is_some_and(|auth| auth == "trusted") {
            return None;
        }
        Some(TrustedHomeCell {
            cell: origin.to_str().ok()?.to_owned(),
            relay: Some((HeaderName::from_static(ORIGIN), origin)),
        })
    }
}

/// A Cell service that answers every call with an `Unavailable` error whose
/// code names the Cell and grant revision it was built for, or that hangs in
/// `get_task` once `entered` is set.
struct Probe {
    label: String,
    entered: Option<Arc<Notify>>,
}

impl Probe {
    fn fail<T>(&self) -> Result<T, GatewayError> {
        Err(GatewayError::Unavailable { code: self.label.clone() })
    }
}

#[async_trait]
impl DistGatewayService for Probe {
    async fn submit(&self, _: &GatewayCaller, _: SubmitInput) -> Result<AdmissionReceipt, GatewayError> {
        self.fail()
    }
    async fn get_task(&self, _: &GatewayCaller, _: &SessionTarget, _: &Tid) -> Result<TaskView, GatewayError> {
        if let Some(entered) = &self.entered {
            entered.notify_one();
            std::future::pending::<()>().await;
        }
        self.fail()
    }
    async fn subscribe(&self, _: &GatewayCaller, _: SubscribeTask) -> Result<TaskSubscription, GatewayError> {
        self.fail()
    }
    async fn wait_task(&self, _: &GatewayCaller, _: WaitTask) -> Result<TaskView, GatewayError> {
        self.fail()
    }
    async fn cancel(&self, _: &GatewayCaller, _: CancelTask) -> Result<AdmissionReceipt, GatewayError> {
        self.fail()
    }
}

fn probe(cell: &str, grant: &CellGrant) -> CellService {
    Arc::new(Probe { label: format!("{cell}:{}", grant.revision), entered: None })
}

fn caller() -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("t-test".into()),
        caller: CallerContext::Bot(BotActor { bot_uuid: "pa-001".into() }),
    }
}

fn dispatcher<F, Fut>(
    zone: &str,
    remotes: BTreeMap<String, Url>,
    routes: watch::Receiver<RoutingSnapshot>,
    build: F,
) -> Arc<CellDispatcher>
where
    F: Fn(String, CellGrant) -> Fut + Send + Sync + 'static,
    Fut: Future<Output = anyhow::Result<CellService>> + Send + 'static,
{
    CellDispatcher::spawn(CellDispatcherConfig::new(zone, zone, remotes), routes, build).unwrap()
}

fn gateway_over(dispatcher: Arc<CellDispatcher>, http: GatewayHttpConfig) -> Router {
    let forwarder = CellForwarder::new(forwarding(), &dispatcher).unwrap();
    let config = CellGatewayConfig { http, home_resolver: Some(Arc::new(Home)) };
    cell_router(config, dispatcher, forwarder).layer(Extension(caller()))
}

fn gateway(dispatcher: Arc<CellDispatcher>) -> Router {
    gateway_over(dispatcher, GatewayHttpConfig::new("http://localhost"))
}

fn loaded(policy: &RoutingPolicy, state: &RoutingState) -> RoutingSnapshot {
    RoutingSnapshot::loaded(
        policy.clone(),
        state.clone(),
        Instant::now(),
        Duration::from_secs(30),
    )
}

fn transfer(
    policy: &RoutingPolicy,
    state: &RoutingState,
    from: &str,
    to: &str,
    phase: &str,
    confirm: Option<&str>,
) -> RoutingState {
    let mut update = json!({
        "expected_revision":state.revision,
        "overrides":{
            "cell-a":{"from":from,"to":to,"phase":phase,"draining_secs":0}
        }
    });
    if let Some(confirm) = confirm {
        update["confirmations"] = json!({"cell-a":confirm});
    }
    let update: RoutingUpdate = serde_json::from_value(update).unwrap();
    policy.apply(state, &update, 0, "test").unwrap()
}

fn request() -> axum::http::request::Builder {
    Request::builder()
        .method("POST")
        .uri("/a2a/agents/fixture")
        .header(header::CONTENT_TYPE, "application/json")
}

fn body(method: &str, params: serde_json::Value) -> serde_json::Value {
    json!({"jsonrpc":"2.0","id":1,"method":method,"params":params})
}

fn new_task() -> serde_json::Value {
    body(
        "SendMessage",
        json!({"message":{"messageId":"new","role":"ROLE_USER","parts":[{"text":"hello"}]}}),
    )
}

fn get_task() -> serde_json::Value {
    body("GetTask", json!({"id":TASK_A}))
}

/// The probe label of the Cell service that answered.
async fn served_by(response: axum::response::Response) -> String {
    assert_eq!(response.status(), StatusCode::OK);
    let bytes = to_bytes(response.into_body(), 64 * 1024).await.unwrap();
    let value: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
    let details = value["error"]["data"].as_array().cloned().unwrap_or_default();
    details
        .iter()
        .find_map(|detail| detail["code"].as_str().map(str::to_owned))
        .unwrap_or_else(|| panic!("no probe label in {value}"))
}

fn refuse_builds(_: String, _: CellGrant) -> std::future::Ready<anyhow::Result<CellService>> {
    panic!("this Gateway must not build a Cell service")
}

#[tokio::test]
async fn list_tasks_checks_auth_and_version_without_dispatch_or_forwarding() {
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let (_route, read) = watch::channel(loaded(&policy, &RoutingState::initial()));
    let dispatcher = dispatcher("cell-a", BTreeMap::from([
        ("cell-b".into(), Url::parse("http://127.0.0.1:9").unwrap()),
    ]), read, |cell, grant| async move { Ok(probe(&cell, &grant)) });
    let forwarder = CellForwarder::new(forwarding(), &dispatcher).unwrap();
    let app = cell_router(CellGatewayConfig::new(GatewayHttpConfig::new("http://localhost")), dispatcher, forwarder);
    let list = body("ListTasks", json!({"contextId": "s0042.cell-b_7f3a9c1234567890"}));
    let response = app.clone().oneshot(request().body(Body::from(list.to_string())).unwrap()).await.unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    let app = app.layer(Extension(caller()));
    for (version, code) in [("0.3", -32009), ("1.0", -32004)] {
        let req = request().header("a2a-version", version).body(Body::from(list.to_string())).unwrap();
        let response = app.clone().oneshot(req).await.unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        let bytes = to_bytes(response.into_body(), 8192).await.unwrap();
        let reply: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(reply["id"], 1);
        assert_eq!(reply["error"]["code"], code);
    }
}

#[tokio::test]
async fn unconfigured_context_mode_is_refused_before_parsing_a_cell_hint() {
    let policy = RoutingPolicy::new(["cell-a"]).unwrap();
    let (_route, read) = watch::channel(loaded(&policy, &RoutingState::initial()));
    let app = gateway_over(
        dispatcher("cell-a", BTreeMap::new(), read, refuse_builds),
        GatewayHttpConfig::new("http://localhost"),
    );
    let mut message = new_task();
    message["params"]["message"]["contextId"] = json!("opaque");
    message["params"]["metadata"] = json!({"contextMode": "caller_provided"});
    let response = app.oneshot(request().body(Body::from(message.to_string())).unwrap()).await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let bytes = to_bytes(response.into_body(), 8192).await.unwrap();
    let reply: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(reply["id"], 1);
    assert_eq!(reply["error"]["code"], -32602);
}

#[tokio::test]
async fn accepts_the_configured_body_limit_and_rejects_one_byte_more() {
    let policy = RoutingPolicy::new(["cell-a"]).unwrap();
    let (_route, read) = watch::channel(loaded(&policy, &RoutingState::initial()));
    let mut http = GatewayHttpConfig::new("http://localhost");
    http.max_message_bytes *= 2;
    let limit = http.max_message_bytes;
    let gateway = gateway_over(
        dispatcher("cell-a", BTreeMap::new(), read, |cell, grant| async move { Ok(probe(&cell, &grant)) }),
        http,
    );
    let mut message = new_task().to_string();
    message.extend(std::iter::repeat_n(' ', limit - message.len()));
    let response = gateway.clone().oneshot(request().body(Body::from(message.clone())).unwrap()).await.unwrap();
    assert_eq!(served_by(response).await, "cell-a:0");
    message.push(' ');
    let response = gateway.oneshot(request().body(Body::from(message)).unwrap()).await.unwrap();
    assert_eq!(response.status(), StatusCode::PAYLOAD_TOO_LARGE);
}

#[tokio::test]
async fn applies_default_and_trusted_home_routing_across_one_hop() {
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let initial = RoutingState::initial();
    let taken = transfer(
        &policy,
        &initial,
        "cell-a",
        "cell-b",
        "active",
        Some("source_isolated"),
    );
    let (_route, read) = watch::channel(loaded(&policy, &taken));

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let target = gateway(dispatcher(
        "cell-b",
        BTreeMap::from([("cell-a".into(), Url::parse("http://127.0.0.1:9").unwrap())]),
        read.clone(),
        |cell, grant| async move { Ok(probe(&cell, &grant)) },
    ));
    let server = tokio::spawn(async move { axum::serve(listener, target).await.unwrap() });

    let source = gateway(dispatcher(
        "cell-a",
        BTreeMap::from([(
            "cell-b".into(),
            Url::parse(&format!("http://{addr}")).unwrap(),
        )]),
        read,
        refuse_builds,
    ));
    let new_task = new_task();
    for (authenticated, expected) in [(false, "cell-b:0"), (true, "cell-a:1")] {
        let mut builder = request().header(ORIGIN, "cell-a");
        if authenticated {
            builder = builder.header("x-test-ingress-auth", "trusted");
        }
        let response = source
            .clone()
            .oneshot(builder.body(Body::from(new_task.to_string())).unwrap())
            .await
            .unwrap();
        assert_eq!(served_by(response).await, expected);
    }
    let response = source
        .clone()
        .oneshot(
            request()
                .header(FROM, "cell-b")
                .header(FORWARDED_TOKEN_HEADER, KEY)
                .body(Body::from(new_task.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    server.abort();
}

#[tokio::test]
async fn route_checks_cell_encoded_ids_and_rebuilds_after_skipped_takeover_and_return() {
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let initial = RoutingState::initial();
    let taken = transfer(
        &policy,
        &initial,
        "cell-a",
        "cell-b",
        "active",
        Some("source_isolated"),
    );
    let returned = transfer(
        &policy,
        &taken,
        "cell-b",
        "cell-a",
        "active",
        Some("source_isolated"),
    );
    let (route, read) = watch::channel(loaded(&policy, &initial));
    let gateway = gateway(dispatcher("cell-a", BTreeMap::new(), read, |cell, grant| async move {
        Ok(probe(&cell, &grant))
    }));
    let legacy = body(
        "GetTask",
        json!({"id":"s0042.7f3a9c1234567890.a1b2c3d4e5f60708"}),
    );
    let response = gateway
        .clone()
        .oneshot(request().body(Body::from(legacy.to_string())).unwrap())
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);

    let first = gateway
        .clone()
        .oneshot(request().body(Body::from(get_task().to_string())).unwrap())
        .await
        .unwrap();
    assert_eq!(served_by(first).await, "cell-a:0");

    route.send_replace(loaded(&policy, &returned));
    let second = gateway
        .oneshot(request().body(Body::from(get_task().to_string())).unwrap())
        .await
        .unwrap();
    assert_eq!(served_by(second).await, "cell-a:2");
}

#[tokio::test]
async fn forwards_stream_before_upstream_finishes_and_preserves_resume_header() {
    use futures::stream;
    use tokio::sync::oneshot;

    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let taken = transfer(
        &policy,
        &RoutingState::initial(),
        "cell-a",
        "cell-b",
        "active",
        Some("source_isolated"),
    );
    let (_route, read) = watch::channel(loaded(&policy, &taken));
    let body = body(
        "SubscribeToTask",
        json!({"id":"s0000.cell-a_0123456789abcdef.0123456789abcdef"}),
    );
    let wire = body.to_string();

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let (resume, remaining) = oneshot::channel();
    let remaining = Arc::new(tokio::sync::Mutex::new(Some(remaining)));
    let target = Router::new().route(
        "/a2a/agents/fixture",
        post({
            let wire = wire.clone();
            move |OriginalUri(uri): OriginalUri, headers: HeaderMap, bytes: Bytes| {
                let remaining = remaining.clone();
                let wire = wire.clone();
                async move {
                    assert_eq!(uri.query(), Some("q=passed"));
                    assert_eq!(headers[FROM], "cell-a");
                    assert_eq!(headers["last-event-id"], "cursor2");
                    assert_eq!(headers["authorization"], "Bearer caller");
                    assert!(!headers.contains_key("proxy-authorization"));
                    assert_eq!(bytes, wire);
                    let remaining = remaining.lock().await.take().unwrap();
                    let first = stream::once(async {
                        Ok::<_, std::io::Error>(Bytes::from_static(b"data: first\n\n"))
                    });
                    let second = stream::once(async {
                        remaining.await.unwrap();
                        Ok::<_, std::io::Error>(Bytes::from_static(b"data: final\n\n"))
                    });
                    (
                        StatusCode::ACCEPTED,
                        [("content-type", "text/event-stream")],
                        Body::from_stream(first.chain(second)),
                    )
                }
            }
        }),
    );
    let server = tokio::spawn(async move { axum::serve(listener, target).await.unwrap() });
    let source = gateway(dispatcher(
        "cell-a",
        BTreeMap::from([(
            "cell-b".into(),
            Url::parse(&format!("http://{addr}")).unwrap(),
        )]),
        read,
        refuse_builds,
    ));
    let request = Request::builder()
        .method("POST")
        .uri("/a2a/agents/fixture?q=passed")
        .header("last-event-id", "cursor2")
        .header("authorization", "Bearer caller")
        .header("proxy-authorization", "skip")
        .body(Body::from(wire))
        .unwrap();
    let response = tokio::time::timeout(Duration::from_secs(2), source.oneshot(request))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(response.status(), StatusCode::ACCEPTED);
    assert_eq!(response.headers()["content-type"], "text/event-stream");
    let mut data = response.into_body().into_data_stream();
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), data.next())
            .await
            .unwrap()
            .unwrap()
            .unwrap(),
        "data: first\n\n"
    );
    resume.send(()).unwrap();
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), data.next())
            .await
            .unwrap()
            .unwrap()
            .unwrap(),
        "data: final\n\n"
    );
    assert!(data.next().await.is_none());
    server.abort();
}

#[tokio::test]
async fn drain_target_does_not_open_a_bundle_until_active() {
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let initial = RoutingState::initial();
    let draining = transfer(&policy, &initial, "cell-a", "cell-b", "draining", None);
    let active = transfer(
        &policy,
        &draining,
        "cell-a",
        "cell-b",
        "active",
        Some("planned"),
    );
    let (route, read) = watch::channel(loaded(&policy, &draining));
    let builds = Arc::new(AtomicUsize::new(0));
    let gateway = gateway(dispatcher("cell-b", BTreeMap::new(), read, {
        let builds = builds.clone();
        move |cell, grant| {
            builds.fetch_add(1, Ordering::AcqRel);
            async move { Ok(probe(&cell, &grant)) }
        }
    }));
    let mut request =
        Box::pin(gateway.oneshot(request().body(Body::from(get_task().to_string())).unwrap()));
    assert!(
        tokio::time::timeout(Duration::from_millis(30), request.as_mut())
            .await
            .is_err()
    );
    assert_eq!(builds.load(Ordering::Acquire), 0);
    route.send_replace(loaded(&policy, &active));
    assert_eq!(served_by(request.await.unwrap()).await, "cell-a:2");
    assert_eq!(builds.load(Ordering::Acquire), 1);
}

#[tokio::test]
async fn revokes_an_admitted_rpc_when_its_draining_grant_ends() {
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let initial = RoutingState::initial();
    let draining = transfer(&policy, &initial, "cell-a", "cell-b", "draining", None);
    let active = transfer(
        &policy,
        &draining,
        "cell-a",
        "cell-b",
        "active",
        Some("planned"),
    );
    let (route, read) = watch::channel(loaded(&policy, &initial));
    let entered = Arc::new(Notify::new());
    use bcs_cell_runtime::{CellActivity, CellObserver};
    let (tx, mut events) = tokio::sync::mpsc::unbounded_channel();
    let observer = CellObserver::new(move |_, event| { let _ = tx.send(event); });
    let gateway = gateway(CellDispatcher::spawn_observed(
        CellDispatcherConfig::new("cell-a", "cell-a", BTreeMap::new()), read, Some(observer), {
        let entered = entered.clone();
        move |cell, _| {
            let service: CellService =
                Arc::new(Probe { label: cell, entered: Some(entered.clone()) });
            async move { Ok(service) }
        }
    }).unwrap());
    let request = request().body(Body::from(get_task().to_string())).unwrap();
    let mut response = tokio::spawn(gateway.oneshot(request));
    tokio::time::timeout(Duration::from_secs(2), entered.notified())
        .await
        .unwrap();

    let CellActivity::Waiting(id) = events.try_recv().unwrap() else { panic!("missing wait") };
    assert_eq!(events.try_recv().unwrap(), CellActivity::WaitEnded { id, timeout: false });
    assert_eq!(events.try_recv().unwrap(), CellActivity::Writing(id));
    route.send_replace(loaded(&policy, &draining));
    let marker = tokio::time::timeout(Duration::from_secs(2), events.recv()).await.unwrap();
    assert_eq!(marker, Some(CellActivity::Draining { revision: Some(draining.revision) }));
    assert!(
        tokio::time::timeout(Duration::from_millis(30), &mut response)
            .await
            .is_err(),
        "the existing RPC may finish during its own drain"
    );
    route.send_replace(loaded(&policy, &active));
    let response = tokio::time::timeout(Duration::from_secs(2), response)
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(events.try_recv().unwrap(), CellActivity::Released(id));
    let revoked = tokio::time::timeout(Duration::from_secs(2), events.recv()).await.unwrap();
    assert_eq!(revoked, Some(CellActivity::Revoked { revision: Some(draining.revision) }));
}

#[tokio::test]
async fn cell_gateway_does_not_serve_agent_cards_before_or_after_readiness() {
    let policy = RoutingPolicy::new(["cell-a"]).unwrap();
    let (route, read) = watch::channel(RoutingSnapshot::cold(policy.clone()));
    let gateway = gateway(dispatcher("cell-a", BTreeMap::new(), read, refuse_builds));
    let card = || {
        Request::builder()
            .uri("/a2a/agents/fixture/.well-known/agent-card.json")
            .body(Body::empty())
            .unwrap()
    };
    let ready = || Request::builder().uri("/readyz").body(Body::empty()).unwrap();

    let response = gateway.clone().oneshot(ready()).await.unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(gateway.clone().oneshot(card()).await.unwrap().status(), StatusCode::NOT_FOUND);

    route.send_replace(loaded(&policy, &RoutingState::initial()));
    let response = gateway.clone().oneshot(ready()).await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(gateway.oneshot(card()).await.unwrap().status(), StatusCode::NOT_FOUND);
}

#[tokio::test]
async fn http_and_other_adapters_share_one_cell_service() {
    let policy = RoutingPolicy::new(["cell-a"]).unwrap();
    let (_route, read) = watch::channel(loaded(&policy, &RoutingState::initial()));
    let builds = Arc::new(AtomicUsize::new(0));
    let dispatcher = dispatcher("cell-a", BTreeMap::new(), read, {
        let builds = builds.clone();
        move |cell, grant| {
            builds.fetch_add(1, Ordering::AcqRel);
            async move { Ok(probe(&cell, &grant)) }
        }
    });
    let http = gateway(dispatcher.clone());
    let response = http
        .oneshot(request().body(Body::from(get_task().to_string())).unwrap())
        .await
        .unwrap();
    assert_eq!(served_by(response).await, "cell-a:0");

    // A non-HTTP adapter resolves the same Cell through the same dispatcher.
    let hint = CellHint::from_ids(None, Some(TASK_A)).unwrap();
    let Ok(CellDispatch::Local(first)) = dispatcher.resolve(&hint, Hop::Client).await else {
        panic!("cell-a is local");
    };
    let Ok(CellDispatch::Local(second)) = dispatcher.resolve(&hint, Hop::Client).await else {
        panic!("cell-a is local");
    };
    assert!(Arc::ptr_eq(first.service(), second.service()));
    assert_eq!(builds.load(Ordering::Acquire), 1);
}

/// A raw peer that records what it was sent and answers with `reply`.
async fn peer(
    reply: fn() -> axum::response::Response,
) -> (Url, tokio::sync::mpsc::UnboundedReceiver<(String, HeaderMap, Bytes)>, tokio::task::JoinHandle<()>) {
    use axum::response::IntoResponse;
    let (seen, requests) = tokio::sync::mpsc::unbounded_channel();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let app = Router::new().fallback(move |OriginalUri(uri): OriginalUri, headers: HeaderMap, bytes: Bytes| {
        let seen = seen.clone();
        async move {
            seen.send((uri.to_string(), headers, bytes)).unwrap();
            reply().into_response()
        }
    });
    let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (Url::parse(&format!("http://{addr}")).unwrap(), requests, server)
}

/// A source Gateway in zone `cell-a` whose Cell `cell-a` moved to `cell-b`.
async fn moved_source(origin: Url) -> (CellForwarder, bcs_cell_runtime::RemoteCell, watch::Sender<RoutingSnapshot>) {
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let taken = transfer(
        &policy,
        &RoutingState::initial(),
        "cell-a",
        "cell-b",
        "active",
        Some("source_isolated"),
    );
    let (route, read) = watch::channel(loaded(&policy, &taken));
    let dispatcher = dispatcher("cell-a", BTreeMap::from([("cell-b".into(), origin)]), read, refuse_builds);
    let forwarder = CellForwarder::new(forwarding(), &dispatcher).unwrap();
    let hint = CellHint::from_ids(None, Some(TASK_A)).unwrap();
    let Ok(CellDispatch::Remote(remote)) = dispatcher.resolve(&hint, Hop::Client).await else {
        panic!("cell-a moved to cell-b");
    };
    assert_eq!((remote.cell.as_str(), remote.zone.as_str()), ("cell-a", "cell-b"));
    (forwarder, remote, route)
}

fn call(streaming: bool) -> ForwardA2a {
    let mut headers = HeaderMap::new();
    headers.insert(header::AUTHORIZATION, HeaderValue::from_static("Bearer caller"));
    ForwardA2a {
        agent: "fixture".into(),
        body: Bytes::from(get_task().to_string()),
        streaming,
        headers,
        relay: Some((HeaderName::from_static(ORIGIN), HeaderValue::from_static("cell-a"))),
    }
}

#[tokio::test]
async fn forward_a2a_sends_a_unary_call_to_the_owning_zone() {
    use axum::response::IntoResponse;
    let (origin, mut requests, server) =
        peer(|| (StatusCode::OK, [("content-type", "application/json")], r#"{"ok":1}"#).into_response()).await;
    let (forwarder, remote, _route) = moved_source(origin).await;
    let ForwardedA2a::Json { status, headers, body } = forwarder.forward_a2a(&remote, call(false)).await.unwrap() else {
        panic!("a JSON reply");
    };
    assert_eq!(status, StatusCode::OK);
    assert_eq!(headers[header::CONTENT_TYPE], "application/json");
    assert_eq!(body, r#"{"ok":1}"#);

    let (uri, headers, bytes) = requests.recv().await.unwrap();
    assert_eq!(uri, "/a2a/agents/fixture");
    assert_eq!(headers[FROM], "cell-a");
    assert_eq!(headers[FORWARDED_TOKEN_HEADER], KEY);
    assert_eq!(headers[ORIGIN], "cell-a");
    assert_eq!(headers[header::AUTHORIZATION], "Bearer caller");
    assert_eq!(headers[header::CONTENT_TYPE], "application/json");
    assert_eq!(bytes, get_task().to_string());

    let mut invalid = call(false);
    invalid.agent = "a/b".into();
    assert!(forwarder.forward_a2a(&remote, invalid).await.is_err());
    server.abort();
}

#[tokio::test]
async fn forward_a2a_parses_a_forwarded_event_stream() {
    use axum::response::IntoResponse;
    let (origin, mut requests, server) = peer(|| {
        (
            StatusCode::OK,
            [("content-type", "text/event-stream")],
            "id: c1\ndata: {\"a\":1}\n\n: comment\r\nevent: note\r\ndata: x\r\ndata: y\r\n\r\n",
        )
            .into_response()
    })
    .await;
    let (forwarder, remote, _route) = moved_source(origin).await;
    let ForwardedA2a::Events { status, events, .. } = forwarder.forward_a2a(&remote, call(true)).await.unwrap() else {
        panic!("an event stream");
    };
    assert_eq!(status, StatusCode::OK);
    let events: Vec<_> = events.map(Result::unwrap).collect().await;
    assert_eq!(events.len(), 2);
    assert_eq!((events[0].id.as_deref(), events[0].data.as_str()), (Some("c1"), r#"{"a":1}"#));
    assert_eq!((events[1].event.as_deref(), events[1].data.as_str()), (Some("note"), "x\ny"));
    assert!(requests.recv().await.is_some());
    server.abort();
}

#[tokio::test]
async fn a_forwarded_call_is_never_forwarded_again() {
    // The destination still sees cell-a at home, so it would forward the call
    // back. A peer hop is refused instead of taking a second hop.
    let policy = RoutingPolicy::new(["cell-a", "cell-b"]).unwrap();
    let (_stale, read) = watch::channel(loaded(&policy, &RoutingState::initial()));
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let destination = gateway(dispatcher(
        "cell-b",
        BTreeMap::from([("cell-a".into(), Url::parse("http://127.0.0.1:9").unwrap())]),
        read,
        refuse_builds,
    ));
    let server = tokio::spawn(async move { axum::serve(listener, destination).await.unwrap() });

    let (forwarder, remote, _route) = moved_source(Url::parse(&format!("http://{addr}")).unwrap()).await;
    let ForwardedA2a::Json { status, .. } = forwarder.forward_a2a(&remote, call(false)).await.unwrap() else {
        panic!("a plain refusal");
    };
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    server.abort();
}

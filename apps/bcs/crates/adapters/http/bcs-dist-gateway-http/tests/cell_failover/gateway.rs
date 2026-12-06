#![allow(clippy::unwrap_used, reason = "test assertions")]

use bcs_dist_gateway_http::{
    CellGatewayConfig, ForwardingConfig, GatewayHttpConfig, HomeCellResolver, TrustedHomeCell,
    cell_router,
};
use axum::{
    Router,
    body::{Body, to_bytes},
    extract::{Path, Request},
    http::{HeaderMap, HeaderName, StatusCode, header},
    routing::post,
};
use bcs_cell_runtime::{RoutingPolicy, RoutingSnapshot, RoutingState, RoutingUpdate};
use serde_json::json;
use std::{collections::BTreeMap, sync::Arc, time::Duration};
use tokio::{net::TcpListener, sync::watch, time::Instant};
use tower::ServiceExt;
use url::Url;

const KEY: &str = "test-forward-secret";
const FROM: &str = "x-test-forwarded-from";
const FORWARDED_TOKEN_HEADER: HeaderName = HeaderName::from_static("x-test-forwarded-token");
const ORIGIN: &str = "x-test-origin";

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

fn config(zone: &str, remotes: BTreeMap<String, Url>) -> CellGatewayConfig {
    let mut config = CellGatewayConfig::new(zone, zone, remotes, forwarding());
    config.home_resolver = Some(Arc::new(Home));
    config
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

#[tokio::test]
async fn accepts_the_configured_body_limit_and_rejects_one_byte_more() {
    let policy = RoutingPolicy::new(["cell-a"]).unwrap();
    let (_route, read) = watch::channel(loaded(&policy, &RoutingState::initial()));
    let mut http = GatewayHttpConfig::new("http://localhost");
    let mut config = config("cell-a", BTreeMap::new());
    assert_eq!(config.max_message_bytes, http.max_message_bytes);
    http.max_message_bytes *= 2;
    config.max_message_bytes = http.max_message_bytes;
    let gateway = cell_router(config, read, |_, _| async {
        Ok(Router::new().route("/a2a/agents/{target}", post(|| async { StatusCode::OK })))
    }).unwrap();
    let mut message = new_task().to_string();
    message.extend(std::iter::repeat_n(' ', http.max_message_bytes - message.len()));
    for status in [StatusCode::OK, StatusCode::PAYLOAD_TOO_LARGE] {
        let response = gateway.clone().oneshot(request().body(Body::from(message.clone())).unwrap()).await.unwrap();
        assert_eq!(response.status(), status);
        message.push(' ');
    }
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
    let target = cell_router(
        config(
            "cell-b",
            BTreeMap::from([("cell-a".into(), Url::parse("http://127.0.0.1:9").unwrap())]),
        ),
        read.clone(),
        |cell, _| async move {
            Ok(Router::new().route(
                "/a2a/agents/{target}",
                post(
                    move |Path(agent): Path<String>, headers: HeaderMap| async move {
                        assert_eq!(agent, "fixture");
                        assert!(!headers.contains_key(ORIGIN));
                        assert!(!headers.contains_key("x-test-ingress-auth"));
                        assert!(!headers.contains_key(FORWARDED_TOKEN_HEADER));
                        cell
                    },
                ),
            ))
        },
    )
    .unwrap();
    let server = tokio::spawn(async move { axum::serve(listener, target).await.unwrap() });

    let source = cell_router(
        config(
            "cell-a",
            BTreeMap::from([(
                "cell-b".into(),
                Url::parse(&format!("http://{addr}")).unwrap(),
            )]),
        ),
        read,
        |_, _| async move { panic!("the old owner must not build a router") },
    )
    .unwrap();
    let new_task = new_task();
    for (authenticated, expected) in [(false, "cell-b"), (true, "cell-a")] {
        let mut builder = request().header(ORIGIN, "cell-a");
        if authenticated {
            builder = builder.header("x-test-ingress-auth", "trusted");
        }
        let response = source
            .clone()
            .oneshot(builder.body(Body::from(new_task.to_string())).unwrap())
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(to_bytes(response.into_body(), 64).await.unwrap(), expected);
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
    let gateway = cell_router(
        config("cell-a", BTreeMap::new()),
        read,
        |cell, grant| async move {
            let value = format!("{cell}:{}", grant.revision);
            Ok(Router::new().route("/a2a/agents/{target}", post(move || async move { value })))
        },
    )
    .unwrap();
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

    let current = body(
        "GetTask",
        json!({"id":"s0042.cell-a_7f3a9c1234567890.a1b2c3d4e5f60708"}),
    );
    let first = gateway
        .clone()
        .oneshot(request().body(Body::from(current.to_string())).unwrap())
        .await
        .unwrap();
    assert_eq!(to_bytes(first.into_body(), 64).await.unwrap(), "cell-a:0");

    route.send_replace(loaded(&policy, &returned));
    let second = gateway
        .oneshot(request().body(Body::from(current.to_string())).unwrap())
        .await
        .unwrap();
    assert_eq!(to_bytes(second.into_body(), 64).await.unwrap(), "cell-a:2");
}

#[tokio::test]
async fn forwards_stream_before_upstream_finishes_and_preserves_resume_header() {
    use axum::body::Bytes;
    use axum::extract::OriginalUri;
    use futures::{StreamExt, stream};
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
    let source = cell_router(
        config(
            "cell-a",
            BTreeMap::from([(
                "cell-b".into(),
                Url::parse(&format!("http://{addr}")).unwrap(),
            )]),
        ),
        read,
        |_, _| async move { panic!("the old owner must not build a router") },
    )
    .unwrap();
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
    let built = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let gateway = cell_router(config("cell-b", BTreeMap::new()), read, {
        let built = built.clone();
        move |_, _| {
            let built = built.clone();
            async move {
                built.store(true, std::sync::atomic::Ordering::Release);
                Ok(Router::new().route("/a2a/agents/fixture", post(|| async { "ready" })))
            }
        }
    })
    .unwrap();
    let current = body(
        "GetTask",
        json!({"id":"s0042.cell-a_7f3a9c1234567890.a1b2c3d4e5f60708"}),
    );
    let mut request =
        Box::pin(gateway.oneshot(request().body(Body::from(current.to_string())).unwrap()));
    assert!(
        tokio::time::timeout(Duration::from_millis(30), request.as_mut())
            .await
            .is_err()
    );
    assert!(!built.load(std::sync::atomic::Ordering::Acquire));
    route.send_replace(loaded(&policy, &active));
    let response = request.await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert!(built.load(std::sync::atomic::Ordering::Acquire));
}

#[tokio::test]
async fn revokes_an_admitted_rpc_when_its_draining_grant_ends() {
    use tokio::sync::Notify;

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
    let gateway = cell_router(config("cell-a", BTreeMap::new()), read, {
        let entered = entered.clone();
        move |_, _| {
            let entered = entered.clone();
            async move {
                Ok(Router::new().route(
                    "/a2a/agents/fixture",
                    post(move || async move {
                        entered.notify_one();
                        std::future::pending::<StatusCode>().await
                    }),
                ))
            }
        }
    })
    .unwrap();
    let task = body(
        "GetTask",
        json!({"id":"s0042.cell-a_7f3a9c1234567890.a1b2c3d4e5f60708"}),
    );
    let request = request().body(Body::from(task.to_string())).unwrap();
    let mut response = tokio::spawn(gateway.oneshot(request));
    tokio::time::timeout(Duration::from_secs(2), entered.notified())
        .await
        .unwrap();

    route.send_replace(loaded(&policy, &draining));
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
}

use std::sync::{Arc, Mutex};
use axum::{Router, body::{Body, to_bytes}, http::{Method, Request, StatusCode}};
use bcs_tracing_api::{Carrier, Context, LogCorrelation, NetworkTracer, Outcome, ParentContext, Record, RequestInfo, StartedTrace};
use opentelemetry::trace::{SpanKind, TracerProvider};
use opentelemetry_sdk::trace::{InMemorySpanExporterBuilder, Sampler, SdkTracerProvider};
use tower::ServiceExt;

#[derive(Default)]
struct Recorder(Mutex<Vec<String>>);
struct Completion;
impl Record for Completion {
    fn finish(self: Box<Self>, _: Outcome, _: Option<u64>) {}
}
impl NetworkTracer for Recorder {
    fn start(&self, info: &RequestInfo<'_>, _: &Carrier, _: ParentContext<'_>) -> StartedTrace {
        self.0.lock().unwrap().push(info.route.unwrap_or(info.endpoint).into());
        StartedTrace { context: Arc::new(()), headers: vec![], remove_headers: vec![], record: Box::new(Completion) }
    }

    fn log_correlation(&self, _: &Context) -> Option<LogCorrelation> {
        LogCorrelation::new("test_trace_id", "network-trace", "test_span_id", "0")
    }
}

#[tokio::test]
async fn diagnostics_and_retired_routes_are_excluded_from_business_tracing() {
    let directory = tempfile::tempdir().unwrap();
    let mut config = crate::BcsConfig { bots_base_dir: directory.path().into(), ..Default::default() };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let server = crate::BcsServer::new_allowing_private_outbound_for_tests(config);
    let router = server.build_router().await.unwrap();
    let recorder = Arc::new(Recorder::default());
    bcs_tracing_api::with_provider(Some(recorder.clone()), async {
        for (method, path) in [
            (Method::GET, "/me/repair-info"),
            (Method::GET, "/admin/secret/test-fixture"),
            (Method::PATCH, "/groups/test-fixture/settings"),
            (Method::GET, "/health"),
            (Method::GET, "/bots/test-fixture"),
            (Method::GET, "/me"),
        ] {
            let request = Request::builder().method(method).uri(path).body(Body::empty()).unwrap();
            let response = router.clone().oneshot(request).await.unwrap();
            assert_ne!(response.status(), axum::http::StatusCode::METHOD_NOT_ALLOWED);
        }
    }).await;
    assert_eq!(*recorder.0.lock().unwrap(), vec!["/bots/{id}", "/me"]);
}

const TRACE_ID: &str = "4bf92f3577b34da6a3ce929d0e0e4736";

async fn unauthorized(
    router: &Router,
    method: Method,
    path: &str,
    flags: Option<&str>,
) -> serde_json::Value {
    let mut request = Request::builder()
        .method(method)
        .uri(path)
        .header("x-request-id", "request-17");
    if let Some(flags) = flags {
        request = request.header("traceparent", format!("00-{TRACE_ID}-00f067aa0ba902b7-{flags}"));
    }
    let request = request.body(Body::empty()).unwrap();
    let response = router.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(response.headers()["x-request-id"], "request-17");
    let body: serde_json::Value =
        serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap();
    assert_eq!(body["request_id"], "request-17");
    assert_eq!(body["data"]["error_code"], "unauthenticated");
    body
}

#[tokio::test]
async fn v1_errors_use_the_ingress_trace_and_prefer_the_network_provider() {
    let directory = tempfile::tempdir().unwrap();
    let mut config = crate::BcsConfig { bots_base_dir: directory.path().into(), ..Default::default() };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let server = crate::BcsServer::new_allowing_private_outbound_for_tests(config);
    let exporter = InMemorySpanExporterBuilder::new().build();
    let provider = SdkTracerProvider::builder()
        .with_sampler(Sampler::ParentBased(Box::new(Sampler::AlwaysOn)))
        .with_simple_exporter(exporter.clone())
        .build();
    let without_tracing = server.build_router().await.unwrap();
    let router = server
        .with_v1_tracer(provider.tracer("v1-http-test"))
        .build_router()
        .await
        .unwrap();
    let me = "/openapi/v1/collaboration/me";
    let token_path = "/openapi/v1/collaboration/sessions/example/token";
    let deliveries = "/openapi/v1/collaboration/messages/m/deliveries?session_id=s";

    let root = bcs_tracing_api::with_provider(None, async {
        assert_eq!(unauthorized(&router, Method::GET, me, Some("01")).await["traceId"], TRACE_ID);
        assert_eq!(unauthorized(&router, Method::POST, token_path, Some("01")).await["traceId"], TRACE_ID);
        assert_eq!(unauthorized(&router, Method::GET, deliveries, Some("01")).await["traceId"], TRACE_ID);
        assert!(unauthorized(&router, Method::GET, me, Some("00")).await.get("traceId").is_none());
        assert!(unauthorized(&without_tracing, Method::GET, me, Some("01")).await.get("traceId").is_none());
        unauthorized(&router, Method::GET, me, None).await["traceId"].as_str().unwrap().to_owned()
    }).await;
    assert_ne!(root, TRACE_ID);

    let recorder = Arc::new(Recorder::default());
    bcs_tracing_api::with_provider(Some(recorder), async {
        assert_eq!(unauthorized(&router, Method::GET, me, Some("01")).await["traceId"], "network-trace");
        assert_eq!(unauthorized(&router, Method::GET, "/collaboration/user/me", Some("01")).await["traceId"], "network-trace");
        assert_eq!(unauthorized(&router, Method::POST, token_path, Some("01")).await["traceId"], "network-trace");
        assert_eq!(unauthorized(&router, Method::GET, deliveries, Some("01")).await["traceId"], "network-trace");
    }).await;

    // A provider that does not expose log_correlation still owns the deployment:
    // omit traceId and do not fall back to the OTel tracer.
    struct UncorrelatedProvider;
    impl NetworkTracer for UncorrelatedProvider {
        fn start(&self, _: &RequestInfo<'_>, _: &Carrier, _: ParentContext<'_>) -> StartedTrace {
            StartedTrace { context: Arc::new(()), headers: vec![], remove_headers: vec![], record: Box::new(Completion) }
        }
    }
    bcs_tracing_api::with_provider(Some(Arc::new(UncorrelatedProvider)), async {
        assert!(unauthorized(&router, Method::GET, me, Some("01")).await.get("traceId").is_none());
    }).await;

    let spans = exporter.get_finished_spans().unwrap();
    assert_eq!(spans.len(), 4);
    for (span, expected_path) in spans[..3].iter().zip([
        "/openapi/v1/collaboration/me",
        "/openapi/v1/collaboration/sessions/example/token",
        "/openapi/v1/collaboration/messages/m/deliveries",
    ]) {
        assert_eq!(span.span_kind, SpanKind::Server);
        assert_eq!(span.span_context.trace_id().to_string(), TRACE_ID);
        assert_eq!(span.parent_span_id.to_string(), "00f067aa0ba902b7");
        assert!(span.attributes.contains(&opentelemetry::KeyValue::new("url.path", expected_path)));
        assert!(span.attributes.contains(&opentelemetry::KeyValue::new("url.scheme", "http")));
    }
    assert_eq!(spans[3].span_kind, SpanKind::Server);
    assert_eq!(spans[3].span_context.trace_id().to_string(), root);
    assert_eq!(spans[3].parent_span_id, opentelemetry::trace::SpanId::INVALID);
    assert!(spans[3].attributes.contains(&opentelemetry::KeyValue::new("url.path", me)));
    assert!(spans[3].attributes.contains(&opentelemetry::KeyValue::new("url.scheme", "http")));
}

#[tokio::test]
async fn v1_panic_records_the_http_500_on_the_exported_server_span() {
    struct PanickingVerifier;
    #[async_trait::async_trait]
    impl bcs_api_http::PrincipalVerifier for PanickingVerifier {
        async fn verify(
            &self,
            _: &axum::http::HeaderMap,
        ) -> Result<bcs_api_http::VerifiedRequestIdentity, bcs_api_http::PrincipalVerificationError> {
            panic!("test principal verifier panicked")
        }
    }

    let directory = tempfile::tempdir().unwrap();
    let mut config = crate::BcsConfig { bots_base_dir: directory.path().into(), ..Default::default() };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let exporter = InMemorySpanExporterBuilder::new().build();
    let provider = SdkTracerProvider::builder().with_simple_exporter(exporter.clone()).build();
    let mut server = crate::BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_v1_tracer(provider.tracer("v1-http-test"));
    Arc::get_mut(&mut server.state).unwrap().openapi_v1.principal_verifier = Arc::new(PanickingVerifier);
    let router = server.build_router().await.unwrap();
    let request = Request::get("/openapi/v1/collaboration/me")
        .header("traceparent", format!("00-{TRACE_ID}-00f067aa0ba902b7-01"))
        .header("user-agent", "bcs-test-client/1.0")
        .body(Body::empty()).unwrap();

    let response = bcs_tracing_api::with_provider(None, router.oneshot(request)).await.unwrap();
    assert_eq!(response.status(), StatusCode::INTERNAL_SERVER_ERROR);
    let spans = exporter.get_finished_spans().unwrap();
    assert_eq!(spans.len(), 1);
    let span = &spans[0];
    assert_eq!(span.span_kind, SpanKind::Server);
    assert_eq!(span.span_context.trace_id().to_string(), TRACE_ID);
    assert!(matches!(span.status, opentelemetry::trace::Status::Error { .. }));
    assert!(span.attributes.contains(&opentelemetry::KeyValue::new("http.response.status_code", 500_i64)));
    assert!(span.attributes.contains(&opentelemetry::KeyValue::new("error.type", "500")));
    assert!(span.attributes.contains(&opentelemetry::KeyValue::new("url.path", "/openapi/v1/collaboration/me")));
    assert!(span.attributes.contains(&opentelemetry::KeyValue::new("url.scheme", "http")));
    assert!(span.attributes.contains(&opentelemetry::KeyValue::new("user_agent.original", "bcs-test-client/1.0")));
}

#[tokio::test]
async fn cancelled_v1_request_marks_its_server_span_as_an_error() {
    struct PendingVerifier;
    #[async_trait::async_trait]
    impl bcs_api_http::PrincipalVerifier for PendingVerifier {
        async fn verify(
            &self,
            _: &axum::http::HeaderMap,
        ) -> Result<bcs_api_http::VerifiedRequestIdentity, bcs_api_http::PrincipalVerificationError> {
            std::future::pending::<()>().await;
            unreachable!()
        }
    }

    let directory = tempfile::tempdir().unwrap();
    let mut config = crate::BcsConfig { bots_base_dir: directory.path().into(), ..Default::default() };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let exporter = InMemorySpanExporterBuilder::new().build();
    let provider = SdkTracerProvider::builder().with_simple_exporter(exporter.clone()).build();
    let mut server = crate::BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_v1_tracer(provider.tracer("v1-cancel"));
    Arc::get_mut(&mut server.state).unwrap().openapi_v1.principal_verifier = Arc::new(PendingVerifier);
    let router = server.build_router().await.unwrap();
    let request = Request::get("/openapi/v1/collaboration/me")
        .header("traceparent", format!("00-{TRACE_ID}-00f067aa0ba902b7-01"))
        .body(Body::empty()).unwrap();
    let response = bcs_tracing_api::with_provider(None, router.oneshot(request));
    assert!(tokio::time::timeout(std::time::Duration::from_millis(20), response).await.is_err());

    let spans = exporter.get_finished_spans().unwrap();
    assert_eq!(spans.len(), 1);
    assert_eq!(spans[0].span_context.trace_id().to_string(), TRACE_ID);
    assert!(matches!(spans[0].status, opentelemetry::trace::Status::Error { .. }));
    assert!(spans[0].attributes.contains(&opentelemetry::KeyValue::new("error.type", "cancelled")));
}

#[tokio::test]
async fn embedded_run_reports_the_exported_http_span() {
    let directory = tempfile::tempdir().unwrap();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let mut config = crate::BcsConfig {
        bind: address.ip().to_string(),
        port: address.port(),
        bots_base_dir: directory.path().into(),
        ..Default::default()
    };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let exporter = InMemorySpanExporterBuilder::new().build();
    let provider = SdkTracerProvider::builder().with_simple_exporter(exporter.clone()).build();
    let server = crate::BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_v1_tracer(provider.tracer("embedded"));
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    let url = format!("http://{address}/openapi/v1/collaboration/me");
    tokio::select! {
        result = server.run_with_listener(Some(listener)) => panic!("server exited before responding: {result:?}"),
        () = async {
            let response = client.get(&url)
                .timeout(std::time::Duration::from_secs(10))
                .send().await.expect("embedded server response");
            assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
            let body: serde_json::Value = response.json().await.unwrap();
            let spans = exporter.get_finished_spans().unwrap();
            assert_eq!(spans.len(), 1);
            assert_eq!(spans[0].span_kind, SpanKind::Server);
            assert_eq!(body["traceId"], spans[0].span_context.trace_id().to_string());
        } => {}
    }
}

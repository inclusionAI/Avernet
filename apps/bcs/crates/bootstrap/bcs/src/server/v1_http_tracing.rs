use std::{collections::BTreeSet, net::{IpAddr, SocketAddr}, sync::Arc};

use axum::extract::{ConnectInfo, MatchedPath, Request, State};
use axum::http::{HeaderMap, StatusCode};
use axum::middleware::Next;
use axum::response::Response;
use bcs_network_tracing::{HttpServerFilter, HttpServerTraceId};
use opentelemetry::trace::{FutureExt, Span, SpanKind, Status, TraceContextExt, Tracer};
use opentelemetry::{Context, KeyValue, global};
use opentelemetry_http::HeaderExtractor;
use opentelemetry::propagation::TextMapPropagator;
use opentelemetry_sdk::{propagation::TraceContextPropagator, trace::SdkTracer};

#[derive(Clone, Copy)]
pub(super) enum Propagation {
    W3c,
    Global,
}

impl Propagation {
    fn extract(self, headers: &HeaderMap) -> Context {
        let extract = |propagator: &dyn TextMapPropagator| {
            propagator.extract_with_context(&Context::new(), &HeaderExtractor(headers))
        };
        match self {
            Self::W3c => extract(&TraceContextPropagator::new()),
            Self::Global => global::get_text_map_propagator(extract),
        }
    }
}

pub(super) struct V1HttpTracing {
    pub tracer: SdkTracer,
    pub propagation: Propagation,
    pub filter: HttpServerFilter,
    pub trusted_proxy_ips: BTreeSet<IpAddr>,
}

fn request_scheme<'a>(request: &'a Request, trusted_proxy_ips: &BTreeSet<IpAddr>) -> &'a str {
    let peer = request.extensions().get::<ConnectInfo<SocketAddr>>();
    if peer.is_some_and(|peer| trusted_proxy_ips.contains(&peer.0.ip().to_canonical())) {
        let mut values = request.headers().get_all("x-forwarded-proto").iter();
        if let (Some(value), None) = (values.next(), values.next()) {
            if value.as_bytes().eq_ignore_ascii_case(b"https") {
                return "https";
            }
            if value.as_bytes().eq_ignore_ascii_case(b"http") {
                return "http";
            }
        }
    }
    request.uri().scheme_str().unwrap_or("http")
}

fn sanitized_url_path(route: &str, path: &str) -> String {
    if route.contains("{token}") {
        route.to_owned()
    } else {
        path.to_owned()
    }
}

struct SpanCompletionGuard {
    context: Option<Context>,
}

impl SpanCompletionGuard {
    fn new(context: Context) -> Self {
        Self { context: Some(context) }
    }

    fn finish(mut self, status: StatusCode) {
        if let Some(context) = self.context.take() {
            let span = context.span();
            span.set_attribute(KeyValue::new("http.response.status_code", i64::from(status.as_u16())));
            if status.is_server_error() {
                span.set_attribute(KeyValue::new("error.type", status.as_u16().to_string()));
                span.set_status(Status::error("HTTP server error"));
            }
            span.end();
        }
    }
}

impl Drop for SpanCompletionGuard {
    fn drop(&mut self) {
        if let Some(context) = self.context.take() {
            let span = context.span();
            span.set_attribute(KeyValue::new("error.type", "cancelled"));
            span.set_status(Status::error("HTTP request cancelled"));
            span.end();
        }
    }
}

pub(super) async fn trace_request(
    State(tracing): State<Arc<V1HttpTracing>>,
    mut request: Request,
    next: Next,
) -> Response {
    // The installed network tracer owns this deployment's trace identity,
    // including requests for which the provider does not expose an ID.
    if bcs_tracing_api::is_enabled() || !tracing.filter.includes(&request) {
        return next.run(request).await;
    }
    let Some(route) = request.extensions().get::<MatchedPath>().map(|route| route.as_str().to_owned()) else {
        return next.run(request).await;
    };
    let method = request.method().as_str().to_owned();
    let parent = tracing.propagation.extract(request.headers());
    let mut attributes = vec![
        KeyValue::new("http.request.method", method.clone()),
        KeyValue::new("http.route", route.clone()),
        KeyValue::new("url.path", sanitized_url_path(&route, request.uri().path())),
        KeyValue::new("url.scheme", request_scheme(&request, &tracing.trusted_proxy_ips).to_owned()),
    ];
    if let Some(user_agent) = request
        .headers()
        .get(axum::http::header::USER_AGENT)
        .and_then(|value| value.to_str().ok())
        .filter(|value| !value.is_empty())
    {
        attributes.push(KeyValue::new("user_agent.original", user_agent.to_owned()));
    }
    let span = tracing.tracer
        .span_builder(format!("{method} {route}"))
        .with_kind(SpanKind::Server)
        .with_attributes(attributes)
        .start_with_context(&tracing.tracer, &parent);
    if span.span_context().is_valid() && span.span_context().is_sampled() {
        request.extensions_mut().insert(HttpServerTraceId(span.span_context().trace_id().to_string()));
    }

    let context = parent.with_span(span);
    let guard = SpanCompletionGuard::new(context.clone());
    let response = next.run(request).with_context(context).await;
    guard.finish(response.status());
    response
}

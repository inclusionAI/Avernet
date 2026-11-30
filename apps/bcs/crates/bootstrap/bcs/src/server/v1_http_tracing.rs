use axum::extract::{MatchedPath, Request, State};
use axum::middleware::Next;
use axum::response::Response;
use bcs_network_tracing::{HttpServerFilter, HttpServerTraceId};
use opentelemetry::propagation::TextMapPropagator;
use opentelemetry::trace::{FutureExt, Span, SpanKind, Status, TraceContextExt, Tracer};
use opentelemetry::{Context, KeyValue};
use opentelemetry_http::HeaderExtractor;
use opentelemetry_sdk::{propagation::TraceContextPropagator, trace::SdkTracer};

pub(super) async fn trace_request(
    State((tracer, filter)): State<(SdkTracer, HttpServerFilter)>,
    mut request: Request,
    next: Next,
) -> Response {
    // The installed network tracer owns this deployment's trace identity,
    // including requests for which the provider does not expose an ID.
    if bcs_tracing_api::is_enabled() || !filter.includes(&request) {
        return next.run(request).await;
    }
    let Some(route) = request.extensions().get::<MatchedPath>() else {
        return next.run(request).await;
    };
    let method = request.method().as_str();
    let parent = TraceContextPropagator::new().extract_with_context(
        &Context::new(),
        &HeaderExtractor(request.headers()),
    );
    let span = tracer
        .span_builder(format!("{method} {}", route.as_str()))
        .with_kind(SpanKind::Server)
        .with_attributes([
            KeyValue::new("http.request.method", method.to_owned()),
            KeyValue::new("http.route", route.as_str().to_owned()),
        ])
        .start_with_context(&tracer, &parent);
    if span.span_context().is_valid() && span.span_context().is_sampled() {
        request.extensions_mut().insert(HttpServerTraceId(span.span_context().trace_id().to_string()));
    }

    let context = parent.with_span(span);
    let response = next.run(request).with_context(context.clone()).await;
    let span = context.span();
    span.set_attribute(KeyValue::new("http.response.status_code", i64::from(response.status().as_u16())));
    if response.status().is_server_error() {
        span.set_status(Status::error("HTTP server error"));
    }
    span.end();
    response
}

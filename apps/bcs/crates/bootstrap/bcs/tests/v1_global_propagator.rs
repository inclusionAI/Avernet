//! This test owns its process's global propagator for the lifetime of the embedded server.

use bcs::{BcsConfig, BcsServer};
use opentelemetry::propagation::{text_map_propagator::FieldIter, Extractor, Injector, TextMapPropagator};
use opentelemetry::trace::{SpanContext, SpanId, TraceContextExt, TraceFlags, TraceId, TraceState, TracerProvider};
use opentelemetry::{global, Context, KeyValue};
use opentelemetry_sdk::trace::{InMemorySpanExporterBuilder, Sampler, SdkTracerProvider};

#[derive(Debug)]
struct CustomHeaderPropagator {
    fields: [String; 1],
}

impl TextMapPropagator for CustomHeaderPropagator {
    fn inject_context(&self, _: &Context, _: &mut dyn Injector) {}

    fn extract_with_context(&self, cx: &Context, extractor: &dyn Extractor) -> Context {
        let Some((trace, span)) = extractor.get(&self.fields[0]).and_then(|raw| raw.split_once(':')) else {
            return cx.clone();
        };
        let (Ok(trace_id), Ok(span_id)) = (TraceId::from_hex(trace), SpanId::from_hex(span)) else {
            return cx.clone();
        };
        cx.with_remote_span_context(SpanContext::new(trace_id, span_id, TraceFlags::SAMPLED, true, TraceState::default()))
    }

    fn fields(&self) -> FieldIter<'_> {
        FieldIter::new(&self.fields)
    }
}

#[tokio::test]
async fn embedded_global_propagator_selects_the_parent_and_redacts_the_invitation_token() {
    global::set_text_map_propagator(CustomHeaderPropagator { fields: ["x-custom-trace".into()] });
    let directory = tempfile::tempdir().unwrap();
    let mut config = BcsConfig { bind: "127.0.0.1".into(), bots_base_dir: directory.path().into(), ..Default::default() };
    config.api.auth = Some(bcs::api_auth_wiring::test_gateway_api_auth());
    let exporter = InMemorySpanExporterBuilder::new().build();
    let provider = SdkTracerProvider::builder()
        .with_sampler(Sampler::ParentBased(Box::new(Sampler::AlwaysOn)))
        .with_simple_exporter(exporter.clone())
        .build();
    let (addr, server) = BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_v1_tracer_and_global_propagator(provider.tracer("v1-custom-propagator"))
        .run_on_random_port().await.unwrap();
    let client = reqwest::Client::builder().no_proxy().build().unwrap();

    let custom_trace = "11111111111111112222222222222222";
    let custom_span = "3333333333333333";
    let w3c_trace = "4bf92f3577b34da6a3ce929d0e0e4736";
    let response = client.get(format!("http://{addr}/openapi/v1/collaboration/invitations/secret-invite-token-xyz"))
        .header("traceparent", format!("00-{w3c_trace}-00f067aa0ba902b7-00"))
        .header("x-custom-trace", format!("{custom_trace}:{custom_span}"))
        .send().await.unwrap();
    assert_eq!(response.status(), 401);
    assert_eq!(response.json::<serde_json::Value>().await.unwrap()["traceId"], custom_trace);
    let spans = exporter.get_finished_spans().unwrap();
    assert_eq!(spans.len(), 1);
    let span = &spans[0];
    assert_eq!(span.span_context.trace_id().to_string(), custom_trace);
    assert_eq!(span.parent_span_id.to_string(), custom_span);
    let template = "/openapi/v1/collaboration/invitations/{token}";
    assert!(span.attributes.contains(&KeyValue::new("http.route", template)));
    assert!(span.attributes.contains(&KeyValue::new("url.path", template)));
    assert!(!format!("{:?}", span.attributes).contains("secret-invite-token-xyz"));

    // A W3C-only request must start a new trace when the custom propagator is selected.
    let response = client.get(format!("http://{addr}/openapi/v1/collaboration/me"))
        .header("traceparent", format!("00-{w3c_trace}-00f067aa0ba902b7-01"))
        .send().await.unwrap();
    assert_eq!(response.status(), 401);
    let body: serde_json::Value = response.json().await.unwrap();
    let spans = exporter.get_finished_spans().unwrap();
    assert_eq!(spans.len(), 2);
    assert_eq!(body["traceId"], spans[1].span_context.trace_id().to_string());
    assert_ne!(body["traceId"], w3c_trace);
    assert_eq!(spans[1].parent_span_id, SpanId::INVALID);
    server.abort();
}

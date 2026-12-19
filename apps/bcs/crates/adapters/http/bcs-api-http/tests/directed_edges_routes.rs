#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::{Arc, Mutex};
use async_trait::async_trait;
use axum::{body::{Body, to_bytes}, http::{HeaderMap, Request}};
use bcs_api_http::{ApiState, PrincipalVerifier, PrincipalVerificationError, VerifiedRequestIdentity, router};
use bcs_network_tracing::HttpServerTraceId;
use bcs_service_api::application::v1::{ApplicationError, RegisterService, IssueRegisterToken, RegisterTokenView, RegisterBot, BotRegistration};
use bcs_service_api::application::v1::directed_edge::{DirectedEdgeRequest, DirectedEdgeService};
use bcs_service_api::types::directed_edge::*;
use serde_json::Value;
use tower::ServiceExt;
#[allow(dead_code)]
mod register_support;
use register_support::{NoopGroupService, NoopSessionService, NoopSessionMessageService, NoopInvitationService};

struct RejectPrincipal;
#[async_trait]
impl PrincipalVerifier for RejectPrincipal {
    async fn verify(&self, _: &HeaderMap) -> Result<VerifiedRequestIdentity, PrincipalVerificationError> {
        Err(PrincipalVerificationError::Missing)
    }
}
struct NoRegister;
#[async_trait]
impl RegisterService for NoRegister {
    async fn issue_register_token(&self, _: IssueRegisterToken) -> Result<RegisterTokenView, ApplicationError> { Err(ApplicationError::internal("unused")) }
    async fn register_bot(&self, _: RegisterBot) -> Result<BotRegistration, ApplicationError> { Err(ApplicationError::internal("unused")) }
}
#[derive(Default)]
struct FixtureService(Mutex<Vec<(DirectedEdgeAction, String, Option<String>)>>);
#[async_trait]
impl DirectedEdgeService for FixtureService {
    async fn execute(&self, request: DirectedEdgeRequest, action: DirectedEdgeAction) -> Result<DirectedEdgeResult, ApplicationError> {
        if request.provider_admin_token == "invalid" { return Err(ApplicationError::Unauthenticated); }
        if request.to_bot_id == "foreign" { return Err(ApplicationError::Forbidden("Provider mismatch".into())); }
        if request.to_bot_id == "broken" { return Err(ApplicationError::internal("Invalid relationship record")); }
        assert_eq!(request.from_bot_id, "A");
        assert_eq!(request.provider_admin_token, "fixture-admin");
        let context = bcs_edge_log_context::current_edge_log_context();
        assert_ne!(context.request_id(), "missing");
        assert_eq!(context.subject, None); // Only application authentication sets the Provider.
        self.0.lock().unwrap().push((action, context.request_id().into(), context.trace_id));
        let (state, outcome) = match action {
            DirectedEdgeAction::Get => (DirectedEdgeState::Revoked, None),
            DirectedEdgeAction::Grant => (DirectedEdgeState::Approved, Some(DirectedEdgeOutcome::Created)),
            DirectedEdgeAction::Revoke => (DirectedEdgeState::Revoked, Some(DirectedEdgeOutcome::Revoked)),
        };
        Ok(DirectedEdgeResult { env: "server-env".into(), state, outcome })
    }
}
fn app(service: Option<Arc<dyn DirectedEdgeService>>) -> axum::Router {
    let mut state = ApiState::new(Arc::new(NoopGroupService), Arc::new(NoopSessionService), Arc::new(NoopSessionMessageService),
        Arc::new(NoopInvitationService), Arc::new(NoRegister), Arc::new(RejectPrincipal));
    state.directed_edge_service = service;
    router(state)
}
async fn call(app: &axum::Router, method: &str, target: &str, token: Option<&str>, status: u16) -> Value {
    let path = format!("/api/v1/collaboration/edges/directed/A/{target}");
    let mut builder = Request::builder().method(method).uri(path);
    if let Some(token) = token { builder = builder.header("Authorization", format!("Bearer {token}")); }
    let mut request = builder.body(Body::empty()).unwrap();
    request.extensions_mut().insert(HttpServerTraceId("trace-from-ingress".into()));
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status().as_u16(), status);
    let body: Value = serde_json::from_slice(&to_bytes(response.into_body(), usize::MAX).await.unwrap()).unwrap();
    assert_eq!(body["traceId"], "trace-from-ingress");
    body
}
#[tokio::test]
async fn provider_routes_are_bodyless_and_do_not_require_gateway_principal() {
    let service = Arc::new(FixtureService::default());
    let app = app(Some(service.clone()));
    let put = call(&app, "PUT", "B", Some("fixture-admin"), 200).await;
    assert_eq!(put["data"]["outcome"], "created"); assert_eq!(put["data"]["status"], "approved");
    assert!(put["data"].get("edge_id").is_none());
    assert!(put["data"].get("effective").is_none());
    let revoke = call(&app, "POST", "B/revoke", Some("fixture-admin"), 200).await;
    assert_eq!(revoke["data"]["outcome"], "revoked");
    let get = call(&app, "GET", "B?env=foreign-env", Some("fixture-admin"), 200).await;
    assert_eq!(get["data"]["effective"], false);
    assert_eq!(get["data"]["env"], "server-env");
    assert_eq!(get["code"], 20000);
    assert!(get["data"].get("status").is_none()); assert!(get["data"].get("outcome").is_none());
    assert_eq!(get["traceId"], "trace-from-ingress");
    let calls = service.0.lock().unwrap();
    assert_eq!(calls.len(), 3);
    assert!(calls.iter().all(|(_, _, trace)| trace.as_deref() == Some("trace-from-ingress")));
}
#[tokio::test]
async fn authentication_and_storage_failures_cannot_be_misreported_as_false() {
    let service = Arc::new(FixtureService::default());
    let app = app(Some(service.clone()));
    for method in ["GET", "PUT", "POST"] {
        let path = if method == "POST" { "B/revoke" } else { "B" };
        assert_eq!(call(&app, method, path, None, 401).await["data"]["error_code"], "unauthenticated");
        assert_eq!(call(&app, method, path, Some("invalid"), 401).await["data"]["error_code"], "unauthenticated");
    }
    assert!(service.0.lock().unwrap().is_empty());
    call(&app, "GET", "foreign", Some("fixture-admin"), 403).await;
    let failure = call(&app, "GET", "broken", Some("fixture-admin"), 500).await;
    assert!(failure["data"].get("effective").is_none());
}

#[tokio::test]
async fn absent_ingress_trace_is_not_fabricated_and_request_id_is_preserved() {
    let service = Arc::new(FixtureService::default());
    let app = app(Some(service.clone()));
    for method in ["GET", "PUT", "POST"] {
        let target = if method == "POST" { "B/revoke" } else { "B" };
        for (token, status) in [(Some("fixture-admin"), 200), (None, 401),
            (Some("invalid"), 401)] {
            let mut request = Request::builder().method(method)
                .uri(format!("/api/v1/collaboration/edges/directed/A/{target}"))
                .header("x-request-id", "request-without-trace")
                // Raw caller headers must not become trusted ingress identity.
                .header("x-trace-id", "caller-supplied-id")
                .header("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01");
            if let Some(token) = token {
                request = request.header("Authorization", format!("Bearer {token}"));
            }
            let response = app.clone().oneshot(request.body(Body::empty()).unwrap()).await.unwrap();
            assert_eq!(response.status().as_u16(), status);
            let body: Value = serde_json::from_slice(&to_bytes(response.into_body(), usize::MAX).await.unwrap()).unwrap();
            assert!(body.get("traceId").is_none());
            assert_eq!(body["request_id"], "request-without-trace");
        }
    }
    let calls = service.0.lock().unwrap();
    assert_eq!(calls.len(), 3);
    assert!(calls.iter().all(|(_, request_id, trace)| request_id == "request-without-trace" && trace.is_none()));
}

#[tokio::test]
async fn bearer_scheme_is_case_insensitive_but_ambiguous_headers_are_rejected() {
    let service = Arc::new(FixtureService::default());
    let app = app(Some(service.clone()));
    for method in ["GET", "PUT", "POST"] {
        let suffix = if method == "POST" { "/revoke" } else { "" };
        for (headers, status) in [
            (vec!["bearer fixture-admin"], 200), (vec!["bEaReR fixture-admin"], 200),
            (vec!["Bearer fixture-admin", "Bearer fixture-admin"], 401),
            (vec!["Bearer fixture-admin extra"], 401), (vec!["Bearer fixture-admin,other"], 401),
            (vec!["Bearer "], 401), (vec!["Bearer  fixture-admin"], 401),
            (vec!["Basic fixture-admin"], 401), (vec!["Bearer\tfixture-admin"], 401),
        ] {
            let mut request = Request::builder().method(method)
                .uri(format!("/api/v1/collaboration/edges/directed/A/B{suffix}"));
            for header in headers { request = request.header("Authorization", header); }
            let response = app.clone().oneshot(request.body(Body::empty()).unwrap()).await.unwrap();
            assert_eq!(response.status().as_u16(), status);
            if status == 401 {
                let body: Value = serde_json::from_slice(&to_bytes(response.into_body(), usize::MAX).await.unwrap()).unwrap();
                assert_eq!(body["data"]["error_code"], "unauthenticated");
            }
        }
    }
    assert_eq!(service.0.lock().unwrap().len(), 6);
}

#[tokio::test]
async fn invalid_utf8_path_uses_the_v1_error_envelope() {
    let service = Arc::new(FixtureService::default());
    let app = app(Some(service.clone()));
    for method in ["GET", "PUT", "POST"] {
        let suffix = if method == "POST" { "/revoke" } else { "" };
        for pair in ["%FF/B", "A/%FF"] {
            let request = Request::builder().method(method)
                .uri(format!("/api/v1/collaboration/edges/directed/{pair}{suffix}"))
                .header("Authorization", "Bearer fixture-admin")
                .header("x-request-id", "bad-path").body(Body::empty()).unwrap();
            let response = app.clone().oneshot(request).await.unwrap();
            assert_eq!(response.status(), 400);
            assert_eq!(response.headers()["content-type"], "application/json");
            let body: Value = serde_json::from_slice(&to_bytes(response.into_body(), usize::MAX).await.unwrap()).unwrap();
            assert_eq!(body["request_id"], "bad-path");
            assert_eq!(body["data"]["error_code"], "invalid_request");
        }
    }
    assert!(service.0.lock().unwrap().is_empty());
}

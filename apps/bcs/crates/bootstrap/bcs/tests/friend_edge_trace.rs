//! HTTP -> real friend application -> Connect -> SQLite DAL attribution.
//! Reuse existing HTTP noops and SQLite schema; no production path is mocked
//! between the friend route, application facade, Connect service and edge store.
#![allow(dead_code, clippy::unwrap_used, clippy::expect_used)]
use std::sync::Arc;
use axum::{Router, body::Body, http::Request, middleware};
use bcs_api_http::ApiState;
use bcs_app_invitation::{InvitationFriendshipServiceConfig, InvitationFriendshipServiceImpl};
use bcs_edge_permission::{DbConnectService, EdgeConnectFriendService};
use bcs_network_tracing::HttpServerTraceId;
use bcs_service_api::{BotCapabilities, BotRegistryCoreService, application::ConnectService};
use bcs_service_api::application::v1::AuthenticatedBotIdentity;
use bcs_service_api::port::{NoopFriendAuthSyncPort, NoopFriendConnectNotificationPort};
use bcs_service_api::types::edge_log::{current_edge_log_context, EdgeLogContext};
use bcs_services_container::Services;
use serde_json::{Value, json};
use tower::ServiceExt;
#[path = "../../../adapters/http/bcs-api-http/tests/friendship_routes/fixtures.rs"]
mod http_fixture;
#[path = "../../../services/bcs-edge-permission/tests/support/friend_auth.rs"]
mod db_fixture;

#[derive(Clone, Copy)]
enum Ingress { ExtensionOnly, NetworkProvider, Absent }
impl Ingress {
    fn expected(self, request: &str) -> String {
        match self { Self::ExtensionOnly => format!("http-{request}"), Self::NetworkProvider => format!("network-{request}"), Self::Absent => "missing".into() }
    }
    fn wrap(self, app: Router) -> Router {
        match self {
            // Reproduce the legacy OTel ingress shape: an extension but no
            // bcs_tracing_api ambient provider/correlation. A copy at HTTP
            // alone would not pass the DAL assertions below.
            Self::ExtensionOnly => app.layer(middleware::from_fn(|mut req: axum::extract::Request, next: middleware::Next| async move {
                assert!(bcs_tracing_api::current_log_correlation().is_none());
                let id = format!("http-{}", req.headers()["x-request-id"].to_str().unwrap());
                req.extensions_mut().insert(HttpServerTraceId(id));
                next.run(req).await
            })),
            Self::NetworkProvider => app.layer(middleware::from_fn_with_state(
                bcs_network_tracing::HttpServerFilter::default(), bcs_network_tracing::http_server)),
            Self::Absent => app,
        }
    }
}
struct TraceProvider;
struct Completion;
impl bcs_tracing_api::Record for Completion {
    fn finish(self: Box<Self>, _: bcs_tracing_api::Outcome, _: Option<u64>) {}
}
impl bcs_tracing_api::NetworkTracer for TraceProvider {
    fn start(&self, _: &bcs_tracing_api::RequestInfo<'_>, incoming: &bcs_tracing_api::Carrier, _: bcs_tracing_api::ParentContext<'_>) -> bcs_tracing_api::StartedTrace {
        let request = incoming.iter().find(|(k, _)| k == "x-request-id").unwrap().1.clone();
        bcs_tracing_api::StartedTrace { context: Arc::new(format!("network-{request}")), headers: vec![], remove_headers: vec![], record: Box::new(Completion) }
    }
    fn log_correlation(&self, context: &bcs_tracing_api::Context) -> Option<bcs_tracing_api::LogCorrelation> {
        bcs_tracing_api::LogCorrelation::new("traceId", context.downcast_ref::<String>()?, "spanId", "test-span")
    }
}
struct Fixture { connect: Arc<dyn ConnectService>, registry: Arc<dyn BotRegistryCoreService> }
impl Fixture {
    async fn new() -> Self {
        let (edges, profiles, requests, bots, db) = db_fixture::assemble().await;
        let registry = Arc::new(bcs_bot::core::BotCore::memory());
        for (bot, strategy) in [("A", "OPEN"), ("B", "APPROVAL"), ("C", "OPEN")] {
            db_fixture::seed_bot(&db, bot, strategy).await;
            registry.register(bot.into(), BotCapabilities { visibility: "protected".into(), ..Default::default() }).await.unwrap();
        }
        let connect = Arc::new(DbConnectService::new(edges, profiles, requests, bots, None,
            Arc::new(NoopFriendConnectNotificationPort), Arc::new(NoopFriendAuthSyncPort), "dev".into()));
        Self { connect, registry }
    }
    fn legacy(&self, actor: &str, ingress: Ingress) -> Router {
        let mut services = Services::noop();
        services.friend_use_cases = Arc::new(EdgeConnectFriendService::new(self.connect.clone(), self.registry.clone()));
        let chain = Arc::new(bcs_auth_api::AuthPluginChain::new(vec![Box::new(bcs_auth_local::StaticAuthPlugin::with_principal(
            bcs_auth_api::AuthPrincipal { bot_uuid: Some(actor.into()), ..Default::default() }))]));
        ingress.wrap(bcs_http::router::build_router(bcs_http::state::HttpAppState::new(services).with_auth_chain(chain, Default::default())))
    }
    fn v1(&self, actor: &str, ingress: Ingress) -> Router {
        let services = Services::noop();
        let invite = Arc::new(bcs_group::application::invite::InviteServiceImpl {
            registry: self.registry.clone(), group: services.group.clone(), session: services.session_management.clone(),
            system_message: services.system_message.clone(), token_secret: Vec::new(), default_ttl_seconds: 60,
            base_url: None, group_link_url: None, session_link_url: None, bot_authority: None,
        });
        let facade = Arc::new(InvitationFriendshipServiceImpl::new(services.friend.clone(), services.friend_use_cases.clone(),
            services.group.clone(), services.session_management.clone(), self.registry.clone(), invite, Vec::new(),
            InvitationFriendshipServiceConfig { default_ttl_seconds: 60 }).with_friend_connection_service(self.connect.clone()));
        let mut caller = http_fixture::caller();
        caller.user = None;
        caller.bot = Some(AuthenticatedBotIdentity { bot_uuid: actor.into(), owner_id: "not-the-caller".into(), app_id: 1, agent_code: "test".into() });
        ingress.wrap(bcs_api_http::router(ApiState::new(Arc::new(http_fixture::NoopGroupService), Arc::new(http_fixture::NoopSessionService),
            Arc::new(http_fixture::NoopSessionMessageService), Arc::new(http_fixture::NoopInvitationService), Arc::new(http_fixture::NoopRegisterService),
            facade.clone(), Arc::new(http_fixture::HeaderVerifier { caller })).with_friend_connection_service(facade)))
    }
}
async fn call(app: &Router, method: &str, path: &str, id: &str, body: Value, ingress: Ingress) -> Value {
    let req = Request::builder().method(method).uri(path).header("content-type", "application/json")
        .header("x-test-auth", "yes").header("x-request-id", id)
        .header("x-trace-id", "raw-header-must-not-win")
        .header("authorization", "Bearer do-not-log-token")
        .body(Body::from(body.to_string())).unwrap();
    let response = app.clone().oneshot(req).await.unwrap();
    let status = response.status();
    let body = http_fixture::response_json(response).await;
    assert!(status.is_success(), "{path}: {status}: {body}");
    if path.starts_with("/openapi") {
        assert_eq!(body["request_id"], id);
        match ingress { Ingress::Absent => assert!(body.get("traceId").is_none()), _ => assert_eq!(body["traceId"], ingress.expected(id)) }
    }
    assert_eq!(current_edge_log_context(), EdgeLogContext::default());
    body
}
async fn exercise(ingress: Ingress) {
    let fx = Fixture::new().await;
    let a = fx.v1("A", ingress); let b = fx.v1("B", ingress);
    let legacy_a = fx.legacy("A", ingress); let legacy_b = fx.legacy("B", ingress);
    let prefix = "/openapi/v1/collaboration/friend-connections";
    let (_, events) = bcs_test_support::capture_request_logs("capture", async {
        let pending = call(&a, "POST", &format!("{prefix}/requests"), "create", json!({"to_actor":{"type":"bot","id":"B"}}), ingress).await;
        assert_eq!(pending["data"]["status"], "pending");
        let id = pending["data"]["request_ids"][0].as_str().unwrap();
        call(&b, "POST", &format!("{prefix}/requests/{id}/accept"), "accept", json!({}), ingress).await;
        call(&a, "DELETE", &format!("{prefix}?target_actor_type=bot&target_actor_id=B"), "revoke", json!({}), ingress).await;
        let pending = call(&legacy_a, "POST", "/friends/request", "legacy-create", json!({"to_bot":"B"}), ingress).await;
        let id = pending["data"]["id"].as_str().unwrap();
        call(&legacy_b, "POST", &format!("/friends/requests/{id}/accept"), "legacy-accept", json!({}), ingress).await;
        call(&a, "DELETE", &format!("{prefix}?target_actor_type=bot&target_actor_id=B"), "second-revoke", json!({}), ingress).await;
        call(&legacy_a, "POST", "/friends/request", "legacy-auto", json!({"to_bot":"C"}), ingress).await;
        // Rejection and cancellation have no edge write: do not invent one.
        let pending = call(&legacy_a, "POST", "/friends/request", "reject-create", json!({"to_bot":"B"}), ingress).await;
        call(&legacy_b, "POST", &format!("/friends/requests/{}/reject", pending["data"]["id"].as_str().unwrap()), "reject", json!({}), ingress).await;
        let pending = call(&a, "POST", &format!("{prefix}/requests"), "cancel-create", json!({"to_actor":{"type":"bot","id":"B"}}), ingress).await;
        call(&a, "POST", &format!("{prefix}/requests/{}/cancel", pending["data"]["request_ids"][0].as_str().unwrap()), "cancel", json!({}), ingress).await;
    }).await;
    let logs: Vec<_> = events.iter().filter(|e| e["target"] == "bcs_edge_grants").collect();
    assert_eq!(logs.len(), 10, "{logs:?}");
    for (id, actor) in [("accept", "B"), ("revoke", "A"), ("legacy-accept", "B"), ("second-revoke", "A"), ("legacy-auto", "A")] {
        let records: Vec<_> = logs.iter().filter(|e| e["fields"]["request_id"] == id).collect();
        assert_eq!(records.len(), 2, "{id}: {logs:?}");
        for record in records {
            let f = &record["fields"];
            assert_eq!(f["traceId"], ingress.expected(id));
            assert_eq!(f["actor_id"], actor);
            assert_eq!(f["caller_type"], "bot");
            assert_eq!(f["providerId"], "missing");
            assert!(!record.to_string().contains("do-not-log"));
            assert!(!record.to_string().contains("raw-header-must-not-win"));
        }
    }
}
#[tokio::test]
async fn extension_only_ingress_reaches_actual_friend_writers() {
    bcs_tracing_api::with_provider(None, exercise(Ingress::ExtensionOnly)).await;
}
#[tokio::test]
async fn network_ingress_matches_response_and_actual_friend_writers() {
    bcs_tracing_api::with_provider(Some(Arc::new(TraceProvider)), exercise(Ingress::NetworkProvider)).await;
}
#[tokio::test]
async fn no_trace_source_remains_missing_despite_raw_headers() {
    bcs_tracing_api::with_provider(None, exercise(Ingress::Absent)).await;
}

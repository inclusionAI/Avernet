use super::fixtures::*;
use std::sync::Arc;
use bcs_service_api::types::edge_log::{EdgeLogContext, EdgeLogSubject, current_edge_log_context};
use serde_json::json;
use bcs_network_tracing::HttpServerTraceId;
use tower::ServiceExt;

fn assert_context(context: &EdgeLogContext, request_id: &str) {
    assert_eq!(context.request_id(), request_id);
    assert_eq!(context.subject, Some(EdgeLogSubject::User("staff-1".into())));
    assert_eq!(context.actor_id(), "human_staff-1");
    assert_eq!(context.caller_type(), "user");
    assert_eq!(context.provider_id(), "missing");
}

#[tokio::test]
async fn all_v1_friend_mutations_use_authenticated_user_not_managed_bot_or_headers() {
    let connections = Arc::new(FakeFriendConnectionService::default());
    let app = openapi_test_router(connections.clone());
    let prefix = "/openapi/v1/collaboration";
    for (method, path, body) in [
        ("POST", "/friend-connections/requests", json!({"from_actor":{"type":"bot","id":"managed-bot"},"to_actor":{"type":"bot","id":"target"}})),
        ("POST", "/friend-connections/requests/persisted-request/accept", json!({})),
        ("POST", "/friend-connections/requests/persisted-request/reject", json!({"reason":"no"})),
        ("POST", "/friend-connections/requests/persisted-request/cancel", json!({})),
        ("DELETE", "/friend-connections?actor_type=bot&actor_id=managed-bot&target_actor_type=bot&target_actor_id=target", json!({})),
    ] {
        let mut request = authenticated_request(method, &format!("{prefix}{path}"), body);
        request.extensions_mut().insert(HttpServerTraceId("trace-from-ingress".into()));
        for (key, value) in [("actor", "forged-bot"), ("providerid", "forged-provider"), ("authorization", "Bearer secret-marker"), ("cookie", "secret-cookie")] {
            request.headers_mut().insert(key, value.parse().expect("header"));
        }
        let response = app.clone().oneshot(request).await.expect("response");
        assert!(response.status().is_success(), "{path}: {}", response.status());
        let response = response_json(response).await;
        assert_context(connections.log_contexts.lock().expect("context").last().expect("captured"), response["request_id"].as_str().expect("request ID"));
        assert_eq!(response["traceId"], "trace-from-ingress");
        assert_eq!(connections.log_contexts.lock().unwrap().last().unwrap().trace_id.as_deref(), Some("trace-from-ingress"));
        assert_eq!(current_edge_log_context(), EdgeLogContext::default());
    }
    assert_eq!(connections.log_contexts.lock().expect("contexts").len(), 5);

    let friendships = Arc::new(FakeFriendshipService::default());
    let app = test_router(friendships.clone());
    for (method, path, body) in [
        ("POST", "/bots/managed-bot/friend-requests", json!({"to_bot_uuid":"target"})),
        ("POST", "/friend-requests/persisted-request/accept", json!({})),
        ("POST", "/friend-requests/persisted-request/reject", json!({})),
        ("DELETE", "/bots/managed-bot/friendships/target", json!({})),
    ] {
        let mut request = authenticated_request(method, &format!("{prefix}{path}"), body);
        request.extensions_mut().insert(HttpServerTraceId("trace-friendship".into()));
        let response = app.clone().oneshot(request).await.expect("response");
        assert!(response.status().is_success(), "{path}");
        assert_context(friendships.log_contexts.lock().expect("contexts").last().expect("context"), "request-123");
        assert_eq!(friendships.log_contexts.lock().unwrap().last().unwrap().trace_id.as_deref(), Some("trace-friendship"));
    }
    assert_eq!(friendships.log_contexts.lock().expect("contexts").len(), 4);
}

#[tokio::test]
async fn generated_request_id_matches_envelope_and_failed_auth_cannot_set_subject() {
    let service = Arc::new(FakeFriendConnectionService::default());
    let app = openapi_test_router(service.clone());
    let mut request = authenticated_request("POST", "/openapi/v1/collaboration/friend-connections/requests/1/accept", json!({}));
    request.headers_mut().remove("x-request-id");
    request.headers_mut().insert("x-trace-id", "untrusted-trace".parse().unwrap());
    request.headers_mut().insert("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01".parse().unwrap());
    let response = response_json(app.clone().oneshot(request).await.expect("response")).await;
    let request_id = response["request_id"].as_str().expect("ID");
    assert!(!request_id.is_empty());
    assert_context(&service.log_contexts.lock().expect("contexts")[0], request_id);
    assert_eq!(service.log_contexts.lock().unwrap()[0].trace_id, None);
    assert!(response.get("traceId").is_none());
    let mut request = authenticated_request("POST", "/openapi/v1/collaboration/friend-connections/requests/1/accept", json!({}));
    request.headers_mut().remove("x-test-auth");
    assert_eq!(app.oneshot(request).await.expect("response").status(), 401);
    assert_eq!(service.log_contexts.lock().expect("contexts").len(), 1);
    assert_eq!(current_edge_log_context(), EdgeLogContext::default());
}

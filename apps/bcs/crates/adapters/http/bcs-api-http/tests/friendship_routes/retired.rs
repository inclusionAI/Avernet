//! Retirement proof (retire-legacy-friendship spec §2.1): the six superseded
//! V1 friendship operations are not mounted. An AUTHENTICATED request with a
//! legal body must answer 404 — never 401/403, which would mean the request
//! failed an auth gate instead of missing the route (a false positive).
//! The sibling friend-connections routes stay mounted on the same router so
//! the 404s cannot be explained by the collaboration nest missing wholesale.

use std::sync::Arc;

use axum::http::StatusCode;
use serde_json::{Value, json};
use tower::ServiceExt;

use super::fixtures::*;

#[tokio::test]
async fn retired_friendship_routes_are_not_mounted() {
    let app = openapi_test_router(Arc::new(FakeFriendConnectionService::default()));

    let cases: [(&str, &str, Value); 6] = [
        (
            "GET",
            "/openapi/v1/collaboration/bots/bot-1/friendships?offset=0&limit=20",
            Value::Null,
        ),
        (
            "DELETE",
            "/openapi/v1/collaboration/bots/bot-1/friendships/bot-2",
            Value::Null,
        ),
        (
            "POST",
            "/openapi/v1/collaboration/bots/bot-1/friend-requests",
            json!({"to_bot_uuid": "bot-2"}),
        ),
        (
            "GET",
            "/openapi/v1/collaboration/bots/bot-1/friend-requests?offset=0&limit=20&direction=sent",
            Value::Null,
        ),
        (
            "POST",
            "/openapi/v1/collaboration/friend-requests/req-1/accept",
            Value::Null,
        ),
        (
            "POST",
            "/openapi/v1/collaboration/friend-requests/req-1/reject",
            Value::Null,
        ),
    ];

    for (method, uri, body) in cases {
        let response = app
            .clone()
            .oneshot(authenticated_request(method, uri, body))
            .await
            .expect("retired route response");
        assert_eq!(
            response.status(),
            StatusCode::NOT_FOUND,
            "{method} {uri}: an authenticated caller must get 404 from the \
             unmounted route (401/403/2xx would mean the retirement did not \
             take effect or the test measures the wrong gate)",
        );
    }
}

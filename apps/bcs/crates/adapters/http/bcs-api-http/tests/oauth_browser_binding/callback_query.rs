use super::{json_body, send, test_router};
use axum::body::Body;
use axum::http::{header, Request, StatusCode};

#[tokio::test]
async fn callback_without_state_returns_invalid_state_envelope() {
    let (app, _, _) = test_router("https://bcs.example.com/openapi/v1/auth", None);
    let request = Request::get("/openapi/v1/auth/callback/mocked?code=placeholder")
        .header("x-request-id", "missing-state")
        .body(Body::empty())
        .expect("callback request");

    let mut response = send(&app, request).await;
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = json_body(&mut response).await;
    assert_eq!(response.headers()[header::CONTENT_TYPE], "application/json");
    assert_eq!(response.headers()[header::CACHE_CONTROL], "no-store");
    assert_eq!(body["code"], 40_000);
    assert_eq!(body["data"]["error_code"], "invalid_state");
    assert_eq!(body["request_id"], "missing-state");
    assert!(!response.headers().contains_key(header::SET_COOKIE));
}

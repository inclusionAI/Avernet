use axum::{body::Body, http::{Request, StatusCode}};
use bcs_http::{router::build_router, state::HttpAppState};
use bcs_services_container::Services;
use tower::ServiceExt;

#[tokio::test]
async fn unversioned_friend_connection_routes_are_not_mounted() {
    let app = build_router(HttpAppState::new(Services::noop()));
    for (method, suffix) in [
        ("POST", "/requests"), ("GET", "/requests"),
        ("POST", "/requests/1/accept"), ("POST", "/requests/1/reject"),
        ("POST", "/requests/1/cancel"), ("DELETE", "/peer"), ("GET", ""),
    ] {
        let request = Request::builder().method(method)
            .uri(format!("/collaboration/friend-connections{suffix}"))
            .body(Body::empty()).unwrap();
        let response = app.clone().oneshot(request).await.unwrap();
        assert_eq!(response.status(), StatusCode::NOT_FOUND, "{method} {suffix}");
    }
}

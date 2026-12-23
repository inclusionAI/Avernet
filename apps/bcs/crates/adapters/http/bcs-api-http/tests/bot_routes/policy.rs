//! Dedicated Owner-only policy routes.
//!
//! Every request goes through the shared protected router (Principal
//! verification + collaboration prefix). The suite pins the success envelope,
//! the strict raw-byte PATCH matrix (no service calls on rejected bodies),
//! the status mapping, the explicit HEAD override, and that ordinary Bot
//! routes never touch the policy service.

use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use axum::body::{Body, to_bytes};
use axum::http::{Request, StatusCode};
use bcs_api_http::{ApiState, router};
use bcs_service_api::application::v1::bot_policy::{
    BotPolicyService, BotPolicyView, GetBotPolicy, PatchBotPolicy,
};
use bcs_service_api::application::v1::ApplicationError;
use serde_json::{Value, json};
use tower::ServiceExt;

use super::fixtures::*;

const POLICY: &str = "/openapi/v1/collaboration/bots/bot-1/policy";

#[derive(Clone, Copy, Default)]
enum Mode {
    #[default]
    Ok,
    Forbidden,
    NotFound,
    Conflict,
    Internal,
}

#[derive(Default)]
struct FakeBotPolicyService {
    mode: Mutex<Mode>,
    gets: Mutex<Vec<GetBotPolicy>>,
    patches: Mutex<Vec<PatchBotPolicy>>,
}

impl FakeBotPolicyService {
    fn with_mode(mode: Mode) -> Arc<Self> {
        Arc::new(Self {
            mode: Mutex::new(mode),
            ..Default::default()
        })
    }

    fn get_count(&self) -> usize {
        self.gets.lock().expect("gets").len()
    }

    fn patch_count(&self) -> usize {
        self.patches.lock().expect("patches").len()
    }
}

fn error_for(mode: Mode) -> Option<ApplicationError> {
    match mode {
        Mode::Ok => None,
        Mode::Forbidden => Some(ApplicationError::forbidden("owner role required")),
        Mode::NotFound => Some(ApplicationError::not_found(
            "bot_not_found",
            "Bot 'bot-1' was not found",
        )),
        Mode::Conflict => Some(ApplicationError::conflict(
            "conflict",
            "The bot policy changed concurrently",
        )),
        Mode::Internal => Some(ApplicationError::internal("policy storage unavailable")),
    }
}

#[async_trait]
impl BotPolicyService for FakeBotPolicyService {
    async fn get_policy(
        &self,
        query: GetBotPolicy,
    ) -> Result<BotPolicyView, ApplicationError> {
        self.gets.lock().expect("gets").push(query.clone());
        let mode = *self.mode.lock().expect("mode");
        if let Some(error) = error_for(mode) {
            return Err(error);
        }
        Ok(BotPolicyView {
            bot_id: query.bot_id,
            allow_public_workflow_usage: true,
        })
    }

    async fn patch_policy(
        &self,
        command: PatchBotPolicy,
    ) -> Result<BotPolicyView, ApplicationError> {
        self.patches.lock().expect("patches").push(command.clone());
        let mode = *self.mode.lock().expect("mode");
        if let Some(error) = error_for(mode) {
            return Err(error);
        }
        Ok(BotPolicyView {
            bot_id: command.bot_id,
            allow_public_workflow_usage: command.allow_public_workflow_usage,
        })
    }
}

fn policy_router(policy: Arc<FakeBotPolicyService>) -> axum::Router {
    router(
        ApiState::new(
            Arc::new(NoopGroupService),
            Arc::new(NoopSessionService),
            Arc::new(NoopMessageService),
            Arc::new(NoopInvitationService),
            Arc::new(NoopRegisterService),
            Arc::new(HeaderVerifier),
        )
        .with_bot_service(Arc::new(FakeBotService::default()))
        .with_bot_policy_service(policy),
    )
}

fn raw_request(method: &str, uri: &str, body: &str) -> Request<Body> {
    Request::builder()
        .method(method)
        .uri(uri)
        .header("content-type", "application/json")
        .header("x-test-auth", "yes")
        .header("x-request-id", "request-policy")
        .body(Body::from(body.to_string()))
        .expect("raw request")
}

async fn response_text(response: axum::response::Response) -> String {
    let bytes = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("read response body");
    String::from_utf8(bytes.to_vec()).expect("utf-8 body")
}

#[tokio::test]
async fn policy_get_and_patch_return_the_dedicated_view() {
    let policy = FakeBotPolicyService::with_mode(Mode::Ok);
    let app = policy_router(policy.clone());

    let get = app
        .clone()
        .oneshot(request("GET", POLICY, Value::Null))
        .await
        .expect("policy GET");
    assert_eq!(get.status(), StatusCode::OK);
    assert_eq!(get.headers()["cache-control"], "no-store");
    let get_body = response_json(get).await;
    assert_eq!(get_body["code"], 20_000);
    assert_eq!(get_body["message"], "OK");
    assert_eq!(get_body["request_id"], "request-bot");
    assert_eq!(
        get_body["data"],
        json!({"bot_id": "bot-1", "allow_public_workflow_usage": true})
    );
    assert_eq!(policy.get_count(), 1);
    assert_eq!(
        policy.gets.lock().expect("gets")[0].caller.user.as_ref().map(|u| u.id.as_str()),
        Some("staff-1"),
        "the verified Human caller reaches the application service"
    );

    let patch = app
        .clone()
        .oneshot(request(
            "PATCH",
            POLICY,
            json!({"allow_public_workflow_usage": false}),
        ))
        .await
        .expect("policy PATCH");
    assert_eq!(patch.status(), StatusCode::OK);
    assert_eq!(patch.headers()["cache-control"], "no-store");
    assert_eq!(
        response_json(patch).await["data"],
        json!({"bot_id": "bot-1", "allow_public_workflow_usage": false})
    );
    assert_eq!(policy.patch_count(), 1);
    assert_eq!(
        policy.patches.lock().expect("patches")[0].bot_id,
        "bot-1"
    );
    assert!(
        !policy.patches.lock().expect("patches")[0].allow_public_workflow_usage
    );
}

#[tokio::test]
async fn policy_rejects_every_invalid_patch_body_without_calling_the_service() {
    let policy = FakeBotPolicyService::with_mode(Mode::Ok);
    let app = policy_router(policy.clone());

    let bodies = [
        ("array", "[]"),
        ("single true array", "[true]"),
        ("single false array", "[false]"),
        ("empty object", "{}"),
        (
            "duplicate key",
            r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#,
        ),
        (
            "unknown key",
            r#"{"allow_public_workflow_usage":true,"surprise":false}"#,
        ),
        (
            "mixed ordinary field",
            r#"{"allow_public_workflow_usage":true,"name":"renamed"}"#,
        ),
        ("number", "1"),
        ("string", "\"true\""),
        ("null", "null"),
        ("boolean value", "true"),
        ("wrong field type", r#"{"allow_public_workflow_usage":"true"}"#),
        ("numeric field", r#"{"allow_public_workflow_usage":1}"#),
        ("empty body", ""),
    ];
    for (label, body) in bodies {
        let response = app
            .clone()
            .oneshot(raw_request("PATCH", POLICY, body))
            .await
            .unwrap_or_else(|error| panic!("{label}: request failed: {error}"));
        assert_eq!(
            response.status(),
            StatusCode::BAD_REQUEST,
            "{label} must be rejected"
        );
        let payload = response_json(response).await;
        assert_eq!(payload["code"], 40_000, "{label}");
        assert_eq!(payload["data"]["error_code"], "invalid_request", "{label}");
    }
    assert_eq!(
        policy.patch_count(),
        0,
        "rejected bodies never reach the application service"
    );
    assert_eq!(policy.get_count(), 0);
}

#[tokio::test]
async fn policy_requires_authentication() {
    let policy = FakeBotPolicyService::with_mode(Mode::Ok);
    let app = policy_router(policy.clone());

    for (method, body) in [
        ("GET", Value::Null),
        ("PATCH", json!({"allow_public_workflow_usage": true})),
    ] {
        let response = app
            .clone()
            .oneshot(anonymous_request(method, POLICY, body))
            .await
            .expect("anonymous response");
        assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    }
    assert_eq!(policy.get_count(), 0);
    assert_eq!(policy.patch_count(), 0);
}

#[tokio::test]
async fn policy_maps_application_failures_to_the_error_envelope() {
    let cases = [
        (Mode::Forbidden, StatusCode::FORBIDDEN, 40_300, "forbidden"),
        (Mode::NotFound, StatusCode::NOT_FOUND, 40_400, "bot_not_found"),
        (Mode::Conflict, StatusCode::CONFLICT, 40_900, "conflict"),
        (
            Mode::Internal,
            StatusCode::INTERNAL_SERVER_ERROR,
            50_000,
            "internal_error",
        ),
    ];
    for (mode, status, code, error_code) in cases {
        let app = policy_router(FakeBotPolicyService::with_mode(mode));
        let get = app
            .clone()
            .oneshot(request("GET", POLICY, Value::Null))
            .await
            .expect("policy GET");
        assert_eq!(get.status(), status);
        let body = response_json(get).await;
        assert_eq!(body["code"], code);
        assert_eq!(body["data"]["error_code"], error_code);

        let patch = app
            .clone()
            .oneshot(request(
                "PATCH",
                POLICY,
                json!({"allow_public_workflow_usage": true}),
            ))
            .await
            .expect("policy PATCH");
        assert_eq!(patch.status(), status);
    }
}

#[tokio::test]
async fn policy_mounts_no_other_methods_and_head_never_reads() {
    let policy = FakeBotPolicyService::with_mode(Mode::Ok);
    let app = policy_router(policy.clone());

    for method in ["HEAD", "POST", "PUT", "DELETE", "OPTIONS"] {
        let response = app
            .clone()
            .oneshot(raw_request(method, POLICY, ""))
            .await
            .unwrap_or_else(|error| panic!("{method}: request failed: {error}"));
        assert_eq!(
            response.status(),
            StatusCode::METHOD_NOT_ALLOWED,
            "{method} must not be mounted"
        );
        let body = response_text(response).await;
        assert!(body.is_empty(), "{method} must not write a body");
    }
    assert_eq!(
        policy.get_count(),
        0,
        "HEAD must not fall back to GET and initialize the policy"
    );
    assert_eq!(policy.patch_count(), 0);
}

#[tokio::test]
async fn policy_rejects_a_malformed_path_before_the_service() {
    let policy = FakeBotPolicyService::with_mode(Mode::Ok);
    let app = policy_router(policy.clone());

    let response = app
        .clone()
        .oneshot(raw_request(
            "GET",
            "/openapi/v1/collaboration/bots/%FF/policy",
            "",
        ))
        .await
        .expect("malformed path response");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert_eq!(response_json(response).await["data"]["error_code"], "invalid_request");
    assert_eq!(policy.get_count(), 0);
}

#[tokio::test]
async fn unwired_policy_service_is_an_internal_error_never_a_default() {
    let app = router(
        ApiState::new(
            Arc::new(NoopGroupService),
            Arc::new(NoopSessionService),
            Arc::new(NoopMessageService),
            Arc::new(NoopInvitationService),
            Arc::new(NoopRegisterService),
            Arc::new(HeaderVerifier),
        )
        .with_bot_service(Arc::new(FakeBotService::default())),
    );

    let response = app
        .oneshot(request("GET", POLICY, Value::Null))
        .await
        .expect("unwired policy response");
    assert_eq!(response.status(), StatusCode::INTERNAL_SERVER_ERROR);
    assert_eq!(
        response_json(response).await["data"]["error_code"],
        "internal_error"
    );
}

#[tokio::test]
async fn ordinary_bot_routes_never_touch_the_policy_service() {
    let policy = FakeBotPolicyService::with_mode(Mode::Ok);
    let app = policy_router(policy.clone());

    let get = app
        .clone()
        .oneshot(request("GET", "/openapi/v1/collaboration/bots/bot-1", Value::Null))
        .await
        .expect("ordinary Bot GET");
    assert_eq!(get.status(), StatusCode::OK);

    let patch = app
        .clone()
        .oneshot(request(
            "PATCH",
            "/openapi/v1/collaboration/bots/bot-1",
            json!({"name": "Renamed"}),
        ))
        .await
        .expect("ordinary Bot PATCH");
    assert_eq!(patch.status(), StatusCode::OK);

    let mine = app
        .clone()
        .oneshot(request(
            "GET",
            "/openapi/v1/collaboration/bots/mine",
            Value::Null,
        ))
        .await
        .expect("mine");
    assert_eq!(mine.status(), StatusCode::OK);

    assert_eq!(
        policy.get_count(),
        0,
        "ordinary Bot GET and mine never read the policy"
    );
    assert_eq!(
        policy.patch_count(),
        0,
        "ordinary Bot PATCH never reads or writes the policy"
    );
}

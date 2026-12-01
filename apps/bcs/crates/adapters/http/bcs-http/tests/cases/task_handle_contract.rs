use async_trait::async_trait;
use axum::{body::{Body, to_bytes}, http::{Request, StatusCode}};
use bcs_service_api::{MessageFlowService, ServiceResult, TaskHandleStatus as S, TaskHandleView as View};
use std::sync::Arc;
use tower::ServiceExt;

struct Flow { cancel_storage_failure: bool }
#[async_trait]
impl MessageFlowService for Flow {
    async fn handle_bot_event(&self, _: bcs_service_api::BotEventCommand) -> ServiceResult<bcs_service_api::BotEventOutcome> { unreachable!() }
    async fn handle_group_callback(&self, _: bcs_service_api::GroupCallbackCommand) -> ServiceResult<bcs_service_api::GroupCallbackOutcome> { unreachable!() }
    async fn handle_chat_abort(&self, _: bcs_service_api::ChatAbortCommand) -> ServiceResult<bcs_service_api::ChatAbortOutcome> { unreachable!() }
    async fn register_task_run_alias(&self, _: &str, _: &str, _: &str) -> ServiceResult<bcs_service_api::TaskRunAliasRegistration> { unreachable!() }
    async fn handle_task_dispatch(&self, _: bcs_service_api::TaskDispatchCommand) -> ServiceResult<bcs_service_api::TaskDispatchOutcome> { unreachable!() }
    async fn handle_task_complete(&self, _: bcs_service_api::TaskCompleteCommand) -> ServiceResult<bcs_service_api::TaskCompleteOutcome> { unreachable!() }
    async fn handle_web_send(&self, _: bcs_service_api::WebSendCommand) -> ServiceResult<bcs_service_api::WebSendOutcome> { unreachable!() }
    async fn dispatch_session_task(&self, cmd: bcs_service_api::DirectTaskDispatchCommand) -> ServiceResult<bcs_service_api::DirectTaskDispatchOutcome> {
        use bcs_service_api::{ServiceError as E, CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER as CALLER};
        assert!(cmd.caller_actor_id.is_none());
        match cmd.target_bot.as_str() {
            "missing-session" => Err(E::SessionNotFound("missing".into())),
            "missing-worker" => Err(E::BotNotFound("missing".into())),
            "muted" => Err(E::InvalidOperation { message:"muted".into(), request_id:None }),
            "caller" => Err(E::Forbidden(format!("{CALLER}: use event stream"))),
            "blocked" => Err(E::Forbidden("policy".into())),
            "offline" => Err(E::InternalError("control plane unavailable".into())),
            _ => Ok(bcs_service_api::DirectTaskDispatchOutcome { task_id: "12345678-1234-4123-8123-123456789abc".into(), task_ref: "T-12345678".into(), status: "queued".into() }),
        }
    }
    async fn task_status(&self, refs: Vec<String>) -> ServiceResult<Vec<View>> {
        assert_eq!(refs.len(), 1);
        Ok(vec![View::new(refs[0].clone(), S::NotFound)])
    }
    async fn cancel_task(&self, reference: String, reason: String) -> ServiceResult<View> {
        assert_eq!(reason, "please stop");
        if self.cancel_storage_failure {
            return Err(bcs_service_api::ServiceError::InternalError("task cancellation persistence failed".into()));
        }
        Ok(View::new(reference, S::Unknown))
    }
}

#[tokio::test]
async fn task_http_contract_is_minimal_and_does_not_treat_absence_as_stop() {
    for (path, input, expected) in [
        ("/tasks/status", serde_json::json!({"intent_ids":["T-1234abcd"]}), serde_json::json!({"tasks":[{"ref":"T-1234abcd","status":"not_found"}]})),
        ("/tasks/status", serde_json::json!({"task_refs":["12345678-1234-4123-8123-123456789abc"]}), serde_json::json!({"tasks":[{"ref":"12345678-1234-4123-8123-123456789abc","status":"not_found"}]})),
        ("/tasks/cancel", serde_json::json!({"task_ref":"12345678-1234-4123-8123-123456789abc","reason":"please stop"}), serde_json::json!({"ref":"12345678-1234-4123-8123-123456789abc","status":"unknown"})),
        ("/tasks/cancel", serde_json::json!({"intent_id":"T-1234abcd","reason":"please stop"}), serde_json::json!({"ref":"T-1234abcd","status":"unknown"})),
    ] {
        let mut services = bcs_services_container::Services::noop();
        services.message_flow = Arc::new(Flow { cancel_storage_failure:false });
        let app = bcs_http::router::build_router(bcs_http::state::HttpAppState::new(services));
        let response = app.oneshot(Request::builder().method("POST").uri(path)
            .header("content-type", "application/json").body(Body::from(input.to_string())).unwrap()).await.unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        assert_eq!(serde_json::from_slice::<serde_json::Value>(&body).unwrap(), expected);
    }
}

#[tokio::test]
async fn cancellation_storage_errors_return_service_unavailable() {
    let mut services = bcs_services_container::Services::noop();
    services.message_flow = Arc::new(Flow { cancel_storage_failure:true });
    let app = bcs_http::router::build_router(bcs_http::state::HttpAppState::new(services));
    let response = app.oneshot(Request::builder().method("POST").uri("/tasks/cancel")
        .header("content-type", "application/json")
        .body(Body::from(serde_json::json!({"task_ref":"T-1234abcd","reason":"please stop"}).to_string())).unwrap()).await.unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
}

#[tokio::test]
async fn dispatch_distinguishes_the_caller_gate_from_policy_and_storage_faults() {
    use bcs_service_api::CALLER_IDENTITY_REQUIRES_AUTHENTICATED_CALLER as CALLER;
    let mut services = bcs_services_container::Services::noop();
    services.message_flow = Arc::new(Flow { cancel_storage_failure:false });
    let app = bcs_http::router::build_router(bcs_http::state::HttpAppState::new(services));
    for (target, status, code) in [("owner",200,""), ("missing-session",404,"session_not_found"), ("missing-worker",404,"bot_not_found"), ("muted",400,"invalid_operation"), ("caller",403,CALLER), ("blocked",403,"forbidden"), ("offline",503,"task_dispatch_unavailable"), ("unknown-field",400,"invalid_request")] {
        let mut body = serde_json::json!({"session_id":"g:s","target_bot":target,"message":"test"});
        if target == "unknown-field" { body["caller_actor_id"] = "manager".into(); }
        let response = app.clone().oneshot(Request::post("/tasks/dispatch").header("content-type","application/json")
            .body(Body::from(body.to_string())).unwrap()).await.unwrap();
        assert_eq!(response.status().as_u16(), status);
        let result: serde_json::Value = serde_json::from_slice(&to_bytes(response.into_body(),4096).await.unwrap()).unwrap();
        if status == 200 {
            assert_eq!(result, serde_json::json!({"task_id":"12345678-1234-4123-8123-123456789abc","task_ref":"T-12345678","status":"queued"}));
        } else {
            assert_eq!(result["error"],code);
            assert!(result["message"].is_string());
        }
    }
}

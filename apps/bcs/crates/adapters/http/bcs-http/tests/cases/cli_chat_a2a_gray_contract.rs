use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use bcs_config_api::{
    CliChatA2aGrayBotsSource, CliChatA2aGrayMode, CliChatA2aGrayPolicyView,
    normalize_gray_bot_uuids,
};
use bcs_http::{
    router::build_router,
    service_key::{ApiKeyEntry, ApiKeyRegistry, sha256_hex},
    state::HttpAppState,
};
use bcs_service_api::{CliChatA2aGrayPolicyPort, ServiceResult};
use bcs_message_flow::CliChatA2aGrayAdmin;
use bcs_services_container::Services;
use tower::ServiceExt;

struct FakeGrayPolicy {
    mode: CliChatA2aGrayMode,
    defaults: Vec<String>,
    override_state: Mutex<Option<(Vec<String>, String, i64)>>,
}

impl FakeGrayPolicy {
    fn new(mode: CliChatA2aGrayMode, defaults: Vec<String>) -> Self {
        Self {
            mode,
            defaults: normalize_gray_bot_uuids(defaults),
            override_state: Mutex::new(None),
        }
    }

    fn current_view(&self) -> CliChatA2aGrayPolicyView {
        let guard = self.override_state.lock().unwrap();
        match guard.as_ref() {
            Some((bots, by, at)) => CliChatA2aGrayPolicyView {
                mode: self.mode,
                bot_uuids: bots.clone(),
                source: CliChatA2aGrayBotsSource::Cache,
                updated_by: Some(by.clone()),
                updated_at_ms: Some(*at),
            },
            None => CliChatA2aGrayPolicyView {
                mode: self.mode,
                bot_uuids: self.defaults.clone(),
                source: CliChatA2aGrayBotsSource::Config,
                updated_by: None,
                updated_at_ms: None,
            },
        }
    }
}

#[async_trait]
impl CliChatA2aGrayPolicyPort for FakeGrayPolicy {
    fn mode(&self) -> CliChatA2aGrayMode {
        self.mode
    }

    async fn matches_bot(&self, target_bot_id: &str) -> bool {
        match self.mode {
            CliChatA2aGrayMode::Disable => false,
            CliChatA2aGrayMode::All => true,
            CliChatA2aGrayMode::Gray => self
                .current_view()
                .bot_uuids
                .iter()
                .any(|id| id == target_bot_id),
        }
    }

    async fn get_policy(&self) -> ServiceResult<CliChatA2aGrayPolicyView> {
        Ok(self.current_view())
    }

    async fn replace_gray_bots(
        &self,
        bot_uuids: Vec<String>,
        updated_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView> {
        let normalized = normalize_gray_bot_uuids(bot_uuids);
        *self.override_state.lock().unwrap() = Some((normalized, updated_by, 12345));
        Ok(self.current_view())
    }

    async fn clear_gray_bots_override(
        &self,
        _cleared_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView> {
        *self.override_state.lock().unwrap() = None;
        Ok(self.current_view())
    }
}

struct ContractAuth;

#[async_trait]
impl bcs_auth_api::AuthPlugin for ContractAuth {
    fn can_authenticate(&self, _: &axum::http::HeaderMap) -> bool {
        true
    }
    fn priority(&self) -> u8 {
        10
    }
    fn name(&self) -> &'static str {
        "contract_auth"
    }
    async fn authenticate(
        &self,
        headers: &axum::http::HeaderMap,
    ) -> Result<Option<bcs_auth_api::AuthPrincipal>, bcs_auth_api::AuthError> {
        if headers.get("Authorization").and_then(|v| v.to_str().ok()) == Some("Bearer bot-token") {
            let mut principal = bcs_auth_api::AuthPrincipal::new(bcs_auth_api::AuthSource::SessionToken);
            principal.bot_uuid = Some("bot".into());
            return Ok(Some(principal));
        }
        let staff_no = match headers.get("Cookie").and_then(|v| v.to_str().ok()) {
            Some("session=human-ok") => Some("operator"),
            Some("session=viewer") => Some("viewer"),
            _ => None,
        };
        if let Some(staff_no) = staff_no {
            let mut principal = bcs_auth_api::AuthPrincipal::new(bcs_auth_api::AuthSource::Cookie);
            principal.user_id = Some(staff_no.into());
            return Ok(Some(principal));
        }
        Ok(None)
    }
}

fn router_with_policy(policy: Arc<FakeGrayPolicy>) -> axum::Router {
    let admin: Arc<dyn bcs_service_api::CliChatA2aGrayAdminService> =
        Arc::new(CliChatA2aGrayAdmin::new(policy, ["operator".to_owned()].into()));
    build_router(
        HttpAppState::new(Services::noop())
            .with_cli_chat_a2a_gray_admin(Some(admin))
            .with_auth_chain(
                Arc::new(bcs_auth_api::AuthPluginChain::new(vec![Box::new(
                    ContractAuth,
                )])),
                Default::default(),
            )
            .with_service_api_keys(Arc::new(ApiKeyRegistry::new(vec![ApiKeyEntry {
                name: "service-admin".into(),
                sha256: sha256_hex("service-key"),
                bound_groups: vec![],
            }]))),
    )
}

#[tokio::test]
async fn admin_endpoints_enforce_human_auth_and_update_only_gray_bots() {
    let policy = Arc::new(FakeGrayPolicy::new(
        CliChatA2aGrayMode::Gray,
        vec!["bot-default".into()],
    ));

    // Only the authenticated Human identity is relevant to these routes.
    for (headers, expected) in [
        (vec![], StatusCode::UNAUTHORIZED),
        (vec![("Authorization", "Bearer bot-token")], StatusCode::FORBIDDEN),
        (vec![("X-BCS-Service-Key", "service-key")], StatusCode::UNAUTHORIZED),
        (vec![("X-Service-Credential", "service-key")], StatusCode::UNAUTHORIZED),
        (vec![("X-BCS-Service-Key", "service-key"), ("Cookie", "session=viewer")], StatusCode::OK),
        (vec![("X-Service-Credential", "unrecognized"), ("Cookie", "session=viewer")], StatusCode::OK),
    ] {
        let mut req = Request::builder()
            .uri("/admin/cli-chat-a2a-gray/policy")
            .method("GET");
        for (k, v) in &headers {
            req = req.header(*k, *v);
        }
        let resp = router_with_policy(policy.clone())
            .oneshot(req.body(Body::empty()).unwrap())
            .await
            .unwrap();
        assert_eq!(resp.status(), expected, "GET headers={headers:?}");
    }

    // Human GET returns config fallback initially
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/cli-chat-a2a-gray/policy")
                .method("GET")
                .header("Cookie", "session=human-ok")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    let view: CliChatA2aGrayPolicyView =
        serde_json::from_slice(&to_bytes(resp.into_body(), 10240).await.unwrap()).unwrap();
    assert_eq!(view.mode, CliChatA2aGrayMode::Gray);
    assert_eq!(view.source, CliChatA2aGrayBotsSource::Config);
    assert_eq!(view.bot_uuids, vec!["bot-default"]);

    // Reject attempts to mutate global `mode` via PUT (deny_unknown_fields -> 422)
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/cli-chat-a2a-gray/bots")
                .method("PUT")
                .header("Cookie", "session=human-ok")
                .header("content-type", "application/json")
                .body(Body::from(
                    serde_json::to_vec(&serde_json::json!({
                        "mode": "all",
                        "bot_uuids": ["bot-x"]
                    }))
                    .unwrap(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::UNPROCESSABLE_ENTITY);

    // Valid PUT replaces gray bot list in cache
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/cli-chat-a2a-gray/bots")
                .method("PUT")
                .header("Cookie", "session=human-ok")
                .header("content-type", "application/json")
                .body(Body::from(
                    serde_json::to_vec(&serde_json::json!({
                        "bot_uuids": [" bot-2 ", "bot-1", "bot-2"]
                    }))
                    .unwrap(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    let updated: CliChatA2aGrayPolicyView =
        serde_json::from_slice(&to_bytes(resp.into_body(), 10240).await.unwrap()).unwrap();
    assert_eq!(updated.mode, CliChatA2aGrayMode::Gray);
    assert_eq!(updated.source, CliChatA2aGrayBotsSource::Cache);
    assert_eq!(updated.bot_uuids, vec!["bot-1", "bot-2"]);
    assert_eq!(updated.updated_by.as_deref(), Some("human_operator"));

    for method in ["PUT", "DELETE"] {
        let resp = router_with_policy(policy.clone())
            .oneshot(
                Request::builder()
                    .method(method)
                    .uri("/admin/cli-chat-a2a-gray/bots")
                    .header("Cookie", "session=viewer")
                    .header("content-type", "application/json")
                    .body(Body::from(r#"{"bot_uuids":[]}"#))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::FORBIDDEN, "{method}");
        assert_eq!(policy.current_view(), updated);
    }

    // DELETE clears cache override and reverts to config default
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/cli-chat-a2a-gray/bots")
                .method("DELETE")
                .header("Cookie", "session=human-ok")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    let reverted: CliChatA2aGrayPolicyView =
        serde_json::from_slice(&to_bytes(resp.into_body(), 10240).await.unwrap()).unwrap();
    assert_eq!(reverted.source, CliChatA2aGrayBotsSource::Config);
    assert_eq!(reverted.bot_uuids, vec!["bot-default"]);
}

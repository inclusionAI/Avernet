use std::sync::Arc;

use async_trait::async_trait;
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use bcs_cache_local::InMemoryCachePlugin;
use bcs_config_api::{
    A2aGrayScene, ChatA2aGrayBotsSource, ChatA2aGrayConfig, ChatA2aGrayMode,
    ChatA2aGrayPolicyView, ChatA2aGraySceneConfig,
};
use bcs_http::{
    router::build_router,
    service_key::{ApiKeyEntry, ApiKeyRegistry, sha256_hex},
    state::HttpAppState,
};
use bcs_service_api::ChatA2aGrayPolicyPort;
use bcs_message_flow::{CacheChatA2aGrayPolicy, ChatA2aGrayAdmin};
use bcs_services_container::Services;
use tower::ServiceExt;

fn test_policy() -> Arc<CacheChatA2aGrayPolicy> {
    Arc::new(CacheChatA2aGrayPolicy::new(
        &ChatA2aGrayConfig {
            mode: ChatA2aGrayMode::Gray,
            bot_uuids: vec!["bot-default".into()],
            group: ChatA2aGraySceneConfig {
                mode: ChatA2aGrayMode::All,
                bot_uuids: vec!["group-default".into()],
            },
            ..Default::default()
        },
        Arc::new(InMemoryCachePlugin::new()), "test:", "local",
    ))
}

struct ContractAuth;

#[async_trait]
impl bcs_auth_api::AuthPlugin for ContractAuth {
    fn can_authenticate_human(&self, headers: &axum::http::HeaderMap) -> bool {
        headers.contains_key("Cookie")
    }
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

fn router_with_policy(policy: Arc<CacheChatA2aGrayPolicy>) -> axum::Router {
    let admin: Arc<dyn bcs_service_api::ChatA2aGrayAdminService> =
        Arc::new(ChatA2aGrayAdmin::new(policy, ["operator".to_owned()].into()));
    build_router(
        HttpAppState::new(Services::noop())
            .with_chat_a2a_gray_admin(Some(admin))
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
async fn invalid_scene_cannot_modify_the_legacy_direct_policy() {
    let policy = test_policy();
    let before = policy.get_policy(A2aGrayScene::DirectA2a).await.unwrap();
    for method in ["PUT", "DELETE"] {
        let resp = router_with_policy(policy.clone()).oneshot(
            Request::builder()
                .method(method)
                .uri("/admin/chat-a2a-gray/unknown/bots")
                .header("Cookie", "session=human-ok")
                .header("Content-Type", "application/json")
                .body(Body::from(r#"{"bot_uuids":[]}"#)).unwrap(),
        ).await.unwrap();
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        assert_eq!(policy.get_policy(A2aGrayScene::DirectA2a).await.unwrap(), before);
    }
}

#[tokio::test]
async fn admin_endpoints_enforce_human_auth_and_update_only_gray_bots() {
    let policy = test_policy();

    // Only the authenticated Human identity is relevant to these routes.
    for (headers, expected) in [
        (vec![], StatusCode::UNAUTHORIZED),
        (vec![("Authorization", "Bearer bot-token")], StatusCode::UNAUTHORIZED),
        (vec![("X-BCS-Bot-Token", "unknown")], StatusCode::UNAUTHORIZED),
        (vec![("Cookie", "session=viewer"), ("Authorization", "Bearer bot-token"),
              ("X-BCS-Bot-Token", "other")], StatusCode::OK),
        (vec![("X-BCS-Service-Key", "service-key")], StatusCode::UNAUTHORIZED),
        (vec![("X-Service-Credential", "service-key")], StatusCode::UNAUTHORIZED),
        (vec![("X-BCS-Service-Key", "service-key"), ("Cookie", "session=viewer")], StatusCode::OK),
        (vec![("X-Service-Credential", "unrecognized"), ("Cookie", "session=viewer")], StatusCode::OK),
    ] {
        let mut req = Request::builder()
            .uri("/admin/chat-a2a-gray/policy")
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

    let legacy = router_with_policy(policy.clone()).oneshot(Request::builder()
        .uri("/admin/cli-chat-a2a-gray/policy").header("Cookie", "session=viewer")
        .body(Body::empty()).unwrap()).await.unwrap();
    assert_eq!(legacy.status(), StatusCode::OK);

    // Human GET returns config fallback initially
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/chat-a2a-gray/policy")
                .method("GET")
                .header("Cookie", "session=human-ok")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    let view: ChatA2aGrayPolicyView =
        serde_json::from_slice(&to_bytes(resp.into_body(), 10240).await.unwrap()).unwrap();
    assert_eq!(view.mode, ChatA2aGrayMode::Gray);
    assert_eq!(view.source, ChatA2aGrayBotsSource::Config);
    assert_eq!(view.bot_uuids, vec!["bot-default"]);

    // Reject attempts to mutate global `mode` via PUT (deny_unknown_fields -> 422)
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/chat-a2a-gray/bots")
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

    // A valid Human login authorizes the write even with unrelated machine credentials.
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/chat-a2a-gray/bots")
                .method("PUT")
                .header("Authorization", "Bearer bot-token")
                .header("X-BCS-Bot-Token", "other")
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
    let updated: ChatA2aGrayPolicyView =
        serde_json::from_slice(&to_bytes(resp.into_body(), 10240).await.unwrap()).unwrap();
    assert_eq!(updated.mode, ChatA2aGrayMode::Gray);
    assert_eq!(updated.source, ChatA2aGrayBotsSource::Cache);
    assert_eq!(updated.bot_uuids, vec!["bot-1", "bot-2"]);
    assert_eq!(updated.updated_by.as_deref(), Some("human_operator"));

    let explicit = router_with_policy(policy.clone()).oneshot(
        Request::builder()
            .uri("/admin/chat-a2a-gray/direct_a2a/policy")
            .header("Cookie", "session=viewer")
            .body(Body::empty()).unwrap(),
    ).await.unwrap();
    assert_eq!(explicit.status(), StatusCode::OK);
    let explicit_view: ChatA2aGrayPolicyView = serde_json::from_slice(
        &to_bytes(explicit.into_body(), 10240).await.unwrap(),
    ).unwrap();
    assert_eq!(explicit_view, updated);

    for method in ["PUT", "DELETE"] {
        let resp = router_with_policy(policy.clone())
            .oneshot(
                Request::builder()
                    .method(method)
                    .uri("/admin/chat-a2a-gray/bots")
                    .header("Cookie", "session=viewer")
                    .header("content-type", "application/json")
                    .body(Body::from(r#"{"bot_uuids":[]}"#))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::FORBIDDEN, "{method}");
        assert_eq!(policy.get_policy(A2aGrayScene::DirectA2a).await.unwrap(), updated);
    }

    // DELETE clears cache override and reverts to config default
    let resp = router_with_policy(policy.clone())
        .oneshot(
            Request::builder()
                .uri("/admin/chat-a2a-gray/bots")
                .method("DELETE")
                .header("Cookie", "session=human-ok")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    let reverted: ChatA2aGrayPolicyView =
        serde_json::from_slice(&to_bytes(resp.into_body(), 10240).await.unwrap()).unwrap();
    assert_eq!(reverted.source, ChatA2aGrayBotsSource::Config);
    assert_eq!(reverted.bot_uuids, vec!["bot-default"]);
}

#[tokio::test]
async fn group_admin_requests_use_the_group_policy_and_operator_allowlist() {
    let policy = test_policy();
    let app = router_with_policy(policy.clone());
    let direct = policy.get_policy(A2aGrayScene::DirectA2a).await.unwrap();
    for (method, route, cookie, expected) in [
        ("GET", "policy", "session=viewer", StatusCode::OK),
        ("PUT", "bots", "session=viewer", StatusCode::FORBIDDEN),
        ("PUT", "bots", "session=human-ok", StatusCode::OK),
        ("DELETE", "bots", "session=viewer", StatusCode::FORBIDDEN),
        ("DELETE", "bots", "session=human-ok", StatusCode::OK),
    ] {
        let resp = app.clone().oneshot(
            Request::builder().method(method)
                .uri(format!("/admin/chat-a2a-gray/group/{route}"))
                .header("Cookie", cookie)
                .header("Content-Type", "application/json")
                .body(Body::from(r#"{"bot_uuids":["group-hot"]}"#)).unwrap(),
        ).await.unwrap();
        assert_eq!(resp.status(), expected, "{method} {cookie}");
        assert_eq!(policy.get_policy(A2aGrayScene::DirectA2a).await.unwrap(), direct);
        if expected == StatusCode::OK {
            let view: ChatA2aGrayPolicyView = serde_json::from_slice(
                &to_bytes(resp.into_body(), 10240).await.unwrap(),
            ).unwrap();
            assert_eq!(view.mode, ChatA2aGrayMode::All);
            if method == "PUT" {
                assert_eq!(view.bot_uuids, ["group-hot"]);
                assert_eq!(view.updated_by.as_deref(), Some("human_operator"));
            } else {
                assert_eq!(view.bot_uuids, ["group-default"]);
                assert_eq!(view.source, ChatA2aGrayBotsSource::Config);
            }
        }
    }
}

use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use bcs_auth_api::{AuthConfig, AuthPluginChain, AuthPrincipal};
use bcs_auth_local::StaticAuthPlugin;
use bcs_http::{
    router::build_router,
    state::{ChainUserIdentityPort, HttpAppState},
};
use bcs_service_api::{ActorKind, ParticipantMode, ParticipantRole};
use bcs_service_api::application::v1::{
    AddGroupParticipant, ApplicationError, BotFinalDelivery, ChatConfiguration,
    CollaborationConfiguration, CollaborationGroupDetail, CreateGroup, DeleteGroup,
    DeleteGroupParticipant, DeleteResult, GetGroup, GroupDeliveryPolicy, GroupDetail, GroupService,
    GroupStatus, GroupVisibility, ListGroups, Page, Participant,
    DisableGroupA2a, GroupA2aSettingReceipt, UpdateGroup, UpdateGroupParticipant,
};
use bcs_services_container::Services;
use serde_json::{Value, json};
use tower::ServiceExt;

#[derive(Default)]
struct RecordingGroupService {
    update: Mutex<Option<UpdateGroup>>,
    disabled: Mutex<Option<DisableGroupA2a>>,
    update_error: Mutex<Option<ApplicationError>>,
}

#[async_trait]
impl GroupService for RecordingGroupService {
    async fn list_groups(
        &self,
        _command: ListGroups,
    ) -> Result<Page<bcs_service_api::application::v1::GroupSummary>, ApplicationError> {
        unreachable!("list is not used by this contract test")
    }

    async fn create(&self, _command: CreateGroup) -> Result<GroupDetail, ApplicationError> {
        unreachable!("create is not used by this contract test")
    }

    async fn get(&self, _query: GetGroup) -> Result<GroupDetail, ApplicationError> {
        unreachable!("get is not used by this contract test")
    }

    async fn update(&self, command: UpdateGroup) -> Result<GroupDetail, ApplicationError> {
        *self.update.lock().expect("update lock") = Some(command);
        if let Some(error) = self.update_error.lock().expect("update error lock").take() {
            return Err(error);
        }
        Ok(group_detail())
    }

    async fn disable_a2a(
        &self,
        command: DisableGroupA2a,
    ) -> Result<GroupA2aSettingReceipt, ApplicationError> {
        *self.disabled.lock().expect("disable lock") = Some(command);
        Ok(GroupA2aSettingReceipt {
            group_id: "group-1".into(),
            version: 2,
            visibility: GroupVisibility::Public,
            support_a2a: false,
        })
    }

    async fn delete(&self, _command: DeleteGroup) -> Result<DeleteResult, ApplicationError> {
        unreachable!("delete is not used by this contract test")
    }

    async fn add_participant(
        &self,
        _command: AddGroupParticipant,
    ) -> Result<Participant, ApplicationError> {
        unreachable!("add_participant is not used by this contract test")
    }

    async fn update_participant(
        &self,
        _command: UpdateGroupParticipant,
    ) -> Result<Participant, ApplicationError> {
        unreachable!("update_participant is not used by this contract test")
    }

    async fn delete_participant(
        &self,
        _command: DeleteGroupParticipant,
    ) -> Result<DeleteResult, ApplicationError> {
        unreachable!("delete_participant is not used by this contract test")
    }
}

fn group_detail() -> GroupDetail {
    GroupDetail::Collaboration(CollaborationGroupDetail { catalog_labels:Default::default(),
        group_id: "group-1".into(),
        version: 2,
        name: Some("Renamed".into()),
        status: GroupStatus::Active,
        visibility: GroupVisibility::Public,
        context: None,
        opening_message: None,
        originator_actor_id: "driver-bot".into(),
        participants: vec![Participant {
            actor_id: "driver-bot".into(),
            actor_kind: ActorKind::Bot,
            name: Some("Driver".into()),
            avatar_url: None,
            role: ParticipantRole::Driver,
            mode: ParticipantMode::Auto,
            tags: Vec::new(),
            message_view_scope: bcs_domain::MessageViewScope::Full,
        }],
        driver_bot_uuid: "driver-bot".into(),
        driver_bot_owner: None,
        driver_bot_owner_name: None,
        collaboration: CollaborationConfiguration::Chat(ChatConfiguration {
            delivery_policy: GroupDeliveryPolicy {
                bot_final_delivery: BotFinalDelivery::InjectObservers,
            },
        }),
        support_a2a: true,
        human_mention_notify_mode: bcs_service_api::HumanMentionNotifyMode::All,
        created_at: 1,
        updated_at: 2,
    })
}

fn test_router(service: Arc<RecordingGroupService>) -> axum::Router {
    let principal = AuthPrincipal {
        user_id: Some("staff-1".to_string()),
        user_name: Some("Ray".to_string()),
        ..Default::default()
    };
    let auth_chain = Arc::new(AuthPluginChain::new(vec![Box::new(
        StaticAuthPlugin::with_principal(principal),
    )]));
    let state = HttpAppState::new(Services::builder().build_for_test())
        .with_group_application(service)
        .with_user_identity(Arc::new(ChainUserIdentityPort::new(auth_chain)));
    build_router(state)
}

fn bot_test_router(service: Arc<RecordingGroupService>) -> axum::Router {
    let principal = AuthPrincipal {
        bot_uuid: Some("caller-bot".to_string()),
        ..Default::default()
    };
    let auth_chain = Arc::new(AuthPluginChain::new(vec![Box::new(
        StaticAuthPlugin::with_principal(principal),
    )]));
    let state = HttpAppState::new(Services::builder().build_for_test())
        .with_group_application(service)
        .with_auth_chain(auth_chain.clone(), AuthConfig::default())
        .with_user_identity(Arc::new(ChainUserIdentityPort::new(auth_chain)))
        .with_strict_container_validation(true);
    build_router(state)
}

fn service_returning(error: ApplicationError) -> Arc<RecordingGroupService> {
    Arc::new(RecordingGroupService {
        update: Mutex::new(None),
        disabled: Mutex::new(None),
        update_error: Mutex::new(Some(error)),
    })
}

async fn patch_response(service: Arc<RecordingGroupService>) -> axum::response::Response {
    test_router(service)
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"name": "Renamed"}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response")
}

#[tokio::test]
async fn legacy_patch_group_delegates_to_v1_group_application() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(
                    json!({
                        "name": "Renamed",
                        "context": "测试1",
                        "opening_message": null,
                        "visibility": "public",
                        "delivery_policy": {
                            "bot_final_delivery": "inject_observers"
                        }
                    })
                    .to_string(),
                ))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::OK);
    let response_body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&response_body).expect("response JSON");
    assert_eq!(response_json["group_id"], "group-1");
    assert_eq!(response_json["name"], "Renamed");

    let command = service
        .update
        .lock()
        .expect("update lock")
        .take()
        .expect("update command");
    assert_eq!(command.group_id, "group-1");
    let user = command.caller.user.expect("human caller");
    assert_eq!(user.id, "staff-1");
    assert_eq!(user.display_name.as_deref(), Some("Ray"));
    assert_eq!(command.patch.name.as_deref(), Some("Renamed"));
    assert_eq!(command.patch.context.as_deref(), Some("测试1"));
    assert_eq!(command.patch.opening_message, Some(None));
    assert_eq!(command.patch.visibility, Some(GroupVisibility::Public));
    assert_eq!(
        command
            .patch
            .delivery_policy
            .expect("delivery policy")
            .bot_final_delivery,
        BotFinalDelivery::InjectObservers
    );
}

#[tokio::test]
async fn legacy_bot_patch_group_preserves_container_validation() {
    let service = Arc::new(RecordingGroupService::default());
    let response = bot_test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .header("X-BCS-Bot-Token", "valid-bot-token")
                .header("x-agentclaw-bolt-id", "caller-bot")
                .body(Body::from(json!({"name": "Renamed"}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::OK);
    let command = service
        .update
        .lock()
        .expect("update lock")
        .take()
        .expect("update command");
    assert_eq!(
        command.caller.bot.as_ref().map(|bot| bot.bot_uuid.as_str()),
        Some("caller-bot")
    );
    assert!(command.caller.user.is_none());
}

#[tokio::test]
async fn legacy_bot_patch_group_rejects_mismatched_container() {
    let service = Arc::new(RecordingGroupService::default());
    let response = bot_test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .header("X-BCS-Bot-Token", "valid-bot-token")
                .header("x-agentclaw-bolt-id", "different-container")
                .body(Body::from(json!({"name": "Renamed"}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert!(service.update.lock().expect("update lock").is_none());
}

#[tokio::test]
async fn legacy_patch_group_rejects_unknown_fields_before_application() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"name": "Renamed", "owner": "other"}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(service.update.lock().expect("update lock").is_none());
}

#[tokio::test]
async fn legacy_patch_group_forwards_human_mention_notify_mode() {
    for (wire, expected) in [
        ("driver_bot_only", bcs_service_api::HumanMentionNotifyMode::DriverBotOnly),
        ("all", bcs_service_api::HumanMentionNotifyMode::All),
        ("none", bcs_service_api::HumanMentionNotifyMode::None),
    ] {
        let service = Arc::new(RecordingGroupService::default());
        let response = test_router(service.clone())
            .oneshot(
                Request::builder()
                    .method("PATCH")
                    .uri("/groups/group-1")
                    .header("content-type", "application/json")
                    .body(
                        json!({
                            "human_mention_notify_mode": wire
                        })
                        .to_string(),
                    )
                    .expect("request"),
            )
            .await
            .expect("response");

        assert_eq!(response.status(), StatusCode::OK);
        let command = service
            .update
            .lock()
            .expect("update lock")
            .take()
            .expect("update command");
        assert_eq!(command.patch.human_mention_notify_mode, Some(expected));
        assert!(command.patch.name.is_none());
    }
}

#[tokio::test]
async fn legacy_patch_group_rejects_invalid_human_mention_notify_mode() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(
                    json!({
                        "human_mention_notify_mode": "invalid"
                    })
                    .to_string(),
                )
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&body).expect("response JSON");
    // The current legacy 400 envelope is { status, code, message, error }.
    assert_eq!(response_json["status"], StatusCode::BAD_REQUEST.as_u16());
    assert_eq!(response_json["code"], "invalid_request");
    assert!(
        response_json["message"]
            .as_str()
            .expect("message")
            .contains("human_mention_notify_mode"),
        "envelope should name the rejected field"
    );
    assert_eq!(
        response_json["error"].as_str(),
        response_json["message"].as_str()
    );
    // The application recorder must not have been called: a boundary
    // parse failure short-circuits before the group application is invoked.
    assert!(service.update.lock().expect("update lock").is_none());
}

#[tokio::test]
async fn legacy_patch_group_rejects_null_human_mention_notify_mode() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(
                    json!({
                        "human_mention_notify_mode": null
                    })
                    .to_string(),
                )
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&body).expect("response JSON");
    assert_eq!(response_json["status"], StatusCode::BAD_REQUEST.as_u16());
    assert_eq!(response_json["code"], "invalid_request");
    assert!(
        response_json["message"]
            .as_str()
            .expect("message")
            .contains("human_mention_notify_mode"),
        "envelope should name the rejected field"
    );
    assert_eq!(
        response_json["error"].as_str(),
        response_json["message"].as_str()
    );
    assert!(service.update.lock().expect("update lock").is_none());
}

#[tokio::test]
async fn legacy_patch_group_maps_application_errors_to_legacy_responses() {
    let cases = [
        (
            ApplicationError::invalid("invalid_group", "invalid group"),
            StatusCode::BAD_REQUEST,
            "invalid_group",
            "invalid group",
        ),
        (
            ApplicationError::Unauthenticated,
            StatusCode::UNAUTHORIZED,
            "unauthenticated",
            "authentication is required",
        ),
        (
            ApplicationError::forbidden("access denied"),
            StatusCode::FORBIDDEN,
            "forbidden",
            "access denied",
        ),
        (
            ApplicationError::forbidden_code("owner_required", "owner required"),
            StatusCode::FORBIDDEN,
            "owner_required",
            "owner required",
        ),
        (
            ApplicationError::not_found("group_not_found", "group not found"),
            StatusCode::NOT_FOUND,
            "group_not_found",
            "group not found",
        ),
        (
            ApplicationError::conflict("version_conflict", "version conflict"),
            StatusCode::CONFLICT,
            "version_conflict",
            "version conflict",
        ),
        (
            ApplicationError::Gone {
                code: "group_gone".into(),
                message: "group is gone".into(),
            },
            StatusCode::GONE,
            "group_gone",
            "group is gone",
        ),
        (
            ApplicationError::QuotaExceeded {
                code: "group_quota_exceeded".into(),
                message: "group quota exceeded".into(),
            },
            StatusCode::TOO_MANY_REQUESTS,
            "group_quota_exceeded",
            "group quota exceeded",
        ),
        (
            ApplicationError::payload_too_large("payload_too_large", "payload too large"),
            StatusCode::PAYLOAD_TOO_LARGE,
            "payload_too_large",
            "payload too large",
        ),
        (
            ApplicationError::unprocessable("invalid_state", "invalid state"),
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_state",
            "invalid state",
        ),
        (
            ApplicationError::bad_gateway("storage_unavailable", "storage unavailable"),
            StatusCode::BAD_GATEWAY,
            "storage_unavailable",
            "storage unavailable",
        ),
        (
            ApplicationError::internal("database credentials leaked"),
            StatusCode::INTERNAL_SERVER_ERROR,
            "internal_error",
            "internal server error",
        ),
    ];

    for (error, expected_status, expected_code, expected_message) in cases {
        let response = patch_response(service_returning(error)).await;
        assert_eq!(response.status(), expected_status);
        let response_body = to_bytes(response.into_body(), usize::MAX)
            .await
            .expect("response body");
        let response_json: Value = serde_json::from_slice(&response_body).expect("response JSON");
        assert_eq!(response_json["status"], expected_status.as_u16());
        assert_eq!(response_json["code"], expected_code);
        assert_eq!(response_json["message"], expected_message);
        assert_eq!(response_json["error"], expected_message);
        assert!(!response_json.to_string().contains("database credentials"));
    }
}

#[tokio::test]
async fn legacy_patch_group_reports_unavailable_application_service() {
    let principal = AuthPrincipal {
        user_id: Some("staff-1".to_string()),
        ..Default::default()
    };
    let auth_chain = Arc::new(AuthPluginChain::new(vec![Box::new(
        StaticAuthPlugin::with_principal(principal),
    )]));
    let state = HttpAppState::new(Services::builder().build_for_test())
        .with_user_identity(Arc::new(ChainUserIdentityPort::new(auth_chain)));
    let response = build_router(state)
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"name": "Renamed"}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::INTERNAL_SERVER_ERROR);
    let response_body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&response_body).expect("response JSON");
    assert_eq!(response_json["code"], "internal_error");
}

#[tokio::test]
async fn legacy_patch_support_a2a_true_forwards_to_the_group_application() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"supportA2A": true}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::OK, "enable is a normal PATCH");
    let response_body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&response_body).expect("response JSON");
    assert_eq!(response_json["group_id"], "group-1");
    assert_eq!(response_json["kind"], "normal");
    assert_eq!(response_json["supportA2A"], true, "the legacy update projection carries the stored switch");
    let updated = service
        .update
        .lock()
        .expect("update lock")
        .take()
        .expect("enable goes through the ordinary update use case");
    assert_eq!(updated.group_id, "group-1");
    assert_eq!(updated.patch.support_a2a, Some(true));
    assert!(
        service.disabled.lock().expect("disable lock").is_none(),
        "an enable is not a withdrawal"
    );
}

#[tokio::test]
async fn legacy_patch_support_a2a_false_alone_returns_the_bare_withdrawal_receipt() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"supportA2A": false}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::OK);
    let response_body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&response_body).expect("response JSON");
    assert_eq!(
        response_json,
        json!({
            "group_id": "group-1",
            "version": 2,
            "visibility": "public",
            "supportA2A": false,
        }),
        "the native withdrawal response is the bare receipt"
    );
    assert!(
        service.update.lock().expect("update lock").is_none(),
        "a pure withdrawal must not go through the ordinary update use case"
    );
    let disabled = service
        .disabled
        .lock()
        .expect("disable lock")
        .take()
        .expect("the standalone withdrawal reaches the disable use case");
    assert_eq!(disabled.group_id, "group-1");
}

#[tokio::test]
async fn legacy_patch_support_a2a_mixed_with_other_fields_stays_on_the_update_path() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(
                    Body::from(json!({"supportA2A": false, "name": "Renamed"}).to_string()),
                )
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(
        response.status(),
        StatusCode::OK,
        "a mixed request is not a pure withdrawal"
    );
    let response_body = to_bytes(response.into_body(), usize::MAX)
        .await
        .expect("response body");
    let response_json: Value = serde_json::from_slice(&response_body).expect("response JSON");
    assert_eq!(response_json["group_id"], "group-1");
    assert_eq!(response_json["name"], "Renamed");
    let updated = service
        .update
        .lock()
        .expect("update lock")
        .take()
        .expect("a mixed request stays on the ordinary update use case");
    assert_eq!(updated.patch.support_a2a, Some(false));
    assert_eq!(updated.patch.name.as_deref(), Some("Renamed"));
    assert!(
        service.disabled.lock().expect("disable lock").is_none(),
        "other fields must not be swallowed by the withdrawal dispatch"
    );
}

#[tokio::test]
async fn legacy_patch_support_a2a_null_is_rejected() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"supportA2A": null}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(service.update.lock().expect("update lock").is_none());
    assert!(service.disabled.lock().expect("disable lock").is_none());
}

#[tokio::test]
async fn legacy_patch_support_a2a_non_boolean_values_are_rejected() {
    for value in [json!("false"), json!(0), json!(1)] {
        let service = Arc::new(RecordingGroupService::default());
        let response = test_router(service.clone())
            .oneshot(
                Request::builder()
                    .method("PATCH")
                    .uri("/groups/group-1")
                    .header("content-type", "application/json")
                    .body(Body::from(json!({"supportA2A": value}).to_string()))
                    .expect("request"),
            )
            .await
            .expect("response");

        assert_eq!(response.status(), StatusCode::BAD_REQUEST, "{value}");
        assert!(service.update.lock().expect("update lock").is_none(), "{value}");
        assert!(service.disabled.lock().expect("disable lock").is_none(), "{value}");
    }
}

#[tokio::test]
async fn legacy_patch_rejects_the_wrong_case_support_a2_a_key() {
    let service = Arc::new(RecordingGroupService::default());
    let response = test_router(service.clone())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri("/groups/group-1")
                .header("content-type", "application/json")
                .body(Body::from(json!({"supportA2a": true}).to_string()))
                .expect("request"),
        )
        .await
        .expect("response");

    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(service.update.lock().expect("update lock").is_none());
}

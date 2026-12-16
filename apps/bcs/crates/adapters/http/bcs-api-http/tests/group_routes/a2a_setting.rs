//! Group A2A setting wire contracts for the V1 management entries
//! (group A2A publication spec §3): the management key is exactly
//! `supportA2A`, enable/disable requests stay on the ordinary management
//! PATCH route, and only the standalone `{"supportA2A": false}` request
//! returns the withdrawal receipt instead of a Group detail.

use super::*;

#[tokio::test]
async fn v1_patch_support_a2a_true_returns_the_updated_detail() {
    let service = Arc::new(FakeGroupService::default());
    let app = test_router(service.clone());
    let response = app
        .oneshot(authenticated_request(
            "PATCH",
            "/openapi/v1/collaboration/groups/group-1",
            json!({"supportA2A": true}),
        ))
        .await
        .expect("patch response");
    assert_eq!(response.status(), StatusCode::OK, "enable is a normal PATCH");
    let body = response_json(response).await;
    assert_eq!(body["data"]["kind"], "normal");
    assert_eq!(body["data"]["group_id"], "group-1");
    assert_eq!(body["data"]["supportA2A"], json!(false), "collaboration details carry the actual persisted value");

    let updated = service
        .updated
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
async fn v1_patch_support_a2a_false_alone_returns_the_withdrawal_receipt() {
    let service = Arc::new(FakeGroupService::default());
    let app = test_router(service.clone());
    let response = app
        .oneshot(authenticated_request(
            "PATCH",
            "/openapi/v1/collaboration/groups/group-1",
            json!({"supportA2A": false}),
        ))
        .await
        .expect("withdrawal response");
    assert_eq!(response.status(), StatusCode::OK);
    let body = response_json(response).await;
    assert_eq!(body["code"], 20_000);
    assert_eq!(body["message"], "OK");
    assert_eq!(body["request_id"], "request-123");
    assert_eq!(body["data"], json!({
        "group_id": "group-1",
        "version": 2,
        "visibility": "public",
        "supportA2A": false,
    }));

    let disabled = service
        .disabled
        .lock()
        .expect("disable lock")
        .take()
        .expect("the standalone withdrawal reaches the disable use case");
    assert_eq!(disabled.group_id, "group-1");
    assert!(
        service.updated.lock().expect("update lock").is_none(),
        "a pure withdrawal must not go through the ordinary update use case"
    );
}

#[tokio::test]
async fn v1_patch_support_a2a_mixed_with_other_fields_returns_the_updated_detail() {
    let service = Arc::new(FakeGroupService::default());
    let app = test_router(service.clone());
    let response = app
        .oneshot(authenticated_request(
            "PATCH",
            "/openapi/v1/collaboration/groups/group-1",
            json!({"supportA2A": false, "name": "Renamed"}),
        ))
        .await
        .expect("mixed patch response");
    assert_eq!(response.status(), StatusCode::OK, "a mixed request is not a pure withdrawal");
    let body = response_json(response).await;
    assert_eq!(body["data"]["kind"], "normal");
    assert_eq!(body["data"]["group_id"], "group-1");

    let updated = service
        .updated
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
async fn v1_patch_support_a2a_null_is_rejected() {
    let app = test_router(Arc::new(FakeGroupService::default()));
    let response = app
        .oneshot(authenticated_request(
            "PATCH",
            "/openapi/v1/collaboration/groups/group-1",
            json!({"supportA2A": null}),
        ))
        .await
        .expect("null patch response");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = response_json(response).await;
    assert_eq!(body["data"]["error_code"], "invalid_request");
}

#[tokio::test]
async fn v1_patch_support_a2a_non_boolean_values_are_rejected() {
    for value in [json!("false"), json!(0), json!(1)] {
        let app = test_router(Arc::new(FakeGroupService::default()));
        let response = app
            .oneshot(authenticated_request(
                "PATCH",
                "/openapi/v1/collaboration/groups/group-1",
                json!({"supportA2A": value}),
            ))
            .await
            .expect("non boolean patch response");
        assert_eq!(response.status(), StatusCode::BAD_REQUEST, "{value}");
    }
}

#[tokio::test]
async fn v1_patch_rejects_the_wrong_case_support_a2_a_key() {
    let app = test_router(Arc::new(FakeGroupService::default()));
    let response = app
        .oneshot(authenticated_request(
            "PATCH",
            "/openapi/v1/collaboration/groups/group-1",
            json!({"supportA2a": true}),
        ))
        .await
        .expect("wrong case patch response");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn v1_create_normal_group_accepts_omitted_support_a2a() {
    let service = Arc::new(FakeGroupService::default());
    let app = test_router(service.clone());
    let response = app
        .oneshot(authenticated_request(
            "POST",
            "/openapi/v1/collaboration/groups",
            json!({
                "group_kind": "normal",
                "driver_bot_uuid": "bot-1",
                "participants": [{"actor_id": "bot-1", "role": "manager"}],
                "collaboration": {"strategy": "manager_worker"}
            }),
        ))
        .await
        .expect("create response");
    assert_eq!(response.status(), StatusCode::CREATED);
    let created = service
        .created
        .lock()
        .expect("create lock")
        .take()
        .expect("create recorded");
    assert_create_support(&created, None);
}

#[tokio::test]
async fn v1_create_normal_group_accepts_explicit_support_a2a_false() {
    let service = Arc::new(FakeGroupService::default());
    let app = test_router(service.clone());
    let response = app
        .oneshot(authenticated_request(
            "POST",
            "/openapi/v1/collaboration/groups",
            json!({
                "group_kind": "normal",
                "driver_bot_uuid": "bot-1",
                "participants": [{"actor_id": "bot-1", "role": "manager"}],
                "collaboration": {"strategy": "manager_worker"},
                "supportA2A": false
            }),
        ))
        .await
        .expect("create response");
    assert_eq!(response.status(), StatusCode::CREATED);
    let created = service
        .created
        .lock()
        .expect("create lock")
        .take()
        .expect("create recorded");
    assert_create_support(&created, Some(false));
}

#[tokio::test]
async fn v1_create_normal_group_forwards_an_explicit_support_a2a_enable() {
    // The adapter forwards the field; the private-visibility rejection of
    // the V1 normal create is proven by the application-level tests.
    let service = Arc::new(FakeGroupService::default());
    let app = test_router(service.clone());
    let response = app
        .oneshot(authenticated_request(
            "POST",
            "/openapi/v1/collaboration/groups",
            json!({
                "group_kind": "normal",
                "driver_bot_uuid": "bot-1",
                "participants": [{"actor_id": "bot-1", "role": "manager"}],
                "collaboration": {"strategy": "manager_worker"},
                "supportA2A": true
            }),
        ))
        .await
        .expect("create response");
    assert_eq!(response.status(), StatusCode::CREATED);
    let created = service
        .created
        .lock()
        .expect("create lock")
        .take()
        .expect("create recorded");
    assert_create_support(&created, Some(true));
}

fn assert_create_support(created: &CreateGroup, support: Option<bool>) {
    let CreateGroupSpec::Collaboration(request) = &created.group else {
        panic!("expected a collaboration create, got {:?}", created.group);
    };
    assert_eq!(request.support_a2a, support, "wire `supportA2A` must roundtrip the DTO");
}

#[tokio::test]
async fn v1_create_normal_group_rejects_a_null_support_a2a() {
    let app = test_router(Arc::new(FakeGroupService::default()));
    let response = app
        .oneshot(authenticated_request(
            "POST",
            "/openapi/v1/collaboration/groups",
            json!({
                "group_kind": "normal",
                "driver_bot_uuid": "bot-1",
                "participants": [{"actor_id": "bot-1", "role": "manager"}],
                "collaboration": {"strategy": "manager_worker"},
                "supportA2A": null
            }),
        ))
        .await
        .expect("create response");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn v1_create_dm_group_rejects_explicit_support_a2a_true() {
    let app = test_router(Arc::new(FakeGroupService::default()));
    let response = app
        .oneshot(authenticated_request(
            "POST",
            "/openapi/v1/collaboration/groups",
            json!({
                "group_kind": "dm",
                "target_actor_id": "bot-2",
                "supportA2A": true
            }),
        ))
        .await
        .expect("dm create response");
    assert_eq!(
        response.status(),
        StatusCode::BAD_REQUEST,
        "a DM cannot be configured as an A2A Agent, and the field must not be accepted silently"
    );
}

#[tokio::test]
async fn v1_patch_support_a2a_forwards_separated_or_encoded_path_ids_verbatim() {
    // The adapter layer addresses whatever single-segment ID the router
    // resolves and forwards it verbatim — never renamed, trimmed, or
    // re-encoded. The enable refusals of these IDs (spec §3 地址限制,
    // acceptance A3: 含分隔符等旧 ID 不能成功开启) are proven by the
    // application-level whitelist tests, where the real use case rejects
    // them with 400 group_a2a_id_unsupported before any Group write.
    for raw_group_id in ["team%2Fblue", "team%2Fblue"] {
        let service = Arc::new(FakeGroupService::default());
        let app = test_router(service.clone());
        let encoded = raw_group_id.replace('/', "%2F");
        let response = app
            .oneshot(authenticated_request(
                "PATCH",
                &format!("/openapi/v1/collaboration/groups/{encoded}"),
                json!({"supportA2A": true}),
            ))
            .await
            .expect("path response");
        assert_eq!(response.status(), StatusCode::OK, "{raw_group_id}");
        let updated = service
            .updated
            .lock()
            .expect("update lock")
            .take()
            .expect("the enable attempted the forwarded Group");
        assert_eq!(
            updated.patch.support_a2a, Some(true),
            "{raw_group_id}: an explicit enable is forwarded"
        );
        // Whatever single-segment spelling the router resolves (the
        // percent-encoded form arrives decoded), the forwarded ID is not a
        // whitelisted publishable ID — so the application whitelist (the
        // real acceptance for these IDs) refuses the enable.
        assert!(
            !bcs_service_api::types::is_supported_a2a_group_id(&updated.group_id),
            "{raw_group_id}: expected the router-resolved ID to be unroutable, got {}",
            updated.group_id
        );
    }
}

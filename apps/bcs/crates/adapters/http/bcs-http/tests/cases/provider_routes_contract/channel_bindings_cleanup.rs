use super::*;

#[tokio::test]
async fn delete_provider_bot_cleans_multiple_bindings_and_preserves_other_bots() {
    let provider_id = "prv_channel_cleanup".to_string();
    let admin_token = "admin-token";
    let TestApp {
        app,
        provider_repo,
        provider_credentials,
        channel_binding_cleanup,
        _temp_dir,
        ..
    } = test_app_with_allowed_switch_provider_ids(vec![provider_id.clone()]);
    seed_allowed_provider(&provider_repo, &provider_credentials, &provider_id, admin_token).await;

    let bot_a = register_provider_bot(&app, &provider_id, admin_token, "bot_a:staff_u1").await;
    let bot_b = register_provider_bot(&app, &provider_id, admin_token, "bot_b:staff_u1").await;
    assert_eq!(bot_a["bot_uuid"], "bot_a:staff_u1");
    assert_eq!(bot_b["bot_uuid"], "bot_b:staff_u1");

    channel_binding_cleanup
        .seed("bot_a:staff_u1", &["bnd_1", "bnd_2"])
        .await;
    channel_binding_cleanup
        .seed("bot_b:staff_u1", &["bnd_other"])
        .await;

    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!("/providers/{provider_id}/bots/bot_a:staff_u1"))
                .header("authorization", format!("Bearer {admin_token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let body = response_json(response).await;
    assert_eq!(body["deleted"], true);
    assert!(channel_binding_cleanup.remaining("bot_a:staff_u1").await.is_empty());
    assert_eq!(
        channel_binding_cleanup.remaining("bot_b:staff_u1").await,
        vec!["bnd_other".to_string()]
    );
}

#[tokio::test]
async fn delete_provider_bot_cleans_bindings_for_unregistered_allowlisted_bot() {
    let provider_id = "prv_unregistered_cleanup".to_string();
    let admin_token = "admin-token";
    let TestApp {
        app,
        provider_repo,
        provider_credentials,
        channel_binding_cleanup,
        _temp_dir,
        ..
    } = test_app_with_allowed_switch_provider_ids(vec![provider_id.clone()]);
    seed_allowed_provider(&provider_repo, &provider_credentials, &provider_id, admin_token).await;

    channel_binding_cleanup
        .seed("orphan_bot:staff_u1", &["bnd_orphan_1", "bnd_orphan_2"])
        .await;
    channel_binding_cleanup
        .seed("other_bot:staff_u1", &["bnd_keep"])
        .await;

    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!("/providers/{provider_id}/bots/orphan_bot:staff_u1"))
                .header("authorization", format!("Bearer {admin_token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let body = response_json(response).await;
    assert_eq!(body["deleted"], false);
    assert_eq!(body["message"], "bot is not registered in BCS");
    assert!(
        channel_binding_cleanup
            .remaining("orphan_bot:staff_u1")
            .await
            .is_empty()
    );
    assert_eq!(
        channel_binding_cleanup.remaining("other_bot:staff_u1").await,
        vec!["bnd_keep".to_string()]
    );
}

#[tokio::test]
async fn delete_provider_bot_channel_bindings_route_cleans_idempotently_and_guards_auth() {
    let provider_id = "prv_direct_channel_cleanup".to_string();
    let admin_token = "admin-token";
    let TestApp {
        app,
        provider_repo,
        provider_credentials,
        channel_binding_cleanup,
        _temp_dir,
        ..
    } = test_app_with_allowed_switch_provider_ids(vec![provider_id.clone()]);
    seed_allowed_provider(&provider_repo, &provider_credentials, &provider_id, admin_token).await;

    // Seed multiple bindings on target and one on another bot.
    channel_binding_cleanup
        .seed("desktop_bot:staff_u1", &["bnd_1", "bnd_2", "bnd_3"])
        .await;
    channel_binding_cleanup
        .seed("desktop_bot_2:staff_u1", &["bnd_other"])
        .await;

    // Missing auth -> 401.
    let unauth = app
        .clone()
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!(
                    "/providers/{provider_id}/bots/desktop_bot:staff_u1/channel-bindings"
                ))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(unauth.status(), StatusCode::UNAUTHORIZED);

    // First call removes all 3 bindings.
    let first = app
        .clone()
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!(
                    "/providers/{provider_id}/bots/desktop_bot:staff_u1/channel-bindings"
                ))
                .header("authorization", format!("Bearer {admin_token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(first.status(), StatusCode::OK);
    let body = response_json(first).await;
    assert_eq!(body["provider_id"], provider_id);
    assert_eq!(body["provider_bot_ref"], "desktop_bot:staff_u1");
    assert_eq!(body["deleted_count"], 3);
    assert!(
        channel_binding_cleanup
            .remaining("desktop_bot:staff_u1")
            .await
            .is_empty()
    );
    assert_eq!(
        channel_binding_cleanup
            .remaining("desktop_bot_2:staff_u1")
            .await,
        vec!["bnd_other".to_string()]
    );

    // Repeat call is idempotent -> 200 with deleted_count = 0.
    let repeat = app
        .clone()
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!(
                    "/providers/{provider_id}/bots/desktop_bot:staff_u1/channel-bindings"
                ))
                .header("authorization", format!("Bearer {admin_token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(repeat.status(), StatusCode::OK);
    let body = response_json(repeat).await;
    assert_eq!(body["deleted_count"], 0);

    // Non-allowlisted provider calling on unregistered target -> 403.
    let other = register_provider(&app, json!({ "mode": "static_bearer" })).await;
    let other_provider_id = other["provider_id"].as_str().unwrap();
    let other_admin_token = other["provider_admin_token"].as_str().unwrap();
    let forbidden = app
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!(
                    "/providers/{other_provider_id}/bots/desktop_bot_2:staff_u1/channel-bindings"
                ))
                .header("authorization", format!("Bearer {other_admin_token}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(forbidden.status(), StatusCode::FORBIDDEN);
    assert_eq!(
        channel_binding_cleanup
            .remaining("desktop_bot_2:staff_u1")
            .await,
        vec!["bnd_other".to_string()]
    );
}

#[tokio::test]
async fn delete_provider_bot_channel_bindings_route_returns_403_and_400_guardrail_errors() {
    let provider_a = "prv_cleanup_owner_a".to_string();
    let provider_b = "prv_cleanup_owner_b".to_string();
    let token_a = "admin-token-a";
    let token_b = "admin-token-b";
    let TestApp {
        app,
        provider_repo,
        provider_credentials,
        channel_binding_cleanup,
        _temp_dir,
        ..
    } = test_app_with_allowed_switch_provider_ids(vec![provider_a.clone(), provider_b.clone()]);
    seed_allowed_provider(&provider_repo, &provider_credentials, &provider_a, token_a).await;
    seed_allowed_provider(&provider_repo, &provider_credentials, &provider_b, token_b).await;

    let bot_a = register_provider_bot(&app, &provider_a, token_a, "owned_a:staff_u1").await;
    assert_eq!(bot_a["bot_uuid"], "owned_a:staff_u1");
    channel_binding_cleanup
        .seed("owned_a:staff_u1", &["bnd_a1"])
        .await;

    // 1. Cross-provider (allowlisted provider_b targeting provider_a's bot) -> 403 provider_id_mismatch.
    let mismatch = app
        .clone()
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!(
                    "/providers/{provider_b}/bots/owned_a:staff_u1/channel-bindings"
                ))
                .header("authorization", format!("Bearer {token_b}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(mismatch.status(), StatusCode::FORBIDDEN);
    let mismatch_body = response_json(mismatch).await;
    assert_eq!(mismatch_body["error"], "provider_id_mismatch");
    assert_eq!(
        channel_binding_cleanup.remaining("owned_a:staff_u1").await,
        vec!["bnd_a1".to_string()]
    );

    // 2. Invalid provider_bot_ref (semicolon) and bare non-owner-suffixed ref -> 400.
    for bad_ref in ["bad_ref;admin=1", "bare_bot_id"] {
        let bad = app
            .clone()
            .oneshot(
                Request::builder()
                    .method("DELETE")
                    .uri(format!(
                        "/providers/{provider_a}/bots/{bad_ref}/channel-bindings"
                    ))
                    .header("authorization", format!("Bearer {token_a}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(bad.status(), StatusCode::BAD_REQUEST, "ref={bad_ref}");
    }

    // 3. Disabled provider -> 403 provider_disabled.
    provider_repo
        .update_provider_disabled(&provider_a, true, 1)
        .await
        .expect("disable provider")
        .expect("provider record exists");
    let disabled = app
        .oneshot(
            Request::builder()
                .method("DELETE")
                .uri(format!(
                    "/providers/{provider_a}/bots/owned_a:staff_u1/channel-bindings"
                ))
                .header("authorization", format!("Bearer {token_a}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(disabled.status(), StatusCode::FORBIDDEN);
    let disabled_body = response_json(disabled).await;
    assert_eq!(disabled_body["error"], "provider_disabled");
    assert_eq!(
        channel_binding_cleanup.remaining("owned_a:staff_u1").await,
        vec!["bnd_a1".to_string()]
    );
}

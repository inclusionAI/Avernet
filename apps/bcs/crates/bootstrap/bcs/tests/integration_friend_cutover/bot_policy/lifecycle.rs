use super::*;

#[tokio::test]
async fn malformed_policy_sibling_blocks_owner_and_group_http_operations() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let path = dir.path().join("policy-history.sqlite");
    let (addr, task) = boot(test_config(&path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    let http = http();
    let driver = register_owned_bot(addr, "alice", "Driver").await;
    let member = register_owned_bot(addr, "alice", "Member").await;
    for id in [&driver, &member] {
        assert_eq!(patch_policy(&http, addr, "alice", id, true).await.0, 200);
    }
    let (status, body) = create_group(&http, addr, "alice", &driver, &member, "history").await;
    assert_eq!(status, 201, "{body}");
    let group = body["data"]["group_id"].as_str().unwrap();
    let db = open_db(&path).await;
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_profiles(bot_id,env,name,is_default,status,rules_template,digest,created_by) \
         VALUES(?,?,'bot_policy',1,'deleted','{}','d','system')",
        vec![member.clone().into(), bcs::resolve_env().into()],
    )).await.unwrap();
    let snapshot = || DbStatement::with_params(
        "SELECT * FROM permission_profiles WHERE bot_id=? AND name='bot_policy' ORDER BY id",
        vec![member.clone().into()],
    );
    let before = db.query(snapshot()).await.unwrap();
    assert_eq!(before.len(), 2);
    assert_eq!(get_policy(&http, addr, "alice", &member).await.0, 500);
    assert_eq!(patch_policy(&http, addr, "alice", &member, false).await.0, 500);
    let (status, body) = patch_group_visibility(&http, addr, "alice", group, "public").await;
    assert_eq!(status, 500, "{body}");
    assert_eq!(get_group(&http, addr, "alice", group).await["data"]["visibility"], "private");
    assert_eq!(db.query(snapshot()).await.unwrap(), before);
}

#[tokio::test]
async fn admin_ensure_seeds_before_first_publication_on_both_backends() {
    ensure_test_secrets();
    for memory in [true, false] {
        let dir = helpers::create_temp_bots_dir();
        let mut config = test_config(&dir.path().join("ensure.sqlite"), dir.path());
        config.bot_authority.legacy_created_by_fallback = true;
        let server = if memory {
            BcsServer::new(config)
        } else {
            BcsServer::new_with_storage(config).await.unwrap()
        };
        let (addr, task, _state) = server.run_on_random_port_with_state().await.unwrap();
        let _stop = Stop(task.abort_handle());
        let http = http();
        for (id, visibility) in [("driver-alice", "public"), ("open-alice", "public"), ("closed-alice", "protected")] {
            let response = http.post(format!("http://{addr}/admin/bots/{id}/ensure"))
                .header("x-bcs-service-key", "dummy")
                .json(&json!({"staff_no":"alice", "name":id, "visibility":visibility}))
                .send().await.unwrap();
            let status = response.status();
            assert!(status.is_success(), "ensure {status}: {}", response.text().await.unwrap());
        }
        // No GET/PATCH /policy: the very first admission must observe registration.
        for (id, expected) in [("open-alice", 200), ("closed-alice", 409)] {
            let (status, body) = create_group(&http, addr, "alice", "driver-alice", id, id).await;
            assert_eq!(status, 201, "memory={memory}: {body}");
            let group = body["data"]["group_id"].as_str().unwrap();
            let (status, body) = patch_group_visibility(&http, addr, "alice", group, "public").await;
            assert_eq!(status, expected, "memory={memory}: {body}");
            if expected == 409 {
                assert_eq!(body["data"]["details"]["blocking_bot_ids"], json!([id]));
            }
        }
    }
}

// ── 11.3 boot-upgrade / backfill ─────────────────────────────────────────────

const BACKFILL_BOTS: usize = 101;

fn backfill_id(index: usize) -> String {
    format!("backfill-{index:03}")
}

#[tokio::test]
async fn boot_backfills_101_bots_across_two_pages_and_first_admission() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("backfill.sqlite");
    let env = bcs::resolve_env();
    let db = fresh_db(&db_path).await;

    let mut public_ids = Vec::new();
    let mut protected_ids = Vec::new();
    for index in 0..BACKFILL_BOTS {
        let id = backfill_id(index);
        let visibility = if index % 2 == 0 { "public" } else { "protected" };
        insert_bot(db.as_ref(), &id, &env, visibility, "bot", 0).await;
        if visibility == "public" {
            public_ids.push(id);
        } else {
            protected_ids.push(id);
        }
        // Non-qualifying controls interleave but never consume a page slot.
        if index == 25 {
            insert_bot(db.as_ref(), "human_control", &env, "public", "human", 0).await;
        }
        if index == 50 {
            insert_bot(db.as_ref(), "tombstone-control", &env, "public", "bot", 1).await;
        }
        if index == 75 {
            insert_bot(db.as_ref(), "other-env-control", "prod", "public", "bot", 0).await;
        }
    }

    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());

    // Verify completeness BEFORE any policy GET: the LIBRARY state must hold
    // every live env Bot's fact, and the first public-group admission must
    // see the same values.
    let store = Arc::new(bcs_edge_permission_store::DbBotPolicyStore::sqlite(
        db.clone(),
        env.clone(),
    ));
    let mut expected = Vec::new();
    for index in 0..BACKFILL_BOTS {
        let id = backfill_id(index);
        expected.push(bcs_service_api::types::bot_policy::BotPolicyFact {
            id,
            granted: index % 2 == 0,
        });
    }
    // The Core batches at POLICY_BATCH, exactly like every admission caller.
    let policy = bcs_edge_permission::BotPolicyCore::new(store);
    use bcs_service_api::core::bot_policy::BotPolicyCoreService;
    let facts = policy
        .facts(&expected.iter().map(|fact| fact.id.clone()).collect::<Vec<_>>())
        .await
        .expect("library facts");
    let mut facts = facts;
    facts.sort_by(|left, right| left.id.cmp(&right.id));
    assert_eq!(facts, expected, "backfill covers every live env Bot exactly once");

    // Controls are never seeded.
    assert!(policy_rows(db.as_ref(), &env, "human_control").await.is_empty());
    assert!(policy_rows(db.as_ref(), &env, "tombstone-control").await.is_empty());
    assert!(policy_rows(db.as_ref(), "prod", "other-env-control").await.is_empty());

    // A first public-group admission (application precheck + facts) agrees
    // with the library state; no authenticated GET ran.
    assert!(policy.blocking(&public_ids).await.expect("public pass").is_empty());
    let blocked = policy.blocking(&protected_ids).await.expect("protected block");
    assert_eq!(blocked.len(), protected_ids.len());
    assert_eq!(blocked, protected_ids);

    // A second boot preserves every value (idempotent conditional inserts).
    let before = policy_rows(db.as_ref(), &env, &backfill_id(0)).await;
    drop(_stop);
    task.abort();
    let _ = task.await;
    let (addr2, task2) = boot(test_config(&db_path, dir.path())).await;
    let _stop2 = Stop(task2.abort_handle());
    assert!(addr2.ip().is_loopback());
    assert_eq!(policy_rows(db.as_ref(), &env, &backfill_id(0)).await, before);
    let _ = addr;
}

#[tokio::test]
async fn boot_preserves_explicit_false_and_recovers_an_interrupted_backfill() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("interrupt.sqlite");
    let env = bcs::resolve_env();
    let db = fresh_db(&db_path).await;
    for index in 0..BACKFILL_BOTS {
        insert_bot(
            db.as_ref(),
            &backfill_id(index),
            &env,
            if index % 2 == 0 { "public" } else { "protected" },
            "bot",
            0,
        )
        .await;
    }

    // Model an interrupted earlier boot: the first page committed, the second
    // page never ran, and an explicitly-false public Bot must survive.
    for index in 0..100 {
        let id = backfill_id(index);
        let raw = if index == 10 {
            r#"{"allow_public_workflow_usage":false}"#
        } else if index % 2 == 0 {
            r#"{"allow_public_workflow_usage":true}"#
        } else {
            r#"{"allow_public_workflow_usage":false}"#
        };
        insert_policy(db.as_ref(), &env, &id, raw).await;
    }
    assert!(policy_rows(db.as_ref(), &env, &backfill_id(100)).await.is_empty());

    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    assert!(addr.ip().is_loopback());

    // The missing second-page row is filled from its visibility, and the
    // explicit false on a public Bot is never overwritten by the seed.
    assert_eq!(
        policy_rows(db.as_ref(), &env, &backfill_id(100)).await,
        vec![r#"{"allow_public_workflow_usage":true}"#.to_string()]
    );
    assert_eq!(
        policy_rows(db.as_ref(), &env, &backfill_id(10)).await,
        vec![r#"{"allow_public_workflow_usage":false}"#.to_string()]
    );

    // A repeated boot changes nothing.
    let mut values = Vec::with_capacity(BACKFILL_BOTS);
    for index in 0..BACKFILL_BOTS {
        values.push(policy_rows(db.as_ref(), &env, &backfill_id(index)).await);
    }
    drop(_stop);
    task.abort();
    let _ = task.await;
    let (addr2, task2) = boot(test_config(&db_path, dir.path())).await;
    let _stop2 = Stop(task2.abort_handle());
    assert!(addr2.ip().is_loopback());
    for index in 0..BACKFILL_BOTS {
        assert_eq!(
            policy_rows(db.as_ref(), &env, &backfill_id(index)).await,
            values[index]
        );
    }
}

#[tokio::test]
async fn boot_fails_fast_on_corrupt_or_duplicate_policy_then_recovers() {
    ensure_test_secrets();
    let env = bcs::resolve_env();

    for (label, raw) in [
        ("corrupt-json", r#"{"allow_public_workflow_usage":"#),
        (
            "duplicate-keys",
            r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#,
        ),
    ] {
        let dir = helpers::create_temp_bots_dir();
        let db_path = dir.path().join(format!("{label}.sqlite"));
        let db = fresh_db(&db_path).await;
        insert_bot(db.as_ref(), "bad-policy-bot", &env, "public", "bot", 0).await;
        insert_policy(db.as_ref(), &env, "bad-policy-bot", raw).await;
        let error = boot_expect_err(test_config(&db_path, dir.path())).await;
        let message = error.to_string();
        assert!(
            message.contains("bot policy"),
            "{label}: boot must fail in the bot policy startup backfill, got: {message}"
        );

        // Repair, then restart: the page re-scans from scratch and fills.
        db.execute(DbStatement::with_params(
            "DELETE FROM permission_profiles WHERE env=? AND bot_id=? AND name='bot_policy'",
            vec![DbValue::from(env.as_str()), DbValue::from("bad-policy-bot")],
        ))
        .await
        .expect("repair corrupt policy");
        let (addr, task) = boot(test_config(&db_path, dir.path())).await;
        let _stop = Stop(task.abort_handle());
        assert!(addr.ip().is_loopback());
        assert_eq!(
            policy_rows(db.as_ref(), &env, "bad-policy-bot").await,
            vec![r#"{"allow_public_workflow_usage":true}"#.to_string()]
        );
    }
}

#[tokio::test]
async fn boot_fails_when_the_last_backfill_page_cannot_write_then_recovers() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("last-page.sqlite");
    let env = bcs::resolve_env();
    let db = fresh_db(&db_path).await;
    for index in 0..BACKFILL_BOTS {
        insert_bot(
            db.as_ref(),
            &backfill_id(index),
            &env,
            if index % 2 == 0 { "public" } else { "protected" },
            "bot",
            0,
        )
        .await;
    }
    let last = backfill_id(100);
    db.execute(DbStatement::new(format!(
        "CREATE TRIGGER reject_last_page BEFORE INSERT ON permission_profiles \
         WHEN NEW.bot_id = '{last}' BEGIN SELECT RAISE(ABORT, 'last page write failure'); END"
    )))
    .await
    .expect("install last-page rejection trigger");

    let error = boot_expect_err(test_config(&db_path, dir.path())).await;
    assert!(
        error.to_string().contains("bot policy"),
        "last-page failure must surface as a bot policy boot failure, got: {error}"
    );
    assert!(policy_rows(db.as_ref(), &env, &last).await.is_empty());

    db.execute(DbStatement::new("DROP TRIGGER reject_last_page"))
        .await
        .expect("drop rejection trigger");
    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    assert!(addr.ip().is_loopback());
    assert_eq!(
        policy_rows(db.as_ref(), &env, &last).await,
        vec![r#"{"allow_public_workflow_usage":true}"#.to_string()]
    );
}

// ── Provider same-UUID resurrection ─────────────────────────────────────────

/// A Provider Bot retired and re-registered with the same stable
/// `provider_bot_ref` is resurrected under the SAME UUID, and its old Group
/// keeps opening Sessions. The resurrected registration resets its own policy
/// row, but no Session path reads it.
#[tokio::test]
async fn provider_same_uuid_resurrection_keeps_old_group_sessions() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("provider-resurrect.sqlite");
    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    let http = http();

    let provider = http
        .post(format!("http://{addr}/providers"))
        .header("X-Mock-User-Id", "11111111")
        .json(&json!({
            "name": "Policy resurrection provider",
            "protocol_version": "2.0",
            "auth": {"mode": "static_bearer"},
            "webhook_url": "https://example.test/policy-provider"
        }))
        .send()
        .await
        .expect("register provider");
    assert!(provider.status().is_success(), "provider: {}", provider.status());
    let provider: serde_json::Value = provider.json().await.unwrap();
    let provider_id = provider["provider_id"].as_str().unwrap().to_string();
    let provider_admin_token = provider["provider_admin_token"].as_str().unwrap().to_string();

    // Provider-management registration owns same-ref reactivation; the
    // dedicated `/register` token flow intentionally rejects an existing ID.
    let register_with = || {
        http.post(format!(
            "http://{addr}/providers/{provider_id}/bots"
        ))
        .bearer_auth(&provider_admin_token)
        .json(&json!({
            "provider_bot_ref": "survivor-ref",
            "name": "Provider Survivor",
            "owners": ["11111111"]
        }))
        .send()
    };
    let first = register_with()
        .await
        .expect("first provider registration");
    let first_status = first.status();
    let first: serde_json::Value = first.json().await.unwrap();
    assert!(first_status.is_success(), "first: {first_status} {first}");
    let provider_bot = first["bot_uuid"].as_str().unwrap().to_string();
    let first_token = first["bot_runtime_token"].as_str().unwrap().to_string();

    // A public, policy-granted participant so the Legacy Group can be formed.
    let (participant, participant_token) =
        register_owned_bot_with_token(addr, "11111111", "Survivor Partner").await;
    assert_eq!(
        patch_policy(&http, addr, "11111111", &participant, true).await.0,
        200
    );
    assert_eq!(
        set_bot_visibility(&http, addr, &participant_token, &participant, "public").await,
        200
    );

    let created = http
        .post(format!("http://{addr}/groups"))
        .bearer_auth(&first_token)
        .json(&json!({
            "driver_bot": provider_bot,
            "participants": [{"bot_uuid": participant, "role": "consultant"}],
            "group_strategy": "chat",
            "visibility": "private",
            "create_initial_session": false
        }))
        .send()
        .await
        .expect("provider group create");
    assert!(created.status().is_success(), "group: {}", created.status());
    let created: serde_json::Value = created.json().await.unwrap();
    let group_id = created["id"]
        .as_str()
        .or_else(|| created["data"]["group_id"].as_str())
        .expect("group id")
        .to_string();
    let first_session = http
        .post(format!("http://{addr}/groups/{group_id}/sessions"))
        .bearer_auth(&first_token)
        .json(&json!({}))
        .send()
        .await
        .expect("provider session");
    assert!(first_session.status().is_success(), "session: {}", first_session.status());

    // Retire the provider Bot, then re-register the same stable ref.
    let retired = http
        .delete(format!(
            "http://{addr}/providers/{provider_id}/bots/survivor-ref"
        ))
        .bearer_auth(&provider_admin_token)
        .send()
        .await
        .expect("retire provider bot");
    assert!(retired.status().is_success(), "retire: {}", retired.status());
    let retired: serde_json::Value = retired.json().await.unwrap();
    assert_eq!(retired["deleted"], true, "retirement must commit: {retired}");
    assert_eq!(retired["bot_uuid"], provider_bot);

    let second = register_with()
        .await
        .expect("resurrection registration");
    let second_status = second.status();
    let second: serde_json::Value = second.json().await.unwrap();
    assert!(second_status.is_success(), "resurrection status: {second}");
    assert_eq!(
        second["bot_uuid"], provider_bot,
        "same provider_bot_ref must resurrect the SAME UUID: {second}"
    );
    let second_token = second["bot_runtime_token"].as_str().unwrap().to_string();
    assert_ne!(second_token, first_token, "resurrection rotates the runtime token");

    // The old Group still has the same driver and still opens Sessions.
    let resumed = http
        .post(format!("http://{addr}/groups/{group_id}/sessions"))
        .bearer_auth(&second_token)
        .json(&json!({}))
        .send()
        .await
        .expect("resurrected session");
    assert!(
        resumed.status().is_success(),
        "old-group session after resurrection: {}",
        resumed.status()
    );
    let detail = get_group(&http, addr, "11111111", &group_id).await;
    assert!(
        roster(&detail).contains(&provider_bot),
        "the old Group keeps the resurrected UUID: {detail}"
    );
}

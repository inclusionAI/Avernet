use super::*;

// ── 11.5 AC-03 zero-read evidence ────────────────────────────────────────────

async fn channel_server() -> RecordedServer {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("policy-ac03.sqlite");
    let mut config = test_config(&db_path, dir.path());
    config.bcs_endpoint = Some("https://bcn.example.test/".into());
    config.channels.enabled = true;
    config.channels.providers.insert(
        TEST_CHANNEL.to_string(),
        bcs_config_api::ChannelProviderConfig {
            enabled: true,
            options: Default::default(),
        },
    );
    boot_recorded(config, dir, &db_path).await
}

#[tokio::test]
async fn channel_conflict_only_discloses_readable_bot_or_group() {
    let server = channel_server().await;
    let addr = server.addr;
    let (bot, _) = register_owned_bot_with_token(addr, "alice", "Original Bot").await;
    let (other, _) = register_owned_bot_with_token(addr, "alice", "Another Bot").await;
    let (status, group) = create_group(&http(), addr, "alice", &bot, &other, "Original Group").await;
    assert_eq!(status, 201, "{group}");
    let group_id = group["data"]["group_id"].as_str().unwrap();

    for (kind, id, name, original) in [
        ("bot", bot.as_str(), "Original Bot", json!({"bot":{"bot_id":bot}})),
        ("group", group_id, "Original Group", json!({"group":{"group_id":group_id}})),
    ] {
        let request = |user: &str, target: serde_json::Value| post_session(
            &server,
            "/channels/bindings".into(),
            ("X-Mock-User-Id", user.into()),
            json!({
                "channel_type":TEST_CHANNEL,
                "account_ref":format!("account-{kind}"),
                "target":target,
                "outbound_visibility":"full_transcript",
                "config":{"private":"do-not-return"}
            }),
        );
        let created = request("alice", original).await;
        assert_eq!(created.status(), 200, "create {kind} binding");
        for user in ["alice", "bob"] {
            let response = request(user, json!({"bot":{"bot_id":other}})).await;
            assert_eq!(response.status(), 409);
            let bytes = to_bytes(response.into_body(), usize::MAX).await.unwrap();
            let body: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
            assert_eq!(body["code"], "conflict");
            assert_eq!(body["params"]["reason"], body["message"]);
            assert!(!body.to_string().contains("do-not-return"));
            if user == "alice" {
                assert_eq!(body["params"]["conflicting_target"],
                    json!({"type":kind,"id":id,"name":name}), "{body}");
            } else {
                assert!(body["params"].get("conflicting_target").is_none());
                assert!(!body.to_string().contains(id));
                assert!(!body.to_string().contains(name));
            }

            let response = post_session(
                &server,
                "/openapi/v1/collaboration/channels/bindings".into(),
                ("x-avernet-principal", principal_header(user)),
                json!({
                    "channel_type":TEST_CHANNEL,
                    "account_ref":format!("account-{kind}"),
                    "target":{"group":{"group_id":group_id}},
                    "outbound_visibility":"full_transcript",
                    "config":{}
                }),
            ).await;
            assert_eq!(response.status(), 409);
            let bytes = to_bytes(response.into_body(), usize::MAX).await.unwrap();
            let v1: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
            assert_eq!(v1["data"]["error_code"], "channel_binding_conflict");
            assert!(!v1.to_string().contains("do-not-return"));
            if user == "alice" {
                assert_eq!(v1["data"]["details"]["conflicting_target"],
                    body["params"]["conflicting_target"]);
            } else {
                assert!(v1["data"].get("details").is_none());
                assert!(!v1.to_string().contains(id));
                assert!(!v1.to_string().contains(name));
            }
        }
    }
    for (kind, channel, expected) in [
        ("group", "dingtalk", Some("https://bcn.example.test/channels/dingtalk/callback")),
        ("group", TEST_CHANNEL, None),
        ("bot", "dingtalk", None),
    ] {
        let response = http()
            .get(format!("http://{addr}/openapi/v1/collaboration/channels/bindings/by-target"))
            .header("x-avernet-principal", principal_header("alice"))
            .query(&[("target_type", kind), ("target_id", group_id), ("channel_type", channel)])
            .send().await.unwrap();
        assert_eq!(response.status(), 200);
        let body: serde_json::Value = response.json().await.unwrap();
        assert_eq!(body["data"]["callback_url"].as_str(), expected);
    }
    server.shutdown().await;
}

#[tokio::test]
async fn ordinary_flows_never_read_the_policy() {
    let server = channel_server().await;
    let addr = server.addr;
    let http = http();
    let env = bcs::resolve_env();

    let (a, a_token) = register_owned_bot_with_token(addr, "alice", "Ac03 A").await;
    let (b, b_token) = register_owned_bot_with_token(addr, "alice", "Ac03 B").await;
    let (c, _c_token) = register_owned_bot_with_token(addr, "alice", "Ac03 C").await;
    assert_eq!(patch_policy(&http, addr, "alice", &a, true).await.0, 200);
    assert_eq!(patch_policy(&http, addr, "alice", &b, true).await.0, 200);
    assert_eq!(patch_policy(&http, addr, "alice", &c, true).await.0, 200);

    let (status, g1) = create_group(&http, addr, "alice", &a, &b, "ac03-one").await;
    assert_eq!(status, 201, "{g1}");
    let group_one = g1["data"]["group_id"].as_str().unwrap().to_string();
    let (status, g2) = create_group(&http, addr, "alice", &a, &b, "ac03-two").await;
    assert_eq!(status, 201, "{g2}");
    let group_two = g2["data"]["group_id"].as_str().unwrap().to_string();
    assert_eq!(
        patch_group_visibility(&http, addr, "alice", &group_one, "public").await.0,
        200
    );
    assert_eq!(
        patch_group_visibility(&http, addr, "alice", &group_two, "public").await.0,
        200
    );

    // Validate the counters against one REAL public admission: a private
    // group becoming public performs the batched policy read.
    let (status, g3) = create_group(&http, addr, "alice", &a, &c, "ac03-control").await;
    assert_eq!(status, 201, "{g3}");
    let control_group = g3["data"]["group_id"].as_str().unwrap().to_string();
    server.traffic.reset();
    let (status, _) =
        patch_group_visibility(&http, addr, "alice", &control_group, "public").await;
    assert_eq!(status, 200);
    let validated = server.traffic.snapshot();
    assert!(
        validated.facts >= 1 && validated.reads >= 1 && validated.writes == 0,
        "real admission must read the policy exactly through facts: {validated:?}"
    );

    // B is now denied in TWO public groups; close it.
    assert_eq!(patch_policy(&http, addr, "alice", &b, false).await.0, 200);

    let roster_one = roster(&get_group(&http, addr, "alice", &group_one).await);
    let roster_two = roster(&get_group(&http, addr, "alice", &group_two).await);
    let (status, session) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "{session}");
    let session_id = session["data"]["session_id"].as_str().unwrap().to_string();

    // Per-case evidence: business result + unchanged fixed roster + zero
    // policy reads/writes.
    server.traffic.reset();
    let (status, _) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "non-member session create");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "session create");

    server.traffic.reset();
    assert_eq!(
        post_session(&server, format!("/sessions/{session_id}/chat"),
            ("authorization", format!("Bearer {a_token}")), json!({"message": "resume message"}))
            .await.status(),
        200,
        "message continue/resume"
    );
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "message resume");

    server.traffic.reset();
    let (status, _) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "session resume");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "session resume");

    server.traffic.reset();
    assert_eq!(
        post_session(&server, format!("/openapi/v1/collaboration/sessions/{session_id}/participants"),
            ("x-avernet-principal", principal_header("alice")), json!({"bot_uuid": c}))
            .await.status(),
        200,
        "temporary session member add"
    );
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "temp member add");

    server.traffic.reset();
    let (status, binding) = create_channel_binding(&http, addr, "alice", &group_one).await;
    assert_eq!(status, 201, "channel create: {binding}");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "channel create");

    // 11.5 rerun: a REAL failed run whose only node is bound to the closed
    // B (a member of the public group), then the real rerun path. The run
    // must inherit the historical plan/bindings and re-dispatch to B while
    // reading zero policy rows.
    let mut b_ws = helpers::MockBot::reconnect(addr, &b_token).await;
    let started = post_session(
        &server,
        format!("/sessions/{session_id}/state-machine-runs"),
        ("authorization", format!("Bearer {a_token}")),
        json!({
            "definition_yaml": RERUN_DEFINITION,
            "participant_bindings": {
                "worker": {"source": "manual", "bot_ids": [b]}
            },
            "input": {"question": "policy rerun"}
        }),
    ).await;
    let started_status = started.status();
    let body = to_bytes(started.into_body(), 1024 * 1024).await.unwrap();
    let started: serde_json::Value = serde_json::from_slice(&body).unwrap();
    assert_eq!(started_status, 202, "{started}");
    let source_run = started["run"]["run_id"].as_str().unwrap().to_string();
    let dispatch = next_chat_send(&mut b_ws).await;
    let dispatch_id = dispatch["id"].as_str().unwrap().to_string();
    b_ws.send_chat_error(&group_one, &dispatch_id, "policy rerun failure")
        .await;
    let failed = wait_run_status(&http, addr, "alice", &source_run, "failed").await;
    assert_eq!(failed["run"]["status"], "failed");

    server.traffic.reset();
    let rerun = http
        .post(format!(
            "http://{addr}/state-machine-runs/{source_run}/reruns"
        ))
        .header("x-avernet-principal", principal_header("alice"))
        .send()
        .await
        .expect("rerun");
    let rerun_status = rerun.status();
    let rerun: serde_json::Value = rerun.json().await.unwrap();
    assert!(rerun_status.is_success(), "rerun: {rerun_status} {rerun}");
    let rerun_id = rerun["run"]["run_id"].as_str().unwrap().to_string();
    assert_ne!(rerun_id, source_run, "rerun creates a new run");
    assert_eq!(rerun["run"]["status"], "running");
    // The historical plan/bindings were inherited: every node starts at a
    // fresh attempt with no artifact, and the dispatch reaches the same B.
    assert!(rerun["nodes"]
        .as_array()
        .expect("rerun nodes")
        .iter()
        .all(|node| node["artifact_text"].is_null() && node["attempt"] == 0));
    let redispatch = next_chat_send(&mut b_ws).await;
    assert_eq!(redispatch["method"], "chat.send");
    assert_ne!(
        redispatch["id"].as_str(),
        Some(dispatch_id.as_str()),
        "the rerun must issue a fresh dispatch"
    );
    assert_eq!(
        server.traffic.snapshot(),
        zero_traffic(),
        "real state-machine rerun with a closed policy B"
    );

    server.traffic.reset();
    let (status, mine) = list_my_groups(&http, addr, &a_token).await;
    assert_eq!(status, 200, "groups/my: {mine}");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "groups/my");

    // The fixed rosters never changed.
    assert_eq!(roster(&get_group(&http, addr, "alice", &group_one).await), roster_one);
    assert_eq!(roster(&get_group(&http, addr, "alice", &group_two).await), roster_two);

    // The fixture counters themselves are exercised off the hot path too.
    assert_eq!(
        policy_rows(server.db.as_ref(), &env, &b).await.len(),
        1,
        "B keeps exactly one stored policy row"
    );
    server.shutdown().await;
}

fn zero_traffic() -> TrafficSnapshot {
    TrafficSnapshot {
        facts: 0,
        ensure: 0,
        save: 0,
        reads: 0,
        writes: 0,
    }
}

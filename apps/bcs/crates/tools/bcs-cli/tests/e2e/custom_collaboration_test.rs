use crate::common::{TestContext, assert_failure, assert_success};
use wiremock::{
    Mock, ResponseTemplate,
    matchers::{bearer_token, body_json, method, path},
};

const WORKFLOW_YAML: &str = r#"name: Content workflow
participants:
  planner:
    required: true
  writer:
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      answer:
        kind: bot_task
        display_name: Answer
        assignee:
          type: bot_binding
          binding: writer
        instruction: Answer.
        final_output: true
"#;

fn validation_response(valid: bool) -> serde_json::Value {
    serde_json::json!({
        "valid": valid,
        "errors": if valid {
            serde_json::json!([])
        } else {
            serde_json::json!([{
                "code": "INVALID_DEFINITION",
                "path": "$",
                "message": "invalid workflow"
            }])
        },
        "summary": {
            "participants": 2,
            "nodes": 1,
            "initial_nodes": ["answer"],
            "final_output_node": "answer"
        },
        "participants": [
            {"binding": "planner", "required": true, "assigned": false},
            {"binding": "writer", "required": true, "assigned": true}
        ]
    })
}

#[tokio::test]
async fn collaborate_permission_queries_current_session_with_bot_token() {
    let ctx = TestContext::new()
        .await
        .expect("Failed to create test context");

    Mock::given(method("GET"))
        .and(path(
            "/sessions/group-1:abc12345/state-machine-permission",
        ))
        .and(bearer_token(&ctx.session.token))
        .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!({
            "session_id": "group-1:abc12345",
            "group_id": "group-1",
            "caller_bot_id": ctx.session.bot_uuid,
            "allowed": true,
            "reason_code": "allowed",
            "message": "the caller may start a one-shot state-machine run in this session",
            "policy_version": "session_state_machine_v1",
            "group_strategy": "chat",
            "group_owner_bot_id": ctx.session.bot_uuid
        })))
        .expect(1)
        .mount(&ctx.mock_server)
        .await;

    let output = ctx
        .cmd()
        .arg("collaborate")
        .arg("permission")
        .arg("--session")
        .arg("group-1:abc12345")
        .output()
        .expect("Failed to execute permission command");

    assert_success(&output);
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["allowed"], true);
    assert_eq!(json["reason_code"], "allowed");
    assert_eq!(json["session_id"], "group-1:abc12345");
}

#[tokio::test]
async fn collaborate_run_posts_yaml_bindings_and_input_once() {
    let ctx = TestContext::new()
        .await
        .expect("Failed to create test context");
    let yaml_file = ctx.temp_dir.path().join("one-shot.yaml");
    std::fs::write(&yaml_file, WORKFLOW_YAML).unwrap();

    Mock::given(method("POST"))
        .and(path("/sessions/group-1:abc12345/state-machine-runs"))
        .and(bearer_token(&ctx.session.token))
        .and(body_json(serde_json::json!({
            "definition_yaml": WORKFLOW_YAML,
            "participant_bindings": {
                "planner": {"source": "manual", "bot_ids": [ctx.session.bot_uuid]},
                "writer": {"source": "manual", "bot_ids": ["bot-writer"]}
            },
            "input": {"question": "resolve it"}
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(serde_json::json!({
            "run": {
                "run_id": "run-one-shot",
                "definition_id": "definition-one-shot",
                "definition_version": 1,
                "group_id": "group-1",
                "group_version": 1,
                "session_id": "group-1:abc12345",
                "created_by": ctx.session.bot_uuid,
                "status": "running",
                "input": {"question": "resolve it"},
                "created_at": 1,
                "updated_at": 1
            },
            "nodes": [],
            "judge_outputs": []
        })))
        .expect(1)
        .mount(&ctx.mock_server)
        .await;

    let output = ctx
        .cmd()
        .arg("collaborate")
        .arg("run")
        .arg(&yaml_file)
        .arg("--session")
        .arg("group-1:abc12345")
        .arg("--binding")
        .arg(format!("planner={}", ctx.session.bot_uuid))
        .arg("--binding")
        .arg("writer=bot-writer")
        .arg("--input")
        .arg(r#"{"question":"resolve it"}"#)
        .output()
        .expect("Failed to execute one-shot run command");

    assert_success(&output);
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["run"]["run_id"], "run-one-shot");
    assert_eq!(json["run"]["session_id"], "group-1:abc12345");
    assert_eq!(json["run"]["status"], "running");
}

#[tokio::test]
async fn collaborate_run_posts_undercover_game_opening_message() {
    let ctx = TestContext::new()
        .await
        .expect("Failed to create test context");
    let yaml_file = ctx.temp_dir.path().join("one-shot-panel.yaml");
    let params_file = ctx.temp_dir.path().join("panel-params.json");
    std::fs::write(&yaml_file, WORKFLOW_YAML).unwrap();
    std::fs::write(
        &params_file,
        r#"{"runId":"{{bcs.run_id}}","groupId":"{{bcs.group_id}}","sessionId":"{{bcs.session_id}}","gameSessionId":"{{bcs.session_id}}","phase":"speaking","round":1,"host":{"actorId":"referee","displayName":"主持人"},"seatOrder":["human"],"players":[{"actorId":"human","displayName":"1号 你","isHuman":true,"alive":true}],"nodeActorMap":{"speak_1":"human"},"currentViewerActorId":"human","currentAction":{"actorId":"human","type":"speech","nodeId":"speak_1"}}"#,
    )
    .unwrap();

    Mock::given(method("POST"))
        .and(path("/sessions/group-1:abc12345/state-machine-runs"))
        .and(bearer_token(&ctx.session.token))
        .and(body_json(serde_json::json!({
            "definition_yaml": WORKFLOW_YAML,
            "participant_bindings": {
                "writer": {"source": "manual", "bot_ids": ["bot-writer"]}
            },
            "input": {},
            "opening_message": {
                "type": "panel",
                "component": "bcsPanel.UndercoverGamePanel",
                "params": {
                    "runId": "{{bcs.run_id}}",
                    "groupId": "{{bcs.group_id}}",
                    "sessionId": "{{bcs.session_id}}",
                    "gameSessionId": "{{bcs.session_id}}",
                    "phase": "speaking",
                    "round": 1,
                    "host": {"actorId": "referee", "displayName": "主持人"},
                    "seatOrder": ["human"],
                    "players": [{"actorId": "human", "displayName": "1号 你", "isHuman": true, "alive": true}],
                    "nodeActorMap": {"speak_1": "human"},
                    "currentViewerActorId": "human",
                    "currentAction": {"actorId": "human", "type": "speech", "nodeId": "speak_1"}
                },
                "tab": {
                    "id": "undercover-session-1-speak-r1-a1-{{bcs.run_id}}",
                    "title": "谁是卧底 · 第 1 轮发言",
                    "closable": true
                }
            }
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(serde_json::json!({
            "run": {
                "run_id": "run-one-shot-panel",
                "definition_id": "definition-one-shot",
                "definition_version": 1,
                "group_id": "group-1",
                "group_version": 1,
                "session_id": "group-1:abc12345",
                "created_by": ctx.session.bot_uuid,
                "status": "running",
                "input": {},
                "created_at": 1,
                "updated_at": 1
            },
            "nodes": [],
            "judge_outputs": []
        })))
        .expect(1)
        .mount(&ctx.mock_server)
        .await;

    let output = ctx
        .cmd()
        .arg("collaborate")
        .arg("run")
        .arg(&yaml_file)
        .arg("--session")
        .arg("group-1:abc12345")
        .arg("--binding")
        .arg("writer=bot-writer")
        .arg("--panel-component")
        .arg("bcsPanel.UndercoverGamePanel")
        .arg("--panel-params")
        .arg(format!("@{}", params_file.display()))
        .arg("--panel-tab-id")
        .arg("undercover-session-1-speak-r1-a1-{{bcs.run_id}}")
        .arg("--panel-tab-title")
        .arg("谁是卧底 · 第 1 轮发言")
        .arg("--panel-tab-closable")
        .arg("true")
        .output()
        .expect("Failed to execute panel one-shot run command");

    assert_success(&output);
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["run"]["run_id"], "run-one-shot-panel");
}

#[tokio::test]
async fn collaboration_validate_calls_server_validation_api() {
    let ctx = TestContext::new()
        .await
        .expect("Failed to create test context");
    let yaml_file = ctx.temp_dir.path().join("workflow.yaml");
    std::fs::write(&yaml_file, WORKFLOW_YAML).unwrap();

    Mock::given(method("POST"))
        .and(path("/collaboration/definitions/validate"))
        .and(body_json(serde_json::json!({
            "definition_yaml": WORKFLOW_YAML
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(validation_response(true)))
        .expect(1)
        .mount(&ctx.mock_server)
        .await;

    let output = ctx
        .cmd()
        .arg("collaboration")
        .arg("validate")
        .arg(&yaml_file)
        .output()
        .expect("Failed to execute validation command");

    assert_success(&output);
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["valid"], true);
    assert_eq!(json["participants"][1]["binding"], "writer");
}

#[tokio::test]
async fn collaboration_validate_exits_nonzero_for_invalid_report() {
    let ctx = TestContext::new()
        .await
        .expect("Failed to create test context");
    let yaml_file = ctx.temp_dir.path().join("invalid.yaml");
    std::fs::write(&yaml_file, "invalid: true\n").unwrap();

    Mock::given(method("POST"))
        .and(path("/collaboration/definitions/validate"))
        .respond_with(ResponseTemplate::new(200).set_body_json(validation_response(false)))
        .mount(&ctx.mock_server)
        .await;

    let output = ctx
        .cmd()
        .arg("collaboration")
        .arg("validate")
        .arg(&yaml_file)
        .output()
        .expect("Failed to execute validation command");

    assert_failure(&output, Some(1));
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["valid"], false);
    assert_eq!(json["errors"][0]["code"], "INVALID_DEFINITION");
}

#[tokio::test]
async fn collaboration_create_validates_then_posts_state_machine_group() {
    assert_collaboration_create(false, true).await;
}

#[tokio::test]
async fn collaboration_create_no_session_preserves_definition_and_skips_session_lookup() {
    assert_collaboration_create(true, false).await;
}

#[tokio::test]
async fn collaboration_create_no_session_rejects_server_that_created_session() {
    assert_collaboration_create(true, true).await;
}

async fn assert_collaboration_create(no_session: bool, server_creates_session: bool) {
    let ctx = TestContext::new()
        .await
        .expect("Failed to create test context");
    let yaml_file = ctx.temp_dir.path().join("workflow.yaml");
    std::fs::write(&yaml_file, WORKFLOW_YAML).unwrap();

    Mock::given(method("POST"))
        .and(path("/collaboration/definitions/validate"))
        .and(bearer_token(&ctx.session.token))
        .respond_with(ResponseTemplate::new(200).set_body_json(validation_response(true)))
        .expect(1)
        .mount(&ctx.mock_server)
        .await;
    Mock::given(method("POST"))
        .and(path("/groups"))
        .and(bearer_token(&ctx.session.token))
        .and(body_json(serde_json::json!({
            "id": null,
            "label": null,
            "driver_bot": "bot-driver",
            "participants": [],
            "participant_bindings": {
                "planner": {"source": "manual", "bot_ids": ["bot-driver"]},
                "writer": {"source": "manual", "bot_ids": ["bot-writer"]}
            },
            "context": "Produce an article",
            "topic": "Article workflow",
            "group_strategy": "state_machine",
            "create_initial_session": !no_session,
            "human_mention_notify_mode": "all",
            "originator": "bot-driver",
            "collaboration_definition_yaml": WORKFLOW_YAML,
            "auto_start_on_service_invocation": false
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!({
            "id": "custom-group-1",
            "driver_bot": "bot-driver",
            "participants": ["bot-driver", "bot-writer"],
            "chat_url": "http://example.test/groups/custom-group-1",
            "session_id": server_creates_session.then_some("custom-group-1:initial"),
            "group_kind": "normal",
            "created": true
        })))
        .expect(1)
        .mount(&ctx.mock_server)
        .await;

    let mut command = ctx.cmd();
    command
        .arg("collaboration")
        .arg("create")
        .arg(&yaml_file)
        .arg("--driver")
        .arg("bot-driver")
        .arg("--binding")
        .arg("planner=bot-driver")
        .arg("--binding")
        .arg("writer=bot-writer")
        .arg("--context")
        .arg("Produce an article")
        .arg("--topic")
        .arg("Article workflow");
    if no_session {
        command.arg("--no-session");
    }
    let output = command.output()
        .expect("Failed to execute create custom group command");

    assert_eq!(ctx.mock_server.received_requests().await.unwrap().len(), 2,
        "only validation and group creation requests are expected");
    if no_session && server_creates_session {
        assert_failure(&output, Some(1));
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(stderr.contains("did not honor --no-session"), "{stderr}");
        assert!(stderr.contains("custom-group-1:initial"), "{stderr}");
        return;
    }
    assert_success(&output);
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(json["id"], "custom-group-1");
    assert_eq!(
        json["participants"],
        serde_json::json!(["bot-driver", "bot-writer"])
    );
    assert_eq!(json["session_id"], serde_json::json!(server_creates_session.then_some("custom-group-1:initial")));
}

fn loop_fixture() -> serde_json::Value {
    serde_json::from_str(include_str!("../../../../../tests/fixtures/fixed_loop_api.json")).unwrap()
}

#[tokio::test]
async fn creator_queries_use_bot_auth_and_only_the_requested_projection() {
    let ctx = TestContext::new().await.unwrap();
    let id = "c36d9372-a4e3-4dfe-b099-c6f5b19f1999";
    for (flags, suffix, expected) in [
        (vec!["--result"], "result".to_string(), serde_json::json!({
            "run_id":"run-1", "creator_bot_id":"bot-a", "session_id":"session-1",
            "group_id":"g", "status":"failed", "reason":"human_timeout",
            "workflow":"Review", "node_id":"review", "attempt":0, "completed_nodes":[]
        })),
        (vec!["--submission-id", id], format!("submissions/{id}"), serde_json::json!({
            "run":{"run_id":"run-1","created_by":"bot-a","group_id":"g","session_id":"session-1"}
        })),
    ] {
        Mock::given(method("GET")).and(path(format!("/state-machine-runs/run-1/{suffix}")))
            .and(bearer_token(&ctx.session.token))
            .respond_with(ResponseTemplate::new(200).set_body_json(&expected))
            .expect(1).mount(&ctx.mock_server).await;
        let output = ctx.cmd().args(["--json", "collaborate", "query", "--run", "run-1"])
            .args(flags).output().unwrap();
        assert_success(&output);
        assert_eq!(serde_json::from_slice::<serde_json::Value>(&output.stdout).unwrap(), expected);
    }
    assert_eq!(ctx.mock_server.received_requests().await.unwrap().len(), 2);
}

#[tokio::test]
async fn creator_query_denial_never_falls_back_to_human_run_details() {
    let ctx = TestContext::new().await.unwrap();
    Mock::given(method("GET")).and(path("/state-machine-runs/run-1/result"))
        .respond_with(ResponseTemplate::new(403)).expect(1).mount(&ctx.mock_server).await;
    let args = ["collaborate", "query", "--run", "run-1", "--result"];
    assert_failure(&ctx.cmd().args(args).output().unwrap(), Some(1));
    for extra in [vec!["--node", "review"], vec!["--pending"], vec!["--graph"], vec!["--submission-id","x"]] {
        assert_failure(&ctx.cmd().args(args).args(extra).output().unwrap(), Some(2));
    }
    assert_eq!(ctx.mock_server.received_requests().await.unwrap().len(), 1);
}

#[tokio::test]
async fn loop_query_preserves_metadata_and_shows_graph_routes() {
    let ctx = TestContext::new().await.unwrap();
    let fixture = loop_fixture();
    for (suffix, key) in [("", "run"), ("/graph", "graph"), ("/nodes/historical-work-3", "node"), ("/pending-human-nodes", "pending_later")] {
        Mock::given(method("GET")).and(path(format!("/state-machine-runs/run-1{suffix}")))
            .and(bearer_token(&ctx.session.token))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!({"code":20000,"data":fixture[key]})))
            .mount(&ctx.mock_server).await;
    }
    let run = ctx.cmd().args(["collaborate", "query", "--run", "run-1"]).output().unwrap();
    assert_success(&run);
    assert_eq!(serde_json::from_slice::<serde_json::Value>(&run.stdout).unwrap(), fixture["run"]);
    for (args, expected) in [
        (vec!["--graph"], "exhausted / exhausted (actual: again)"),
        (vec!["--node", "historical-work-3"], "Logical work · Loop rounds · iteration 3/3"),
        (vec!["--pending"], "Reply using --node historical-work-3"),
    ] {
        let output = ctx.cmd().args(["--no-json", "collaborate", "query", "--run", "run-1"]).args(args).output().unwrap();
        assert_success(&output);
        assert!(String::from_utf8_lossy(&output.stdout).contains(expected), "{}", String::from_utf8_lossy(&output.stdout));
    }
}

#[tokio::test]
async fn loop_response_only_posts_to_the_returned_pending_execution_node() {
    let ctx = TestContext::new().await.unwrap();
    let fixture = loop_fixture();
    Mock::given(method("GET")).and(path("/state-machine-runs/run-1/pending-human-nodes"))
        .respond_with(ResponseTemplate::new(200).set_body_json(&fixture["pending_later"]))
        .expect(2).mount(&ctx.mock_server).await;
    Mock::given(method("POST")).and(path("/state-machine-runs/run-1/nodes/historical-work-3/respond"))
        .and(bearer_token(&ctx.session.token)).and(body_json(serde_json::json!({"content":"approved final result"})))
        .respond_with(ResponseTemplate::new(200).set_body_json(&fixture["node"]))
        .expect(1).mount(&ctx.mock_server).await;
    let stale = ctx.cmd().args(["collaborate", "respond", "--run", "run-1", "--node", "historical-work-1", "--content", "old response"]).output().unwrap();
    assert_failure(&stale, Some(1));
    assert!(String::from_utf8_lossy(&stale.stderr).contains("not pending"));
    let output = ctx.cmd().args(["collaborate", "respond", "--run", "run-1", "--node", "historical-work-3", "--content", "approved final result"]).output().unwrap();
    assert_success(&output);
    assert_eq!(serde_json::from_slice::<serde_json::Value>(&output.stdout).unwrap(), fixture["node"]);
}

#[tokio::test]
async fn loop_validation_displays_paths_and_execution_preview() {
    let ctx = TestContext::new().await.unwrap();
    let file = ctx.temp_dir.path().join("loop.yaml");
    let yaml = include_str!("../../../../../tests/fixtures/fixed_loop_authoring.yaml");
    std::fs::write(&file, yaml).unwrap();
    let fixture = loop_fixture();
    let mut response = validation_response(true);
    response["warnings"] = serde_json::json!([{ "code": "VALIDATION_ONLY_FEATURE", "path": "runtime.state_machine.version", "message": "v2 execution is disabled" }]);
    response["graph"] = fixture["graph"].clone();
    response["graph"]["execution_graph_mode"] = serde_json::json!("acyclic");
    response["graph"]["graph_mode"] = serde_json::json!("hierarchical");
    Mock::given(method("POST")).and(path("/collaboration/definitions/validate")).and(body_json(serde_json::json!({"definition_yaml": yaml})))
        .respond_with(ResponseTemplate::new(200).set_body_json(response)).mount(&ctx.mock_server).await;
    let output = ctx.cmd().args(["--no-json", "collaboration", "validate"]).arg(file).output().unwrap();
    assert_success(&output);
    let text = String::from_utf8_lossy(&output.stdout);
    assert!(text.contains("VALID"));
    assert!(text.contains("VALIDATION_ONLY_FEATURE runtime.state_machine.version: v2 execution is disabled"));
    assert!(text.contains("iteration 3/3"));
    assert!(text.contains("Graph: hierarchical → acyclic"));
}

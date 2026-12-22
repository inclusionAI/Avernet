use super::*;

const SUBMISSION: &str = "cec4c251c6b44d56b12872c126c7063b";

async fn trial() -> (Fixture, String, String) {
    let fixture = Fixture::new().await;
    let mut request = group_request("chat");
    request["create_initial_session"] = json!(true);
    let (status, created) = fixture.request("POST", "/groups", request).await;
    assert_eq!(status, StatusCode::OK, "{created}");
    let sid = created["session_id"].as_str().unwrap();
    let (status, start) = fixture.request("POST", &format!("/sessions/{sid}/state-machine-runs"), json!({
        "definition_yaml": WORKFLOW_YAML,
        "participant_bindings":{"writer":{"source":"manual","bot_ids":["member-bot"]}},
        "input":{"submission_id":SUBMISSION,"word":"word-sentinel"}
    })).await;
    assert_eq!(status, StatusCode::ACCEPTED, "{start}");
    let run = start["run"]["run_id"].as_str().unwrap().to_owned();
    fixture.runtime.cancel_state_machine_run(bcs_service_api::CancelStateMachineRunCommand {
        run_id: run.clone(), reason: Some("cancel-sentinel".into()),
    }).await.unwrap();
    (fixture, run, sid.to_owned())
}

async fn lookup(fixture: &Fixture, uri: &str, bearer: Option<&str>, expected: StatusCode) -> Value {
    let mut request = Request::builder().uri(uri);
    if let Some(token) = bearer {
        request = request.header("authorization", format!("Bearer {token}"));
    }
    let response = fixture.app.clone().oneshot(request.body(Body::empty()).unwrap()).await.unwrap();
    assert_eq!(response.headers()["cache-control"], "no-store");
    let status = response.status();
    let body = to_bytes(response.into_body(), usize::MAX).await.unwrap();
    assert_eq!(status, expected, "{}", String::from_utf8_lossy(&body));
    assert!(!String::from_utf8_lossy(&body).contains("sentinel"));
    serde_json::from_slice(&body).unwrap()
}

#[tokio::test]
async fn launch_rejection_binds_only_a_valid_submission_id_and_never_echoes_input() {
    let (fixture, _, sid) = trial().await;
    let uri = format!("/sessions/{sid}/state-machine-runs");
    for id in [json!(SUBMISSION), json!("word-sentinel"), Value::Null] {
        let (status, body) = fixture.request("POST", &uri, json!({
            "definition_yaml": WORKFLOW_YAML, "participant_bindings": {},
            "opening_message": 1,
            "input": {"submission_id": id, "word":"word-sentinel"}
        })).await;
        assert_eq!(status, StatusCode::BAD_REQUEST);
        assert_eq!(body["error"], "invalid_opening_message");
        assert!(!body.to_string().contains("sentinel"));
        if id == SUBMISSION {
            assert_eq!(body["rejected_submission_id"], SUBMISSION);
        } else {
            assert!(body.get("rejected_submission_id").is_none());
        }
    }
}

#[tokio::test]
async fn creator_result_and_submission_use_only_authenticated_bot_identity() {
    let (fixture, run, sid) = trial().await;
    let base = format!("/state-machine-runs/{run}");
    let result = format!("{base}/result");
    let submission = format!("{base}/submissions/{SUBMISSION}");
    for uri in [&result, &submission] {
        lookup(&fixture, uri, None, StatusCode::UNAUTHORIZED).await;
        lookup(&fixture, &format!("{uri}?caller_bot_id=lead-bot"), Some("member-token"), StatusCode::FORBIDDEN).await;
        lookup(&fixture, uri, Some("other-environment-token"), StatusCode::UNAUTHORIZED).await;
    }
    let creator = Some("lead-token");
    assert_eq!(lookup(&fixture, &result, creator, StatusCode::OK).await, json!({
        "run_id":run, "group_id":"new-group", "session_id":sid, "creator_bot_id":"lead-bot",
        "workflow":"Deferred workflow", "status":"aborted", "reason":"user_aborted",
        "node_id":null, "attempt":null, "completed_nodes":[]
    }));
    assert_eq!(lookup(&fixture, &submission, creator, StatusCode::OK).await, json!({
        "run":{"run_id":run, "group_id":"new-group", "session_id":sid, "created_by":"lead-bot"}
    }));
    lookup(&fixture, &format!("{base}/submissions/invalid"), creator, StatusCode::BAD_REQUEST).await;
    let wrong = format!("{base}/submissions/cec4c251c6b44d56b12872c126c7063c");
    lookup(&fixture, &wrong, creator, StatusCode::NOT_FOUND).await;
}

#[tokio::test]
async fn ownership_transfer_never_retargets_the_result_and_live_membership_is_required() {
    let (fixture, run, _) = trial().await;
    let uri = format!("/state-machine-runs/{run}/result");
    let mut group = fixture.groups.get("new-group").await.unwrap();
    group.driver_bot = "member-bot".into();
    fixture.groups.upsert(group.clone()).await.unwrap();
    lookup(&fixture, &uri, Some("member-token"), StatusCode::FORBIDDEN).await;
    lookup(&fixture, &uri, Some("lead-token"), StatusCode::OK).await;
    group.participants.retain(|p| p.bot_uuid != "lead-bot");
    fixture.groups.upsert(group).await.unwrap();
    lookup(&fixture, &uri, Some("lead-token"), StatusCode::FORBIDDEN).await;
}

#[tokio::test]
async fn closing_the_group_revokes_both_creator_queries() {
    let (fixture, run, _) = trial().await;
    fixture.groups.update_status("new-group", bcs_domain::GroupStatus::Closed).await.unwrap();
    for suffix in ["result".to_string(), format!("submissions/{SUBMISSION}")] {
        lookup(&fixture, &format!("/state-machine-runs/{run}/{suffix}"),
            Some("lead-token"), StatusCode::FORBIDDEN).await;
    }
}

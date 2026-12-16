//! Publication precedence: unpublished groups and snapshot faults answer
//! their typed rows with the seam never called.

use crate::common::*;

#[tokio::test]
async fn get_is_not_a_subscribe_alias() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let response = service
        .oneshot(request(
            "GET",
            &format!("{GROUP}/tasks/task-1:subscribe"),
            &[
                ("a2a-version", "1.0"),
                ("a2a-extensions", GROUP_CALLER_URI),
                ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
            ],
            None,
        ))
        .await
        .expect("GET on :subscribe");
    assert_ne!(response.status(), StatusCode::OK);
    assert_ne!(
        response.headers()["content-type"], "text/event-stream",
        "GET never aliases POST subscribe (the same-version proto annotation is not the binding)"
    );
    assert!(execution.take_calls().is_empty());
}

#[tokio::test]
async fn encoded_task_delimiters_are_data_not_actions() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let headers = [("a2a-version", "1.0"), ("a2a-extensions", GROUP_CALLER_URI),
        ("BCS-Group-Caller-Params", r#"{"caller":{"id":"a"}}"#), ("content-type", "application/json")];
    for (wire, id) in [("task%3A1", "task:1"), ("task%3asubscribe", "task:subscribe"), ("task%253A1", "task%3A1")] {
        let url = format!("{GROUP}/tasks/{wire}");
        let response = service.clone().oneshot(request("GET", &url, &headers, None)).await.unwrap();
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert!(matches!(&execution.take_calls()[..], [call] if matches!(&call.operation, GroupOperation::Get(op) if op.task_id == id)));
        let response = service.clone().oneshot(request("POST", &format!("{url}:subscribe"), &headers, Some(json!({"id":id})))).await.unwrap();
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert!(matches!(&execution.take_calls()[..], [call] if matches!(&call.operation, GroupOperation::Subscribe(op) if op.task_id == id)));
    }
    let response = service.oneshot(request("POST", &format!("{GROUP}/tasks/task%3Asubscribe"), &headers, Some(json!({"id":"task"})))).await.unwrap();
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(execution.take_calls().is_empty());
}

#[tokio::test]
async fn unpublished_groups_answer_404_after_the_parameter_gates_and_before_the_seam() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(
        Arc::new(StubPublication { published_ids: vec![], unavailable: false }),
        execution.clone(),
    );
    // Valid everything on an unpublished group: 404 GROUP_NOT_PUBLISHED,
    // with no executor call — the publication read refuses first.
    let response = service
        .clone()
        .oneshot(send_request(
            json!({GROUP_CALLER_URI: {"caller": {"id": "order-service"}}}),
            &[],
        ))
        .await
        .expect("valid on unpublished");
    assert_eq!(response.status(), StatusCode::NOT_FOUND);
    let body = body_json(response).await;
    assert_a2a_error_contract(404, &body, "NOT_FOUND", "GROUP_NOT_PUBLISHED", "bcs.avernet.com");

    // The wire/negotiation gates still answer their own conditions first:
    // the group is simply never entered with a bad call.
    let mut invalid = send_request(
        json!({GROUP_CALLER_URI: {"caller": {"id": "order-service"}}}),
        &[],
    );
    invalid.headers_mut().remove("a2a-extensions");
    let response = service
        .clone()
        .oneshot(invalid)
        .await
        .expect("invalid on unpublished");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "EXTENSION_SUPPORT_REQUIRED", "a2a-protocol.org");
    assert!(execution.take_calls().is_empty(), "the seam is never called for an unpublished group");
}

#[tokio::test]
async fn publication_snapshot_faults_answer_503_not_a_fake_404() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(
        Arc::new(StubPublication { published_ids: vec![], unavailable: true }),
        execution.clone(),
    );
    let response = service
        .oneshot(send_request(
            json!({GROUP_CALLER_URI: {"caller": {"id": "order-service"}}}),
            &[],
        ))
        .await
        .expect("snapshot fault");
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    let body = body_json(response).await;
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "PUBLICATION_UNAVAILABLE", "bcs.avernet.com");
    assert!(
        !serde_json::to_string(&body).unwrap().contains("store unreadable"),
        "the dependency detail never leaks into the public body"
    );
    assert!(execution.take_calls().is_empty());
}

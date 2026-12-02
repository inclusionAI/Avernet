//! Wire gates: HTTP version, media negotiation, request size, undeclared
//! capabilities (push, output modes, extended Card) and the GET-verb
//! rule.

use crate::common::*;

#[tokio::test]
async fn version_and_media_gates_answer_their_standard_conditions() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let body = json!({
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
        "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
    });
    for version in ["0.3", "2.0", "1", ""] {
        let advertised = if version.is_empty() { None } else { Some(version) };
        let mut request = request(
            "POST",
            &format!("{GROUP}/message:send"),
            &[
                ("content-type", "application/a2a+json"),
                ("a2a-extensions", GROUP_CALLER_URI),
            ],
            Some(body.clone()),
        );
        if let Some(advertised) = advertised {
            request
                .headers_mut()
                .insert("a2a-version", advertised.parse().expect("version"));
        }
        let response = service
            .clone()
            .oneshot(request)
            .await
            .expect("version gate");
        assert_eq!(response.status(), StatusCode::BAD_REQUEST, "version '{version}'");
        let body = body_json(response).await;
        assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "VERSION_NOT_SUPPORTED", "a2a-protocol.org");
    }
    // Two physical A2A-Version lines are an ambiguous single-valued gate.
    let mut duplicated = request(
        "POST",
        &format!("{GROUP}/message:send"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-extensions", GROUP_CALLER_URI),
            ("a2a-version", "1.0"),
        ],
        Some(body.clone()),
    );
    duplicated
        .headers_mut()
        .append("a2a-version", "1.0".parse().expect("version"));
    let response = service
        .clone()
        .oneshot(duplicated)
        .await
        .expect("duplicated version");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(execution.take_calls().is_empty(), "every version rejection happens before the seam");

    // Request content media: only the two JSON bodies parse.
    let text = request(
        "POST",
        &format!("{GROUP}/message:send"),
        &[
            ("content-type", "text/plain"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
        ],
        None,
    );
    let text = {
        let mut parts = text;
        *parts.body_mut() = Body::from("plain");
        parts
    };
    let response = service
        .clone()
        .oneshot(text)
        .await
        .expect("text content type");
    let text_body = body_json(response).await;
    assert_a2a_error_contract(400, &text_body, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", "a2a-protocol.org");

    // An Accept excluding every representable media: 406 content
    // condition (spec §5/§11).
    let unacceptable = request(
        "GET",
        &format!("{GROUP}/tasks"),
        &[
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
            ("accept", "text/plain"),
            ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
        ],
        None,
    );
    let response = service
        .clone()
        .oneshot(unacceptable)
        .await
        .expect("unacceptable accept");
    assert_eq!(response.status(), StatusCode::NOT_ACCEPTABLE);
    let body = body_json(response).await;
    assert_a2a_error_contract(406, &body, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", "a2a-protocol.org");

    // An SSE-only Accept is fine on subscribe: failures still answer a
    // direct JSON error (the SDK's requester reads either).
    let sse_accept = request(
        "POST",
        &format!("{GROUP}/tasks/task-1:subscribe"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
            ("accept", "text/event-stream"),
            ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
        ],
        Some(json!({"id": "task-1"})),
    );
    let response = service
        .oneshot(sse_accept)
        .await
        .expect("sse accept on subscribe");
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(response.headers()["content-type"], "application/json");
    assert!(execution.take_calls().len() == 1, "the SSE-accepting subscribe still reaches the seam");
}

#[tokio::test]
async fn wildcard_cannot_override_json_exclusions_or_implicitly_opt_in_to_sse() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    for (operation, sse, admitted) in [
        ("send", "", false), ("stream", "", false),
        ("send", ", text/event-stream", false), ("stream", ", text/event-stream;q=0.5", true),
        ("stream", ", text/event-stream;q=0", false),
    ] {
        let accept = format!("application/json;q=0, application/a2a+json;q=0, */*;q=1{sse}");
        let response = service.clone().oneshot(request("POST", &format!("{GROUP}/message:{operation}"), &[
            ("accept", &accept), ("a2a-version", "1.0"), ("a2a-extensions", GROUP_CALLER_URI),
            ("content-type", "application/json"),
        ], Some(json!({"message":{"messageId":"m", "role":"ROLE_USER", "parts":[{"text":"hi"}]},
                      "metadata":{GROUP_CALLER_URI:{"caller":{"id":"app"}}}})))).await.unwrap();
        assert_eq!(response.status(), if admitted { StatusCode::SERVICE_UNAVAILABLE } else { StatusCode::NOT_ACCEPTABLE }, "{operation}: {accept}");
        let body = body_json(response).await;
        if admitted {
            assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
        } else {
            assert_a2a_error_contract(406, &body, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", "a2a-protocol.org");
        }
        assert_eq!(execution.take_calls().len(), usize::from(admitted));
    }
}

#[tokio::test]
async fn oversized_request_bodies_answer_413_without_consuming_a_message_id() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let oversized = json!({
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "x".repeat(3 * 1024 * 1024)}]},
        "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
    });
    let request = request(
        "POST",
        &format!("{GROUP}/message:send"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
        ],
        Some(oversized),
    );
    let response = service.oneshot(request).await.expect("oversized request");
    assert_eq!(response.status(), StatusCode::PAYLOAD_TOO_LARGE);
    assert!(execution.take_calls().is_empty());
}

#[tokio::test]
async fn text_mime_matching_ignores_case_in_parts_and_output_modes() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let body = json!({
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello", "mediaType": "Text/Plain"}]},
        "configuration": {"acceptedOutputModes": ["TEXT/PLAIN"]},
        "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
    });
    let headers = [("a2a-version", "1.0"), ("a2a-extensions", GROUP_CALLER_URI), ("content-type", "application/json")];
    let response = service.oneshot(request("POST", &format!("{GROUP}/message:send"), &headers, Some(body))).await.unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(execution.take_calls().len(), 1);
}

#[tokio::test]
async fn undeclared_push_output_modes_and_extended_cards_are_refused_not_faked() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let headers = [
        ("content-type", "application/a2a+json"),
        ("a2a-version", "1.0"),
        ("a2a-extensions", GROUP_CALLER_URI),
    ];
    let push = json!({
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
        "configuration": {"taskPushNotificationConfig": {"url": "https://push.example.test"}},
        "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
    });
    let response = service
        .clone()
        .oneshot(request("POST", &format!("{GROUP}/message:send"), &headers, Some(push)))
        .await
        .expect("push");
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "PUSH_NOTIFICATION_NOT_SUPPORTED", "a2a-protocol.org");

    let modes = json!({
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "t"}]},
        "configuration": {"acceptedOutputModes": ["application/pdf"]},
        "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
    });
    let response = service
        .clone()
        .oneshot(request("POST", &format!("{GROUP}/message:send"), &headers, Some(modes)))
        .await
        .expect("output modes");
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", "a2a-protocol.org");

    // The undeclared extended Card address answers the capability
    // condition, never a bare unrouted 404 pretending nothing happened.
    let response = service
        .clone()
        .oneshot(request("GET", &format!("{GROUP}/extendedAgentCard"), &[], None))
        .await
        .expect("extended card");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "UNSUPPORTED_OPERATION", "a2a-protocol.org");

    // A part shape the standard model cannot express: content condition.
    let file_part = json!({
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"file_with_media_type": true}]},
        "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
    });
    let response = service
        .oneshot(request("POST", &format!("{GROUP}/message:send"), &headers, Some(file_part)))
        .await
        .expect("unknown part");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", "a2a-protocol.org");
}


#[tokio::test]
async fn a_malformed_message_never_reaches_the_executor() {
    let execution = RecordingGroupExecution::new();
    let router = test_router(StubPublication::publishing("orders"), execution.clone());
    for message in [json!({"messageId":"m"}), json!({"messageId":"m", "role":"ROLE_USER"}),
        json!({"messageId":"m", "parts":[{"text":"hello"}]}),
        json!({"messageId":"m", "role":"ROLE_USER", "parts":[{"text":"hello", "data":{}}]})] {
        let body = json!({"message":message,"metadata":{GROUP_CALLER_URI:{"caller":{"id":"app"}}}});
        let headers = [("a2a-version", "1.0"), ("a2a-extensions", GROUP_CALLER_URI), ("content-type", "application/json")];
        let response = router.clone().oneshot(request("POST", &format!("{GROUP}/message:send"), &headers, Some(body))).await.unwrap();
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
        assert_a2a_error_contract(400, &body_json(response).await, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");
    }
    assert!(execution.take_calls().is_empty());
}

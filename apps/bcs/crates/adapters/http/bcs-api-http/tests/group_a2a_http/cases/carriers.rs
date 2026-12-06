//! Carrier rules: negotiation requirements, the header-carrier family,
//! duplicate keys/headers and multi-carrier rejection.

use crate::common::*;

#[tokio::test]
async fn missing_or_legacy_negotiation_answers_extension_support_required() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let mut unegotiated = send_request(
        json!({GROUP_CALLER_URI: {"caller": {"id": "order-service"}}}),
        &[],
    );
    unegotiated.headers_mut().remove("a2a-extensions");
    let response = service
        .clone()
        .oneshot(unegotiated)
        .await
        .expect("no negotiation");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "EXTENSION_SUPPORT_REQUIRED", "a2a-protocol.org");

    // Only an old/legacy URI never satisfies the versioned requirement.
    let legacy = request(
        "POST",
        &format!("{GROUP}/message:send"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", "https://example.test/group-caller/old"),
        ],
        Some(json!({"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]}})),
    );
    let response = service.oneshot(legacy).await.expect("legacy URI");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "FAILED_PRECONDITION", "EXTENSION_SUPPORT_REQUIRED", "a2a-protocol.org");
    assert!(execution.take_calls().is_empty());
}

#[tokio::test]
async fn missing_null_blank_mistyped_or_duplicated_caller_parameters_are_invalid() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let mut rejects: Vec<Request<Body>> = vec![
        // metadata[U] absent entirely (unrelated metadata is preserved but
        // is not a caller).
        send_request(json!({"unrelated": {"keep": true}}), &[]),
        // metadata[U] null.
        send_request(json!({GROUP_CALLER_URI: Value::Null}), &[]),
        // The pre-v1 string caller shape.
        send_request(json!({GROUP_CALLER_URI: {"caller": "order-service"}}), &[]),
        // Blank id.
        send_request(json!({GROUP_CALLER_URI: {"caller": {"id": "  "}}}), &[]),
        // Mistyped id.
        send_request(json!({GROUP_CALLER_URI: {"caller": {"id": 7}}}), &[]),
        // No id, only a name.
        send_request(json!({GROUP_CALLER_URI: {"caller": {"name": "订单服务"}}}), &[]),
        // Null name.
        send_request(
            json!({GROUP_CALLER_URI: {"caller": {"id": "a", "name": Value::Null}}}),
            &[],
        ),
        // message.metadata is NOT the carrier.
        request(
            "POST",
            &format!("{GROUP}/message:send"),
            &[
                ("content-type", "application/a2a+json"),
                ("a2a-version", "1.0"),
                ("a2a-extensions", GROUP_CALLER_URI),
            ],
            Some(json!({
                "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}],
                    "metadata": {GROUP_CALLER_URI: {"caller": {"id": "order-service"}}}},
            })),
        ),
        // Only a top-level caller field: never a carrier.
        request(
            "POST",
            &format!("{GROUP}/message:send"),
            &[
                ("content-type", "application/a2a+json"),
                ("a2a-version", "1.0"),
                ("a2a-extensions", GROUP_CALLER_URI),
            ],
            Some(json!({
                "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
                "caller": {"id": "order-service"},
            })),
        ),
        // Only a tenant: never a caller.
        request(
            "POST",
            &format!("{GROUP}/message:send"),
            &[
                ("content-type", "application/a2a+json"),
                ("a2a-version", "1.0"),
                ("a2a-extensions", GROUP_CALLER_URI),
            ],
            Some(json!({
                "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
                "tenant": "tenant-a",
            })),
        ),
    ];
    // Both carriers on one request: ambiguous, no value chosen.
    let mut both = send_request(
        json!({GROUP_CALLER_URI: {"caller": {"id": "a"}}}),
        &[("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}")],
    );
    both.headers_mut().remove("content-length");
    rejects.push(both);

    for reject in rejects {
        let response = service
            .clone()
            .oneshot(reject)
            .await
            .expect("invalid caller request");
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
        let body = body_json(response).await;
        assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");
    }
    assert!(execution.take_calls().is_empty());
}

#[tokio::test]
async fn duplicated_caller_keys_inside_one_body_are_rejected() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    // Duplicate JSON members: ambiguous, refused before value selection.
    let raw = format!(
        "{{\"message\":{{\"messageId\":\"m\",\"parts\":[]}},\"metadata\":{{\"{GROUP_CALLER_URI}\":{{\"caller\":{{\"id\":\"a\"}}}},\"{GROUP_CALLER_URI}\":{{\"caller\":{{\"id\":\"b\"}}}}}}}}"
    );
    let duplicated = request(
        "POST",
        &format!("{GROUP}/message:send"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
        ],
        None,
    );
    let duplicated = {
        let mut parts = duplicated;
        *parts.body_mut() = Body::from(raw);
        parts
    };
    let response = service.oneshot(duplicated).await.expect("duplicated keys");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");
    assert!(execution.take_calls().is_empty());
}

// ---------------------------------------------------------------------------
// The header carrier family: list/get/subscribe.
// ---------------------------------------------------------------------------

#[tokio::test]
async fn list_get_and_subscribe_carry_the_caller_in_one_header() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let caller = "{\"caller\":{\"id\":\"order-service\",\"name\":\"订单服务\"}}";
    let mut headers: Vec<(&str, &str)> = vec![
        ("a2a-version", "1.0"),
        ("a2a-extensions", GROUP_CALLER_URI),
        ("BCS-Group-Caller-Params", caller),
    ];
    headers.push(("content-type", "application/a2a+json"));

    // List keeps its original query parameters; `?caller=` never serves.
    let list = service
        .clone()
        .oneshot(request(
            "GET",
            &format!("{GROUP}/tasks?pageToken=x%2By+z&historyLength=11&caller=impersonator"),
            &headers,
            None,
        ))
        .await
        .expect("list");
    assert_eq!(list.status(), StatusCode::SERVICE_UNAVAILABLE);
    let calls = execution.take_calls();
    assert_eq!(calls.len(), 1);
    match &calls[0].operation {
        GroupOperation::List(operation) => {
            assert_eq!(calls[0].caller.id, "order-service", "the header carrier wins");
            assert_eq!(operation.parameters["pageToken"], "x+y z");
            assert!(operation.parameters.get("caller").is_none());
            assert_eq!(operation.parameters["historyLength"], "11");
        }
        other => panic!("unexpected operation: {other:?}"),
    }

    let get = service
        .clone()
        .oneshot(request(
            "GET",
            &format!("{GROUP}/tasks/task-1?historyLength=2"),
            &headers,
            None,
        ))
        .await
        .expect("get");
    assert_eq!(get.status(), StatusCode::SERVICE_UNAVAILABLE);
    let calls = execution.take_calls();
    assert_eq!(calls.len(), 1);
    match &calls[0].operation {
        GroupOperation::Get(operation) => {
            assert_eq!(operation.task_id, "task-1");
            assert_eq!(operation.parameters["historyLength"], "2");
        }
        other => panic!("unexpected operation: {other:?}"),
    }

    let subscribe = service
        .clone()
        .oneshot(request(
            "POST",
            &format!("{GROUP}/tasks/task-1:subscribe"),
            &headers,
            Some(json!({"id": "task-1"})),
        ))
        .await
        .expect("subscribe");
    assert_eq!(subscribe.status(), StatusCode::SERVICE_UNAVAILABLE);
    let calls = execution.take_calls();
    assert_eq!(calls.len(), 1);
    match &calls[0].operation {
        GroupOperation::Subscribe(operation) => assert_eq!(operation.task_id, "task-1"),
        other => panic!("unexpected operation: {other:?}"),
    }
    // Non-ASCII ids travel JSON-escaped inside the single header value.
    let unicode = service
        .clone()
        .oneshot(request(
            "GET",
            &format!("{GROUP}/tasks"),
            &[
                ("a2a-version", "1.0"),
                ("a2a-extensions", GROUP_CALLER_URI),
                (
                    "BCS-Group-Caller-Params",
                    "{\"caller\":{\"id\":\"订单服务-92\",\"name\":\"阅\"}}",
                ),
            ],
            None,
        ))
        .await
        .expect("unicode caller");
    assert_eq!(unicode.status(), StatusCode::SERVICE_UNAVAILABLE);
    let calls = execution.take_calls();
    assert_eq!(calls[0].caller.id, "订单服务-92");
}

#[tokio::test]
async fn duplicated_header_values_and_wrong_carriers_are_rejected() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    // Two copies, even with the SAME value: an ambiguous single-valued
    // header. Name case is irrelevant.
    let duplicated = request(
        "GET",
        &format!("{GROUP}/tasks"),
        &[
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
            ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
            ("bcs-group-caller-params", "{\"caller\":{\"id\":\"a\"}}"),
        ],
        None,
    );
    let response = service
        .clone()
        .oneshot(duplicated)
        .await
        .expect("duplicated headers");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let body = body_json(response).await;
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");

    // Missing header on the header-carrier family.
    let missing = request(
        "GET",
        &format!("{GROUP}/tasks"),
        &[("a2a-version", "1.0"), ("a2a-extensions", GROUP_CALLER_URI)],
        None,
    );
    let response = service
        .clone()
        .oneshot(missing)
        .await
        .expect("missing header");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);

    // A duplicate JSON key inside the header value hides the intended
    // caller: refused before value selection.
    let duplicated_keys = request(
        "GET",
        &format!("{GROUP}/tasks"),
        &[
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
            (
                "BCS-Group-Caller-Params",
                "{\"caller\":{\"id\":\"a\",\"id\":\"b\"}}",
            ),
        ],
        None,
    );
    let response = service
        .clone()
        .oneshot(duplicated_keys)
        .await
        .expect("duplicated header keys");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);

    // A subscribe body's request-level `metadata[U]` is a wrong carrier.
    let wrong_carrier = request(
        "POST",
        &format!("{GROUP}/tasks/task-1:subscribe"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
            ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
        ],
        Some(json!({"id": "task-1", "metadata": {GROUP_CALLER_URI: {"caller": {"id": "b"}}}})),
    );
    let response = service.oneshot(wrong_carrier).await.expect("wrong carrier");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(execution.take_calls().is_empty());
}

#[tokio::test]
async fn cancel_carries_the_caller_in_request_metadata_like_the_send_family() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let headers = [
        ("content-type", "application/a2a+json"),
        ("a2a-version", "1.0"),
        ("a2a-extensions", GROUP_CALLER_URI),
    ];
    let cancel = request(
        "POST",
        &format!("{GROUP}/tasks/task-1:cancel"),
        &headers,
        Some(json!({
            "id": "task-1",
            "metadata": {GROUP_CALLER_URI: {"caller": {"id": "order-service"}}},
        })),
    );
    let response = service
        .clone()
        .oneshot(cancel)
        .await
        .expect("cancel");
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    let calls = execution.take_calls();
    assert_eq!(calls.len(), 1);
    match &calls[0].operation {
        GroupOperation::Cancel(operation) => {
            assert_eq!(operation.task_id, "task-1");
            let encoded = format!("{operation:?}");
            assert!(!encoded.contains("order-service"), "no identity copy inside the operation");
        }
        other => panic!("unexpected operation: {other:?}"),
    }

    // The header carrier plus the metadata carrier: ambiguous.
    let both = request(
        "POST",
        &format!("{GROUP}/tasks/task-1:cancel"),
        &[
            ("content-type", "application/a2a+json"),
            ("a2a-version", "1.0"),
            ("a2a-extensions", GROUP_CALLER_URI),
            ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
        ],
        Some(json!({
            "id": "task-1",
            "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
        })),
    );
    let response = service
        .clone()
        .oneshot(both)
        .await
        .expect("both carriers");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);

    // The body id must address the path's task.
    let mismatched = request(
        "POST",
        &format!("{GROUP}/tasks/task-1:cancel"),
        &headers,
        Some(json!({
            "id": "task-other",
            "metadata": {GROUP_CALLER_URI: {"caller": {"id": "a"}}},
        })),
    );
    let response = service.oneshot(mismatched).await.expect("mismatched id");
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(execution.take_calls().is_empty());
}

// ---------------------------------------------------------------------------
// Version, media, size and capability conditions.
// ---------------------------------------------------------------------------


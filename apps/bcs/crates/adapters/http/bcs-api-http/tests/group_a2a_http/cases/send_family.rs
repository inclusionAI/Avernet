//! The send family: the request-metadata carrier, the progress flag,
//! and the rule that subscribe/cancel cannot rewrite the progress
//! option.

use crate::common::*;

#[tokio::test]
async fn send_reaches_the_use_case_with_the_declared_caller_and_refuses_503() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(
        StubPublication::publishing("orders"),
        execution.clone(),
    );
    let response = service
        .clone()
        .oneshot(send_request(
            json!({GROUP_CALLER_URI: {"caller": {"id": "order-service", "name": "订单服务"}}}),
            &[
                // Neither a Bearer token nor a tenant is presented: the
                // caller is an unregistered application using extension U.
                ("authorization", ""),
                ("tenant", "tenant-a"),
            ],
        ))
        .await
        .expect("send");

    // Published group + agreed extension + valid caller + no executor:
    // the exact spec §5 503 body, never an SSE and never a fake 200.
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_ne!(response.headers()["content-type"], "text/event-stream");
    let response_extensions = activated(&response).map(str::to_string);
    let body = body_json(response).await;
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
    assert_activated_extensions(response_extensions.as_deref(), Some(GROUP_CALLER_URI));

    // The recorder saw the addressed group and the declared caller,
    // verbatim; contextId passes through unmodified; includeProgress
    // defaults to false without extension P.
    let calls = execution.take_calls();
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].group, "orders");
    assert_eq!(calls[0].caller.id, "order-service");
    assert_eq!(calls[0].caller.name.as_deref(), Some("订单服务"));
    let (message_id, context_id, progress) = calls[0].send_inputs().expect("send operation");
    assert_eq!(message_id, "order-42");
    assert_eq!(context_id, Some("ctx-41"));
    assert!(!progress);
    // The operation copy carries no identity copy: `metadata[U]` and the
    // P-owned field were lifted out, the original message fields - the
    // standard contextId among them - stay in the request untouched.
    let encoded = format!("{:?}", calls[0].operation);
    assert!(!encoded.contains("order-service"), "no identity copy inside the operation");
    assert!(!encoded.contains("includeProgress"), "the progress flag traveled in the explicit field");
}

#[tokio::test]
async fn stream_never_opens_sse_when_it_fails() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let body = json!({
        "message": {"messageId": "order-43", "role": "ROLE_USER", "parts": [{"text": "流"}]},
        "metadata": {
            GROUP_CALLER_URI: {"caller": {"id": "order-service"}},
            "includeProgress": true,
        },
    });
    let response = service
        .oneshot(request(
            "POST",
            &format!("{GROUP}/message:stream"),
            &[
                ("content-type", "application/a2a+json"),
                ("a2a-version", "1.0"),
                ("a2a-extensions", &format!("{GROUP_CALLER_URI}, {PROGRESS_URI}")),
            ],
            Some(body),
        ))
        .await
        .expect("stream");
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(
        response.headers()["content-type"], "application/json",
        "the pre-stream failure is a direct JSON error, never an opened SSE"
    );
    let response_extensions = activated(&response).map(str::to_string);
    let body = body_json(response).await;
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
    assert_activated_extensions(
        response_extensions.as_deref(),
        Some(&format!("{GROUP_CALLER_URI}, {PROGRESS_URI}")),
    );
    let calls = execution.take_calls();
    assert_eq!(calls.len(), 1);
    let (message_id, context, progress) = calls[0].send_inputs().expect("stream operation");
    assert_eq!(message_id, "order-43");
    assert_eq!(context, None, "no context sent means no context recorded");
    assert!(progress);
}

#[tokio::test]
async fn include_progress_supports_omission_and_both_explicit_values() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let message = |metadata: Value| {
        json!({
            "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "两轮"}], "contextId": "ctx-9"},
            "metadata": metadata,
        })
    };

    // Omitted: no activation needed, defaults to false.
    let headers = [
        ("content-type", "application/a2a+json"),
        ("a2a-version", "1.0"),
        ("a2a-extensions", GROUP_CALLER_URI),
    ];
    let first = service
        .clone()
        .oneshot(request(
            "POST",
            &format!("{GROUP}/message:send"),
            &headers,
            Some(message(json!({GROUP_CALLER_URI: {"caller": {"id": "order-service"}}}))),
        ))
        .await
        .expect("omitted");
    assert_eq!(first.status(), StatusCode::SERVICE_UNAVAILABLE);
    let first_extensions = activated(&first);
    assert_activated_extensions(first_extensions, Some(GROUP_CALLER_URI));

    // Two explicit sends: same caller.id, different display names, same
    // Session-shaped context, a NEW messageId each, and opposite values.
    for (message_id, display, progress_value) in
        [("m-2", "订单服务-旧", false), ("m-3", "订单服务-新", true)]
    {
        let body = json!({
            "message": {"messageId": message_id, "role": "ROLE_USER", "parts": [{"text": "两轮"}], "contextId": "ctx-9"},
            "metadata": {
                GROUP_CALLER_URI: {"caller": {"id": "order-service", "name": display}},
                "includeProgress": progress_value,
            },
        });
        let response = service
            .clone()
            .oneshot(request(
                "POST",
                &format!("{GROUP}/message:send"),
                &[
                    ("content-type", "application/a2a+json"),
                    ("a2a-version", "1.0"),
                    ("a2a-extensions", &format!("{GROUP_CALLER_URI}, {PROGRESS_URI}")),
                ],
                Some(body),
            ))
            .await
            .expect("explicit send");
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
        // The response confirms the URIs actually activated this call.
        let response_extensions = activated(&response);
        assert_activated_extensions(
            response_extensions,
            Some(&format!("{GROUP_CALLER_URI}, {PROGRESS_URI}")),
        );
    }

    let calls = execution.take_calls();
    assert_eq!(calls.len(), 3);
    assert_eq!(calls[0].send_inputs().unwrap(), ("m", Some("ctx-9"), false));
    assert_eq!(calls[1].send_inputs().unwrap(), ("m-2", Some("ctx-9"), false));
    assert_eq!(calls[2].send_inputs().unwrap(), ("m-3", Some("ctx-9"), true));
    // Callers are distinguished by id only; the display name is never an
    // identity key.
    assert_eq!(calls[1].caller.id, calls[2].caller.id);
    assert_ne!(calls[1].caller.name, calls[2].caller.name);
}

#[tokio::test]
async fn explicit_include_progress_without_activation_answers_call_metadata_not_activated() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    for progress_value in [true, false] {
        let response = service
            .clone()
            .oneshot(send_request(
                json!({
                    GROUP_CALLER_URI: {"caller": {"id": "order-service"}},
                    "includeProgress": progress_value,
                }),
                &[],
            ))
            .await
            .expect("unactivated send");
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
        let body = body_json(response).await;
        assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "CALL_METADATA_NOT_ACTIVATED", "bcs.avernet.com");
    }
    // Wrong types with P activated: refused, never coerced.
    for bad in [json!(1), json!("true"), Value::Null] {
        let body = json!({
            "message": {"messageId": "m-x", "role": "ROLE_USER", "parts": [{"text": "坏类型"}]},
            "metadata": {
                GROUP_CALLER_URI: {"caller": {"id": "order-service"}},
                "includeProgress": bad,
            },
        });
        let response = service
            .clone()
            .oneshot(request(
                "POST",
                &format!("{GROUP}/message:send"),
                &[
                    ("content-type", "application/a2a+json"),
                    ("a2a-version", "1.0"),
                    ("a2a-extensions", &format!("{GROUP_CALLER_URI}, {PROGRESS_URI}")),
                ],
                Some(body),
            ))
            .await
            .expect("bad type");
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
        let body = body_json(response).await;
        assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");
    }
    assert!(execution.take_calls().is_empty(), "no call passes with a bad progress flag");
}

#[tokio::test]
async fn the_reserved_progress_flag_is_rejected_on_every_non_send_operation() {
    let execution = RecordingGroupExecution::new();
    let service = test_router(StubPublication::publishing("orders"), execution.clone());
    let extensions = format!("{GROUP_CALLER_URI}, {PROGRESS_URI}");
    let negotiate_headers = [
        ("content-type", "application/a2a+json"),
        ("a2a-version", "1.0"),
        ("a2a-extensions", &extensions),
        ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
    ];
    let parameters = json!({"id": "task-1", "metadata": {"includeProgress": true}});

    // Subscribe: the reserved field rides the REST body's request-level
    // metadata - rejected before any value is chosen or stripped.
    let subscribe = service
        .clone()
        .oneshot(request(
            "POST",
            &format!("{GROUP}/tasks/task-1:subscribe"),
            &negotiate_headers,
            Some(parameters.clone()),
        ))
        .await
        .expect("subscribe with the reserved flag");
    assert_eq!(subscribe.status(), StatusCode::BAD_REQUEST);
    let body = body_json(subscribe).await;
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");

    // Cancel: same reserved field and same refusal - the request-level
    // metadata is NOT the send family's.
    let cancel_headers = [
        ("content-type", "application/a2a+json"),
        ("a2a-version", "1.0"),
        ("a2a-extensions", &extensions),
    ];
    let cancel = service
        .clone()
        .oneshot(request(
            "POST",
            &format!("{GROUP}/tasks/task-1:cancel"),
            &cancel_headers,
            Some(json!({
                "id": "task-1",
                "metadata": {
                    GROUP_CALLER_URI: {"caller": {"id": "order-service"}},
                    "includeProgress": false,
                },
            })),
        ))
        .await
        .expect("cancel with the reserved flag");
    assert_eq!(cancel.status(), StatusCode::BAD_REQUEST);
    let body = body_json(cancel).await;
    assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");

    // Get and List: the reserved key cannot ride the query either.
    for (method, uri) in [
        ("GET", format!("{GROUP}/tasks/task-1?includeProgress=true")),
        ("GET", format!("{GROUP}/tasks?historyLength=3&includeProgress=true")),
    ] {
        let read = service
            .clone()
            .oneshot(request(
                method,
                &uri,
                &[
                    ("a2a-version", "1.0"),
                    ("a2a-extensions", &extensions),
                    ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
                ],
                None,
            ))
            .await
            .expect("task read with the reserved flag in the query");
        assert_eq!(read.status(), StatusCode::BAD_REQUEST, "{uri}");
        let body = body_json(read).await;
        assert_a2a_error_contract(400, &body, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", "bcs.avernet.com");
    }

    // Nothing was admitted: the reserved flag never reaches the seam as
    // a settable option, and no strip-in-copy can mask it.
    assert!(execution.take_calls().is_empty());
}

// ---------------------------------------------------------------------------
// Negotiation and parameter rejections.
// ---------------------------------------------------------------------------


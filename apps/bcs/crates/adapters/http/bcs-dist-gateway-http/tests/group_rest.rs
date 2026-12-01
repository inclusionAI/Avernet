//! The strict group REST surface over a scripted application service: every
//! protocol rule of this adapter — dispatch, request normalization, refunds
//! (`rest_error`), SSE frame semantics, cursor ids, frame budgets — asserted
//! end-to-end through the public `group_router`, never by calling handlers.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

mod group_rest_support;

use base64::Engine as _;
use group_rest_support::*;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::port::repo::distributed::group_listing::{GroupIndexPage, GroupIndexRow};
use serde_json::{Value, json};
use std::num::NonZeroU32;
use std::sync::Arc;
use std::time::Duration;

// ---- message:send ----

#[tokio::test]
async fn a_blocking_send_waits_and_answers_the_task_it_waits_for() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    let request = post(&format!("/{G}/message:send"), send_body("msg-1", "hello", json!({})));
    let (status, body) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["task"]["id"], json!(TID));
    assert_eq!(body["task"]["status"]["state"], "TASK_STATE_COMPLETED");
    assert_eq!(body["task"]["artifacts"][0]["artifactId"], "a-1");
    assert_eq!(body["task"]["history"].as_array().unwrap().len(), 0);
    let calls = fake.calls.lock().unwrap();
    assert_eq!(*calls, ["send", "wait"], "blocking is the A2A default");
}

#[tokio::test]
async fn the_blocking_choice_and_the_caller_budget_reach_the_wait() {
    for (configuration, waits, timeout) in [
        (json!({}), true, Duration::from_secs(60)),
        (json!({ "blocking": true }), true, Duration::from_secs(60)),
        (json!({ "returnImmediately": false }), true, Duration::from_secs(60)),
        (json!({ "returnImmediately": true }), false, Duration::from_secs(60)),
        (json!({ "blocking": false, "returnImmediately": false }), false, Duration::from_secs(60)),
        // An explicit blocking choice wins over `returnImmediately`, and the
        // caller's own budget is capped by the deployment's blocking limit.
        (json!({ "blocking": true, "returnImmediately": true }), true, Duration::from_secs(60)),
        (json!({ "waitTimeoutMillis": 10 }), true, Duration::from_millis(10)),
        (json!({ "wait_timeout_millis": 5 }), true, Duration::from_millis(5)),
        (json!({ "waitTimeoutMillis": 600_000 }), true, Duration::from_secs(60)),
        // A request without any configuration block is blocking too, as the
        // A2A convention demands.
        (Value::Null, true, Duration::from_secs(60)),
    ] {
        let fake = Arc::new(happy());
        let app = app(&fake);
        let request = post(&format!("/{G}/message:send"), send_body("msg-1", "hello", configuration.clone()));
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::OK, "{configuration}");
        let expected = if waits { TID } else { OTHER_TID };
        assert_eq!(body["task"]["id"], json!(expected), "{configuration}");
        if waits {
            assert_eq!(*fake.calls.lock().unwrap(), ["send", "wait"], "{configuration}");
            assert_eq!(fake.last_wait.lock().unwrap().as_ref().unwrap().timeout, timeout, "{configuration}");
        } else {
            assert_eq!(*fake.calls.lock().unwrap(), ["send", "get"], "{configuration}");
        }
    }
}

#[tokio::test]
async fn a_waited_out_budget_answers_the_current_task_with_504() {
    let mut fake = happy();
    fake.wait = Ok((task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 1), true));
    let app = app(&Arc::new(fake));
    let request = post(&format!("/{G}/message:send"), send_body("msg-1", "hello", json!({})));
    let (status, body) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::GATEWAY_TIMEOUT);
    assert_eq!(body["task"]["id"], json!(TID));
    assert_eq!(body["task"]["status"]["state"], "TASK_STATE_WORKING");
}

#[tokio::test]
async fn an_immediate_send_answers_the_stored_task_and_its_history_shape() {
    let mut fake = happy();
    fake.task = Ok(task_view("s0001.g00112233445566ff", TID, TaskStatus::Completed, 3));
    let app = app(&Arc::new(fake));
    for (requested, expected) in [(Value::Null, 0), (json!(1), 1), (json!(0), 0), (json!(500), 3)] {
        let configuration = match requested {
            Value::Null => json!({ "returnImmediately": true }),
            n => json!({ "returnImmediately": true, "historyLength": n }),
        };
        let request = post(&format!("/{G}/message:send"), send_body("msg-1", "hello", configuration.clone()));
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::OK);
        let task = &body["task"];
        assert_eq!(task["id"], json!(TID));
        assert_eq!(task["history"].as_array().unwrap().len(), expected);
        assert_eq!(task["artifacts"][0]["parts"], json!([{ "text": "the final answer" }]));
    }
}

#[tokio::test]
async fn send_refuses_missing_ids_push_configs_and_foreign_output_modes() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    let mut empty_id = send_body("  ", "hello", json!({}));
    empty_id["message"]["messageId"] = json!("   ");
    for (name, body) in [
        ("empty message id", empty_id),
        ("push config", send_body("msg-1", "hi", json!({
            "taskPushNotificationConfig": { "url": "https://client.example/hook" } }))),
        ("push config alias", send_body("msg-1", "hi", json!({
            "push_notification_config": { "url": "https://client.example/hook" } }))),
        ("output mode", send_body("msg-1", "hi", json!({ "acceptedOutputModes": ["application/json"] }))),
    ] {
        let request = post(&format!("/{G}/message:send"), body);
        let (status, answered) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{name}");
        assert_eq!(answered["error"]["code"], "INVALID_ARGUMENT", "{name}");
        assert_eq!(answered["error"]["message"], "invalid argument", "{name}");
    }
    assert!(fake.calls.lock().unwrap().is_empty(), "a refused shape never reaches the service");
    // Only the plain-text profile this surface implements is accepted; a
    // request may ask for less (an empty list is still plain only, or none).
    for modes in [json!(["text/plain"]), json!([])] {
        let request = post(
            &format!("/{G}/message:send"),
            send_body("msg-1", "hi", json!({ "acceptedOutputModes": modes, "blocking": false })),
        );
        let (status, _) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::OK, "{modes}");
    }
}

// ---- message:stream ----

#[tokio::test]
async fn a_stream_send_subscribes_to_the_new_task_and_frames_it() {
    let mut fake = happy();
    fake.subscribe = Ok(vec![
        Ok(TaskStreamItem::Snapshot {
            view: task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 0),
            cursor: Some(a_cursor("s0001.g00112233445566ff", TID, "1-1", "tbase", "1")),
        }),
        Ok(status_event(TID, 2, 1, TaskStatus::Completed)),
    ]);
    let app = app(&Arc::new(fake));
    let request = post(&format!("/{G}/message:stream"), send_body("msg-1", "hello", json!({})));
    let frames = sse_of(&app, request).await;
    assert_eq!(frames.len(), 2, "{frames:?}");
    // Group frames carry the A2A union directly, no JSON-RPC envelope.
    assert_eq!(frames[0].data["task"]["id"], json!(TID));
    assert_eq!(frames[0].data["task"]["status"]["state"], "TASK_STATE_WORKING");
    assert_eq!(frames[1].data["statusUpdate"]["status"]["state"], "TASK_STATE_COMPLETED");
    // Every frame after the first carries the cursor of its position.
    let id = cursor::decode(frames[0].id.as_ref().unwrap()).unwrap();
    assert_eq!(id.tid.0, TID);
    assert_eq!(id.token.value, "1-1");
    let id = cursor::decode(frames[1].id.as_ref().unwrap()).unwrap();
    assert_eq!(id.token.value, "12-1");
}

#[tokio::test]
async fn a_failed_admission_of_a_stream_send_is_answered_as_a_rest_error() {
    let mut fake = happy();
    fake.send = Err(GatewayError::Conflict);
    let app = app(&Arc::new(fake));
    let request = post(&format!("/{G}/message:stream"), send_body("msg-1", "hello", json!({})));
    let (status, body) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(body["error"]["code"], "CONFLICT");
}

#[tokio::test]
async fn failures_after_a_successful_admission_reach_the_rest_error() {
    // An immediate send whose read of the new task fails.
    let mut immediate = happy();
    immediate.task = Err(GatewayError::NotFound);
    let immediate_app = app(&Arc::new(immediate));
    let (status, body) = answer_of(
        &immediate_app,
        post(&format!("/{G}/message:send"), send_body("msg-1", "hello", json!({ "returnImmediately": true }))),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "NOT_FOUND");

    // A blocking send whose wait fails.
    let mut blocking = happy();
    blocking.wait = Err(GatewayError::Conflict);
    let blocking_app = app(&Arc::new(blocking));
    let (status, body) = answer_of(
        &blocking_app,
        post(&format!("/{G}/message:send"), send_body("msg-1", "hello", json!({}))),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(body["error"]["code"], "CONFLICT");

    // A stream send whose subscription fails after admission.
    let mut stream = happy();
    stream.subscribe = Err(GatewayError::Quarantined);
    let stream_app = app(&Arc::new(stream));
    let (status, body) = answer_of(&stream_app, post(&format!("/{G}/message:stream"), send_body("msg-1", "hello", json!({})))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "CONTEXT_UNAVAILABLE");

    // A stream send whose normalized message is refused before admission.
    let mut empty = send_body("msg-1", "hello", json!({}));
    empty["message"]["messageId"] = json!("  ");
    let fake = Arc::new(happy());
    let app = app(&fake);
    let (status, body) = answer_of(&app, post(&format!("/{G}/message:stream"), empty)).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "INVALID_ARGUMENT");
    assert!(fake.calls.lock().unwrap().is_empty(), "nothing reaches the service");
}

#[tokio::test]
async fn a_request_body_no_layer_can_buffer_is_an_invalid_argument() {
    // The one `BytesRejection` that is not the frame budget: a body stream
    // that fails mid-transfer answers the generic invalid-argument apology.
    let broken = Body::from_stream(futures::stream::once(async {
        Err::<Vec<u8>, std::io::Error>(std::io::Error::other("a broken transfer"))
    }));
    let request = Request::post(format!("{GROUPS_PREFIX}/{G}/message:send"))
        .header("content-type", "application/json")
        .body(broken)
        .unwrap();
    let fake = Arc::new(happy());
    let app = app(&fake);
    let (status, body) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    assert_eq!(body["error"]["code"], "INVALID_ARGUMENT");
    assert!(fake.calls.lock().unwrap().is_empty());
}

// ---- tasks/{id}:subscribe ----

#[tokio::test]
async fn a_subscription_frames_snapshots_events_and_resume_acknowledgements() {
    let mut fake = happy();
    fake.subscribe = Ok(vec![
        Ok(TaskStreamItem::Snapshot {
            view: task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 0),
            cursor: Some(a_cursor("s0001.g00112233445566ff", TID, "10-1", "tbase", "1")),
        }),
        Ok(TaskStreamItem::ResumeAccepted {
            cursor: a_cursor("s0001.g00112233445566ff", TID, "11-1", "sqlite", "9"),
        }),
        Ok(TaskStreamItem::Events {
            events: vec![
                // An artifact without readable content is skipped: its position
                // is still advanced by the frame of the last event.
                artifact_event(TID, 12, 1, json!({ "append": true })),
                artifact_event(TID, 12, 2, json!({
                    "artifact": { "artifactId": "a-1", "parts": [{ "text": "hello world" }] },
                    "append": true, "lastChunk": true })),
                FormattedOutputEvent {
                    id: EventId { commit: CommitSeq(13), index: NonZeroU32::new(1).unwrap() },
                    tid: Tid(TID.into()),
                    body: FormattedOutputBody::Status {
                        status: TaskStatus::InputRequired,
                        interactions: vec![],
                    },
                },
            ],
            cursor: a_cursor("s0001.g00112233445566ff", TID, "13-1", "tbase", "1"),
        }),
    ]);
    let app = app(&Arc::new(fake));
    for method in [axum::http::Method::GET, axum::http::Method::POST] {
        let mut request = get(&format!("/{G}/tasks/{TID}:subscribe"));
        *request.method_mut() = method;
        let frames = sse_of(&app, request).await;
        assert_eq!(frames.len(), 4, "{frames:?}");
        assert_eq!(frames[0].data["task"]["id"], json!(TID));
        assert_eq!(frames[1].data["resumeAccepted"], json!(true));
        assert!(frames[1].id.as_deref().unwrap().starts_with("2."), "a cursor of another backend");
        assert_eq!(frames[2].data["artifactUpdate"]["artifact"]["artifactId"], "a-1");
        assert_eq!(frames[2].data["artifactUpdate"]["append"], json!(true));
        assert!(frames[2].id.is_none(), "only the last frame of a batch carries its id");
        assert_eq!(frames[3].data["statusUpdate"]["status"]["state"], "TASK_STATE_INPUT_REQUIRED");
        let id = cursor::decode(frames[3].id.as_ref().unwrap()).unwrap();
        assert_eq!(id.token.value, "13-1");
    }
}

#[tokio::test]
async fn a_usable_last_event_id_resumes_and_everything_else_re_reads_the_snapshot() {
    // A stream first hands out a cursor of a backend format-1 cannot express.
    let cursor = a_cursor("s0001.g00112233445566ff", TID, "40-2", "sqlite", "9");
    let mut first = happy();
    first.subscribe = Ok(vec![Ok(TaskStreamItem::Snapshot {
        view: task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 0),
        cursor: Some(cursor.clone()),
    })]);
    let app = app(&Arc::new(first));
    let frames = sse_of(&app, get(&format!("/{G}/tasks/{TID}:subscribe"))).await;
    let id = frames[0].id.clone().expect("the cursor rides the frame id");
    assert!(id.starts_with("2."));

    // The same id in a `Last-Event-ID` resumes exactly there.
    let fake = Arc::new(happy());
    let app = config_app(&fake, 20);
    let request = Request::get(format!("{GROUPS_PREFIX}/{G}/tasks/{TID}:subscribe"))
        .header("last-event-id", &id)
        .body(Body::empty())
        .unwrap();
    let _ = sse_of(&app, request).await;
    assert_eq!(fake.last_mode.lock().unwrap().clone(), Some(SubscribeMode::Resume(cursor)));

    for header in [
        String::new(),
        "garbage".to_owned(),
        "1.!!!".to_owned(),
        // A well-formed format-2 tail that is not a cursor.
        format!("2.{}", base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(b"not a cursor")),
        // An oversized id is refused by length, not by content.
        format!("2.{}", "A".repeat(2000)),
    ] {
        let request = Request::get(format!("{GROUPS_PREFIX}/{G}/tasks/{TID}:subscribe"))
            .header("last-event-id", &header)
            .body(Body::empty())
            .unwrap();
        let _ = sse_of(&app, request).await;
        assert_eq!(fake.last_mode.lock().unwrap().clone(), Some(SubscribeMode::Snapshot), "{header}");
    }

    // A usable id of another task never resumes this one.
    let other = cursor::encode(&a_cursor("s0002.g00ffeedccbba9987", OTHER_TID, "50-1", "tbase", "1")).unwrap();
    let request = Request::get(format!("{GROUPS_PREFIX}/{G}/tasks/{TID}:subscribe"))
        .header("last-event-id", &other)
        .body(Body::empty())
        .unwrap();
    let _ = sse_of(&app, request).await;
    assert_eq!(fake.last_mode.lock().unwrap().clone(), Some(SubscribeMode::Snapshot));
}

#[tokio::test]
async fn a_cursor_without_an_encoding_gets_no_frame_id() {
    // The tid carries a colon (no format-1) and the serialized cursor is
    // above the public id budget: the frame carries data only.
    let giant = a_cursor(&format!("s0001.{}", "x".repeat(2000)), "we:ird:tid", "1-1", "tbase", "1");
    let mut fake = happy();
    fake.subscribe = Ok(vec![Ok(TaskStreamItem::Snapshot {
        view: task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 0),
        cursor: Some(giant),
    })]);
    let app = app(&Arc::new(fake));
    let frames = sse_of(&app, get(&format!("/{G}/tasks/{TID}:subscribe"))).await;
    assert_eq!(frames.len(), 1);
    assert_eq!(frames[0].data["task"]["id"], json!(TID));
    assert!(frames[0].id.is_none());
}

// ---- frame budgets ----

#[tokio::test]
async fn a_frame_above_the_public_budget_closes_the_stream_with_one_error_frame() {
    let big = "A".repeat(PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES + 1024);
    let mut snapshot = happy();
    snapshot.subscribe = Ok(vec![
        Ok(TaskStreamItem::Snapshot {
            view: task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 0),
            cursor: None,
        }),
        Ok(TaskStreamItem::Snapshot {
            view: TaskView {
                scope: TaskScope {
                    tenant: TenantId("t-ant".into()),
                    principal: PrincipalId("bot:pa-001".into()),
                },
                sid: Sid("s0001.g00112233445566ff".into()),
                tid: Tid(TID.into()),
                content: TaskContent {
                    status: TaskStatus::Working,
                    interactions: vec![],
                    snapshot: Payload::Inline(json!({
                        "history": [message("big", &big)],
                    })),
                    result_ref: None,
                },
                covered_through: None,
            },
            cursor: None,
        }),
    ]);
    let budget_app = app(&Arc::new(snapshot));
    let frames = sse_of(&budget_app, get(&format!("/{G}/tasks/{TID}:subscribe"))).await;
    assert_eq!(frames.len(), 2, "{frames:?}");
    assert_eq!(frames[0].data["task"]["id"], json!(TID));
    assert_eq!(frames[1].data["error"]["code"], "FRAME_BUDGET_EXCEEDED");
    assert_eq!(frames[1].data["error"]["message"], "public frame budget exceeded");

    // An events batch whose serialized payload is above the budget: one
    // terminal budget frame, then the stream closes even though the feed has
    // a next position.
    let mut events = happy();
    events.subscribe = Ok(vec![Ok(TaskStreamItem::Events {
        events: vec![artifact_event(TID, 30, 1, json!({
            "artifact": { "artifactId": "a-1", "parts": [{ "text": big }] },
            "append": true }))],
        cursor: a_cursor("s0001.g00112233445566ff", TID, "30-1", "tbase", "1"),
    })]);
    let second = app(&Arc::new(events));
    let frames = sse_of(&second, get(&format!("/{G}/tasks/{TID}:subscribe"))).await;
    assert_eq!(frames.len(), 1, "{frames:?}");
    assert_eq!(frames[0].data["error"]["code"], "FRAME_BUDGET_EXCEEDED");
}

#[tokio::test]
async fn a_body_above_the_frame_budget_is_refused_as_a_budget_error() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    let request = post_raw(
        &format!("/{G}/message:send"),
        vec![b'x'; PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES + 1024],
        Some("application/json"),
    );
    let (status, body) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE);
    assert_eq!(body["error"]["code"], "FRAME_BUDGET_EXCEEDED");
}

#[tokio::test]
async fn a_malformed_body_is_an_invalid_argument_whatever_its_rejection() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    for (name, bytes, content_type) in [
        ("broken json", b"{".to_vec(), Some("application/json")),
        ("wrong shape", b"{\"nope\":1}".to_vec(), Some("application/json")),
        ("wrong field type", b"{\"message\":3}".to_vec(), Some("application/json")),
        ("no content type", b"{}".to_vec(), None),
    ] {
        let request = post_raw(&format!("/{G}/message:send"), bytes, content_type);
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{name}");
        assert_eq!(body["error"]["code"], "INVALID_ARGUMENT", "{name}");
        assert!(
            body["error"]["message"].as_str().unwrap().starts_with("malformed request") ||
                body["error"]["message"].as_str().unwrap().is_empty(),
            "{name}: {}",
            body["error"]["message"]
        );
        let streaming = post_raw(&format!("/{G}/message:stream"), b"{".to_vec(), Some("application/json"));
        let (status, _) = answer_of(&app, streaming).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{name}");
    }
}

// ---- tasks/{id}:cancel ----

#[tokio::test]
async fn cancel_replays_the_same_final_answer_of_an_already_canceled_task() {
    let mut fake = happy();
    fake.task = Ok(task_view("s0001.g00112233445566ff", TID, TaskStatus::Canceled, 0));
    fake.wait = Ok((task_view("s0001.g00112233445566ff", TID, TaskStatus::Canceled, 0), false));
    let fake = Arc::new(fake);
    let app = app(&fake);
    for _ in 0..3 {
        let request = post(&format!("/{G}/tasks/{TID}:cancel"), json!({}));
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(body["id"], json!(TID), "a bare task object, not a union");
        assert_eq!(body["status"]["state"], "TASK_STATE_CANCELED");
    }
    // Idempotent recovery never re-issues the cancellation itself.
    assert_eq!(*fake.calls.lock().unwrap(), ["get", "wait", "get", "wait", "get", "wait"]);
    assert!(fake.last_cancel.lock().unwrap().is_none());
}

#[tokio::test]
async fn a_live_cancel_carries_the_request_id_and_reason_and_answers_the_waited_view() {
    let mut fake = happy();
    fake.cancel = Ok(AdmissionReceipt {
        sid: Sid("s0001.g00112233445566ff".into()),
        tid: Tid(TID.into()),
        input_id: InputId("in-cancel".into()),
        business_digest: Digest("sha256:cancel".into()),
    });
    fake.wait = Ok((task_view("s0001.g00112233445566ff", TID, TaskStatus::Submitted, 0), true));
    let fake = Arc::new(fake);
    let app = app(&fake);

    let with_reason = post(&format!("/{G}/tasks/{TID}:cancel?reason=too%20slow"), json!({}));
    let (status, body) = answer_of(&app, with_reason).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["id"], json!(TID));
    let cancel = fake.last_cancel.lock().unwrap().clone().unwrap();
    assert_eq!(cancel.reason, Some("too slow".to_owned()));
    assert_eq!(cancel.request_id, RequestId("cancel".into()), "the default request id");

    let with_id = Request::post(format!("{GROUPS_PREFIX}/{G}/tasks/{TID}:cancel"))
        .header("content-type", "application/json")
        .header("x-request-id", "rid-42")
        .body(Body::empty())
        .unwrap();
    let (status, _) = answer_of(&app, with_id).await;
    assert_eq!(status, StatusCode::OK);
    let cancel = fake.last_cancel.lock().unwrap().clone().unwrap();
    assert_eq!(cancel.request_id, RequestId("rid-42".into()));
    // The cancel obligation is durable: the wait answers the current view.
    assert_eq!(*fake.calls.lock().unwrap(), ["get", "cancel", "wait", "get", "cancel", "wait"]);
}

#[tokio::test]
async fn a_cancellation_whose_wait_or_admission_fails_answers_the_rest_error() {
    // A failing wait after the admission was already accepted.
    let mut admitted = happy();
    admitted.wait = Err(GatewayError::Quarantined);
    let admitted_app = app(&Arc::new(admitted));
    let (status, body) = answer_of(&admitted_app, post(&format!("/{G}/tasks/{TID}:cancel"), json!({}))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "CONTEXT_UNAVAILABLE");

    // A failing wait of the idempotent recovery of an already canceled task.
    let mut replay = happy();
    replay.task = Ok(task_view("s0001.g00112233445566ff", TID, TaskStatus::Canceled, 0));
    replay.wait = Err(GatewayError::NotFound);
    let replay_app = app(&Arc::new(replay));
    let (status, body) = answer_of(&replay_app, post(&format!("/{G}/tasks/{TID}:cancel"), json!({}))).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "NOT_FOUND");
}

// ---- GET tasks/{id} ----

#[tokio::test]
async fn one_task_answers_the_stored_view_with_the_requested_history() {
    let mut fake = happy();
    fake.task = Ok(task_view("s0001.g00112233445566ff", TID, TaskStatus::InputRequired, 3));
    let app = app(&Arc::new(fake));
    for (query, expected) in [("", 0), ("?historyLength=2", 2), ("?historyLength=-4", 0), ("?historyLength=500", 3)] {
        let request = get(&format!("/{G}/tasks/{TID}{query}"));
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(body["id"], json!(TID), "{query}");
        assert_eq!(body["status"]["state"], "TASK_STATE_INPUT_REQUIRED", "{query}");
        assert_eq!(body["history"].as_array().unwrap().len(), expected, "{query}");
    }
}

// ---- GET tasks ----

#[tokio::test]
async fn a_listing_request_is_normalized_into_the_public_query() {
    let fake = Arc::new(happy());
    let app = config_app(&fake, 7);
    let uri = format!(
        "/{G}/tasks?status=,submitted,working,input_required,inputrequired,auth_required,\
         authrequired,completed,failed,canceled,rejected,&pageSize=30&includeArtifacts=true&pageCursor="
    );
    let (status, _) = answer_of(&app, get(&uri)).await;
    assert_eq!(status, StatusCode::OK);
    let asked = fake.last_list.lock().unwrap().clone().unwrap();
    assert_eq!(asked, GroupTaskList {
        group: GroupId(G.into()),
        statuses: vec![
            TaskStatus::Submitted,
            TaskStatus::Working,
            TaskStatus::InputRequired,
            TaskStatus::InputRequired,
            TaskStatus::AuthRequired,
            TaskStatus::AuthRequired,
            TaskStatus::Completed,
            TaskStatus::Failed,
            TaskStatus::Canceled,
            TaskStatus::Rejected,
        ],
        limit: NonZeroU32::new(30).unwrap(),
        cursor: None,
        include_artifacts: true,
    });

    let (status, _) = answer_of(&app, get(&format!("/{G}/tasks?pageSize=0&pageCursor=tok-9"))).await;
    assert_eq!(status, StatusCode::OK);
    let asked = fake.last_list.lock().unwrap().clone().unwrap();
    assert_eq!(asked.limit, NonZeroU32::new(1).unwrap(), "a zero page size falls back to one");
    assert_eq!(asked.cursor, Some(PageToken("tok-9".into())));
    assert!(!asked.include_artifacts, "artifacts are off by default");
    assert_eq!(asked.statuses, Vec::new());

    // Zero-by-zero: no page size and no deployment default keeps the minimum.
    let bare = Arc::new(happy());
    let app = config_app(&bare, 0);
    let (status, _) = answer_of(&app, get(&format!("/{G}/tasks"))).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(bare.last_list.lock().unwrap().as_ref().unwrap().limit, NonZeroU32::MIN);
}

#[tokio::test]
async fn one_page_answers_heavy_rows_light_rows_and_the_cut() {
    let mut fake = happy();
    fake.list = Ok(GroupIndexPage {
        rows: vec![
            GroupIndexRow {
                tid: Tid(TID.into()),
                sid: Sid("s0001.g00112233445566ff".into()),
                status: TaskStatus::Completed,
                status_updated_at: TimestampMillis(90),
                view: Some(task_view("s0001.g00112233445566ff", TID, TaskStatus::Completed, 2)),
            },
            light_row("s0002.g00ffeedccbba9987.t-9", "s0002.g00ffeedccbba9987", TaskStatus::Submitted, 10),
        ],
        total: 41,
        cut: "cut-9f".into(),
        next: Some(PageToken("next-token".into())),
    });
    let app = app(&Arc::new(fake));
    let (status, page) = answer_of(&app, get(&format!("/{G}/tasks"))).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(page["totalSize"], json!(41));
    assert_eq!(page["pageSize"], json!(2));
    assert_eq!(page["nextPageCursor"], json!("next-token"));
    assert_eq!(page["cut"], json!("cut-9f"));
    let tasks = page["tasks"].as_array().unwrap();
    assert_eq!(tasks[0]["id"], json!(TID));
    assert_eq!(tasks[0]["status"]["state"], "TASK_STATE_COMPLETED");
    assert_eq!(tasks[0]["artifacts"][0]["artifactId"], "a-1");
    assert_eq!(tasks[1]["id"], json!("s0002.g00ffeedccbba9987.t-9"));
    assert_eq!(tasks[1]["contextId"], json!("s0002.g00ffeedccbba9987"));
    assert_eq!(tasks[1]["status"]["state"], "TASK_STATE_SUBMITTED");
    assert_eq!(tasks[1]["statusUpdatedAt"], json!(10));
    assert!(tasks[1].get("artifacts").is_none(), "a light row carries no projections");
}

#[tokio::test]
async fn an_unknown_status_filter_is_refused_as_an_invalid_argument() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    for filter in ["unknown", "canceled,bogus"] {
        let request = get(&format!("/{G}/tasks?status={filter}"));
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{filter}");
        assert_eq!(body["error"]["code"], "INVALID_ARGUMENT", "{filter}");
    }
}

// ---- agent card ----

#[tokio::test]
async fn a_card_declares_only_what_the_publication_declares() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    let (status, card) = answer_of(&app, get(&format!("/{G}/agent-card.json"))).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(card["name"], json!(G));
    assert_eq!(
        card["description"],
        json!(format!("Published FSM group {G}"))
    );
    assert_eq!(
        card["supportedInterfaces"][0]["url"],
        json!(format!("https://gw.example{GROUPS_PREFIX}/{G}"))
    );
    assert_eq!(card["capabilities"]["streaming"], json!(true));
    assert_eq!(card["capabilities"]["pushNotifications"], json!(false));
    assert_eq!(card["capabilities"]["extendedAgentCard"], json!(false));
    assert_eq!(
        card["capabilities"]["extensions"],
        json!([{ "uri": "https://ext.example/x", "description": "enabled by request", "required": false }])
    );
    assert_eq!(card["defaultInputModes"], json!(["text/plain"]));
    assert_eq!(card["defaultOutputModes"], json!(["text/plain"]));
}

// ---- dispatch ----

#[tokio::test]
async fn the_caller_is_required_on_every_group_entrance() {
    let fake = Arc::new(happy());
    let bare = group_router(fake.clone(), fake.clone(), GatewayHttpConfig::new("https://gw.example"));
    for request in [
        post(&format!("/{G}/message:send"), send_body("msg-1", "hello", json!({}))),
        post(&format!("/{G}/message:stream"), send_body("msg-1", "hello", json!({}))),
        get(&format!("/{G}/tasks")),
        get(&format!("/{G}/tasks/{TID}")),
        get(&format!("/{G}/tasks/{TID}:subscribe")),
        post(&format!("/{G}/tasks/{TID}:cancel"), json!({})),
        get(&format!("/{G}/agent-card.json")),
    ] {
        let (status, body) = answer_of(&bare, request).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED);
        assert_eq!(body["error"]["code"], "UNAUTHENTICATED");
        assert_eq!(body["error"]["message"], "missing resolved caller");
    }
}

#[tokio::test]
async fn unknown_actions_answer_method_not_allowed() {
    let fake = Arc::new(happy());
    let app = app(&fake);
    let request = post(&format!("/{G}/message:poll"), send_body("msg-1", "hello", json!({})));
    let (status, body) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::METHOD_NOT_ALLOWED);
    assert_eq!(body["error"]["code"], "UNKNOWN_ACTION");
    assert_eq!(body["error"]["message"], json!(format!("unknown action: message:poll")));

    for tail in [":frobnicate", ":cancel"] {
        let request = get(&format!("/{G}/tasks/{TID}{tail}"));
        let (status, body) = answer_of(&app, request).await;
        assert_eq!(status, StatusCode::METHOD_NOT_ALLOWED, "{tail}");
        assert_eq!(body["error"]["code"], "UNKNOWN_ACTION", "{tail}");
        assert_eq!(body["error"]["message"], "unknown task action");
    }
    // POST on the plain task tail is unknown too, like every other method.
    let request = post(&format!("/{G}/tasks/{TID}"), json!({}));
    let (status, _) = answer_of(&app, request).await;
    assert_eq!(status, StatusCode::METHOD_NOT_ALLOWED);
}

// ---- error mapping ----

#[tokio::test]
async fn every_gateway_error_is_its_status_and_machine_code_on_every_entrance() {
    let cases: Vec<(GatewayError, StatusCode, &str)> = vec![
        (GatewayError::NotFound, StatusCode::NOT_FOUND, "NOT_FOUND"),
        (GatewayError::AccessDenied, StatusCode::FORBIDDEN, "PERMISSION_DENIED"),
        (GatewayError::Conflict, StatusCode::CONFLICT, "CONFLICT"),
        (GatewayError::NotCancelable, StatusCode::CONFLICT, "TASK_NOT_CANCELABLE"),
        (GatewayError::Quarantined, StatusCode::BAD_REQUEST, "CONTEXT_UNAVAILABLE"),
        (GatewayError::OutcomeUnknown { request_id: RequestId("msg-1".into()) }, StatusCode::SERVICE_UNAVAILABLE, "UNAVAILABLE"),
        (GatewayError::Invalid { code: "group_round_expired".into() }, StatusCode::GONE, "TASK_EXPIRED"),
        (GatewayError::Invalid { code: "cursor_format".into() }, StatusCode::BAD_REQUEST, "CURSOR_FORMAT_INVALID"),
        (GatewayError::Invalid { code: "cursor_signature".into() }, StatusCode::BAD_REQUEST, "CURSOR_SIGNATURE_INVALID"),
        (GatewayError::Invalid { code: "cursor_subject_mismatch".into() }, StatusCode::BAD_REQUEST, "CURSOR_SUBJECT_MISMATCH"),
        (GatewayError::Invalid { code: "cursor_binding".into() }, StatusCode::BAD_REQUEST, "CURSOR_BINDING_INVALID"),
        (GatewayError::Invalid { code: "cursor_last_key".into() }, StatusCode::BAD_REQUEST, "CURSOR_LAST_KEY_INVALID"),
        (GatewayError::Invalid { code: "cursor_expired".into() }, StatusCode::BAD_REQUEST, "CURSOR_EXPIRED"),
        (GatewayError::Invalid { code: "cut_expired".into() }, StatusCode::BAD_REQUEST, "CURSOR_EXPIRED"),
        (GatewayError::Invalid { code: "frame_budget".into() }, StatusCode::PAYLOAD_TOO_LARGE, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Invalid { code: "projection_frame_budget".into() }, StatusCode::PAYLOAD_TOO_LARGE, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Invalid { code: "page_size_budget".into() }, StatusCode::BAD_REQUEST, "INVALID_ARGUMENT"),
        (GatewayError::Invalid { code: "interaction_not_open".into() }, StatusCode::BAD_REQUEST, "INVALID_ARGUMENT"),
        (GatewayError::Unavailable { code: "inbox_schedule_full".into() }, StatusCode::TOO_MANY_REQUESTS, "ADMISSION_CAPACITY"),
        (GatewayError::Unavailable { code: "group_round_busy".into() }, StatusCode::CONFLICT, "CONTEXT_BUSY"),
        (GatewayError::Unavailable { code: "frame_budget".into() }, StatusCode::PAYLOAD_TOO_LARGE, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Unavailable { code: "projection_frame_budget".into() }, StatusCode::PAYLOAD_TOO_LARGE, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Unavailable { code: "cut_released".into() }, StatusCode::BAD_REQUEST, "CURSOR_RELEASED"),
        (GatewayError::Unavailable { code: "cursor_secret_unconfigured".into() }, StatusCode::SERVICE_UNAVAILABLE, "UNAVAILABLE"),
    ];
    for (error, status, code) in cases {
        let fake = Arc::new(failing(error.clone()));
        let app = app(&fake);
        let requests: Vec<Request<Body>> = vec![
            post(&format!("/{G}/message:send"), send_body("msg-1", "hello", json!({}))),
            post(&format!("/{G}/message:stream"), send_body("msg-1", "hello", json!({}))),
            get(&format!("/{G}/tasks")),
            get(&format!("/{G}/tasks/{TID}")),
            get(&format!("/{G}/tasks/{TID}:subscribe")),
            post(&format!("/{G}/tasks/{TID}:cancel"), json!({})),
            get(&format!("/{G}/agent-card.json")),
        ];
        for request in requests {
            let (answered, body) = answer_of(&app, request).await;
            assert_eq!(answered, status, "{error:?} code {code}");
            assert_eq!(body["error"]["code"], json!(code), "{error:?}");
        }
    }
}

#[tokio::test]
async fn a_refused_subscription_closes_the_stream_with_one_terminal_error_frame() {
    let cases: Vec<(GatewayError, &str)> = vec![
        (GatewayError::NotFound, "NOT_FOUND"),
        (GatewayError::AccessDenied, "PERMISSION_DENIED"),
        (GatewayError::Conflict, "CONFLICT"),
        (GatewayError::NotCancelable, "TASK_NOT_CANCELABLE"),
        (GatewayError::Quarantined, "CONTEXT_UNAVAILABLE"),
        (GatewayError::OutcomeUnknown { request_id: RequestId("msg-1".into()) }, "UNAVAILABLE"),
        (GatewayError::Invalid { code: "group_round_expired".into() }, "TASK_EXPIRED"),
        (GatewayError::Invalid { code: "cursor_format".into() }, "CURSOR_FORMAT_INVALID"),
        (GatewayError::Invalid { code: "cursor_signature".into() }, "CURSOR_SIGNATURE_INVALID"),
        (GatewayError::Invalid { code: "cursor_subject_mismatch".into() }, "CURSOR_SUBJECT_MISMATCH"),
        (GatewayError::Invalid { code: "cursor_binding".into() }, "CURSOR_BINDING_INVALID"),
        (GatewayError::Invalid { code: "cursor_last_key".into() }, "CURSOR_LAST_KEY_INVALID"),
        (GatewayError::Invalid { code: "cursor_expired".into() }, "CURSOR_EXPIRED"),
        (GatewayError::Invalid { code: "cut_expired".into() }, "CURSOR_EXPIRED"),
        (GatewayError::Invalid { code: "frame_budget".into() }, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Invalid { code: "projection_frame_budget".into() }, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Invalid { code: "interaction_not_open".into() }, "INVALID_ARGUMENT"),
        (GatewayError::Unavailable { code: "group_round_busy".into() }, "CONTEXT_BUSY"),
        (GatewayError::Unavailable { code: "frame_budget".into() }, "FRAME_BUDGET_EXCEEDED"),
        (GatewayError::Unavailable { code: "cut_released".into() }, "CURSOR_RELEASED"),
        (GatewayError::Unavailable { code: "store_not_applied".into() }, "UNAVAILABLE"),
    ];
    for (error, code) in cases {
        let mut fake = happy();
        fake.subscribe = Ok(vec![Ok(TaskStreamItem::Snapshot {
            view: task_view("s0001.g00112233445566ff", TID, TaskStatus::Working, 0),
            cursor: None,
        }), Err(error.clone())]);
        let app = app(&Arc::new(fake));
        let frames = sse_of(&app, get(&format!("/{G}/tasks/{TID}:subscribe"))).await;
        assert_eq!(frames.len(), 2, "{error:?}: {frames:?}");
        assert_eq!(frames[0].data["task"]["id"], json!(TID), "{error:?}");
        assert_eq!(frames[1].data["error"]["code"], json!(code), "{error:?}");
        assert_eq!(frames[1].id, None);
    }
}

#[tokio::test]
async fn every_group_json_route_enforces_its_actual_encoded_boundary() {
    async fn call(route: &str, padding: usize) -> (StatusCode, Value) {
        let mut view = task_view("sid", TID, TaskStatus::Completed, 0);
        let Payload::Inline(snapshot) = &mut view.content.snapshot else { unreachable!() };
        snapshot["artifacts"][0]["parts"][0]["text"] = json!("x".repeat(padding));
        let mut f = happy();
        f.task = Ok(view.clone()); f.wait = Ok((view.clone(), false));
        let mut row = light_row(TID, "sid", TaskStatus::Completed, 1);
        row.view = Some(view); f.list = Ok(a_page(vec![row], 1, None));
        let req = match route {
            "get" => get(&format!("/{G}/tasks/{TID}")),
            "send" => post(&format!("/{G}/message:send"), send_body("m", "go", json!({}))),
            "cancel" => post(&format!("/{G}/tasks/{TID}:cancel"), json!({})),
            _ => get(&format!("/{G}/tasks?includeArtifacts=true")),
        };
        answer_of(&app(&Arc::new(f)), req).await
    }
    for route in ["get", "send", "cancel", "list"] {
        let (status, base) = call(route, 0).await;
        assert_eq!(status, StatusCode::OK);
        let b = PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES;
        let overhead = serde_json::to_vec(&base).unwrap().len();
        for size in [b - 1, b, b + 1] {
            let (status, value) = call(route, size - overhead).await;
            if size <= b {
                assert_eq!(status, StatusCode::OK, "{route} at {size}");
                assert_eq!(serde_json::to_vec(&value).unwrap().len(), size);
            } else {
                assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE, "{route} at {size}");
                assert_eq!(value["error"]["code"], "FRAME_BUDGET_EXCEEDED");
            }
        }
    }
}

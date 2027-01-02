use super::*;

#[test]
fn constructor_rejects_blank_and_non_http_base_urls() {
    assert!(HttpFriendConnectNotificationPort::new("").is_err());
    assert!(HttpFriendConnectNotificationPort::new("ftp://backend.example.com").is_err());
}

#[tokio::test]
async fn notify_returns_ok_when_recipient_list_is_empty() {
    let adapter = HttpFriendConnectNotificationPort::new("http://127.0.0.1:9").expect("valid url");
    adapter
        .notify(FriendConnectNotificationCommand {
            kind: FriendConnectNotificationKind::Reviewed,
            env: "dev".to_string(),
            request_ids: vec!["3".to_string()],
            applicant_actor_id: "bot_1001".to_string(),
            target_bot_id: "bot_2001".to_string(),
            recipient_user_ids: Vec::new(),
            message: Some("ignored".to_string()),
            request_auth: None,
            applicant_name: None,
            target_bot_name: None,
            target_owner_name: None,
            applicant_user_id: None,
        })
        .await
        .expect("empty recipients should short-circuit");
}

#[test]
fn builds_request_with_forwarded_auth_headers() {
    let adapter = HttpFriendConnectNotificationPort::new("https://backend.example.com/api/")
        .expect("valid url");
    let request_auth = bcs_service_api::RequestAuthHeaders {
        authorization: Some("Bearer user-token".to_string()),
        cookie: Some("session=abc".to_string()),
        forwarded_headers: vec![
            ("authorization".to_string(), "Bearer user-token".to_string()),
            ("cookie".to_string(), "session=abc".to_string()),
            ("x-avernet-principal".to_string(), "jwt-payload".to_string()),
            ("x-request-id".to_string(), "rid-1".to_string()),
        ],
    };
    let command = FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("please add me".to_string()),
        request_auth: Some(request_auth.clone()),
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    };
    let payload = FriendWorkOrderEventRequest::from_command(&command);
    let request = adapter
        .build_request(&command, &payload)
        .expect("build request")
        .build()
        .expect("materialize request");
    assert_eq!(request.url().as_str(), "https://backend.example.com/api/v1/work-orders/events");
    assert!(request.headers().get(reqwest::header::AUTHORIZATION).is_none(), "openapi Authorization is not forwarded to the internal endpoint");
    assert!(request.headers().get(reqwest::header::COOKIE).is_none(), "openapi Cookie is not forwarded to the internal endpoint");
    assert_eq!(request.headers().get("x-avernet-principal").and_then(|value| value.to_str().ok()), Some("jwt-payload"));
    assert_eq!(request.headers().get("x-request-id").and_then(|value| value.to_str().ok()), Some("rid-1"));
}

#[tokio::test]
async fn notify_returns_internal_error_when_backend_is_unavailable() {
    let mut adapter = HttpFriendConnectNotificationPort::new("http://127.0.0.1:9")
        .expect("valid url");
    adapter.client = reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_millis(100))
        .build()
        .expect("build test client");
    let result = adapter
        .notify(FriendConnectNotificationCommand {
            kind: FriendConnectNotificationKind::ApprovalRequested,
            env: "dev".to_string(),
            request_ids: vec!["1".to_string()],
            applicant_actor_id: "human_1001".to_string(),
            target_bot_id: "bot_2001".to_string(),
            recipient_user_ids: vec!["user_2001".to_string()],
            message: Some("please add me".to_string()),
            request_auth: None,
            applicant_name: None,
            target_bot_name: None,
            target_owner_name: None,
            applicant_user_id: None,
        })
        .await;
    assert!(matches!(result, Err(ServiceError::InternalError(message)) if message.contains("friend work-order create request failed")));
}

#[test]
fn non_success_error_logs_request_payload_with_json_content_and_approvers() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("please add me".to_string()),
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });
    let url = reqwest::Url::parse(
        "https://backend.example.com/api/v1/work-orders/events",
    )
    .expect("url");

    let command = FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("please add me".to_string()),
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    };
    let error = friend_work_order_non_success_error(
        reqwest::StatusCode::UNPROCESSABLE_ENTITY,
        "Invalid request",
        &url,
        &payload,
        &command,
    );
    assert!(matches!(error, ServiceError::InternalError(message) if message.contains("422 Unprocessable Entity")));

    let logged_payload: serde_json::Value = serde_json::from_str(
        &friend_work_order_payload_for_log(&payload),
    )
    .expect("request payload log is json");
    assert_eq!(
        logged_payload["content"],
        serde_json::json!({
            "text": "human_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。",
            "applicant_actor_id": "human_1001",
            "applicant_user_id": "1001",
            "target_bot_id": "bot_2001",
            "target_owner_user_id": "user_2001",
        })
    );
    assert_eq!(logged_payload["approver_user_ids"], serde_json::json!(["user_2001"]));
}

#[test]
fn builds_pending_friend_request_payload() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("please add me".to_string()),
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_category, "APPROVAL");
    assert_eq!(payload.event_type, "HUMAN2BOT_FRIEND_APPLIED");
    assert_eq!(payload.biz_type, "BOT_FRIEND");
    assert_eq!(payload.biz_id, "1");
    assert_eq!(payload.applicant_user_id.as_deref(), Some("1001"));
    assert_eq!(payload.apply_reason.as_deref(), Some("please add me"));
    assert_eq!(payload.approver_user_ids, vec!["user_2001".to_string()]);
    assert!(payload.recipient_user_ids.is_empty());
    assert_eq!(payload.title, "好友申请待审批");
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "human_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。",
            "applicant_actor_id": "human_1001",
            "applicant_user_id": "1001",
            "target_bot_id": "bot_2001",
            "target_owner_user_id": "user_2001",
        }))
    );
    assert_eq!(
        payload.biz_data,
        Some(serde_json::json!({
            "request_ids": ["1"],
            "applicant_actor_id": "human_1001",
            "target_bot_id": "bot_2001",
            "notification_kind": "approval_requested",
            "message": "please add me"
        }))
    );
}

#[test]
fn serializes_content_as_json_object_and_keeps_approvers() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("please add me".to_string()),
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });

    let serialized = serde_json::to_value(&payload).expect("serialize payload");
    assert!(serialized["content"].is_object(), "content must be a JSON object for backend schema");
    assert_eq!(
        serialized["content"],
        serde_json::json!({
            "text": "human_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。",
            "applicant_actor_id": "human_1001",
            "applicant_user_id": "1001",
            "target_bot_id": "bot_2001",
            "target_owner_user_id": "user_2001",
        })
    );
    assert_eq!(
        serialized["approver_user_ids"],
        serde_json::json!(["user_2001"]),
        "approval notifications must pass target owner ids as approvers"
    );
}

#[test]
fn builds_auto_approved_notice_payload() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::AutoApproved,
        env: "dev".to_string(),
        request_ids: vec!["2".to_string()],
        applicant_actor_id: "bot_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: None,
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_category, "NOTICE");
    assert_eq!(payload.event_type, "BOT2BOT_FRIEND_REVIEWED");
    assert_eq!(payload.applicant_user_id, None);
    assert!(payload.approver_user_ids.is_empty());
    assert_eq!(payload.recipient_user_ids, vec!["user_2001".to_string()]);
    assert_eq!(payload.title, "好友申请已自动通过");
}

#[test]
fn builds_bot_to_bot_pending_payload_without_applicant_user_id() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["4".to_string()],
        applicant_actor_id: "bot_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("bot-to-bot".to_string()),
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_category, "APPROVAL");
    assert_eq!(payload.event_type, "BOT2BOT_FRIEND_APPLIED");
    assert_eq!(payload.applicant_user_id, None);
    assert_eq!(payload.approver_user_ids, vec!["user_2001".to_string()]);
    assert!(payload.recipient_user_ids.is_empty());
    assert_eq!(payload.biz_id, "4");
    assert_eq!(payload.title, "好友申请待审批");
    assert_eq!(payload.apply_reason.as_deref(), Some("bot-to-bot"));
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "bot_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。",
            "applicant_actor_id": "bot_1001",
            "target_bot_id": "bot_2001",
            "target_owner_user_id": "user_2001",
        }))
    );
    // The Bot applicant still travels as the Bot actor id.
    assert_eq!(
        payload.biz_data,
        Some(serde_json::json!({
            "request_ids": ["4"],
            "applicant_actor_id": "bot_1001",
            "target_bot_id": "bot_2001",
            "notification_kind": "approval_requested",
            "message": "bot-to-bot"
        }))
    );

    // SERIALIZED payload: the field is ABSENT — the Backend's
    // `(applicant_user_id or actor_id)` fallback then derives the
    // acting Manager/Owner Human from the verified principal.
    let serialized = serde_json::to_value(&payload).expect("serialize payload");
    assert!(
        serialized.get("applicant_user_id").is_none(),
        "bot→bot approval must omit applicant_user_id from the JSON"
    );
    assert_eq!(serialized["event_type"], "BOT2BOT_FRIEND_APPLIED");
    assert_eq!(serialized["biz_data"]["applicant_actor_id"], "bot_1001");
}

#[test]
fn bot_pending_payload_ignores_residual_creator_values() {
    // Even when the command still carries a residual historical
    // creator value, a Bot applicant never maps it into the Human
    // applicant field.
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["9".to_string()],
        applicant_actor_id: "bot_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: None,
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: Some("152819".to_string()),
    });
    assert_eq!(payload.applicant_user_id, None);
    let serialized = serde_json::to_value(&payload).expect("serialize payload");
    assert!(serialized.get("applicant_user_id").is_none());
}

#[test]
fn human_pending_payload_keeps_the_human_applicant_mapping() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["7".to_string()],
        applicant_actor_id: "human_327325".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: None,
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_type, "HUMAN2BOT_FRIEND_APPLIED");
    assert_eq!(payload.applicant_user_id.as_deref(), Some("327325"));
    let serialized = serde_json::to_value(&payload).expect("serialize payload");
    assert_eq!(serialized["applicant_user_id"], "327325");
    assert_eq!(serialized["biz_data"]["applicant_actor_id"], "human_327325");
}

#[test]
fn builds_reviewed_notice_payload_for_human_actor() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::Reviewed,
        env: "dev".to_string(),
        request_ids: vec!["5".to_string()],
        applicant_actor_id: "human_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["user_2001".to_string()],
        message: Some("handled".to_string()),
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_category, "NOTICE");
    assert_eq!(payload.event_type, "HUMAN2BOT_FRIEND_REVIEWED");
    assert_eq!(payload.applicant_user_id, None);
    assert!(payload.approver_user_ids.is_empty());
    assert_eq!(payload.recipient_user_ids, vec!["user_2001".to_string()]);
    assert_eq!(payload.title, "好友申请已处理");
    assert_eq!(payload.apply_reason.as_deref(), Some("handled"));
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "human_1001与 Bot「bot_2001」的好友申请已处理。"
        }))
    );
}

#[test]
fn builds_removed_by_owner_payload_for_human_friend() {
    // Owner removed a human friend: the removed human is the
    // applicant actor, the managed Bot is the target.
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::RemovedByOwner,
        env: "dev".to_string(),
        request_ids: vec!["17".to_string(), "18".to_string()],
        applicant_actor_id: "human_447147".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["447147".to_string()],
        message: None,
        request_auth: None,
        applicant_name: Some("李四".to_string()),
        target_bot_name: Some("本地代码专家".to_string()),
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_category, "NOTICE");
    assert_eq!(payload.event_type, "HUMAN2BOT_FRIEND_REMOVED");
    assert_eq!(payload.title, "你已被移出 Bot 好友名单");
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "Bot「本地代码专家」的管理者已将你移出其好友名单，好友关系已解除。"
        }))
    );
    assert_eq!(payload.recipient_user_ids, vec!["447147".to_string()]);
    assert!(payload.approver_user_ids.is_empty());
    assert_eq!(payload.biz_id, "17");
    assert_eq!(
        payload.biz_data,
        Some(serde_json::json!({
            "request_ids": ["17", "18"],
            "applicant_actor_id": "human_447147",
            "target_bot_id": "bot_2001",
            "notification_kind": "removed_by_owner"
        }))
    );
}

#[test]
fn builds_removed_by_owner_payload_for_bot_friend() {
    // Owner removed a Bot friend: the removed friend Bot is the
    // applicant actor, the managed Bot is the target; recipients are
    // the friend Bot's Owner.
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::RemovedByOwner,
        env: "dev".to_string(),
        request_ids: vec!["21".to_string()],
        applicant_actor_id: "bot_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["327325".to_string()],
        message: None,
        request_auth: None,
        applicant_name: Some("好友助手".to_string()),
        target_bot_name: Some("本地代码专家".to_string()),
        target_owner_name: None,
        applicant_user_id: None,
    });

    assert_eq!(payload.event_category, "NOTICE");
    assert_eq!(payload.event_type, "BOT2BOT_FRIEND_REMOVED");
    assert_eq!(payload.title, "你的 Bot 已被移出好友名单");
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "Bot「本地代码专家」的管理者已将你的 Bot「好友助手」移出其好友名单，好友关系已解除。"
        }))
    );
    assert_eq!(payload.recipient_user_ids, vec!["327325".to_string()]);
}

#[test]
fn removed_by_owner_bot_content_falls_back_per_field() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::RemovedByOwner,
        env: "dev".to_string(),
        request_ids: vec!["21".to_string()],
        applicant_actor_id: "bot_1001".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["327325".to_string()],
        message: None,
        request_auth: None,
        applicant_name: None,
        target_bot_name: Some("本地代码专家".to_string()),
        target_owner_name: None,
        applicant_user_id: None,
    });
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "Bot「本地代码专家」的管理者已将你的 Bot「bot_1001」移出其好友名单，好友关系已解除。"
        }))
    );
}

#[test]
fn removed_by_owner_serialized_payload_omits_applicant_and_approvers() {
    // NOTICE intake forbids applicant/approver fields.
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::RemovedByOwner,
        env: "dev".to_string(),
        request_ids: vec!["17".to_string()],
        applicant_actor_id: "human_447147".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["447147".to_string()],
        message: None,
        request_auth: None,
        applicant_name: None,
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: Some("447147".to_string()),
    });
    let serialized = serde_json::to_value(&payload).expect("serialize payload");
    assert!(
        serialized.get("applicant_user_id").is_none(),
        "NOTICE removal must omit applicant_user_id from the JSON"
    );
    assert!(
        serialized.get("approver_user_ids").is_none(),
        "NOTICE removal must omit approver_user_ids from the JSON"
    );
    assert_eq!(serialized["event_type"], "HUMAN2BOT_FRIEND_REMOVED");
    assert_eq!(serialized["biz_data"]["request_ids"], serde_json::json!(["17"]));
}

#[test]
fn builds_internal_work_order_event_url() {
    let adapter = HttpFriendConnectNotificationPort::new("https://backend.example.com/api/")
        .expect("valid url");
    let url = adapter.work_order_url().expect("work order url");
    assert_eq!(
        url.as_str(),
        "https://backend.example.com/api/v1/work-orders/events"
    );
}

#[test]
fn applicant_user_id_handles_non_human_actor() {
    assert_eq!(applicant_user_id("bot_1001"), None);
    assert_eq!(applicant_user_id("human_"), None);
}

#[test]
fn approval_requested_content_uses_resolved_names() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_447147".to_string(),
        target_bot_id: "20260828_eeua0r54:330429".to_string(),
        recipient_user_ids: vec!["447147".to_string()],
        message: None,
        request_auth: None,
        applicant_name: Some("李四".to_string()),
        target_bot_name: Some("本地代码专家".to_string()),
        target_owner_name: None,
        applicant_user_id: None,
    });
    assert_eq!(payload.title, "好友申请待审批");
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "李四申请添加你的 Bot「本地代码专家」为好友，请及时处理。",
            "applicant_actor_id": "human_447147",
            "applicant_name": "李四",
            "applicant_user_id": "447147",
            "target_bot_id": "20260828_eeua0r54:330429",
            "target_bot_name": "本地代码专家",
            "target_owner_user_id": "447147",
        }))
    );
}

#[test]
fn approval_requested_content_falls_back_per_field_when_partially_resolved() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::ApprovalRequested,
        env: "dev".to_string(),
        request_ids: vec!["1".to_string()],
        applicant_actor_id: "human_447147".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["447147".to_string()],
        message: None,
        request_auth: None,
        applicant_name: Some("李四".to_string()),
        target_bot_name: None,
        target_owner_name: None,
        applicant_user_id: None,
    });
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "李四申请添加你的 Bot「bot_2001」为好友，请及时处理。",
            "applicant_actor_id": "human_447147",
            "applicant_name": "李四",
            "applicant_user_id": "447147",
            "target_bot_id": "bot_2001",
            "target_owner_user_id": "447147",
        }))
    );
}

#[test]
fn auto_approved_content_uses_resolved_names() {
    let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
        kind: FriendConnectNotificationKind::AutoApproved,
        env: "dev".to_string(),
        request_ids: vec!["2".to_string()],
        applicant_actor_id: "human_447147".to_string(),
        target_bot_id: "bot_2001".to_string(),
        recipient_user_ids: vec!["447147".to_string()],
        message: None,
        request_auth: None,
        applicant_name: Some("李四".to_string()),
        target_bot_name: Some("本地代码专家".to_string()),
        target_owner_name: None,
        applicant_user_id: None,
    });
    assert_eq!(payload.title, "好友申请已自动通过");
    assert_eq!(
        payload.content,
        Some(serde_json::json!({
            "text": "李四与 Bot「本地代码专家」的好友申请已自动通过。"
        }))
    );
}

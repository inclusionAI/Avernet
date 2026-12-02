use a2a_e2e_sdk as a2a;

pub(super) fn send_request(message_id: &str) -> a2a::SendMessageRequest {
    a2a::SendMessageRequest {
        message: a2a::Message {
            message_id: message_id.to_string(),
            role: a2a::Role::User,
            parts: vec![a2a::Part::text("检查订单")],
            context_id: None,
            task_id: None,
            metadata: None,
            extensions: None,
            reference_task_ids: None,
        },
        configuration: None,
        metadata: None,
        tenant: None,
    }
}

pub(super) fn get_request(id: &str) -> a2a::GetTaskRequest {
    a2a::GetTaskRequest {
        id: a2a::TaskId::from(id),
        history_length: None,
        tenant: None,
    }
}

pub(super) fn cancel_request(id: &str) -> a2a::CancelTaskRequest {
    a2a::CancelTaskRequest { id: a2a::TaskId::from(id), metadata: None, tenant: None }
}

pub(super) fn subscribe_request(id: &str) -> a2a::SubscribeToTaskRequest {
    a2a::SubscribeToTaskRequest { id: a2a::TaskId::from(id), tenant: None }
}

pub(super) fn list_request() -> a2a::ListTasksRequest {
    a2a::ListTasksRequest {
        context_id: None,
        status: None,
        page_size: None,
        page_token: None,
        history_length: None,
        status_timestamp_after: None,
        include_artifacts: None,
        tenant: None,
    }
}

/// The A2AError the wrapper surfaces for a typed BCS reason: the pinned SDK
/// maps an unknown reason onto its internal generic code, and the
/// ErrorInfo detail MUST survive with reason + domain intact.
pub(super) fn assert_retained_typed_detail(error: &a2a::A2AError, expected_reason: &str) {
    assert_eq!(
        error.code,
        a2a::error_code::INTERNAL_ERROR,
        "{expected_reason}: the SDK's internal generic mapping for non-standard reasons"
    );
    let details = error
        .details
        .as_ref()
        .unwrap_or_else(|| panic!("{expected_reason}: the SDK must not drop the details[]"));
    let matching: Vec<_> = details
        .iter()
        .filter(|detail| {
            detail.type_url == "type.googleapis.com/google.rpc.ErrorInfo"
                && detail.value.get("reason").and_then(serde_json::Value::as_str) == Some(expected_reason)
        })
        .collect();
    assert_eq!(matching.len(), 1, "{expected_reason}: exactly one matching ErrorInfo");
    assert_eq!(
        matching[0].value.get("domain").and_then(serde_json::Value::as_str),
        Some("bcs.avernet.com"),
        "{expected_reason}: the BCS reason domain survives"
    );
}

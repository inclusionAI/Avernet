//! The single group HTTP error encoder (spec §5 A2A 错误合同) — every
//! condition the six operations can answer, including pre-SSE failures,
//! goes through THIS one encoder: `error.code` equals the HTTP number,
//! `status` is the canonical A2A status name, `details[]` carries a
//! `google.rpc.ErrorInfo` whose `domain` is `a2a-protocol.org` for
//! standard reasons and `bcs.avernet.com` for BCS reasons.

use axum::{
    http::{HeaderValue, StatusCode},
    response::{IntoResponse, Response},
};
use serde_json::json;

use bcs_service_api::application::dist_gateway::GatewayError;
use bcs_service_api::application::group_a2a::GroupCallError;

/// The protocol domain of standard A2A reasons (spec §5).
pub(crate) const A2A_PROTOCOL_DOMAIN: &str = "a2a-protocol.org";
/// The standalone domain of BCS reasons (spec §5).
pub(crate) const BCS_DOMAIN: &str = "bcs.avernet.com";

/// One row of the spec §5 error matrix: the typed condition, its HTTP
/// status, the A2A status name, the ErrorInfo reason and the domain that
/// owns it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum GroupA2aError {
    // -- Standard A2A reasons (a2a-protocol.org) -------------------------
    /// Missing required extension U negotiation.
    ExtensionSupportRequired,
    /// Unsupported (or absent) A2A wire version.
    VersionNotSupported,
    /// Unsupported request/response content or output mode.
    ContentTypeNotSupported,
    /// The Accept header excludes every representable media of this
    /// operation family (HTTP 406 mapping of the content condition).
    UnacceptableMedia,
    /// Push configured although the Card declares no push capability.
    PushNotificationNotSupported,
    /// Unsupported operation, including undeclared extended Card use.
    UnsupportedOperation,
    /// Execution-time: unknown Task (verifiable with the seam only).
    TaskNotFound,
    /// Execution-time: Task cannot be canceled.
    TaskNotCancelable,
    // -- BCS reasons (bcs.avernet.com) -----------------------------------
    /// Caller or progress parameter missing, ambiguous or ill-typed.
    InvalidCallParameters,
    /// `includeProgress` explicitly present without extending P activated.
    CallMetadataNotActivated,
    /// Group not published at the addressed entry.
    GroupNotPublished,
    /// No execution service configured for a legal published call.
    GroupExecutionNotConfigured,
    /// Publication snapshot read/decode fault.
    PublicationUnavailable,
    /// Execution-time: context busy.
    ContextBusy,
    /// Execution-time: context not acceptable here.
    ContextUnavailable,
    /// Execution-time: unknown context.
    ContextNotFound,
    /// Same message id already accepted with conflicting semantics.
    MessageIdConflict,
    /// Result already collected/expired for this message id.
    MessageResultExpired,
    /// Synchronous wait timed out. Constructed only by a real executor
    /// seam (phase 2); the phase-1 mount never waits.
    #[allow(dead_code)]
    SendWaitTimeout,
    /// An internal fault for conditions the spec §5 matrix does not own.
    Internal,
}

impl GroupA2aError {
    /// `(http status, A2A status name, reason, domain, public message)`.
    pub(crate) fn contract(&self) -> (StatusCode, &'static str, &'static str, &'static str, &'static str) {
        use GroupA2aError as E;
        let (status, name, reason, domain, message): (
            StatusCode,
            &str,
            &str,
            &str,
            &str,
        ) = match *self {
            E::ExtensionSupportRequired => (
                StatusCode::BAD_REQUEST,
                "FAILED_PRECONDITION",
                "EXTENSION_SUPPORT_REQUIRED",
                A2A_PROTOCOL_DOMAIN,
                "The required group caller extension is not negotiated; list its URI in A2A-Extensions",
            ),
            E::VersionNotSupported => (
                StatusCode::BAD_REQUEST,
                "FAILED_PRECONDITION",
                "VERSION_NOT_SUPPORTED",
                A2A_PROTOCOL_DOMAIN,
                "A2A-Version 1.0 is required",
            ),
            E::ContentTypeNotSupported => (
                StatusCode::BAD_REQUEST,
                "INVALID_ARGUMENT",
                "CONTENT_TYPE_NOT_SUPPORTED",
                A2A_PROTOCOL_DOMAIN,
                "This group interface supports text/plain content and application/a2a+json or application/json requests only",
            ),
            E::UnacceptableMedia => (
                StatusCode::NOT_ACCEPTABLE,
                "INVALID_ARGUMENT",
                "CONTENT_TYPE_NOT_SUPPORTED",
                A2A_PROTOCOL_DOMAIN,
                "Accept must allow application/a2a+json or application/json (text/event-stream for the streaming operations)",
            ),
            E::PushNotificationNotSupported => (
                StatusCode::BAD_REQUEST,
                "FAILED_PRECONDITION",
                "PUSH_NOTIFICATION_NOT_SUPPORTED",
                A2A_PROTOCOL_DOMAIN,
                "This group interface does not provide push notifications",
            ),
            E::UnsupportedOperation => (
                StatusCode::BAD_REQUEST,
                "FAILED_PRECONDITION",
                "UNSUPPORTED_OPERATION",
                A2A_PROTOCOL_DOMAIN,
                "This group interface does not support the requested operation",
            ),
            E::TaskNotFound => (
                StatusCode::NOT_FOUND,
                "NOT_FOUND",
                "TASK_NOT_FOUND",
                A2A_PROTOCOL_DOMAIN,
                "Task not found",
            ),
            E::TaskNotCancelable => (
                StatusCode::BAD_REQUEST,
                "FAILED_PRECONDITION",
                "TASK_NOT_CANCELABLE",
                A2A_PROTOCOL_DOMAIN,
                "Task cannot be canceled",
            ),
            E::InvalidCallParameters => (
                StatusCode::BAD_REQUEST,
                "INVALID_ARGUMENT",
                "INVALID_CALL_PARAMETERS",
                BCS_DOMAIN,
                "The group caller parameters are missing, duplicated or invalid",
            ),
            E::CallMetadataNotActivated => (
                StatusCode::BAD_REQUEST,
                "INVALID_ARGUMENT",
                "CALL_METADATA_NOT_ACTIVATED",
                BCS_DOMAIN,
                "includeProgress is only allowed when the call metadata extension is activated",
            ),
            E::GroupNotPublished => (
                StatusCode::NOT_FOUND,
                "NOT_FOUND",
                "GROUP_NOT_PUBLISHED",
                BCS_DOMAIN,
                "Group collaboration interface is not published",
            ),
            E::GroupExecutionNotConfigured => (
                StatusCode::SERVICE_UNAVAILABLE,
                "UNAVAILABLE",
                "GROUP_EXECUTION_NOT_CONFIGURED",
                BCS_DOMAIN,
                "Group execution is not configured",
            ),
            E::PublicationUnavailable => (
                StatusCode::SERVICE_UNAVAILABLE,
                "UNAVAILABLE",
                "PUBLICATION_UNAVAILABLE",
                BCS_DOMAIN,
                "Group publication is temporarily unavailable",
            ),
            E::ContextBusy => (
                StatusCode::CONFLICT,
                "ABORTED",
                "CONTEXT_BUSY",
                BCS_DOMAIN,
                "The requested context is busy",
            ),
            E::ContextUnavailable => (
                StatusCode::BAD_REQUEST,
                "FAILED_PRECONDITION",
                "CONTEXT_UNAVAILABLE",
                BCS_DOMAIN,
                "The requested context is not acceptable",
            ),
            E::ContextNotFound => (
                StatusCode::NOT_FOUND,
                "NOT_FOUND",
                "CONTEXT_NOT_FOUND",
                BCS_DOMAIN,
                "The requested context is unknown",
            ),
            E::MessageIdConflict => (
                StatusCode::BAD_REQUEST,
                "INVALID_ARGUMENT",
                "MESSAGE_ID_CONFLICT",
                BCS_DOMAIN,
                "The message id was already accepted with different semantics",
            ),
            E::MessageResultExpired => (
                StatusCode::NOT_FOUND,
                "NOT_FOUND",
                "MESSAGE_RESULT_EXPIRED",
                BCS_DOMAIN,
                "The collected result of this message is no longer retained",
            ),
            E::SendWaitTimeout => (
                StatusCode::GATEWAY_TIMEOUT,
                "DEADLINE_EXCEEDED",
                "SEND_WAIT_TIMEOUT",
                BCS_DOMAIN,
                "The synchronous wait for the reply timed out",
            ),
            E::Internal => (
                StatusCode::INTERNAL_SERVER_ERROR,
                "INTERNAL",
                "INTERNAL_ERROR",
                A2A_PROTOCOL_DOMAIN,
                "Group collaboration operation could not be processed",
            ),
        };
        (status, name, reason, domain, message)
    }

    /// Encode as the HTTP error body of the spec §11.6 condition, with the
    /// optional list of actually-activated extension URIs riding on the
    /// `A2A-Extensions` response header.
    pub(crate) fn into_response_with_extensions(
        self,
        activated: Option<&str>,
    ) -> Response {
        let (status, status_name, reason, domain, message) = self.contract();
        let body = json!({
            "error": {
                "code": status.as_u16(),
                "status": status_name,
                "message": message,
                "details": [{
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": reason,
                    "domain": domain,
                }],
            }
        });
        if status.is_server_error() {
            bcs_observability::business_warning::warn_current(reason, "", message);
        }
        let mut response = (
            status,
            [
                ("content-type", "application/json"),
                ("vary", "Accept"),
                ("cache-control", "no-store"),
                ("pragma", "no-cache"),
            ],
            serde_json::to_vec(&body).unwrap_or_default(),
        )
            .into_response();
        if let Some(extensions) = activated
            && let Ok(value) = HeaderValue::from_str(extensions)
        {
            response.headers_mut().insert("a2a-extensions", value);
        }
        response
    }

    pub(crate) fn into_response(self) -> Response {
        self.into_response_with_extensions(None)
    }
}

/// Wire errors convert to their encoded response, so parameter parsing can
/// use `?` behind the typed conditions.
impl From<GroupA2aError> for Response {
    fn from(error: GroupA2aError) -> Response {
        error.into_response()
    }
}

/// Map the application call outcome to the matrix, logging internal
/// details that never travel the wire.
pub(crate) fn call_error_response(error: GroupCallError, activated: Option<&str>) -> Response {
    let typed = match &error {
        GroupCallError::NotPublished => GroupA2aError::GroupNotPublished,
        GroupCallError::PublicationUnavailable(detail) => {
            tracing::warn!("group A2A publication read failed: {detail}");
            GroupA2aError::PublicationUnavailable
        }
        GroupCallError::Seam(GatewayError::Unavailable { code }) => {
            if code == "GROUP_EXECUTION_NOT_CONFIGURED" {
                GroupA2aError::GroupExecutionNotConfigured
            } else {
                tracing::error!("group A2A seam refused with unmapped code '{code}'");
                GroupA2aError::Internal
            }
        }
        // Execution-time rows of the spec §5 matrix (reachable with a real
        // executor only); #3979 business reasons travel in `code` verbatim.
        GroupCallError::Seam(GatewayError::NotFound) => GroupA2aError::TaskNotFound,
        GroupCallError::Seam(GatewayError::NotCancelable) => GroupA2aError::TaskNotCancelable,
        GroupCallError::Seam(GatewayError::Conflict) => GroupA2aError::ContextBusy,
        GroupCallError::Seam(GatewayError::Quarantined) => GroupA2aError::ContextUnavailable,
        GroupCallError::Seam(GatewayError::Invalid { code }) => match code.as_str() {
            "MESSAGE_ID_CONFLICT" => GroupA2aError::MessageIdConflict,
            "MESSAGE_RESULT_EXPIRED" => GroupA2aError::MessageResultExpired,
            "CONTEXT_NOT_FOUND" => GroupA2aError::ContextNotFound,
            _ => {
                tracing::error!("group A2A seam rejected with unmapped code '{code}'");
                GroupA2aError::Internal
            }
        },
        GroupCallError::Seam(other) => {
            tracing::error!("group A2A seam returned an unmapped refusal: {other}");
            GroupA2aError::Internal
        }
    };
    typed.into_response_with_extensions(activated)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Spec §5, byte-level: the one published example body.
    #[tokio::test]
    async fn the_specified_503_body_shape_is_exact() {
        let (status, ..) = GroupA2aError::GroupExecutionNotConfigured.contract();
        assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
        let response = GroupA2aError::GroupExecutionNotConfigured.into_response();
        assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
        let bytes = axum::body::to_bytes(response.into_body(), usize::MAX)
            .await
            .unwrap();
        let body: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(
            body,
            json!({"error":{"code":503,"status":"UNAVAILABLE","message":"Group execution is not configured",
                "details":[{"@type":"type.googleapis.com/google.rpc.ErrorInfo","reason":"GROUP_EXECUTION_NOT_CONFIGURED","domain":"bcs.avernet.com"}]}}),
        );
    }

    /// Every reachable row of the spec §5 matrix, line by line:
    /// HTTP number == `error.code`, the A2A status name, the reason and
    /// its owning domain.
    #[test]
    fn every_spec5_matrix_row_holds_its_exact_contract() {
        let cases: &[(GroupA2aError, u16, &str, &str, &str)] = &[
            // 缺 U；不支持 A2A 版本
            (GroupA2aError::ExtensionSupportRequired, 400, "FAILED_PRECONDITION", "EXTENSION_SUPPORT_REQUIRED", A2A_PROTOCOL_DOMAIN),
            (GroupA2aError::VersionNotSupported, 400, "FAILED_PRECONDITION", "VERSION_NOT_SUPPORTED", A2A_PROTOCOL_DOMAIN),
            // 不支持的输入/输出模式
            (GroupA2aError::ContentTypeNotSupported, 400, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", A2A_PROTOCOL_DOMAIN),
            (GroupA2aError::UnacceptableMedia, 406, "INVALID_ARGUMENT", "CONTENT_TYPE_NOT_SUPPORTED", A2A_PROTOCOL_DOMAIN),
            // 调用未提供的 push 能力；未支持的操作
            (GroupA2aError::PushNotificationNotSupported, 400, "FAILED_PRECONDITION", "PUSH_NOTIFICATION_NOT_SUPPORTED", A2A_PROTOCOL_DOMAIN),
            (GroupA2aError::UnsupportedOperation, 400, "FAILED_PRECONDITION", "UNSUPPORTED_OPERATION", A2A_PROTOCOL_DOMAIN),
            // caller/进展参数非法；使用 includeProgress 却未激活 P
            (GroupA2aError::InvalidCallParameters, 400, "INVALID_ARGUMENT", "INVALID_CALL_PARAMETERS", BCS_DOMAIN),
            (GroupA2aError::CallMetadataNotActivated, 400, "INVALID_ARGUMENT", "CALL_METADATA_NOT_ACTIVATED", BCS_DOMAIN),
            // 群未发布；执行器未配置；发布快照读取故障
            (GroupA2aError::GroupNotPublished, 404, "NOT_FOUND", "GROUP_NOT_PUBLISHED", BCS_DOMAIN),
            (GroupA2aError::GroupExecutionNotConfigured, 503, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", BCS_DOMAIN),
            (GroupA2aError::PublicationUnavailable, 503, "UNAVAILABLE", "PUBLICATION_UNAVAILABLE", BCS_DOMAIN),
            // 真实执行期：未知 Task；不可取消 Task
            (GroupA2aError::TaskNotFound, 404, "NOT_FOUND", "TASK_NOT_FOUND", A2A_PROTOCOL_DOMAIN),
            (GroupA2aError::TaskNotCancelable, 400, "FAILED_PRECONDITION", "TASK_NOT_CANCELABLE", A2A_PROTOCOL_DOMAIN),
            // 真实执行期：context/消息错误（#3979 业务 reason，独立域）
            (GroupA2aError::ContextBusy, 409, "ABORTED", "CONTEXT_BUSY", BCS_DOMAIN),
            (GroupA2aError::ContextUnavailable, 400, "FAILED_PRECONDITION", "CONTEXT_UNAVAILABLE", BCS_DOMAIN),
            (GroupA2aError::ContextNotFound, 404, "NOT_FOUND", "CONTEXT_NOT_FOUND", BCS_DOMAIN),
            (GroupA2aError::MessageIdConflict, 400, "INVALID_ARGUMENT", "MESSAGE_ID_CONFLICT", BCS_DOMAIN),
            (GroupA2aError::MessageResultExpired, 404, "NOT_FOUND", "MESSAGE_RESULT_EXPIRED", BCS_DOMAIN),
            (GroupA2aError::SendWaitTimeout, 504, "DEADLINE_EXCEEDED", "SEND_WAIT_TIMEOUT", BCS_DOMAIN),
        ];
        for (typed, http, status_name, reason, domain) in cases {
            let (status, name, actual_reason, actual_domain, message) = typed.contract();
            assert_eq!(status.as_u16(), *http, "{reason}");
            assert_eq!(name, *status_name, "{reason}");
            assert_eq!(actual_reason, *reason);
            assert_eq!(actual_domain, *domain);
            assert!(!message.is_empty(), "{reason} keeps a public description");
            // The encoded body repeats the numbers, so HTTP == error.code
            // holds at wire level too.
            let response = typed.into_response();
            assert_eq!(response.status().as_u16(), *http, "{reason}");
        }
    }
}

#[cfg(test)]
mod seam_mapping_tests {
    use super::*;

    /// The execution-time rows are reachable only through a real executor
    /// seam (phase 2); phase 1 verifies the MAPPING itself with the seam
    /// error doubles, exactly as the spec allows (验证映射或测试替身，不能
    /// 由一期伪造持久记录)。
    #[tokio::test]
    async fn every_execution_time_gateway_error_maps_to_its_schema_row() {
        let cases: Vec<(GatewayError, GroupA2aError)> = vec![
            (GatewayError::NotFound, GroupA2aError::TaskNotFound),
            (GatewayError::NotCancelable, GroupA2aError::TaskNotCancelable),
            (GatewayError::Conflict, GroupA2aError::ContextBusy),
            (GatewayError::Quarantined, GroupA2aError::ContextUnavailable),
            (
                GatewayError::Invalid { code: "MESSAGE_ID_CONFLICT".into() },
                GroupA2aError::MessageIdConflict,
            ),
            (
                GatewayError::Invalid { code: "MESSAGE_RESULT_EXPIRED".into() },
                GroupA2aError::MessageResultExpired,
            ),
            (
                GatewayError::Invalid { code: "CONTEXT_NOT_FOUND".into() },
                GroupA2aError::ContextNotFound,
            ),
            (
                GatewayError::Unavailable { code: "GROUP_EXECUTION_NOT_CONFIGURED".into() },
                GroupA2aError::GroupExecutionNotConfigured,
            ),
        ];
        for (cause, expected) in cases {
            let response = call_error_response(GroupCallError::Seam(cause.clone()), None);
            let (status, status_name, reason, domain, _) = expected.contract();
            assert_eq!(response.status(), status, "{cause}");
            let bytes = axum::body::to_bytes(response.into_body(), usize::MAX).await.unwrap();
            let body: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
            assert_a2a_row(&body, status.as_u16(), status_name, reason, domain);
        }
        // An unrecognized seam refusal is an internal fault, never a
        // fabricated matrix answer (它不冒充标准 Task 错误).
        let response =
            call_error_response(GroupCallError::Seam(GatewayError::Unavailable { code: "?!!".into() }), None);
        assert_eq!(response.status(), StatusCode::INTERNAL_SERVER_ERROR);
    }

    fn assert_a2a_row(
        body: &serde_json::Value,
        http: u16,
        status_name: &str,
        reason: &str,
        domain: &str,
    ) {
        assert_eq!(body["error"]["code"].as_u64(), Some(u64::from(http)), "{reason}");
        assert_eq!(body["error"]["status"].as_str(), Some(status_name), "{reason}");
        let detail = &body["error"]["details"][0];
        assert_eq!(detail["reason"].as_str(), Some(reason));
        assert_eq!(detail["domain"].as_str(), Some(domain));
    }
}

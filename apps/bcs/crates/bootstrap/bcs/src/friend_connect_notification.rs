//! Friend-connect notification adapter that forwards BCS friend requests to
//! the backend work-order API.

use bcs_network_tracing::RequestBuilderExt;
use async_trait::async_trait;
use bcs_service_api::port::{
    FriendConnectIdentity, FriendConnectNotificationCommand, FriendConnectNotificationKind,
    FriendConnectNotificationPort, FriendConnectParty,
};
use bcs_service_api::{ServiceError, ServiceResult};
use serde::Serialize;
use tracing::{debug, info, warn};

mod legacy_bot;

/// Backend internal (non-openapi) endpoint; authenticates BCS via the
/// forwarded gateway principal (`x-avernet-principal`) and derives the
/// acting user from it, so no `user_id` query param is sent.
const WORK_ORDER_PATH: &str = "/api/v1/work-orders/events";

#[derive(Debug, Clone)]
pub struct HttpFriendConnectNotificationPort {
    client: reqwest::Client,
    base_url: reqwest::Url,
    legacy_bot_principal: Option<legacy_bot::LegacyBotWorkOrderPrincipal>,
}

impl HttpFriendConnectNotificationPort {
    pub fn new(base_url: &str) -> Result<Self, ServiceError> {
        let base_url = base_url.trim();
        if base_url.is_empty() {
            return Err(ServiceError::InternalError(
                "friend work-order base url must not be blank".to_string(),
            ));
        }
        let base_url = reqwest::Url::parse(base_url).map_err(|error| {
            ServiceError::InternalError(format!(
                "invalid friend work-order base url '{base_url}': {error}"
            ))
        })?;
        if !matches!(base_url.scheme(), "http" | "https") {
            return Err(ServiceError::InternalError(format!(
                "friend work-order base url must use http or https: {base_url}"
            )));
        }
        Ok(Self {
            client: reqwest::Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .build()
                .map_err(|error| ServiceError::InternalError(format!("friend work-order HTTP client: {error}")))?,
            base_url,
            legacy_bot_principal: None,
        })
    }

    fn work_order_url(&self) -> Result<reqwest::Url, ServiceError> {
        self.base_url.join(WORK_ORDER_PATH).map_err(|error| {
            ServiceError::InternalError(format!(
                "failed to build friend work-order url from '{}': {error}",
                self.base_url
            ))
        })
    }

    fn request_parts(
        &self,
        command: &FriendConnectNotificationCommand,
    ) -> Result<(reqwest::Url, FriendWorkOrderEventRequest), ServiceError> {
        let url = self.work_order_url()?;
        let payload = FriendWorkOrderEventRequest::from_command(command);
        Ok((url, payload))
    }

    fn build_request_with_payload(
        &self,
        command: &FriendConnectNotificationCommand,
        url: reqwest::Url,
        payload: &FriendWorkOrderEventRequest,
    ) -> reqwest::RequestBuilder {
        let mut request = self.client.post(url);
        // The backend internal endpoint authenticates BCS via the forwarded
        // gateway principal (`x-avernet-principal`) and derives the acting
        // user from it. Propagate request-id/trace-id for diagnostics.
        // Openapi Authorization/Cookie identity is intentionally NOT sent.
        if let Some(auth) = command.request_auth.as_ref() {
            for (name, value) in &auth.forwarded_headers {
                let lower = name.to_ascii_lowercase();
                if lower == "x-avernet-principal" || lower == "x-request-id" || lower == "x-trace-id" {
                    if let (Ok(header_name), Ok(mut header_value)) = (
                        reqwest::header::HeaderName::try_from(name.as_str()),
                        reqwest::header::HeaderValue::from_str(value),
                    ) {
                        header_value.set_sensitive(lower == "x-avernet-principal");
                        request = request.header(header_name, header_value);
                    }
                }
            }
        }
        request.json(payload)
    }

    #[cfg(test)]
    fn build_request(
        &self,
        command: &FriendConnectNotificationCommand,
        payload: &FriendWorkOrderEventRequest,
    ) -> Result<reqwest::RequestBuilder, ServiceError> {
        let url = self.work_order_url()?;
        Ok(self.build_request_with_payload(command, url, payload))
    }
}

#[derive(Debug, Serialize)]
struct FriendWorkOrderEventRequest {
    event_category: String,
    biz_type: String,
    biz_id: String,
    event_type: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    applicant_user_id: Option<String>,
    /// Empty (all NOTICE kinds) serializes to an ABSENT field: the
    /// work-order intake forbids approver fields on NOTICE events.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    approver_user_ids: Vec<String>,
    #[serde(default)]
    recipient_user_ids: Vec<String>,
    title: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    content: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    apply_reason: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    biz_data: Option<serde_json::Value>,
}

#[derive(Debug, Serialize)]
struct FriendWorkOrderBizData {
    request_ids: Vec<String>,
    applicant_actor_id: String,
    target_bot_id: String,
    notification_kind: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    message: Option<String>,
    /// Human Owner of the applicant Bot (absent for a Human applicant).
    #[serde(skip_serializing_if = "Option::is_none")]
    applicant_owner_user_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    applicant_owner_name: Option<String>,
    /// Human Owner of the target Bot: the approval authority.
    #[serde(skip_serializing_if = "Option::is_none")]
    target_bot_owner_user_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    target_bot_owner_name: Option<String>,
}

fn is_human_actor(actor_id: &str) -> bool {
    actor_id.starts_with("human_")
}

fn applicant_user_id(actor_id: &str) -> Option<String> {
    actor_id
        .strip_prefix("human_")
        .filter(|user_id| !user_id.is_empty())
        .map(ToOwned::to_owned)
}

fn event_type_for(kind: FriendConnectNotificationKind, applicant_actor_id: &str) -> &'static str {
    match (kind, is_human_actor(applicant_actor_id)) {
        (FriendConnectNotificationKind::ApprovalRequested, true) => {
            "HUMAN2BOT_FRIEND_APPLIED"
        }
        (FriendConnectNotificationKind::ApprovalRequested, false) => {
            "BOT2BOT_FRIEND_APPLIED"
        }
        (FriendConnectNotificationKind::AutoApproved, true)
        | (FriendConnectNotificationKind::Reviewed, true) => "HUMAN2BOT_FRIEND_REVIEWED",
        (FriendConnectNotificationKind::AutoApproved, false)
        | (FriendConnectNotificationKind::Reviewed, false) => "BOT2BOT_FRIEND_REVIEWED",
        (FriendConnectNotificationKind::RemovedByOwner, true) => "HUMAN2BOT_FRIEND_REMOVED",
        (FriendConnectNotificationKind::RemovedByOwner, false) => "BOT2BOT_FRIEND_REMOVED",
    }
}

fn event_category_for(kind: FriendConnectNotificationKind) -> &'static str {
    match kind {
        FriendConnectNotificationKind::ApprovalRequested => "APPROVAL",
        FriendConnectNotificationKind::AutoApproved
        | FriendConnectNotificationKind::Reviewed
        | FriendConnectNotificationKind::RemovedByOwner => "NOTICE",
    }
}

fn notification_kind_label(kind: FriendConnectNotificationKind) -> &'static str {
    match kind {
        FriendConnectNotificationKind::ApprovalRequested => "approval_requested",
        FriendConnectNotificationKind::AutoApproved => "auto_approved",
        FriendConnectNotificationKind::Reviewed => "reviewed",
        FriendConnectNotificationKind::RemovedByOwner => "removed_by_owner",
    }
}

fn title_for(kind: FriendConnectNotificationKind, applicant_actor_id: &str) -> &'static str {
    match kind {
        FriendConnectNotificationKind::ApprovalRequested => "好友申请待审批",
        FriendConnectNotificationKind::AutoApproved => "好友申请已自动通过",
        FriendConnectNotificationKind::Reviewed => "好友申请已处理",
        // These strings equal the Backend work-order event catalog titles
        // exactly; the catalog is authoritative for registered event types
        // and this payload title is only a fallback.
        FriendConnectNotificationKind::RemovedByOwner => {
            if is_human_actor(applicant_actor_id) {
                "你已被移出 Bot 好友名单"
            } else {
                "你的 Bot 已被移出好友名单"
            }
        }
    }
}

fn content_for(command: &FriendConnectNotificationCommand) -> String {
    // Prefer the resolved display names (a human nick name / a bot name); fall
    // back to the raw actor ids when a name could not be resolved.
    let applicant = command
        .applicant_name
        .as_deref()
        .unwrap_or(&command.applicant_actor_id);
    let target = command
        .target_bot_name
        .as_deref()
        .unwrap_or(&command.target_bot_id);
    match command.kind {
        FriendConnectNotificationKind::ApprovalRequested => {
            approval_content(command, applicant, target)
        }
        FriendConnectNotificationKind::AutoApproved => format!(
            "{}与 Bot「{}」的好友申请已自动通过。",
            applicant, target
        ),
        FriendConnectNotificationKind::Reviewed => format!(
            "{}与 Bot「{}」的好友申请已处理。",
            applicant, target
        ),
        // `target` is the managed Bot whose Owner performed the removal;
        // `applicant` is the removed friend (human or friend Bot).
        FriendConnectNotificationKind::RemovedByOwner => {
            if is_human_actor(&command.applicant_actor_id) {
                format!(
                    "Bot「{}」的管理者已将你移出其好友名单，好友关系已解除。",
                    target
                )
            } else {
                format!(
                    "Bot「{}」的管理者已将你的 Bot「{}」移出其好友名单，好友关系已解除。",
                    target, applicant
                )
            }
        }
    }
}

/// Compose the approval card body. The first line stays the historical
/// sentence every existing consumer already knows; the remaining lines carry
/// the identity facts an approver needs before deciding:
///
/// * Human applicant: nick name + staff id, explicitly marked as the human.
/// * Bot applicant: Bot name + Bot id + its Owner, explicitly marked as a
///   Bot/assignment relay so it is never mistaken for the human themself.
/// * Target Bot: name + Bot id + Owner (the approval authority).
fn approval_content(
    command: &FriendConnectNotificationCommand,
    applicant: &str,
    target: &str,
) -> String {
    let mut lines = vec![format!(
        "{}申请添加你的 Bot「{}」为好友，请及时处理。",
        applicant, target
    )];
    if is_human_actor(&command.applicant_actor_id) {
        let staff_no = command
            .applicant_user_id
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(ToOwned::to_owned)
            .or_else(|| applicant_user_id(&command.applicant_actor_id));
        match staff_no {
            Some(staff_no) => lines.push(format!(
                "申请人：{}（账号 {}，用户本人）",
                applicant, staff_no
            )),
            None => lines.push(format!("申请人：{}（用户本人）", applicant)),
        }
    } else {
        lines.push(format!("申请人：{}（Bot 代发）", applicant));
        lines.push(format!("申请 Bot ID：{}", command.applicant_actor_id));
        if let Some(owner) = identity_party(command, |identity| {
            identity.applicant_owner.as_ref()
        }) {
            lines.push(format!("申请 Bot Owner：{}", party_label(owner)));
        }
    }
    lines.push(format!(
        "被申请 Bot：{}（ID：{}）",
        target, command.target_bot_id
    ));
    if let Some(owner) = identity_party(command, |identity| {
        identity.target_bot_owner.as_ref()
    }) {
        lines.push(format!("被申请 Bot Owner：{}", party_label(owner)));
    }
    lines.join("\n")
}

fn identity_party<'a>(
    command: &'a FriendConnectNotificationCommand,
    select: impl FnOnce(&'a FriendConnectIdentity) -> Option<&'a FriendConnectParty>,
) -> Option<&'a FriendConnectParty> {
    command.identity.as_ref().and_then(select)
}

fn party_label(party: &FriendConnectParty) -> String {
    match party
        .name
        .as_deref()
        .map(str::trim)
        .filter(|name| !name.is_empty())
    {
        Some(name) => format!("{}（{}）", name, party.user_id),
        None => party.user_id.clone(),
    }
}

fn friend_work_order_payload_for_log(payload: &FriendWorkOrderEventRequest) -> String {
    serde_json::to_string(payload).unwrap_or_else(|error| {
        format!("<failed to serialize friend work-order request payload: {error}>")
    })
}

fn friend_work_order_non_success_error(
    status: reqwest::StatusCode,
    body: &str,
    url: &reqwest::Url,
    payload: &FriendWorkOrderEventRequest,
    command: &FriendConnectNotificationCommand,
) -> ServiceError {
    warn!(
        kind = %notification_kind_label(command.kind),
        request_ids = ?command.request_ids,
        target_bot_id = %command.target_bot_id,
        status = %status,
        url = %url,
        response_body = %body,
        request_payload = %friend_work_order_payload_for_log(payload),
        "friend-connect notification failed"
    );
    ServiceError::InternalError(format!(
        "friend work-order create request returned {status}: {body}"
    ))
}

impl FriendWorkOrderEventRequest {
    fn from_command(command: &FriendConnectNotificationCommand) -> Self {
        let event_type = event_type_for(command.kind, &command.applicant_actor_id);
        let biz_data = FriendWorkOrderBizData {
            request_ids: command.request_ids.clone(),
            applicant_actor_id: command.applicant_actor_id.clone(),
            target_bot_id: command.target_bot_id.clone(),
            notification_kind: notification_kind_label(command.kind).to_string(),
            message: command.message.clone(),
            applicant_owner_user_id: command
                .identity
                .as_ref()
                .and_then(|identity| identity.applicant_owner.as_ref())
                .map(|owner| owner.user_id.clone()),
            applicant_owner_name: command
                .identity
                .as_ref()
                .and_then(|identity| identity.applicant_owner.as_ref())
                .and_then(|owner| owner.name.clone()),
            target_bot_owner_user_id: command
                .identity
                .as_ref()
                .and_then(|identity| identity.target_bot_owner.as_ref())
                .map(|owner| owner.user_id.clone()),
            target_bot_owner_name: command
                .identity
                .as_ref()
                .and_then(|identity| identity.target_bot_owner.as_ref())
                .and_then(|owner| owner.name.clone()),
        };
        let biz_data = serde_json::to_value(biz_data).expect("friend work-order biz_data json");
        let (applicant_user_id, approver_user_ids, recipient_user_ids) = match command.kind {
            FriendConnectNotificationKind::ApprovalRequested => (
                // Human applicants: the acting Human IS a legitimate
                // applicant id (command value first, then the `human_`
                // strip mapping).
                //
                // For a Bot the work-order intake derives the user from the
                // Human principal, including the Legacy Bot notification-only
                // Owner identity. The Bot actor remains in biz_data.
                if is_human_actor(&command.applicant_actor_id) {
                    command
                        .applicant_user_id
                        .clone()
                        .or_else(|| applicant_user_id(&command.applicant_actor_id))
                } else {
                    None
                },
                command.recipient_user_ids.clone(),
                Vec::new(),
            ),
            FriendConnectNotificationKind::AutoApproved
            | FriendConnectNotificationKind::Reviewed
            | FriendConnectNotificationKind::RemovedByOwner => (
                None,
                Vec::new(),
                command.recipient_user_ids.clone(),
            ),
        };
        Self {
            event_category: event_category_for(command.kind).to_string(),
            event_type: event_type.to_string(),
            biz_type: "BOT_FRIEND".to_string(),
            biz_id: command
                .request_ids
                .first()
                .map(|id| id.to_string())
                .unwrap_or_default(),
            applicant_user_id,
            approver_user_ids,
            recipient_user_ids,
            title: title_for(command.kind, &command.applicant_actor_id).to_string(),
            content: Some(serde_json::json!({ "text": content_for(command) })),
            apply_reason: command.message.clone(),
            biz_data: Some(biz_data),
        }
    }
}

#[async_trait]
impl FriendConnectNotificationPort for HttpFriendConnectNotificationPort {
    async fn notify_legacy_bot_request(&self, command: FriendConnectNotificationCommand) -> ServiceResult<()> {
        self.deliver_legacy_bot_request(command).await
    }

    async fn notify(&self, command: FriendConnectNotificationCommand) -> ServiceResult<()> {
        bcs_observability::observe_result("callback.friend_work_order", async {
        if command.recipient_user_ids.is_empty() {
            debug!(
                kind = %notification_kind_label(command.kind),
                request_ids = ?command.request_ids,
                target_bot_id = %command.target_bot_id,
                "friend-connect notification skipped: no recipients"
            );
            return Ok(());
        }
        info!(
            kind = %notification_kind_label(command.kind),
            request_ids = ?command.request_ids,
            target_bot_id = %command.target_bot_id,
            recipient_count = command.recipient_user_ids.len(),
            "sending friend-connect notification"
        );
        let (url, payload) = self.request_parts(&command)?;
        let request_payload = friend_work_order_payload_for_log(&payload);
        let response = self
            .build_request_with_payload(&command, url.clone(), &payload)
            .send_traced()
            .await
            .map_err(|error| {
                warn!(
                    kind = %notification_kind_label(command.kind),
                    request_ids = ?command.request_ids,
                    target_bot_id = %command.target_bot_id,
                    url = %url,
                    request_payload = %request_payload,
                    error = %error,
                    "friend-connect notification request failed"
                );
                ServiceError::InternalError(format!(
                    "friend work-order create request failed: {error}"
                ))
            })?;
        if response.status().is_success() {
            info!(
                kind = %notification_kind_label(command.kind),
                request_ids = ?command.request_ids,
                target_bot_id = %command.target_bot_id,
                status = %response.status(),
                "friend-connect notification sent successfully"
            );
            return Ok(());
        }
        let status = response.status();
        let body = response.text().await.unwrap_or_default();
        Err(friend_work_order_non_success_error(
            status,
            &body,
            &url,
            &payload,
            &command,
        ))
            }).await
    }
}

#[cfg(test)]
mod tests {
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
                applicant_user_id: None,
                identity: None,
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
            applicant_user_id: None,
            identity: None,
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
                applicant_user_id: None,
                identity: None,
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
                "text": "human_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。\n申请人：human_1001（账号 1001，用户本人）\n被申请 Bot：bot_2001（ID：bot_2001）"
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
            applicant_user_id: None,
            identity: None,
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
                "text": "human_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。\n申请人：human_1001（账号 1001，用户本人）\n被申请 Bot：bot_2001（ID：bot_2001）"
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
            applicant_user_id: None,
            identity: None,
        });

        let serialized = serde_json::to_value(&payload).expect("serialize payload");
        assert!(serialized["content"].is_object(), "content must be a JSON object for backend schema");
        assert_eq!(
            serialized["content"],
            serde_json::json!({
                "text": "human_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。\n申请人：human_1001（账号 1001，用户本人）\n被申请 Bot：bot_2001（ID：bot_2001）"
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
                "text": "bot_1001申请添加你的 Bot「bot_2001」为好友，请及时处理。\n申请人：bot_1001（Bot 代发）\n申请 Bot ID：bot_1001\n被申请 Bot：bot_2001（ID：bot_2001）"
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
            applicant_user_id: Some("152819".to_string()),
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: None,
            identity: None,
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
            applicant_user_id: Some("447147".to_string()),
            identity: None,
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
            applicant_user_id: None,
            identity: None,
        });
        assert_eq!(payload.title, "好友申请待审批");
        assert_eq!(
            payload.content,
            Some(serde_json::json!({
                "text": "李四申请添加你的 Bot「本地代码专家」为好友，请及时处理。\n申请人：李四（账号 447147，用户本人）\n被申请 Bot：本地代码专家（ID：20260828_eeua0r54:330429）"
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
            applicant_user_id: None,
            identity: None,
        });
        assert_eq!(
            payload.content,
            Some(serde_json::json!({
                "text": "李四申请添加你的 Bot「bot_2001」为好友，请及时处理。\n申请人：李四（账号 447147，用户本人）\n被申请 Bot：bot_2001（ID：bot_2001）"
            }))
        );
    }

    #[test]
    fn approval_requested_content_shows_applicant_and_target_owner_identity() {
        let payload = FriendWorkOrderEventRequest::from_command(&FriendConnectNotificationCommand {
            kind: FriendConnectNotificationKind::ApprovalRequested,
            env: "dev".to_string(),
            request_ids: vec!["1".to_string()],
            applicant_actor_id: "bot_1001".to_string(),
            target_bot_id: "bot_2001".to_string(),
            recipient_user_ids: vec!["199671".to_string()],
            message: None,
            request_auth: None,
            applicant_name: Some("我的星耀计划2作业".to_string()),
            target_bot_name: Some("赛博念念".to_string()),
            applicant_user_id: None,
            identity: Some(FriendConnectIdentity {
                applicant_owner: Some(FriendConnectParty {
                    user_id: "199671".to_string(),
                    name: Some("念念".to_string()),
                }),
                target_bot_owner: Some(FriendConnectParty {
                    user_id: "199671".to_string(),
                    name: Some("念念".to_string()),
                }),
            }),
        });

        assert_eq!(payload.title, "好友申请待审批");
        assert_eq!(
            payload.content,
            Some(serde_json::json!({
                "text": "我的星耀计划2作业申请添加你的 Bot「赛博念念」为好友，请及时处理。\n申请人：我的星耀计划2作业（Bot 代发）\n申请 Bot ID：bot_1001\n申请 Bot Owner：念念（199671）\n被申请 Bot：赛博念念（ID：bot_2001）\n被申请 Bot Owner：念念（199671）"
            }))
        );
        let biz_data = payload.biz_data.expect("biz data");
        assert_eq!(biz_data["applicant_owner_user_id"], "199671");
        assert_eq!(biz_data["applicant_owner_name"], "念念");
        assert_eq!(biz_data["target_bot_owner_user_id"], "199671");
        assert_eq!(biz_data["target_bot_owner_name"], "念念");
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
            applicant_user_id: None,
            identity: None,
        });
        assert_eq!(payload.title, "好友申请已自动通过");
        assert_eq!(
            payload.content,
            Some(serde_json::json!({
                "text": "李四与 Bot「本地代码专家」的好友申请已自动通过。"
            }))
        );
    }
}

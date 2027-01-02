//! Friend-connect notification adapter that forwards BCS friend requests to
//! the backend work-order API.

use bcs_network_tracing::RequestBuilderExt;
use async_trait::async_trait;
use bcs_service_api::port::{
    FriendConnectNotificationCommand, FriendConnectNotificationKind,
    FriendConnectNotificationPort,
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

fn content_for(command: &FriendConnectNotificationCommand) -> serde_json::Value {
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
    let text = match command.kind {
        FriendConnectNotificationKind::ApprovalRequested => format!(
            "{}申请添加你的 Bot「{}」为好友，请及时处理。",
            applicant, target
        ),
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
    };
    let mut content = serde_json::json!({ "text": text });
    // Approval cards must let the reviewer identify both sides before they
    // decide: who is asking (including the Bot-versus-human actor identity)
    // and which Bot is being added (name, id and Owner). Keep these as
    // structured fields beside `text` so clients do not have to parse prose.
    if command.kind == FriendConnectNotificationKind::ApprovalRequested {
        if let Some(object) = content.as_object_mut() {
            object.insert(
                "applicant_actor_id".to_string(),
                serde_json::Value::String(command.applicant_actor_id.clone()),
            );
            if let Some(name) = command
                .applicant_name
                .as_deref()
                .filter(|name| !name.is_empty())
            {
                object.insert(
                    "applicant_name".to_string(),
                    serde_json::Value::String(name.to_string()),
                );
            }
            let human_applicant_user_id = if is_human_actor(&command.applicant_actor_id) {
                command
                    .applicant_user_id
                    .clone()
                    .or_else(|| applicant_user_id(&command.applicant_actor_id))
            } else {
                None
            };
            if let Some(user_id) = human_applicant_user_id.filter(|user_id| !user_id.is_empty()) {
                object.insert(
                    "applicant_user_id".to_string(),
                    serde_json::Value::String(user_id),
                );
            }
            object.insert(
                "target_bot_id".to_string(),
                serde_json::Value::String(command.target_bot_id.clone()),
            );
            if let Some(name) = command
                .target_bot_name
                .as_deref()
                .filter(|name| !name.is_empty())
            {
                object.insert(
                    "target_bot_name".to_string(),
                    serde_json::Value::String(name.to_string()),
                );
            }
            if let Some(owner_user_id) = command.recipient_user_ids.first() {
                object.insert(
                    "target_owner_user_id".to_string(),
                    serde_json::Value::String(owner_user_id.clone()),
                );
            }
            if let Some(name) = command
                .target_owner_name
                .as_deref()
                .filter(|name| !name.is_empty())
            {
                object.insert(
                    "target_owner_name".to_string(),
                    serde_json::Value::String(name.to_string()),
                );
            }
        }
    }
    content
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
            content: Some(content_for(command)),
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
mod tests;

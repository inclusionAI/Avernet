use axum::{
    Json, body::{Body, Bytes},
    extract::{Path, Query, State},
    http::{HeaderMap, Method, Response, Uri},
};
use bcs_channel_api::{
    ChannelHttpMethod, ChannelHttpRequest,
};
use bcs_domain::{
    BindingTarget, ChannelBinding, ChannelConfig, ChannelType, ConversationSessionMap,
    GroupChatScope, SessionScope, Visibility,
};
use bcs_service_api::{ChannelUseCaseError, CreateBindingCommand, ServiceError};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::HttpAdapterError;
use crate::state::HttpAppState;

#[derive(Debug, Deserialize)]
pub struct CreateBindingRequest {
    pub channel_type: ChannelType,
    pub account_ref: String,
    pub target: BindingTarget,
    #[serde(default)]
    pub group_chat_scope: Option<GroupChatScope>,
    pub outbound_visibility: Visibility,
    #[serde(default)]
    pub env: Option<String>,
    pub config: ChannelConfig,
}

#[derive(Debug, Serialize)]
pub struct BindingResponse {
    pub id: String,
    pub channel_type: ChannelType,
    pub account_ref: String,
    pub target: BindingTarget,
    pub group_chat_scope: Option<GroupChatScope>,
    pub outbound_visibility: Visibility,
    pub env: String,
    pub status: bcs_domain::BindingStatus,
    pub created_by: Option<String>,
    pub config: ChannelConfig,
}

impl From<ChannelBinding> for BindingResponse {
    fn from(binding: ChannelBinding) -> Self {
        Self {
            id: binding.id,
            channel_type: binding.channel_type,
            account_ref: binding.account_ref,
            target: binding.target,
            group_chat_scope: binding.group_chat_scope,
            outbound_visibility: binding.outbound_visibility,
            env: binding.env,
            status: binding.status,
            created_by: binding.created_by,
            config: binding.config,
        }
    }
}

#[derive(Debug, Serialize)]
pub struct BindingListResponse {
    pub items: Vec<BindingResponse>,
}

#[derive(Debug, Serialize)]
pub struct ConversationResponse {
    pub binding_id: String,
    pub conversation_id: String,
    pub conversation_type: String,
    pub session_scope: SessionScope,
    pub bcs_session_id: String,
    pub last_active_at: u64,
}

impl From<ConversationSessionMap> for ConversationResponse {
    fn from(mapping: ConversationSessionMap) -> Self {
        Self {
            binding_id: mapping.binding_id,
            conversation_id: mapping.im_conversation_id,
            conversation_type: mapping.im_conversation_type,
            session_scope: mapping.session_scope,
            bcs_session_id: mapping.bcs_session_id,
            last_active_at: mapping.last_active_at,
        }
    }
}

#[derive(Debug, Serialize)]
pub struct ConversationListResponse {
    pub items: Vec<ConversationResponse>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BindingTargetType {
    Bot,
    Group,
}

#[derive(Debug, Deserialize)]
pub struct ListBindingsByTargetQuery {
    pub target_type: BindingTargetType,
    pub target_id: String,
    pub channel_type: Option<ChannelType>,
}

#[derive(Debug, Deserialize)]
pub struct ListConversationsBySessionQuery {
    pub bcs_session_id: String,
    pub channel_type: Option<ChannelType>,
}

pub async fn provider_http_ingress(
    State(state): State<HttpAppState>,
    method: Method,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Response<Body>, HttpAdapterError> {
    let Some(ingress) = state.channel_http_ingress.as_ref() else {
        return Err(HttpAdapterError::NotFound(
            "channel HTTP ingress is disabled".to_string(),
        ));
    };
    let Some(method) = channel_http_method(&method) else {
        return Err(HttpAdapterError::BadRequest(
            "unsupported channel HTTP method".to_string(),
        ));
    };
    let request = ChannelHttpRequest {
        method,
        path: uri.path().to_string(),
        query: uri.query().map(str::to_string),
        headers: headers
            .iter()
            .filter_map(|(name, value)| {
                value
                    .to_str()
                    .ok()
                    .map(|value| (name.as_str().to_string(), value.to_string()))
            })
            .collect(),
        body,
    };
    let Some(response) = ingress.handle_http(request).await else {
        return Err(HttpAdapterError::NotFound(
            "channel HTTP ingress route is not registered".to_string(),
        ));
    };
    channel_http_response(response)
}

pub async fn create_binding(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
    Json(req): Json<CreateBindingRequest>,
) -> Result<Json<BindingResponse>, HttpAdapterError> {
    let created_by = require_staff_no(&state, &headers, &uri).await?;
    let binding = state
        .services
        .channel
        .create_binding(CreateBindingCommand {
            channel_type: req.channel_type,
            account_ref: req.account_ref,
            target: req.target,
            group_chat_scope: req.group_chat_scope,
            outbound_visibility: req.outbound_visibility,
            env: req.env.unwrap_or_default(),
            created_by: Some(created_by.clone()),
            config: req.config,
        })
        .await;
    match binding {
        Ok(binding) => Ok(Json(binding.into())),
        Err(ChannelUseCaseError::BindingConflict { message, target }) => {
            Err(binding_conflict(&state, created_by, message, target).await)
        }
        Err(error) => Err(channel_error(error)),
    }
}

async fn binding_conflict(
    state: &HttpAppState,
    staff_no: String,
    message: String,
    target: BindingTarget,
) -> HttpAdapterError {
    // A denied, stale or slow detail lookup must neither expose the target
    // nor turn the original conflict into a different failure.
    let lookup = visible_binding_target(state, staff_no, target);
    match tokio::time::timeout(std::time::Duration::from_secs(2), lookup).await {
        Ok(Some(target)) => HttpAdapterError::ConflictStructured {
            params: serde_json::json!({ "reason": message, "conflicting_target": target }),
            message,
        },
        _ => HttpAdapterError::Conflict(message),
    }
}

async fn visible_binding_target(
    state: &HttpAppState,
    staff_no: String,
    target: BindingTarget,
) -> Option<Value> {
    use super::group_messages::{GroupChatCaller, HttpGroupCaller, application_caller};
    use bcs_service_api::application::v1::{GetGroup, GroupDetail};

    let actor_id = format!("human_{staff_no}");
    let (kind, id, name) = match target {
        BindingTarget::Bot { bot_id } => {
            let bot = state.services.bot_query.get_bot(bcs_service_api::BotDetailCommand {
                caller_actor_id: Some(actor_id),
                bot_id: bot_id.clone(),
            }).await.ok()?;
            if bot.bot_uuid != bot_id || bot.actor_kind != bcs_domain::ActorKind::Bot {
                return None;
            }
            ("bot", bot_id, bot.capabilities.name)
        }
        BindingTarget::Group { group_id } => {
            let caller = application_caller(&GroupChatCaller::Human(HttpGroupCaller {
                actor_id, staff_no, nick_name: None,
            }));
            let group = state.group_application.as_ref()?.get(GetGroup {
                caller, group_id: group_id.clone(),
            }).await.ok()?;
            let GroupDetail::Collaboration(group) = group else { return None };
            if group.group_id != group_id {
                return None;
            }
            ("group", group_id, group.name)
        }
    };
    Some(serde_json::json!({ "type": kind, "id": id, "name": name }))
}

pub async fn list_bindings(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<BindingListResponse>, HttpAdapterError> {
    let _staff_no = require_staff_no(&state, &headers, &uri).await?;
    let items = state
        .services
        .channel
        .list_bindings()
        .await
        .map_err(channel_error)?;
    let items = items.into_iter().map(BindingResponse::from).collect();
    Ok(Json(BindingListResponse { items }))
}

pub async fn list_bindings_by_target(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
    Query(query): Query<ListBindingsByTargetQuery>,
) -> Result<Json<BindingListResponse>, HttpAdapterError> {
    let _staff_no = require_staff_no(&state, &headers, &uri).await?;
    let (target, channel_type) = normalize_target_query(query)?;
    let items = state
        .services
        .channel
        .list_bindings_by_target(target, channel_type)
        .await
        .map_err(channel_error)?;
    let items = items.into_iter().map(BindingResponse::from).collect();
    Ok(Json(BindingListResponse { items }))
}

pub async fn list_conversations_by_session(
    State(state): State<HttpAppState>,
    headers: HeaderMap,
    uri: Uri,
    Query(query): Query<ListConversationsBySessionQuery>,
) -> Result<Json<ConversationListResponse>, HttpAdapterError> {
    let (bcs_session_id, channel_type) = normalize_session_query(query)?;
    authorize_conversation_lookup(&state, &headers, &uri, &bcs_session_id).await?;
    let items = state
        .services
        .channel
        .list_conversations_by_session(&bcs_session_id, channel_type)
        .await
        .map_err(channel_error)?;
    let items = items.into_iter().map(ConversationResponse::from).collect();
    Ok(Json(ConversationListResponse { items }))
}

async fn authorize_conversation_lookup(
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
    bcs_session_id: &str,
) -> Result<(), HttpAdapterError> {
    enum Caller {
        Bot(String),
        Human { actor_id: String, staff_no: String },
    }

    let caller = if let Some(bot_uuid) = state.bot_uuid_from_headers(headers).await? {
        Caller::Bot(bot_uuid)
    } else {
        let staff_no = state
            .user_identity
            .extract(headers, uri)
            .await
            .and_then(|identity| identity.staff_no)
            .map(|staff_no| staff_no.trim().to_string())
            .filter(|staff_no| !staff_no.is_empty())
            .ok_or_else(|| {
                HttpAdapterError::Unauthorized(
                    "valid bot token or human identity is required".to_string(),
                )
            })?;
        Caller::Human {
            actor_id: format!("human_{staff_no}"),
            staff_no,
        }
    };

    let session = state
        .services
        .session_management
        .get(bcs_session_id)
        .await
        .map_err(|error| HttpAdapterError::Service(ServiceError::InternalError(error.to_string())))?
        .ok_or_else(|| {
            HttpAdapterError::Forbidden("caller cannot access this session".to_string())
        })?;

    // Session conversation mappings are non-public. Authorize against the
    // session's current participants so callers cannot enumerate mappings for
    // unrelated sessions by guessing their ids.
    let authorized = match caller {
        Caller::Bot(bot_uuid) => session
            .participants
            .iter()
            .any(|participant| participant.bot_uuid == bot_uuid),
        Caller::Human { actor_id, staff_no } => {
            crate::routes::sessions::human_has_session_access(
                state,
                &session,
                &actor_id,
                &staff_no,
            )
            .await?
        }
    };
    if !authorized {
        return Err(HttpAdapterError::Forbidden(
            "caller cannot access this session".to_string(),
        ));
    }
    Ok(())
}

pub async fn set_binding_status(
    State(state): State<HttpAppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    Json(req): Json<UpdateBindingRequest>,
) -> Result<Json<Value>, HttpAdapterError> {
    let _staff_no = require_staff_no(&state, &headers, &uri).await?;
    let has_active = req.active.is_some();
    let has_config = req.config.is_some();
    if !has_active && !has_config {
        return Err(HttpAdapterError::BadRequest(
            "active or config is required".to_string(),
        ));
    }
    if has_active && has_config {
        return Err(HttpAdapterError::BadRequest(
            "update active and config separately".to_string(),
        ));
    }
    if let Some(active) = req.active {
        state
            .services
            .channel
            .set_binding_status(&id, active)
            .await
            .map_err(channel_error)?;
    }
    if let Some(config) = req.config {
        state
            .services
            .channel
            .update_binding_config(&id, config)
            .await
            .map_err(channel_error)?;
    }
    Ok(Json(serde_json::json!({ "ok": true })))
}

#[derive(Debug, Deserialize)]
pub struct UpdateBindingRequest {
    pub active: Option<bool>,
    pub config: Option<Value>,
}

pub async fn delete_binding(
    State(state): State<HttpAppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, HttpAdapterError> {
    let _staff_no = require_staff_no(&state, &headers, &uri).await?;
    state
        .services
        .channel
        .delete_binding(&id)
        .await
        .map_err(channel_error)?;
    Ok(Json(serde_json::json!({ "ok": true })))
}

fn channel_http_method(method: &Method) -> Option<ChannelHttpMethod> {
    match *method {
        Method::GET => Some(ChannelHttpMethod::Get),
        Method::POST => Some(ChannelHttpMethod::Post),
        Method::PUT => Some(ChannelHttpMethod::Put),
        Method::PATCH => Some(ChannelHttpMethod::Patch),
        Method::DELETE => Some(ChannelHttpMethod::Delete),
        _ => None,
    }
}

fn channel_http_response(
    response: bcs_channel_api::ChannelHttpResponse,
) -> Result<Response<Body>, HttpAdapterError> {
    let mut builder = Response::builder().status(response.status);
    for (name, value) in response.headers {
        builder = builder.header(name, value);
    }
    builder
        .body(Body::from(response.body))
        .map_err(|error| HttpAdapterError::Service(ServiceError::InternalError(error.to_string())))
}

async fn require_staff_no(
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
) -> Result<String, HttpAdapterError> {
    state
        .user_identity
        .extract(headers, uri)
        .await
        .and_then(|identity| identity.staff_no)
        .map(|staff_no| staff_no.trim().to_string())
        .filter(|staff_no| !staff_no.is_empty())
        .ok_or_else(|| {
            HttpAdapterError::Unauthorized("valid human identity is required".to_string())
        })
}

fn channel_error(error: ChannelUseCaseError) -> HttpAdapterError {
    match error {
        ChannelUseCaseError::NotFound(id) => HttpAdapterError::NotFound(id),
        ChannelUseCaseError::Conflict(message)
        | ChannelUseCaseError::BindingConflict { message, .. } => HttpAdapterError::Conflict(message),
        ChannelUseCaseError::InvalidParams(message) => HttpAdapterError::BadRequest(message),
        ChannelUseCaseError::Internal(error) => match error {
            ServiceError::Conflict(message) => HttpAdapterError::Conflict(message),
            other => HttpAdapterError::Service(other),
        },
    }
}

#[cfg(test)]
mod conflict_mapping_tests {
    use super::channel_error;
    use crate::error::HttpAdapterError;
    use bcs_service_api::ChannelUseCaseError;

    #[test]
    fn channel_error_maps_top_level_conflict_to_http_conflict() {
        let mapped = channel_error(ChannelUseCaseError::Conflict("dup".to_string()));
        assert!(matches!(
            mapped,
            HttpAdapterError::Conflict(ref msg) if msg.as_str() == "dup"
        ));
    }
}

fn normalize_target_query(
    query: ListBindingsByTargetQuery,
) -> Result<(BindingTarget, Option<ChannelType>), HttpAdapterError> {
    let target_id = query.target_id.trim();
    if target_id.is_empty() {
        return Err(HttpAdapterError::BadRequest(
            "target_id is required".to_string(),
        ));
    }
    let channel_type = query
        .channel_type
        .map(|channel_type| channel_type.trim().to_string())
        .filter(|channel_type| !channel_type.is_empty());
    let target = match query.target_type {
        BindingTargetType::Bot => BindingTarget::Bot {
            bot_id: target_id.to_string(),
        },
        BindingTargetType::Group => BindingTarget::Group {
            group_id: target_id.to_string(),
        },
    };
    Ok((target, channel_type))
}

fn normalize_session_query(
    query: ListConversationsBySessionQuery,
) -> Result<(String, Option<ChannelType>), HttpAdapterError> {
    let bcs_session_id = query.bcs_session_id.trim();
    if bcs_session_id.is_empty() {
        return Err(HttpAdapterError::BadRequest(
            "bcs_session_id is required".to_string(),
        ));
    }
    let channel_type = query
        .channel_type
        .map(|channel_type| channel_type.trim().to_string())
        .filter(|channel_type| !channel_type.is_empty());
    Ok((bcs_session_id.to_string(), channel_type))
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_domain::{BindingStatus, GroupChatScope};

    #[test]
    fn binding_response_uses_service_redacted_config() {
        let response = BindingResponse::from(ChannelBinding {
            id: "binding_1".to_string(),
            channel_type: "dingtalk".to_string(),
            account_ref: "robot_1".to_string(),
            target: BindingTarget::Bot {
                bot_id: "bot_1:user_1".to_string(),
            },
            group_chat_scope: Some(GroupChatScope::ConversationShared),
            outbound_visibility: Visibility::FullTranscript,
            env: "prod".to_string(),
            status: BindingStatus::Active,
            created_by: Some("creator".to_string()),
            config: serde_json::json!({
                "robot_code": "robot_1",
                "client_id": "robot_1",
                "client_secret": "<redacted>",
                "send_mode": {
                    "mode": "streaming_card",
                    "card_template_id": "card_tpl_123"
                }
            }),
        });

        let json = serde_json::to_value(response).expect("serialize response");

        assert_eq!(json["channel_type"], "dingtalk");
        assert!(json.get("created_at").is_none());
        assert_eq!(json["config"]["send_mode"]["mode"], "streaming_card");
        assert_eq!(
            json["config"]["send_mode"]["card_template_id"],
            "card_tpl_123"
        );
        assert_eq!(json["config"]["client_secret"], "<redacted>");
    }

    #[test]
    fn create_binding_request_accepts_missing_env() {
        let request: CreateBindingRequest = serde_json::from_value(serde_json::json!({
            "channel_type": "dingtalk",
            "account_ref": "robot_1",
            "target": { "bot": { "bot_id": "bot_1" } },
            "outbound_visibility": "full_transcript",
            "config": {}
        }))
        .expect("create binding request should not require client env");

        assert!(request.env.is_none());
    }

    #[test]
    fn conversation_response_exposes_lookup_fields_without_im_user_id() {
        let response = ConversationResponse::from(ConversationSessionMap {
            binding_id: "binding_1".to_string(),
            im_conversation_id: "conversation_1".to_string(),
            im_conversation_type: "2".to_string(),
            session_scope: SessionScope::PerSender,
            im_user_id: Some("staff_1".to_string()),
            bcs_session_id: "group_1:session_1".to_string(),
            last_active_at: 42,
        });

        let json = serde_json::to_value(response).expect("serialize response");
        assert_eq!(json["conversation_id"], "conversation_1");
        assert_eq!(json["bcs_session_id"], "group_1:session_1");
        assert!(json.get("im_user_id").is_none());
    }

    #[test]
    fn target_query_builds_trimmed_bot_target_and_channel_filter() {
        let (target, channel_type) = normalize_target_query(ListBindingsByTargetQuery {
            target_type: BindingTargetType::Bot,
            target_id: " bot_1:user_1 ".to_string(),
            channel_type: Some(" dingtalk ".to_string()),
        })
        .expect("valid target query");

        assert_eq!(
            target,
            BindingTarget::Bot {
                bot_id: "bot_1:user_1".to_string()
            }
        );
        assert_eq!(channel_type.as_deref(), Some("dingtalk"));
    }

    #[test]
    fn target_query_rejects_blank_target_id() {
        let error = normalize_target_query(ListBindingsByTargetQuery {
            target_type: BindingTargetType::Group,
            target_id: "   ".to_string(),
            channel_type: None,
        })
        .expect_err("blank target id must fail");

        assert!(matches!(
            error,
            HttpAdapterError::BadRequest(message) if message == "target_id is required"
        ));
    }

    #[test]
    fn session_query_trims_session_and_channel_type() {
        let (session_id, channel_type) =
            normalize_session_query(ListConversationsBySessionQuery {
                bcs_session_id: " group_1:session_1 ".to_string(),
                channel_type: Some(" dingtalk ".to_string()),
            })
            .expect("valid session query");

        assert_eq!(session_id, "group_1:session_1");
        assert_eq!(channel_type.as_deref(), Some("dingtalk"));
    }

    #[test]
    fn session_query_rejects_blank_session_id() {
        let error = normalize_session_query(ListConversationsBySessionQuery {
            bcs_session_id: "   ".to_string(),
            channel_type: None,
        })
        .expect_err("blank session id must fail");

        assert!(matches!(
            error,
            HttpAdapterError::BadRequest(message) if message == "bcs_session_id is required"
        ));
    }
}

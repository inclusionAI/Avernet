//! The six standard group A2A operations on the final HTTP binding
//! (spec §5): `POST /message:send`, `POST /message:stream`,
//! `GET /tasks`, `GET /tasks/{id}`, `POST /tasks/{id}:cancel` and
//! `POST /tasks/{id}:subscribe` — POST only, GET is never a subscribe
//! alias. These routes stay out of the management envelope: no Bearer, no
//! principal verification, no tenant defaulting and no Bot lookups; the
//! only source context is the self-declared caller extension parameter.
//! Unpublished groups answer 404 before any executor involvement, and a
//! published group without an execution seam answers the typed 503 — for
//! both `includeProgress` values, without opening an SSE stream, a Task
//! or a Session.

use std::sync::Arc;

use axum::{
    Router,
    body::Bytes,
    extract::{DefaultBodyLimit, Path, RawQuery, State},
    http::{HeaderMap, StatusCode, Uri, header},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use futures::StreamExt;

use bcs_service_api::application::group_a2a::{
    DeclaredCaller, GroupCallService, GroupListOperation, GroupOperation, GroupReply, GroupSendOperation,
    GroupTaskOperation,
};
use bcs_group_a2a_card::GROUP_CALLER_EXTENSION_URI;

use super::accept::{A2A_JSON, Accept, SSE};
use super::errors::{GroupA2aError, call_error_response};
use super::params::{
    Negotiation, caller_from_header, caller_from_request_metadata, include_progress,
    negotiate, parse_unique_json, require_request_media, require_version_1, reserved_progress_in_body,
    reserved_progress_in_query, wrong_metadata_carrier,
};

/// The request-body ceiling agreed with the outer Gateway (spec §5: the
/// messageId of an oversized request is never consumed).
const MAX_REQUEST_BYTES: usize = 2 * 1024 * 1024;

/// The six operation routes under `G`. They mount under the SAME presence
/// gate as the Card read and carry none of the management envelope.
pub(crate) fn router() -> Router<crate::v1::common::ApiState> {
    Router::new()
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/message:send",
            post(send_message),
        )
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/message:stream",
            post(stream_message),
        )
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/tasks",
            get(list_tasks),
        )
        // One addressable segment per matchit route: the task-addressed
        // operations bind their action with a literal `:suffix` INSIDE
        // the segment, so a single `{task_ref}` capture serves
        // `GET /tasks/{id}`, `POST /tasks/{id}:cancel` and
        // `POST /tasks/{id}:subscribe` — POST only for the last two, so
        // GET never becomes a subscribe alias.
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/tasks/{task_ref}",
            get(get_task).post(task_addressed_request),
        )
        // The group Card declares no extended Card: the well-known
        // extended address answers the typed capability condition, never
        // a faked extended projection and never a bare unrouted 404.
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/extendedAgentCard",
            get(extended_card_unsupported),
        )
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/tasks/{task_id}/pushNotificationConfigs",
            get(push_unsupported).post(push_unsupported),
        )
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/tasks/{task_id}/pushNotificationConfigs/{config_id}",
            get(push_unsupported).delete(push_unsupported),
        )
        // Rejected request bodies never reach a parser, so they cannot
        // consume a messageId.
        .layer(DefaultBodyLimit::max(MAX_REQUEST_BYTES))
}

/// Wire-shared pre-use-case gates: request media (bodied operations),
/// response media (Accept), wire version and extension negotiation. The
/// use case itself stays behind all of them; a missing `group_call`
/// composition answers the typed unconfigured refusal, never a fake 200.
struct Admitted {
    service: Arc<dyn GroupCallService>,
    negotiation: Negotiation,
}

async fn admit(
    state: &crate::v1::common::ApiState,
    headers: &HeaderMap,
    has_body: bool,
    allows_sse: bool,
) -> Result<Admitted, Response> {
    if has_body
        && let Err(error) = require_request_media(headers)
    {
        return Err(error.into_response());
    }
    if !Accept::from_headers(headers).admits_operation(allows_sse) {
        return Err(GroupA2aError::UnacceptableMedia.into_response());
    }
    if let Err(error) = require_version_1(headers) {
        return Err(error.into_response());
    }
    let negotiation = negotiate(headers)?;
    let Some(service) = state.group_call.clone() else {
        return Err(GroupA2aError::GroupExecutionNotConfigured.into_response());
    };
    Ok(Admitted { service, negotiation })
}

/// Send/Stream share one body treatment: strict duplicate-key-free JSON,
/// the request-level caller carrier, the optional progress flag and the
/// standard send validations with the declared capabilities.
struct ParsedSend {
    caller: DeclaredCaller,
    operation: GroupOperation,
}

fn parse_send_request(
    headers: &HeaderMap,
    bytes: &Bytes,
    negotiation: &Negotiation,
    streaming: bool,
) -> Result<ParsedSend, Response> {
    let body = parse_unique_json(bytes)?;
    let caller = caller_from_request_metadata(&body, headers)?;
    parse_send_message_shape(&body)?;
    let progress = include_progress(&body, negotiation)?.unwrap_or(false);
    // The operation never carries an identity copy (spec §5): the caller
    // carrier and the P-owned field are lifted out; unrelated metadata
    // namespaces - including every message.metadata key - stay untouched.
    let model: a2a::SendMessageRequest = serde::Deserialize::deserialize(&body)
        .map_err(|_| GroupA2aError::InvalidCallParameters)?;
    if model.configuration.as_ref().and_then(|c| c.history_length).is_some_and(|n| n < 0) {
        return Err(GroupA2aError::InvalidCallParameters.into());
    }
    let send = GroupSendOperation {
        request: strip_caller_carrier(body),
        message_id: model.message.message_id,
        context_id: model.message.context_id,
        include_progress: progress,
    };
    let operation = if streaming {
        GroupOperation::Stream(Box::new(send))
    } else {
        GroupOperation::Send(Box::new(send))
    };
    Ok(ParsedSend { caller, operation })
}

/// The `SendMessageRequest` shape over what the group Card declares:
/// `message` requires a non-blank `messageId`, a known `role` and parts
/// carrying one of the standard content keys. `configuration` may not
/// request capabilities the Card does not declare: that answers the
/// capability conditions (§3.3.4), not a faked acceptance.
fn parse_send_message_shape(body: &serde_json::Value) -> Result<(), GroupA2aError> {
    let Some(message) = body.get("message").and_then(serde_json::Value::as_object) else {
        return Err(GroupA2aError::InvalidCallParameters);
    };
    let id_ok = message
        .get("messageId")
        .and_then(serde_json::Value::as_str)
        .is_some_and(|id| !id.trim().is_empty());
    if !id_ok {
        return Err(GroupA2aError::InvalidCallParameters);
    }
    use GroupA2aError::InvalidCallParameters as Invalid;
    if !matches!(message.get("role").and_then(|v| v.as_str()), Some("ROLE_USER" | "ROLE_AGENT")) {
        return Err(Invalid);
    }
    let parts = message.get("parts").and_then(|v| v.as_array()).ok_or(Invalid)?;
    if parts.is_empty() { return Err(Invalid); }
    for part in parts {
        let part = part.as_object().ok_or(Invalid)?;
        let mut keys = ["text", "raw", "url", "data"].into_iter().filter(|key| part.contains_key(*key));
        let key = keys.next().ok_or(GroupA2aError::ContentTypeNotSupported)?;
        if keys.next().is_some() || (key != "data" && !part[key].is_string()) { return Err(Invalid); }
        if let Some(media) = part.get("mediaType") {
            if !is_text_plain(media.as_str().ok_or(Invalid)?) { return Err(GroupA2aError::ContentTypeNotSupported); }
        } else if key != "text" { return Err(GroupA2aError::ContentTypeNotSupported); }
    }
    if let Some(value) = body.get("configuration") {
        let configuration = value.as_object().ok_or(Invalid)?;
        if configuration.contains_key("taskPushNotificationConfig") {
            return Err(GroupA2aError::PushNotificationNotSupported);
        }
        if let Some(value) = configuration.get("acceptedOutputModes") {
            let modes = value.as_array().ok_or(Invalid)?;
            if modes.iter().any(|mode| !mode.is_string()) { return Err(Invalid); }
            if !modes.is_empty() && !modes.iter().any(|mode| mode.as_str().is_some_and(is_text_plain)) {
                return Err(GroupA2aError::ContentTypeNotSupported);
            }
        }
    }
    Ok(())
}

fn is_text_plain(media: &str) -> bool {
    media.eq_ignore_ascii_case("text/plain")
}

/// Remove the group extension parameters from the request copy handed to
/// the use case: `metadata[U]` (the caller carrier) and
/// `metadata.includeProgress` (owned by P, lifted into the operation).
fn strip_caller_carrier(body: serde_json::Value) -> serde_json::Value {
    strip_metadata_keys(body, [GROUP_CALLER_EXTENSION_URI, "includeProgress"])
}

/// Remove ONLY the caller carrier from a request copy: the task-addressed
/// operations own no progress flag, so nothing else is lifted or dropped.
fn strip_caller_parameter(body: serde_json::Value) -> serde_json::Value {
    strip_metadata_keys(body, [GROUP_CALLER_EXTENSION_URI])
}

fn strip_metadata_keys<'a>(
    mut request: serde_json::Value,
    keys: impl IntoIterator<Item = &'a str>,
) -> serde_json::Value {
    let Some(metadata) = request
        .get_mut("metadata")
        .and_then(serde_json::Value::as_object_mut)
    else {
        return request;
    };
    for key in keys {
        metadata.remove(key);
    }
    if metadata.is_empty()
        && let Some(object) = request.as_object_mut()
    {
        object.remove("metadata");
    }
    request
}

async fn send_message(
    State(state): State<crate::v1::common::ApiState>,
    Path(group_id): Path<String>,
    headers: HeaderMap,
    bytes: Bytes,
) -> Response {
    let admitted = match admit(&state, &headers, true, false).await {
        Ok(admitted) => admitted,
        Err(response) => return response,
    };
    let parsed = match parse_send_request(&headers, &bytes, &admitted.negotiation, false) {
        Ok(parsed) => parsed,
        Err(response) => return response,
    };
    finish(
        admitted
            .service
            .call(&group_id, &parsed.caller, parsed.operation)
            .await,
        admitted.negotiation.activated(),
    )
}

async fn stream_message(
    State(state): State<crate::v1::common::ApiState>,
    Path(group_id): Path<String>,
    headers: HeaderMap,
    bytes: Bytes,
) -> Response {
    let admitted = match admit(&state, &headers, true, true).await {
        Ok(admitted) => admitted,
        Err(response) => return response,
    };
    let parsed = match parse_send_request(&headers, &bytes, &admitted.negotiation, true) {
        Ok(parsed) => parsed,
        Err(response) => return response,
    };
    // A stream request opens text/event-stream ONLY on success (spec §5:
    // 流未打开前的失败直接返回 HTTP 错误); with the phase-1 seam the
    // failure is always the direct JSON error.
    finish(
        admitted
            .service
            .call(&group_id, &parsed.caller, parsed.operation)
            .await,
        admitted.negotiation.activated(),
    )
}

async fn list_tasks(
    State(state): State<crate::v1::common::ApiState>,
    Path(group_id): Path<String>,
    headers: HeaderMap,
    RawQuery(query): RawQuery,
) -> Response {
    let admitted = match admit(&state, &headers, false, false).await {
        Ok(admitted) => admitted,
        Err(response) => return response,
    };
    let caller = match caller_from_header(&headers) {
        Ok(caller) => caller,
        Err(error) => {
            return error
                .into_response_with_extensions(admitted.negotiation.activated())
        }
    };
    // The caller never rides in the query (the extension contract bans
    // a bare query caller); the original query parameters - standard
    // pagination included - travel unchanged to the seam. The P-reserved
    // `includeProgress` key never rides the query of this operation.
    let parameters = match collect_query(query.as_deref().unwrap_or_default(), true) {
        Ok(parameters) => parameters,
        Err(error) => return error.into_response_with_extensions(admitted.negotiation.activated()),
    };
    if reserved_progress_in_query(&parameters) {
        return GroupA2aError::InvalidCallParameters
            .into_response_with_extensions(admitted.negotiation.activated());
    }
    finish(
        admitted
            .service
            .call(&group_id, &caller, GroupOperation::List(param_list(parameters)))
            .await,
        admitted.negotiation.activated(),
    )
}

async fn get_task(
    State(state): State<crate::v1::common::ApiState>,
    Path(TaskPath { group_id }): Path<TaskPath>,
    uri: Uri,
    headers: HeaderMap,
    RawQuery(query): RawQuery,
) -> Response {
    // The GET binding addresses exactly `/tasks/{id}`: an action suffix
    // never rides the GET verb, so it cannot alias subscribe.
    let Ok((task_id, None)) = task_address(&uri) else {
        return GroupA2aError::InvalidCallParameters.into_response();
    };
    let admitted = match admit(&state, &headers, false, false).await {
        Ok(admitted) => admitted,
        Err(response) => return response,
    };
    let caller = match caller_from_header(&headers) {
        Ok(caller) => caller,
        Err(error) => {
            return error
                .into_response_with_extensions(admitted.negotiation.activated())
        }
    };
    let parameters = match collect_query(query.as_deref().unwrap_or_default(), false) {
        Ok(parameters) => parameters,
        Err(error) => return error.into_response_with_extensions(admitted.negotiation.activated()),
    };
    if reserved_progress_in_query(&parameters) {
        return GroupA2aError::InvalidCallParameters
            .into_response_with_extensions(admitted.negotiation.activated());
    }
    finish(
        admitted
            .service
            .call(&group_id, &caller, GroupOperation::Get(param_task(task_id, parameters)))
            .await,
        admitted.negotiation.activated(),
    )
}

#[derive(serde::Deserialize)]
struct TaskPath {
    group_id: String,
}

/// Only a literal colon introduces an action. Axum's `Path` decodes `%3A`,
/// so split the raw segment first, then decode the opaque task ID exactly once.
fn task_address(uri: &Uri) -> Result<(String, Option<TaskAddress>), GroupA2aError> {
    let segment = uri.path().rsplit('/').next().unwrap_or_default();
    let (id, action) = match segment.rsplit_once(':') {
        None => (segment, None),
        Some((id, "cancel")) => (id, Some(TaskAddress::Cancel)),
        Some((id, "subscribe")) => (id, Some(TaskAddress::Subscribe)),
        Some(_) => return Err(GroupA2aError::UnsupportedOperation),
    };
    if id.is_empty() { return Err(GroupA2aError::InvalidCallParameters); }
    let id = urlencoding::decode(id).map_err(|_| GroupA2aError::InvalidCallParameters)?;
    Ok((id.into_owned(), action))
}

async fn push_unsupported() -> Response {
    GroupA2aError::PushNotificationNotSupported.into_response()
}

/// The undeclared extended Card address: the group Card publishes no
/// extended projection, so the request answers the standard capability
/// condition (§3.3.4) rather than pretending to serve one (spec §5)
async fn extended_card_unsupported() -> Response {
    GroupA2aError::UnsupportedOperation.into_response()
}

/// The POST binding of `/tasks/{id}:cancel` and `/tasks/{id}:subscribe`
/// (the GET verb stays a task read only — never a subscribe alias). The
/// single captured segment carries the action suffix this handler
/// dispatches on.
async fn task_addressed_request(
    State(state): State<crate::v1::common::ApiState>,
    Path(TaskPath { group_id }): Path<TaskPath>,
    uri: Uri,
    headers: HeaderMap,
    bytes: Bytes,
) -> Response {
    let (task_id, address) = match task_address(&uri) {
        Ok((id, Some(action))) => (id, action),
        Ok((_, None)) => {
            // `POST /tasks/{id}` without an action is no binding
            // operation of this interface: the capability answer is more
            // honest than a bare 404 pretending the resource family is
            // unknown.
            return GroupA2aError::UnsupportedOperation.into_response();
        }
        Err(error) => return error.into_response(),
    };
    task_addressed(state, group_id, task_id, headers, bytes, address).await
}

enum TaskAddress {
    /// Cancel is a standard request with request-level metadata: the
    /// caller rides `metadata[U]`, same as the two send operations.
    Cancel,
    /// Subscribe has no standard request-level metadata: the caller rides
    /// the single `BCS-Group-Caller-Params` header.
    Subscribe,
}

/// Cancel and Subscribe share the REST-binding body `{id, ...}`: the body
/// `id` must address the same Task as the path (consistency per spec §5).
/// The carriers differ per the extension contract: cancel's `metadata[U]`
/// (with the header carrier rejected as a duplicate), subscribe's single
/// header (with a `metadata[U]` in the body rejected as a wrong carrier).
async fn task_addressed(
    state: crate::v1::common::ApiState,
    group_id: String,
    task_id: String,
    headers: HeaderMap,
    bytes: Bytes,
    address: TaskAddress,
) -> Response {
    let admitted = match admit(&state, &headers, true, matches!(address, TaskAddress::Subscribe)).await {
        Ok(admitted) => admitted,
        Err(response) => return response,
    };
    let activated = admitted.negotiation.activated();
    let body = match parse_unique_json(&bytes) {
        Ok(body) => body,
        Err(error) => return error.into_response_with_extensions(activated),
    };
    if let Err(error) = task_body_consistency(&body, &task_id) {
        return error.into_response_with_extensions(activated);
    }
    // Extension P reserves `metadata.includeProgress` to the send family:
    // both task-addressed operations own no progress flag to set, so the
    // reserved field is REJECTED here - never stripped, never passed
    // through to the seam (call-metadata.v1.md: 拒绝把该保留字段混入
    // 这些操作).
    if reserved_progress_in_body(&body) {
        return GroupA2aError::InvalidCallParameters.into_response_with_extensions(activated);
    }
    let caller = match address {
        TaskAddress::Cancel => caller_from_request_metadata(&body, &headers),
        TaskAddress::Subscribe => {
            if wrong_metadata_carrier(&body) {
                Err(GroupA2aError::InvalidCallParameters)
            } else {
                caller_from_header(&headers)
            }
        }
    };
    let caller = match caller {
        Ok(caller) => caller,
        Err(error) => return error.into_response_with_extensions(activated),
    };
    // The operation never carries an identity copy: cancel's carrier is
    // stripped from the body the seam receives. The reserved progress
    // field never reaches this point (rejected above), so nothing is
    // silently dropped from the wire copy.
    let parameters = match address {
        TaskAddress::Cancel => strip_caller_parameter(body),
        TaskAddress::Subscribe => body,
    };
    let operation = match address {
        TaskAddress::Cancel => GroupOperation::Cancel(param_task(task_id, parameters)),
        TaskAddress::Subscribe => GroupOperation::Subscribe(param_task(task_id, parameters)),
    };
    finish(admitted.service.call(&group_id, &caller, operation).await, activated)
}

/// The REST-binding body carries the task id; a mismatching or missing id
/// never addresses a different task.
fn task_body_consistency(body: &serde_json::Value, task_id: &str) -> Result<(), GroupA2aError> {
    match body.get("id") {
        Some(serde_json::Value::String(id)) if id == task_id => Ok(()),
        _ => Err(GroupA2aError::InvalidCallParameters),
    }
}

fn param_list(parameters: serde_json::Value) -> Box<GroupListOperation> {
    Box::new(GroupListOperation { parameters })
}

fn param_task(task_id: String, parameters: serde_json::Value) -> Box<GroupTaskOperation> {
    Box::new(GroupTaskOperation { task_id, parameters })
}

/// Validate the standard filter types before reaching the execution service.
/// The handoff keeps decoded query strings, not form-encoded URL fragments.
fn collect_query(raw: &str, list: bool) -> Result<serde_json::Value, GroupA2aError> {
    use GroupA2aError::InvalidCallParameters as Invalid;
    let mut object = serde_json::Map::new();
    for (key, value) in url::form_urlencoded::parse(raw.as_bytes()) {
        let valid = match key.as_ref() {
            "historyLength" => value.parse::<i32>().is_ok_and(|n| n >= 0),
            "pageSize" if list => value.parse::<i32>().is_ok_and(|n| (1..=100).contains(&n)),
            "includeArtifacts" if list => matches!(value.as_ref(), "true" | "false"),
            "statusTimestampAfter" if list => time::OffsetDateTime::parse(&value, &time::format_description::well_known::Rfc3339).is_ok(),
            "status" if list => !value.is_empty() && serde_json::from_value::<a2a::TaskState>(serde_json::json!(value)).is_ok(),
            "caller" => continue, // never copy an untrusted query caller into the handoff
            _ => true,
        };
        if !valid || object.insert(key.into_owned(), value.into_owned().into()).is_some() {
            return Err(Invalid);
        }
    }
    Ok(serde_json::Value::Object(object))
}

fn finish(
    outcome: Result<
        GroupReply,
        bcs_service_api::application::group_a2a::GroupCallError,
    >,
    activated: Option<&str>,
) -> Response {
    match outcome {
        Ok(reply) => success(reply, activated),
        Err(error) => call_error_response(error, activated),
    }
}

/// Success arms: the standard wire projections with the preferred A2A
/// media type — except the stream, which answers `text/event-stream` and
/// then only for a successful send (a pre-stream failure never opens an
/// SSE). The phase-1 seam produces no success, so these are the wire
/// behaviors the phase-2 executor inherits through the same seam.
fn success(reply: GroupReply, activated: Option<&str>) -> Response {
    let (body, media): (axum::body::Body, &'static str) = match reply {
        GroupReply::SendMessage(value)
        | GroupReply::Task(value)
        | GroupReply::ListTasks(value) => {
            (axum::body::Body::from(value.to_string()), A2A_JSON)
        }
        GroupReply::Stream(stream) => {
            let body = axum::body::Body::from_stream(stream.map(|event| match event {
                Ok(value) => {
                    Ok::<_, std::io::Error>(format!("data: {value}\n\n").into_bytes())
                }
                Err(..) => Err(std::io::Error::other("group stream interrupted")),
            }));
            (body, SSE)
        }
    };
    let mut response = (StatusCode::OK, body).into_response();
    let headers = response.headers_mut();
    headers.insert(header::CONTENT_TYPE, media.parse().expect("valid media type"));
    headers.insert(
        header::CACHE_CONTROL,
        "no-store".parse().expect("static header value"),
    );
    headers.insert(
        header::PRAGMA,
        "no-cache".parse().expect("static header value"),
    );
    if let Some(extensions) = activated
        && let Ok(value) = axum::http::HeaderValue::from_str(extensions)
    {
        headers.insert("a2a-extensions", value);
    }
    response
}

//! Session file workspace HTTP routes.
//!
//! Surface: 11 handlers covering three-stage upload (prepare / upload /
//! complete), delete, list, get, capabilities, download (302/stream), share
//! mint, shared-file meta/content. Mutate authz (delete/share) is resolved in
//! the HTTP layer (`session_creator` + `driver_bot` + `caller_identities`) and
//! fed to the service via commands; the HTTP layer never judges ownership.
//!
//! Route-registration ordering note: `/files/capabilities` is registered before
//! `/files/{file_id}` — axum matchit is static-first by default, and an
//! explicit regression test guards it.

use axum::{
    Json,
    body::{Body, BodyDataStream},
    extract::{Path, Query, State},
    http::{header, HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Redirect, Response},
};
use bytes::Bytes;
use futures::Stream;
use std::pin::Pin;
use std::task::{Context, Poll};
use bcs_domain::{ActorKind, ActorRef, FileStatus, SessionFile};
use bcs_service_api::application::session_files::{
    CapabilitiesView, DeleteFileCommand, PrepareUploadCommand, SessionFileUseCaseError,
    ShareMintCommand,
};
use bcs_service_api::application::v1::{
    ApplicationError, CompleteSessionFile, SessionFileActorKind, SessionFileStatus, SessionFileView,
};
use bcs_service_api::port::repo::SessionFileListParams;
use serde::Deserialize;
use serde_json::json;

use bcs_storage_api::{ByteStream, ByteStreamTrait};

use crate::routes::group_messages::{
    GroupChatCaller, application_caller, resolve_group_chat_caller,
};
use crate::state::HttpAppState;

/// Adapts an axum `Body` data stream into a `ByteStream` for proxy upload
/// ingestion, without buffering the whole request body into memory. This lets
/// the `PUT .../content` route accept large single-part uploads (bytes stream
/// straight to the storage backend) and sidesteps axum's default 2 MiB body
/// limit that a buffering `Bytes` extractor would impose (the route also sets
/// `DefaultBodyLimit::disable`). When a client sends an oversize body, the
/// backend's per-chunk cap rejects it mid-stream rather than after buffering.
struct RequestBodyStream(BodyDataStream);

impl Stream for RequestBodyStream {
    type Item = Result<Bytes, std::io::Error>;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        match Pin::new(&mut self.0).poll_next(cx) {
            Poll::Ready(Some(Ok(b))) => Poll::Ready(Some(Ok(b))),
            Poll::Ready(Some(Err(e))) => Poll::Ready(Some(Err(std::io::Error::other(e)))),
            Poll::Ready(None) => Poll::Ready(None),
            Poll::Pending => Poll::Pending,
        }
    }
}
impl ByteStreamTrait for RequestBodyStream {}

// ---------------------------------------------------------------
// DTOs
// ---------------------------------------------------------------

#[derive(serde::Serialize)]
struct ActorRefDto {
    actor_kind: String,
    actor_id: String,
}

#[derive(serde::Serialize)]
struct SessionFileDto {
    file_id: String,
    session_id: String,
    file_name: String,
    mime_type: String,
    size: u64,
    sha256: Option<String>,
    owner: ActorRefDto,
    storage_backend: String,
    status: String,
    created_at: u64,
    updated_at: u64,
    // NOTE: `object_handle` intentionally omitted — internal only, never leaked.
}

fn status_slug(status: &FileStatus) -> &'static str {
    use bcs_domain::FileStatus::*;
    match status {
        Pending => "Pending",
        Ready => "Ready",
        Deleting => "Deleting",
        Failed => "Failed",
    }
}

/// Wire DTO for the shared-file meta endpoint — omits `session_id` so the
/// share consumer never learns which session the file belongs to.
#[derive(serde::Serialize)]
struct SharedFileMetaDto {
    file_id: String,
    file_name: String,
    mime_type: String,
    size: u64,
    sha256: Option<String>,
    owner: ActorRefDto,
    storage_backend: String,
    status: String,
    created_at: u64,
    updated_at: u64,
}

fn to_shared_dto(f: &SessionFile) -> SharedFileMetaDto {
    SharedFileMetaDto {
        file_id: f.file_id.clone(),
        file_name: f.file_name.clone(),
        mime_type: f.mime_type.clone(),
        size: f.size,
        sha256: f.sha256.clone(),
        owner: ActorRefDto {
            actor_kind: match f.owner.actor_kind {
                ActorKind::Bot => "Bot".to_string(),
                ActorKind::Human => "Human".to_string(),
            },
            actor_id: f.owner.actor_id.clone(),
        },
        storage_backend: f.storage_backend.clone(),
        status: status_slug(&f.status).to_string(),
        created_at: f.created_at,
        updated_at: f.updated_at,
    }
}

fn to_dto(f: &SessionFile) -> SessionFileDto {
    SessionFileDto {
        file_id: f.file_id.clone(),
        session_id: f.session_id.clone(),
        file_name: f.file_name.clone(),
        mime_type: f.mime_type.clone(),
        size: f.size,
        sha256: f.sha256.clone(),
        owner: ActorRefDto {
            actor_kind: match f.owner.actor_kind {
                ActorKind::Bot => "Bot".to_string(),
                ActorKind::Human => "Human".to_string(),
            },
            actor_id: f.owner.actor_id.clone(),
        },
        storage_backend: f.storage_backend.clone(),
        status: status_slug(&f.status).to_string(),
        created_at: f.created_at,
        updated_at: f.updated_at,
    }
}

fn application_file_to_dto(file: &SessionFileView) -> SessionFileDto {
    SessionFileDto {
        file_id: file.file_id.clone(),
        session_id: file.session_id.clone(),
        file_name: file.file_name.clone(),
        mime_type: file.mime_type.clone(),
        size: file.size,
        sha256: file.sha256.clone(),
        owner: ActorRefDto {
            actor_kind: match file.owner.actor_kind {
                SessionFileActorKind::Bot => "Bot".to_string(),
                SessionFileActorKind::Human => "Human".to_string(),
            },
            actor_id: file.owner.actor_id.clone(),
        },
        storage_backend: file.storage_backend.clone(),
        status: match file.status {
            SessionFileStatus::Pending => "Pending",
            SessionFileStatus::Ready => "Ready",
            SessionFileStatus::Deleting => "Deleting",
            SessionFileStatus::Failed => "Failed",
        }
        .to_string(),
        created_at: file.created_at,
        updated_at: file.updated_at,
    }
}

#[derive(Debug, Deserialize)]
pub struct PrepareRequest {
    pub file_name: String,
    pub size: u64,
    pub mime_type: String,
}

#[derive(Debug, Deserialize, Default)]
pub struct ListQuery {
    #[serde(default)]
    pub prefix: Option<String>,
    #[serde(default)]
    pub status: Option<String>,
    #[serde(default)]
    pub limit: Option<u32>,
    #[serde(default)]
    pub offset: Option<u32>,
}

#[derive(Debug, Deserialize, Default)]
pub struct ShareRequest {
    #[serde(default)]
    pub ttl_seconds: Option<u64>,
}

#[derive(Debug, Deserialize, Default)]
pub struct DownloadQuery {
    #[serde(default)]
    pub ttl: Option<u64>,
    #[serde(default)]
    pub token: Option<String>,
    #[serde(default)]
    pub show: bool,
}

// ---------------------------------------------------------------
// Error mapping
// ---------------------------------------------------------------
//
// Spec error-code table:
//   NotFound            -> 404 FILE_NOT_FOUND
//   Forbidden           -> 403 FORBIDDEN
//   PayloadTooLarge     -> 413 PAYLOAD_TOO_LARGE
//   InvalidInput        -> 400 INVALID_INPUT
//   Conflict            -> 409 INVALID_TRANSITION
//   InvalidState        -> 422 INVALID_STATE
//   Backend             -> 502 STORAGE_BACKEND
//   Internal            -> 500 INTERNAL

fn err_to_response(err: SessionFileUseCaseError) -> Response {
    use SessionFileUseCaseError::*;
    let (code, status) = match &err {
        NotFound(_) => ("FILE_NOT_FOUND", StatusCode::NOT_FOUND),
        Forbidden(_) => ("FORBIDDEN", StatusCode::FORBIDDEN),
        PayloadTooLarge(_) => ("PAYLOAD_TOO_LARGE", StatusCode::PAYLOAD_TOO_LARGE),
        InvalidInput(_) => ("INVALID_INPUT", StatusCode::BAD_REQUEST),
        Conflict(_) => ("INVALID_TRANSITION", StatusCode::CONFLICT),
        InvalidState(_) => ("INVALID_STATE", StatusCode::UNPROCESSABLE_ENTITY),
        Backend => ("STORAGE_BACKEND", StatusCode::BAD_GATEWAY),
        Internal(_) => ("INTERNAL", StatusCode::INTERNAL_SERVER_ERROR),
    };
    (
        status,
        Json(json!({ "error": code, "message": err.to_string() })),
    )
        .into_response()
}

fn application_err_to_response(err: ApplicationError) -> Response {
    use ApplicationError::*;
    // Never relay any variant-specific detail into the file protocol; the
    // Group admission denial keeps a static message even though `Display`
    // no longer carries the ids.
    let message = if matches!(&err, NonPublicParticipants { .. }) {
        "Bot is not eligible for this public group".to_string()
    } else {
        err.to_string()
    };
    let (code, status) = match &err {
        InvalidInput { .. } => ("INVALID_INPUT", StatusCode::BAD_REQUEST),
        Unauthenticated => ("UNAUTHORIZED", StatusCode::UNAUTHORIZED),
        Forbidden(_) | ForbiddenCode { .. } => ("FORBIDDEN", StatusCode::FORBIDDEN),
        NotFound { .. } => ("FILE_NOT_FOUND", StatusCode::NOT_FOUND),
        Conflict { .. } => ("INVALID_TRANSITION", StatusCode::CONFLICT),
        Gone { .. } => ("GONE", StatusCode::GONE),
        QuotaExceeded { .. } => ("QUOTA_EXCEEDED", StatusCode::TOO_MANY_REQUESTS),
        PayloadTooLarge { .. } => ("PAYLOAD_TOO_LARGE", StatusCode::PAYLOAD_TOO_LARGE),
        Unprocessable { .. } => ("INVALID_STATE", StatusCode::UNPROCESSABLE_ENTITY),
        BadGateway { .. } => ("STORAGE_BACKEND", StatusCode::BAD_GATEWAY),
        Unavailable { .. } => ("SERVICE_UNAVAILABLE", StatusCode::SERVICE_UNAVAILABLE),
        // Never forward the V1 Group blocking detail into the file protocol.
        NonPublicParticipants { .. } => ("CONFLICT", StatusCode::CONFLICT),
        Internal(_) => ("INTERNAL", StatusCode::INTERNAL_SERVER_ERROR),
    };
    (
        status,
        Json(json!({ "error": code, "message": message })),
    )
        .into_response()
}

fn unauthorized() -> Response {
    (
        StatusCode::UNAUTHORIZED,
        Json(json!({ "error": "UNAUTHORIZED" })),
    )
        .into_response()
}

fn forbidden_not_participant() -> Response {
    (
        StatusCode::FORBIDDEN,
        Json(json!({ "error": "FORBIDDEN", "message": "not a session participant" })),
    )
        .into_response()
}

/// Uniform 404 for all `share_consume` failures — closes the token-validity /
/// file-existence oracle. The underlying `SessionFileUseCaseError` variants
/// (InvalidInput / InvalidState / NotFound / …) stay distinct at the service
/// layer for tests; the HTTP surface never distinguishes them.
/// A failing authority read is an internal error (HTTP 500),
/// never a silent deny-as-forbidden.
fn authority_internal_error(error: impl std::fmt::Display) -> Response {
    (
        StatusCode::INTERNAL_SERVER_ERROR,
        Json(json!({
            "error": "INTERNAL_SERVER_ERROR",
            "message": format!("bot authority lookup failed: {error}")
        })),
    )
        .into_response()
}

fn share_consume_err_to_response() -> Response {
    (
        StatusCode::NOT_FOUND,
        Json(json!({ "error": "NOT_FOUND", "message": "shared file not found" })),
    )
        .into_response()
}

// ---------------------------------------------------------------
// Caller helpers
// ---------------------------------------------------------------

fn caller_to_actor_ref(caller: &GroupChatCaller) -> ActorRef {
    match caller {
        GroupChatCaller::Bot { bot_uuid } => ActorRef {
            actor_kind: ActorKind::Bot,
            actor_id: bot_uuid.clone(),
        },
        GroupChatCaller::Human(h) => ActorRef {
            actor_kind: ActorKind::Human,
            actor_id: h.actor_id.clone(),
        },
    }
}

/// Collect the caller actor_id plus any Bot the Human
/// CONTROLS among `candidates` (for Humans), or just the
/// bot_uuid (for Bots). Used to feed mutate-authz into the
/// service. The candidates are the relevant Bot actors of
/// the resource; the live authority hook decides per Bot
/// (bot-authority plan Task 6.5): the legacy
/// `list_bots_by_creator` expansion is gone. A failing
/// authority read is an internal error.
async fn caller_identities(
    state: &HttpAppState,
    caller: &GroupChatCaller,
    candidates: &[String],
) -> Result<Vec<String>, crate::error::HttpAdapterError> {
    match caller {
        GroupChatCaller::Bot { bot_uuid } => Ok(vec![bot_uuid.clone()]),
        GroupChatCaller::Human(h) => {
            let mut ids = vec![h.actor_id.clone()];
            for bot_id in candidates {
                if ids.contains(bot_id) {
                    continue;
                }
                if crate::routes::sessions::human_controls_bot(
                    state,
                    &h.staff_no,
                    bot_id,
                )
                .await?
                {
                    ids.push(bot_id.clone());
                }
            }
            Ok(ids)
        }
    }
}

/// Verify the caller is a member of the session and return the loaded session
/// for reuse. Returns `None` when the session or its parent group is missing,
/// or the caller is not a member (handler should 403).
///
/// Membership is judged against the session's *own* participants, not the
/// group's seed: session participants are seeded from the group at creation
/// and then evolve independently (see `Session::participants`). A participant
/// may be added to a session without joining the parent group
/// (`add_session_participant`), and the group's list may change without
/// affecting an in-flight session. Checking `group.participants` here would
/// wrongly deny a session-only participant or drift once the session diverges.
///
/// Returning the session lets mutate handlers (e.g. share) reuse the already
/// loaded `participants` for service-layer authz instead of fetching again.
async fn ensure_session_member(
    state: &HttpAppState,
    sid: &str,
    caller: &GroupChatCaller,
) -> Result<Option<bcs_service_api::Session>, crate::error::HttpAdapterError> {
    let sess = match state.services.session_management.get(sid).await {
        Ok(Some(s)) => s,
        _ => return Ok(None),
    };
    // The session is always scoped to a parent group; require it to still
    // exist. Membership, however, is judged against the session's own
    // participants — not the group's seed.
    if state.services.group.get(&sess.group_id).await.is_none() {
        return Ok(None);
    }
    let is_member = match caller {
        GroupChatCaller::Bot { bot_uuid } => sess
            .participants
            .iter()
            .any(|p| &p.bot_uuid == bot_uuid),
        GroupChatCaller::Human(h) => {
            crate::routes::sessions::human_has_session_access(
                state,
                &sess,
                &h.actor_id,
                &h.staff_no,
            )
            .await?
        }
    };
    if is_member {
        Ok(Some(sess))
    } else {
        Ok(None)
    }
}

/// Resolve mutate-authz inputs (session_creator + driver_bot) for delete/share
/// commands. Returns `(session_creator, driver_bot)`.
async fn resolve_mutate_authz(
    state: &HttpAppState,
    sid: &str,
) -> (Option<String>, Option<String>) {
    let sess = state
        .services
        .session_management
        .get(sid)
        .await
        .ok()
        .flatten();
    let group = match sess.as_ref() {
        Some(s) => state.services.group.get(&s.group_id).await,
        None => None,
    };
    let session_creator = sess.as_ref().and_then(|s| s.created_by.clone());
    let driver_bot = group.as_ref().map(|g| g.driver_bot.clone());
    (session_creator, driver_bot)
}

// ---------------------------------------------------------------
// Step 3: prepare_upload
// ---------------------------------------------------------------

pub async fn prepare_upload(
    State(state): State<HttpAppState>,
    Path(sid): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<PrepareRequest>,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    let cmd = PrepareUploadCommand {
        session_id: sid.clone(),
        file_name: body.file_name,
        size: body.size,
        mime_type: body.mime_type,
        caller: caller_to_actor_ref(&caller),
    };
    match state.services.session_files.prepare_upload(cmd).await {
        Ok(r) => {
            let mut v = r.client_target_json.clone();
            v["file_id"] = json!(r.file.file_id);
            (StatusCode::CREATED, Json(v)).into_response()
        }
        Err(e) => err_to_response(e),
    }
}

// ---------------------------------------------------------------
// Step 5: upload_bytes + complete_upload
// ---------------------------------------------------------------

pub async fn upload_bytes(
    State(state): State<HttpAppState>,
    Path((sid, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
    body: Body,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    let part = uri
        .query()
        .and_then(|q| q.split('&').find(|p| p.starts_with("part=")))
        .and_then(|p| p["part=".len()..].parse().ok());
    // Content-Length is absent for chunked (streamed) request bodies — e.g. the
    // CLI's `Body::wrap_stream` uploads. Pass 0 = "unknown" so the service
    // skips its size-equality guard and relies on the backend's per-chunk cap
    // plus `complete_upload`'s cumulative-size check.
    let content_length = headers
        .get(header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.parse::<u64>().ok())
        .unwrap_or(0);
    let stream: ByteStream = Box::new(RequestBodyStream(body.into_data_stream()));
    match state
        .services
        .session_files
        .stream_upload(&sid, &file_id, part, stream, content_length)
        .await
    {
        Ok(()) => (
            StatusCode::ACCEPTED,
            Json(json!({ "file_id": file_id, "status": "Pending" })),
        )
            .into_response(),
        Err(e) => err_to_response(e),
    }
}

pub async fn complete_upload(
    State(state): State<HttpAppState>,
    Path((sid, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    let Some(application) = state.session_file_application.as_ref() else {
        return application_err_to_response(ApplicationError::internal(
            "session file application service is not configured",
        ));
    };
    let command = CompleteSessionFile {
        caller: application_caller(&caller),
        session_id: sid.clone(),
        file_id: file_id.clone(),
    };
    match application.complete(command).await {
        Ok(file) => (
            StatusCode::OK,
            Json(json!(application_file_to_dto(&file))),
        )
            .into_response(),
        Err(error) => application_err_to_response(error),
    }
}

// ---------------------------------------------------------------
// Step 6: delete_file + list_files + get_file + capabilities
// ---------------------------------------------------------------

pub async fn delete_file(
    State(state): State<HttpAppState>,
    Path((sid, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    let (session_creator, driver_bot) = resolve_mutate_authz(&state, &sid).await;
    // Identity expansion follows the LIVE authority
    // edge (bot-authority plan Task 6.5); a failing
    // read is an internal error.
    let mut candidate_actors: Vec<String> = Vec::new();
    if let Some(c) = &session_creator {
        candidate_actors.push(c.clone());
    }
    if let Some(d) = &driver_bot {
        if !d.is_empty() {
            candidate_actors.push(d.clone());
        }
    }
    // V1-facade parity: the FILE's owner is an
    // authorized-delete candidate — a Human DELETEing a
    // file a participant Bot uploaded must still be
    // admitted through its CURRENT control edge, not the
    // file's historical ownership facts. A missing file
    // keeps the service's own NotFound path.
    match state.services.session_files.get(&sid, &file_id).await {
        Ok(file) => {
            let owner = file.owner.actor_id;
            if !candidate_actors.contains(&owner) {
                candidate_actors.push(owner);
            }
        }
        Err(SessionFileUseCaseError::NotFound(_)) => {}
        Err(error) => return authority_internal_error(error),
    }
    let caller_identities =
        match caller_identities(&state, &caller, &candidate_actors).await {
            Ok(ids) => ids,
            Err(error) => return authority_internal_error(error),
        };
    let cmd = DeleteFileCommand {
        session_id: sid,
        file_id,
        caller: caller_to_actor_ref(&caller),
        caller_identities,
        session_creator,
        driver_bot,
    };
    match state.services.session_files.delete_file(cmd).await {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => err_to_response(e),
    }
}

pub async fn list_files(
    State(state): State<HttpAppState>,
    Path(sid): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    Query(q): Query<ListQuery>,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    let status: Option<FileStatus> = match q.status.as_deref() {
        Some("Pending") => Some(FileStatus::Pending),
        Some("Ready") => Some(FileStatus::Ready),
        Some("Deleting") => Some(FileStatus::Deleting),
        Some("Failed") => Some(FileStatus::Failed),
        Some(invalid) => {
            return (StatusCode::BAD_REQUEST, Json(json!({
                "error": "INVALID_INPUT",
                "message": format!("invalid status value: {invalid}"),
            }))).into_response();
        }
        None => None,
    };
    let params = SessionFileListParams {
        prefix: q.prefix,
        status,
        limit: q.limit.unwrap_or(100),
        offset: q.offset.unwrap_or(0),
    };
    match state.services.session_files.list(&sid, params).await {
        Ok(page) => Json(json!({
            "items": page.items.iter().map(to_dto).collect::<Vec<_>>(),
            "total": page.total,
        }))
        .into_response(),
        Err(e) => err_to_response(e),
    }
}

pub async fn get_file(
    State(state): State<HttpAppState>,
    Path((sid, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    match state.services.session_files.get(&sid, &file_id).await {
        Ok(f) => (StatusCode::OK, Json(json!(to_dto(&f)))).into_response(),
        Err(e) => err_to_response(e),
    }
}

pub async fn capabilities(
    State(state): State<HttpAppState>,
    Path(sid): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    let c: CapabilitiesView = state.services.session_files.capabilities().await;
    (StatusCode::OK, Json(json!(c))).into_response()
}

// ---------------------------------------------------------------
// Step 7: download_content (302 / streaming)
// ---------------------------------------------------------------

pub async fn download_content(
    State(state): State<HttpAppState>,
    Path((sid, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
    Query(q): Query<DownloadQuery>,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let is_member = match ensure_session_member(&state, &sid, &caller).await {
        Ok(v) => v.is_some(),
        Err(error) => return authority_internal_error(error),
    };
    if !is_member {
        return forbidden_not_participant();
    }
    // TTL hidden from frontend: always None → download_route uses share_link_ttl.
    download_file_by_id(&state, &sid, &file_id, None, q.show).await
}

/// Shared streaming/redirect logic for both authenticated download_content
/// and shared_file_content (post share-consume). Resolves the route and either
/// 302-redirects to the presigned URL or streams the bytes locally with
/// Content-Disposition / Content-Type / Content-Length.
async fn download_file_by_id(
    state: &HttpAppState,
    sid: &str,
    file_id: &str,
    ttl: Option<u64>,
    show: bool,
) -> Response {
    match state
        .services
        .session_files
        .download_route(sid, file_id, ttl, show)
        .await
    {
        Ok((file, route)) => match route.presign {
            Some(ticket) => Redirect::to(&ticket.download_url).into_response(),
            None => match state.services.session_files.get_stream(sid, file_id).await {
                Ok((_f, stream)) => {
                    let mut h = HeaderMap::new();
                    if let Ok(v) = file.mime_type.parse() {
                        h.insert(header::CONTENT_TYPE, v);
                    }
                    if let Ok(v) = file.size.to_string().parse() {
                        h.insert(header::CONTENT_LENGTH, v);
                    }
                    let disposition = if show { "inline" } else { "attachment" };
                    if let Ok(v) = format!(
                        "{}; filename=\"{}\"",
                        disposition,
                        file.file_name.replace('"', "\\\"")
                    )
                    .parse()
                    {
                        h.insert(header::CONTENT_DISPOSITION, v);
                    }
                    (h, Body::from_stream(stream)).into_response()
                }
                Err(e) => err_to_response(e),
            },
        },
        Err(e) => err_to_response(e),
    }
}

// ---------------------------------------------------------------
// Step 8: share_mint + shared_file_meta + shared_file_content (no auth)
// ---------------------------------------------------------------

pub async fn share_mint(
    State(state): State<HttpAppState>,
    Path((sid, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<ShareRequest>,
) -> Response {
    let caller = match resolve_group_chat_caller(&state, &headers, &uri).await {
        Ok(c) => c,
        Err(_) => return unauthorized(),
    };
    let sess = match ensure_session_member(&state, &sid, &caller).await {
        Ok(Some(sess)) => sess,
        Ok(None) => return forbidden_not_participant(),
        Err(error) => return authority_internal_error(error),
    };
    // Identity expansion follows the LIVE authority
    // edge (bot-authority plan Task 6.5); a failing
    // read is an internal error.
    let share_candidates = sess
        .participants
        .iter()
        .map(|p| p.bot_uuid.clone())
        .collect::<Vec<_>>();
    let caller_identities =
        match caller_identities(&state, &caller, &share_candidates).await {
            Ok(ids) => ids,
            Err(error) => return authority_internal_error(error),
        };
    let cmd = ShareMintCommand {
        session_id: sid,
        file_id,
        caller: caller_to_actor_ref(&caller),
        ttl_seconds: body.ttl_seconds,
        caller_identities,
        session_participants: sess
            .participants
            .iter()
            .map(|p| p.bot_uuid.clone())
            .collect(),
    };
    match state.services.session_files.share_mint(cmd).await {
        Ok(r) => (
            StatusCode::CREATED,
            Json(json!({
                "share_url": r.share_url,
                "share_token": r.share_token,
                "expires_at": r.expires_at,
            })),
        )
            .into_response(),
        Err(e) => err_to_response(e),
    }
}

pub async fn shared_file_meta(
    State(state): State<HttpAppState>,
    Query(q): Query<DownloadQuery>,
) -> Response {
    let Some(token) = q.token else {
        return unauthorized();
    };
    match state.services.session_files.share_consume(&token).await {
        Ok(r) => (StatusCode::OK, Json(json!(to_shared_dto(&r.file)))).into_response(),
        Err(_) => share_consume_err_to_response(),
    }
}

pub async fn shared_file_content(
    State(state): State<HttpAppState>,
    Query(q): Query<DownloadQuery>,
) -> Response {
    let Some(token) = q.token else {
        return unauthorized();
    };
    match state.services.session_files.share_consume(&token).await {
        Ok(r) => {
            let sid_owned = r.file.session_id.clone();
            let fid = r.file.file_id.clone();
            // TTL hidden from frontend: always None so download_route
            // uses share_link_ttl. q.ttl is accepted-but-ignored.
            download_file_by_id(&state, &sid_owned, &fid, None, q.show).await
        }
        Err(_) => share_consume_err_to_response(),
    }
}

// ---------------------------------------------------------------
// Tests
// ---------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use crate::router::build_api_router;
    use crate::state::HttpAppState;
    use axum::body::to_bytes;
    use axum::http::{header, HeaderValue, Method, Request, StatusCode};
    use bcs_bot::BotCore;
    use bcs_bot_store::MemoryBotRepo;
    use bcs_domain::{
        ActorKind as DomainActorKind, FileStatus, SystemMessageEvent,
    };
    use bcs_group::GroupCore;
    use bcs_group_store::MemoryGroupRepo;
    use bcs_service_api::application::session_files::SessionFileService;
    use bcs_service_api::port::repo::{
        GroupRepoPort, SessionFileRepoPort, SessionRepoPort,
    };
    use bcs_service_api::{
        BotCapabilities, BotRegistryCoreService, Group, GroupKind, GroupStatus,
        HumanMentionNotifyMode, Participant, ParticipantRole, ServiceResult, SessionKind,
        SystemMessageService,
    };
    use bcs_services_container::Services;
    use bcs_session::SessionManagementServiceImpl;
    use bcs_session_file_store::MemorySessionFileRepo;
    use bcs_session_file::{SessionFileServiceConfig, SessionFileServiceImpl};
    use bcs_session_store::MemorySessionRepo;
    use bcs_storage_api::fake::FakeStoragePlugin;
    use bcs_storage_api::StorageCapabilities;
    use std::path::PathBuf;
    use std::sync::Arc;
    use tower::ServiceExt;
    use async_trait::async_trait;
    use tokio::sync::Mutex;

    // ------------------- Helpers -------------------

    #[derive(Default)]
    struct RecordingSystemMessage {
        notifications: Mutex<Vec<SystemMessageEvent>>,
    }

    #[async_trait]
    impl SystemMessageService for RecordingSystemMessage {
        async fn notify(
            &self,
            _group_id: &str,
            event: SystemMessageEvent,
            _session_id: &str,
            _session_participants: &[Participant],
        ) -> ServiceResult<usize> {
            self.notifications.lock().await.push(event);
            Ok(1)
        }
    }

    fn local_caps() -> StorageCapabilities {
        StorageCapabilities {
            supports_presign_put: false,
            supports_presign_download: false,
            supports_stream_put: true,
            supports_stream_get: true,
            supports_inline_view: true,
            max_object_size: 1024 * 1024 * 1024,
        }
    }

    fn empty_caps() -> BotCapabilities {
        BotCapabilities {
            name: Some("test-bot".into()),
            summary: None,
            domains: Vec::new(),
            skills: Vec::new(),
            scopes: Vec::new(),
            binding_channels: None,
            hidden: false,
            visibility: String::new(),
            agent_code: None,
            agent_token: None,
        }
    }

    /// Test no-auth shared-content URL projector used by the upload-completion
    /// notification assertions.
    struct CompletionShareProjector;
    impl bcs_service_api::application::v1::SessionFileInternalContentUrlProjector
        for CompletionShareProjector
    {
        fn shared_content_url(&self, token: &str) -> String {
            format!("http://test.local/sessions/shared-file/content?token={token}")
        }
    }

    fn group_participant(bot_uuid: &str) -> Participant {
        Participant {
            bot_uuid: bot_uuid.to_string(),
            bot_name: None,
            kind: None,
            role: ParticipantRole::default(),
            actor_kind: DomainActorKind::Bot,
            mode: None,
            tags: Vec::new(),
            message_view_scope: bcs_domain::MessageViewScope::Full,
        }
    }

    struct TestApp {
        state: HttpAppState,
        bot_a_token: String,
        bot_b_token: String,
        system_messages: Arc<RecordingSystemMessage>,
        #[allow(dead_code)]
        bot_a: String,
        #[allow(dead_code)]
        bot_b: String,
        sid: String,
    }

    async fn build_test_app() -> TestApp {
        build_test_app_with_max_size(1024 * 1024).await
    }

    async fn build_test_app_with_max_size(max_size: u64) -> TestApp {
        // Registry: two bots registered with stable tokens.
        let bot_dir = tempfile::tempdir().expect("temp dir for bot registry");
        let bot_repo = Arc::new(MemoryBotRepo::with_base_dir(PathBuf::from(
            bot_dir.path(),
        )));
        let registry = Arc::new(BotCore::with_repo(bot_repo.clone()));
        registry
            .register_with_owner_and_token(
                "bot-a".into(),
                empty_caps(),
                "alice",
                "token-a",
            )
            .await
            .expect("register bot-a");
        registry
            .register_with_owner_and_token(
                "bot-b".into(),
                empty_caps(),
                "bob",
                "token-b",
            )
            .await
            .expect("register bot-b");

        // Group: g1 with bot_a and bot_b as participants, bot_a as driver.
        let group_repo = Arc::new(MemoryGroupRepo::new());
        let group_core = Arc::new(GroupCore::with_repo(group_repo.clone()));
        let group = Group {
            id: "g1".into(),
            label: None,
            status: GroupStatus::default(),
            driver_bot: "bot-a".into(),
            originator: Some("bot-a".into()),
            routing_policy: None,
            human_mention_notify_mode: HumanMentionNotifyMode::default(),
            context: None,
            opening_message: None,
            participants: vec![group_participant("bot-a"), group_participant("bot-b")],
            messages: Vec::new(),
            service_group_uuid: None,
            service_mode: None,
            created_at: 0,
            updated_at: 0,
            group_kind: GroupKind::default(),
            dm_pair_key: None,
            group_strategy: bcs_service_api::GroupStrategy::default(),
            version: 1,
            record_status: "active".to_string(),
            visibility: "protected".to_string(),
        };
        group_repo.upsert(group).await.expect("upsert group");

        // Session id MUST follow `{group_id}:{8_hex}` per
        // `bcs_service_api::core::session::validate_session_id`.
        let sid = "g1:abcd1234".to_string();

        // Session: g1:abcd1234 -> g1, participants [bot-a, bot-b], created_by
        // "human_alice". Seed via the repo directly to bypass application-layer
        // validation that would otherwise require a fully wired group store.
        let session_repo = Arc::new(MemorySessionRepo::new());
        session_repo
            .create(
                "g1",
                bcs_service_api::port::repo::NewSessionParams {
                    session_kind: SessionKind::Chat,
                    participants: vec![group_participant("bot-a"), group_participant("bot-b")],
                    group_version: Some(1),
                    caller_id: Some("bot-a".into()),
                    caller_principal: None,
                    input: None,
                    created_by: Some("human_alice".into()),
                    session_title: None,
                    id: Some(sid.clone()),
                    meta: None,
                    message_visibility_version: 1,
                },
            )
            .await
            .expect("create session");

        let session_management = Arc::new(SessionManagementServiceImpl::new(
            session_repo.clone(),
            group_repo.clone(),
        ));

        // The CURRENT owner edges for the seeded
        // bots (bot-authority plan Task 6.3): the
        // file facade consults the authority hook;
        // the historic registry owner facts alone
        // no longer authorize.
        let authority = bcs_test_support::lazy_authority_chain();
        authority.hook.seed_owner("bot-a", "alice");
        authority.hook.seed_owner("bot-b", "bob");

        // SessionFileService with FakeStoragePlugin (local caps) + in-memory repo.
        let storage: Arc<dyn bcs_storage_api::StoragePlugin> =
            Arc::new(FakeStoragePlugin::new(local_caps()));
        let file_repo: Arc<dyn SessionFileRepoPort> = Arc::new(MemorySessionFileRepo::new());
        let session_repo_dyn: Arc<dyn SessionRepoPort> = session_repo.clone();
        let file_cfg = SessionFileServiceConfig {
            storage,
            repo: file_repo,
            session_repo: session_repo_dyn,
            env: "local".into(),
            max_size,
            // effectively never multipart for tests
            multipart_threshold: 1024 * 1024 * 1024,
            bcs_base_url: "http://test.local".into(),
            share_secret: b"test-secret-32-bytes-0123456789".to_vec(),
            share_default_ttl: 3600,
            share_link_ttl: 3600,
            share_base_url: Some("http://test.local".into()),
        };
        let session_files: Arc<dyn SessionFileService> =
            Arc::new(SessionFileServiceImpl::new(file_cfg));

        let system_messages = Arc::new(RecordingSystemMessage::default());
        let session_file_application = Arc::new(
            bcs_app_session::SessionFileApplicationServiceImpl::new(
                session_files.clone(),
                session_management.clone(),
                group_core.clone(),
                registry.clone(),
                system_messages.clone(),
                Arc::new(CompletionShareProjector),
            )
            .with_bot_authority_hook(authority.hook.clone()),
        );
        let services = Services::builder()
            .registry(registry)
            .group(group_core)
            .session_management(session_management)
            .session_files(session_files)
            .system_message(system_messages.clone())
            .build_for_test();

        let state = HttpAppState::new(services)
            .with_session_file_application(Some(session_file_application));

        // Sanity: the session exists and the bots resolve.
        assert!(
            state
                .services
                .session_management
                .get(&sid)
                .await
                .unwrap()
                .is_some(),
            "seed session not found"
        );

        TestApp {
            state,
            bot_a_token: "token-a".into(),
            bot_b_token: "token-b".into(),
            system_messages,
            bot_a: "bot-a".into(),
            bot_b: "bot-b".into(),
            sid,
        }
    }

    fn auth_request(
        method: Method,
        uri: &str,
        token: &str,
        body: Option<Vec<u8>>,
    ) -> Request<Body> {
        let builder = Request::builder()
            .method(method)
            .uri(uri)
            .header(header::AUTHORIZATION, format!("Bearer {token}"));
        if let Some(b) = body {
            builder
                .header(header::CONTENT_TYPE, "application/json")
                .body(Body::from(b))
                .unwrap()
        } else {
            builder.body(Body::empty()).unwrap()
        }
    }

    async fn send(
        app: &TestApp,
        req: Request<Body>,
    ) -> (StatusCode, serde_json::Value, Option<HeaderValue>) {
        let router = build_api_router(app.state.clone());
        let resp = router.oneshot(req).await.expect("router oneshot");
        let status = resp.status();
        let cd = resp
            .headers()
            .get(header::CONTENT_DISPOSITION)
            .cloned();
        let bytes = to_bytes(resp.into_body(), usize::MAX).await.expect("body bytes");
        let json: serde_json::Value = if bytes.is_empty() {
            serde_json::Value::Null
        } else {
            serde_json::from_slice(&bytes).unwrap_or(serde_json::Value::Null)
        };
        (status, json, cd)
    }

    fn post_json(
        app: &TestApp,
        uri: &str,
        token: &str,
        body: serde_json::Value,
    ) -> Request<Body> {
        let _ = app;
        auth_request(
            Method::POST,
            uri,
            token,
            Some(serde_json::to_vec(&body).unwrap()),
        )
    }

    fn put_bytes(app: &TestApp, uri: &str, token: &str, body: Vec<u8>) -> Request<Body> {
        let _ = app;
        let builder = Request::builder()
            .method(Method::PUT)
            .uri(uri)
            .header(header::AUTHORIZATION, format!("Bearer {token}"))
            .header(header::CONTENT_TYPE, "application/octet-stream")
            .header(header::CONTENT_LENGTH, body.len().to_string());
        builder.body(Body::from(body)).unwrap()
    }

    // ------------------- Tests -------------------

    #[tokio::test]
    async fn three_stage_upload_complete_download_roundtrip() {
        let app = build_test_app().await;

        // 1. Prepare
        let prepare_uri = format!("/sessions/{}/files", app.sid);
        let req = post_json(
            &app,
            &prepare_uri,
            &app.bot_a_token,
            json!({
                "file_name": "hello.txt",
                "size": 5u64,
                "mime_type": "text/plain",
            }),
        );
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::CREATED, "prepare body: {body:?}");
        let file_id = body
            .get("file_id")
            .and_then(|v| v.as_str())
            .expect("file_id in prepare response")
            .to_string();
        assert!(!file_id.is_empty());

        // For the local proxy backend, FakeStoragePlugin returns ProxyViaBcs,
        // so the service synthesizes a single-part URL (mode=single).
        assert_eq!(
            body.get("mode").and_then(|v| v.as_str()),
            Some("single")
        );

        // 2. Upload (single part)
        let upload_uri = format!(
            "/sessions/{}/files/{}/content",
            app.sid, file_id
        );
        let req = put_bytes(&app, &upload_uri, &app.bot_a_token, b"hello".to_vec());
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::ACCEPTED, "upload body: {body:?}");

        // 3. Complete
        let complete_uri = format!(
            "/sessions/{}/files/{}/complete",
            app.sid, file_id
        );
        let req = post_json(&app, &complete_uri, &app.bot_a_token, json!({}));
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK, "complete body: {body:?}");
        assert_eq!(
            body.get("status").and_then(|v| v.as_str()),
            Some("Ready")
        );
        assert_eq!(
            body.get("file_id").and_then(|v| v.as_str()),
            Some(file_id.as_str())
        );
        assert_eq!(
            body.get("size").and_then(|v| v.as_u64()),
            Some(5)
        );

        // 4. Download — local backend streams via get_stream, no 302.
        let download_uri = format!(
            "/sessions/{}/files/{}/content",
            app.sid, file_id
        );
        let req = auth_request(
            Method::GET,
            &download_uri,
            &app.bot_a_token,
            None,
        );
        let (status, _body, cd) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK);
        assert!(
            cd.is_some(),
            "expected Content-Disposition on streamed download"
        );
        let cd = cd.unwrap().to_str().unwrap().to_string();
        assert!(cd.contains("attachment"), "cd: {cd}");
        assert!(cd.contains("hello.txt"), "cd: {cd}");
    }

    #[tokio::test]
    async fn capabilities_route_not_shadowed_by_file_id() {
        // Build the router then call GET /sessions/s1/files/capabilities with a
        // known bot member. The static segment MUST resolve to the
        // `capabilities` handler returning a CapabilitiesView JSON body — not
        // be treated as `file_id = "capabilities"`.
        let app = build_test_app().await;
        let uri = format!("/sessions/{}/files/capabilities", app.sid);
        let req = auth_request(Method::GET, &uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK, "capabilities body: {body:?}");
        assert!(
            body.get("storage").is_some(),
            "expected CapabilitiesView JSON: {body:?}"
        );
        assert_eq!(
            body.get("presign_upload").and_then(|v| v.as_bool()),
            Some(false)
        );
        assert_eq!(
            body.get("inline_view").and_then(|v| v.as_bool()),
            Some(true),
            "expected inline_view in capabilities: {body:?}"
        );
    }

    #[tokio::test]
    async fn delete_ready_is_204_and_idempotent() {
        let app = build_test_app().await;

        // Prepare + upload + complete a file owned by bot-a.
        let (file_id, _) = upload_complete(&app, "del.txt", b"bye").await;

        // First delete -> 204.
        let uri = format!("/sessions/{}/files/{}", app.sid, file_id);
        let req = auth_request(Method::DELETE, &uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::NO_CONTENT, "delete body: {body:?}");

        // Repeat delete (idempotent) -> 204. Even though the row is gone, the
        // service's `delete_file` returns Ok(()) for absent rows.
        let req = auth_request(Method::DELETE, &uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::NO_CONTENT, "repeat delete body: {body:?}");
    }

    #[tokio::test]
    async fn delete_someone_else_file_is_403() {
        // bot-a uploads, bot-b attempts to delete — bot-b is a participant but
        // does not own the file and is neither session_creator nor driver_bot.
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "owned.txt", b"x").await;

        let uri = format!("/sessions/{}/files/{}", app.sid, file_id);
        let req = auth_request(Method::DELETE, &uri, &app.bot_b_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(
            status,
            StatusCode::FORBIDDEN,
            "expected 403 forbidding bot-b delete, body: {body:?}"
        );
    }

    #[tokio::test]
    async fn share_mint_then_consume() {
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "share.txt", b"s").await;

        // Mint share token.
        let mint_uri = format!("/sessions/{}/files/{}/share", app.sid, file_id);
        let req = post_json(&app, &mint_uri, &app.bot_a_token, json!({}));
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::CREATED, "share mint body: {body:?}");
        let token = body
            .get("share_token")
            .and_then(|v| v.as_str())
            .expect("share_token in mint response")
            .to_string();
        assert!(!token.is_empty());

        // Consume via shared_file_meta — 200 with file DTO, no session_id in response.
        let meta_uri = format!("/sessions/shared-file?token={}", token);
        let req = auth_request(Method::GET, &meta_uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK, "share consume body: {body:?}");
        assert_eq!(
            body.get("file_id").and_then(|v| v.as_str()),
            Some(file_id.as_str())
        );
        assert_eq!(
            body.get("status").and_then(|v| v.as_str()),
            Some("Ready")
        );
        // Meta response must NOT contain session_id.
        assert!(
            body.get("session_id").is_none(),
            "shared-file meta response must not expose session_id: {body:?}"
        );

        // Consume via shared_file_content — token-only (no sid, no member
        // auth), local backend streams with Content-Disposition.
        let content_uri = format!("/sessions/shared-file/content?token={}", token);
        let req = auth_request(Method::GET, &content_uri, &app.bot_a_token, None);
        let (status, _body, cd) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK, "share content body: {_body:?}");
        let cd = cd.expect("content-disposition on shared-file content");
        let s = cd.to_str().unwrap();
        assert!(s.contains("attachment"), "cd: {s}");
        assert!(s.contains("share.txt"), "cd: {s}");
    }

    #[tokio::test]
    async fn shared_file_show_true_uses_inline_disposition() {
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "share.txt", b"s").await;

        // Mint share token (verbatim steps from share_mint_then_consume).
        let mint_uri = format!("/sessions/{}/files/{}/share", app.sid, file_id);
        let req = post_json(&app, &mint_uri, &app.bot_a_token, json!({}));
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::CREATED, "share mint body: {body:?}");
        let token = body
            .get("share_token")
            .and_then(|v| v.as_str())
            .expect("share_token in mint response")
            .to_string();

        // Consume shared-file content with show=true → inline disposition.
        let content_uri = format!("/sessions/shared-file/content?token={}&show=true", token);
        let req = auth_request(Method::GET, &content_uri, &app.bot_a_token, None);
        let (status, _body, cd) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK);
        let cd = cd.expect("content-disposition on shared-file content");
        let s = cd.to_str().unwrap();
        assert!(s.contains("inline"), "shared-file show=true must be inline, got: {s}");
        assert!(s.contains("share.txt"), "cd: {s}");
    }

    #[tokio::test]
    async fn shared_file_meta_no_token_is_401() {
        let app = build_test_app().await;
        let uri = "/sessions/shared-file";
        let req = auth_request(Method::GET, uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(
            status,
            StatusCode::UNAUTHORIZED,
            "expected 401 for missing token, body: {body:?}"
        );
        assert_eq!(
            body.get("error").and_then(|v| v.as_str()),
            Some("UNAUTHORIZED")
        );
    }

    #[tokio::test]
    async fn shared_file_content_no_token_is_401() {
        // Guards the *content* static route wiring: no token ⇒ 401 from the
        // shared-file handler, not 404 from the `/sessions/{sid}` param route.
        let app = build_test_app().await;
        let uri = "/sessions/shared-file/content";
        let req = auth_request(Method::GET, uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(
            status,
            StatusCode::UNAUTHORIZED,
            "expected 401 for missing token on content, body: {body:?}"
        );
    }

    #[tokio::test]
    async fn share_consume_expired_token_is_404() {
        // Mint a valid token, then construct a clone with `exp` in the past via
        // the domain share encode function. Consume must return uniform 404 —
        // no 422/410 leakage that reveals the token was expired.
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "share-exp.txt", b"e").await;

        let mint_uri = format!("/sessions/{}/files/{}/share", app.sid, file_id);
        let req = post_json(&app, &mint_uri, &app.bot_a_token, json!({}));
        let (_status, body, _) = send(&app, req).await;
        let valid_token = body
            .get("share_token")
            .and_then(|v| v.as_str())
            .unwrap()
            .to_string();

        // Re-encode an expired token with the same file_id using the app's share secret.
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs();
        let expired_token = bcs_domain::share_token_encode(
            &bcs_domain::ShareTokenPayload {
                v: 1,
                file_id: file_id.clone(),
                exp: now.saturating_sub(10),
            },
            b"test-secret-32-bytes-0123456789",
        );
        assert_ne!(valid_token, expired_token);

        let meta_uri = format!("/sessions/shared-file?token={}", expired_token);
        let req = auth_request(Method::GET, &meta_uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(
            status,
            StatusCode::NOT_FOUND,
            "expected uniform 404 for expired share token, got {status}; body: {body:?}",
        );
        assert_eq!(
            body.get("error").and_then(|v| v.as_str()),
            Some("NOT_FOUND")
        );
    }

    #[tokio::test]
    async fn share_consume_tampered_token_is_404() {
        // Mint a valid token, tamper one character, consume must return uniform
        // 404 — no 400/401 leakage that reveals the token was tampered.
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "share-tamper.txt", b"t").await;

        let mint_uri = format!("/sessions/{}/files/{}/share", app.sid, file_id);
        let req = post_json(&app, &mint_uri, &app.bot_a_token, json!({}));
        let (_status, body, _) = send(&app, req).await;
        let token = body
            .get("share_token")
            .and_then(|v| v.as_str())
            .unwrap()
            .to_string();

        let mut chars: Vec<char> = token.chars().collect();
        let idx = chars.len() - 1;
        let last = chars[idx];
        chars[idx] = if last == 'a' { 'b' } else { 'a' };
        let tampered: String = chars.into_iter().collect();

        let meta_uri = format!("/sessions/shared-file?token={}", tampered);
        let req = auth_request(Method::GET, &meta_uri, &app.bot_a_token, None);
        let (status, body, _) = send(&app, req).await;
        assert_eq!(
            status,
            StatusCode::NOT_FOUND,
            "expected uniform 404 for tampered share token, got {status}; body: {body:?}",
        );
        assert_eq!(
            body.get("error").and_then(|v| v.as_str()),
            Some("NOT_FOUND")
        );
    }

    #[tokio::test]
    async fn local_download_streams_with_content_disposition() {
        // Build a non-multipart upload, complete, and verify the GET response
        // carries Content-Disposition: attachment; filename="...".
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "disp.txt", b"abc").await;

        let uri = format!(
            "/sessions/{}/files/{}/content",
            app.sid, file_id
        );
        let req = auth_request(Method::GET, &uri, &app.bot_a_token, None);
        let (status, _body, cd) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK);
        let cd = cd.expect("content-disposition header");
        let s = cd.to_str().unwrap();
        assert!(s.contains("attachment"), "cd: {s}");
        assert!(s.contains("disp.txt"), "cd: {s}");
    }

    #[tokio::test]
    async fn local_download_show_true_uses_inline_disposition() {
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "view.txt", b"abc").await;
        let uri = format!("/sessions/{}/files/{}/content?show=true", app.sid, file_id);
        let req = auth_request(Method::GET, &uri, &app.bot_a_token, None);
        let (status, _body, cd) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK);
        let cd = cd.expect("content-disposition header");
        let s = cd.to_str().unwrap();
        assert!(s.contains("inline"), "expected inline disposition for show=true, got: {s}");
        assert!(s.contains("view.txt"), "filename must still be present: {s}");
    }

    #[tokio::test]
    async fn local_download_show_false_and_absent_still_attach() {
        let app = build_test_app().await;
        let (file_id, _) = upload_complete(&app, "dl.txt", b"abc").await;
        for q in &["?show=false", ""] {
            let uri = format!("/sessions/{}/files/{}/content{}", app.sid, file_id, q);
            let req = auth_request(Method::GET, &uri, &app.bot_a_token, None);
            let (status, _body, cd) = send(&app, req).await;
            assert_eq!(status, StatusCode::OK);
            let s = cd.expect("content-disposition").to_str().unwrap().to_string();
            assert!(s.contains("attachment"), "absent/show=false must attach: {s}");
            assert!(s.contains("dl.txt"), "cd: {s}");
        }
    }

    #[tokio::test]
    async fn upload_accepts_large_chunked_body() {
        // Regression: the proxy `PUT .../content` route must NOT be subject to
        // axum's default 2 MiB body limit, and must accept a chunked upload
        // (no Content-Length header) — which is what the CLI sends via
        // `reqwest::Body::wrap_stream`. Before the fix this returned
        // 413 "Failed to buffer the request body: length limit exceeded".
        //
        // Use a 3 MiB body (>2 MiB default limit) and a max_size large enough
        // to prepare it. The body is sent as a stream with no Content-Length,
        // exercising the service's `content_length == 0` (unknown) path that
        // relies on the backend's per-chunk cap.
        let app = build_test_app_with_max_size(5 * 1024 * 1024).await;
        let size: u64 = 3 * 1024 * 1024;

        // 1. Prepare
        let prepare_uri = format!("/sessions/{}/files", app.sid);
        let req = post_json(
            &app,
            &prepare_uri,
            &app.bot_a_token,
            json!({ "file_name": "big.bin", "size": size, "mime_type": "application/octet-stream" }),
        );
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::CREATED, "prepare body: {body:?}");
        let file_id = body.get("file_id").and_then(|v| v.as_str()).unwrap().to_string();
        assert_eq!(body.get("mode").and_then(|v| v.as_str()), Some("single"));

        // 2. Upload — chunked (no Content-Length), 3 MiB body.
        let upload_uri = format!("/sessions/{}/files/{}/content", app.sid, file_id);
        let payload = Bytes::from(vec![0u8; size as usize]);
        let stream = futures::stream::once(async move { Ok::<Bytes, std::io::Error>(payload) });
        let req = Request::builder()
            .method(Method::PUT)
            .uri(&upload_uri)
            .header(header::AUTHORIZATION, format!("Bearer {}", app.bot_a_token))
            .header(header::CONTENT_TYPE, "application/octet-stream")
            // NOTE: deliberately NO Content-Length — chunked transfer.
            .body(Body::from_stream(stream))
            .unwrap();
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::ACCEPTED, "upload body: {body:?}");

        // 3. Complete — backend-reported size must equal the 3 MiB prepared.
        let complete_uri = format!("/sessions/{}/files/{}/complete", app.sid, file_id);
        let req = post_json(&app, &complete_uri, &app.bot_a_token, json!({}));
        let (status, body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::OK, "complete body: {body:?}");
        assert_eq!(body.get("status").and_then(|v| v.as_str()), Some("Ready"));
        assert_eq!(body.get("size").and_then(|v| v.as_u64()), Some(size));
    }

    #[tokio::test]
    async fn complete_upload_fires_generic_notification_to_other_bots() {
        let app = build_test_app().await;
        // bot-a uploads; the session also has bot-b, so receivers must be [bot-b].
        let (file_id, _status) = upload_complete(&app, "hello.txt", b"hello").await;

        // The download link in the notification is a no-auth share link (15-day
        // TTL) instead of the authenticated content endpoint.
        let expected_prefix = format!(
            "Bot test-bot 上传了一个文件 hello.txt ({file_id}，5 B)，下载链接：",
        );
        let expected_share_prefix =
            "http://test.local/sessions/shared-file/content?token=";

        let notifications = app.system_messages.notifications.lock().await;
        assert_eq!(notifications.len(), 1, "expected exactly one system message");
        match &notifications[0] {
            SystemMessageEvent::GenericNotification {
                group_id,
                message,
                receivers,
            } => {
                assert_eq!(group_id, "g1");
                assert!(
                    message.starts_with(&expected_prefix),
                    "unexpected message: {message}",
                );
                assert!(
                    message[expected_prefix.len()..].starts_with(expected_share_prefix),
                    "expected a share link, got: {message}",
                );
                let receiver_ids: Vec<String> =
                    receivers.iter().map(|p| p.bot_uuid.clone()).collect();
                assert_eq!(receiver_ids, vec!["bot-b".to_string()]);
            }
            other => panic!("expected GenericNotification, got {other:?}"),
        }
    }

    #[tokio::test]
    async fn complete_upload_failure_does_not_notify() {
        let app = build_test_app().await;
        // Complete a non-existent file_id -> 404; no system message.
        let uri = format!("/sessions/{}/files/nope/complete", app.sid);
        let req = post_json(&app, &uri, &app.bot_a_token, json!({}));
        let (status, _body, _) = send(&app, req).await;
        assert_eq!(status, StatusCode::NOT_FOUND);
        let notifications = app.system_messages.notifications.lock().await;
        assert!(notifications.is_empty(), "no notify on failed complete");
    }

    // ------------------- Internal test helpers -------------------

    /// Run the full prepare→upload→complete sequence and return the file_id
    /// plus the file's status slug. Uploads as bot-a (the session's driver).
    async fn upload_complete(app: &TestApp, name: &str, bytes: &[u8]) -> (String, FileStatus) {
        // Prepare
        let prepare_uri = format!("/sessions/{}/files", app.sid);
        let req = post_json(
            &app,
            &prepare_uri,
            &app.bot_a_token,
            json!({
                "file_name": name,
                "size": bytes.len() as u64,
                "mime_type": "text/plain",
            }),
        );
        let (status, body, _) = send(app, req).await;
        assert_eq!(status, StatusCode::CREATED, "prepare body: {body:?}");
        let file_id = body
            .get("file_id")
            .and_then(|v| v.as_str())
            .unwrap()
            .to_string();

        // Upload (single part)
        let upload_uri = format!(
            "/sessions/{}/files/{}/content",
            app.sid, file_id
        );
        let req = put_bytes(app, &upload_uri, &app.bot_a_token, bytes.to_vec());
        let (status, body, _) = send(app, req).await;
        assert_eq!(status, StatusCode::ACCEPTED, "upload body: {body:?}");

        // Complete
        let complete_uri = format!(
            "/sessions/{}/files/{}/complete",
            app.sid, file_id
        );
        let req = post_json(&app, &complete_uri, &app.bot_a_token, json!({}));
        let (status, body, _) = send(app, req).await;
        assert_eq!(status, StatusCode::OK, "complete body: {body:?}");

        let status_slug = body
            .get("status")
            .and_then(|v| v.as_str())
            .unwrap()
            .to_string();
        let file_status = match status_slug.as_str() {
            "Ready" => FileStatus::Ready,
            "Pending" => FileStatus::Pending,
            "Deleting" => FileStatus::Deleting,
            _ => FileStatus::Failed,
        };
        (file_id, file_status)
    }

}

//! Transport-neutral OpenAPI V1 session-file application contract.

use async_trait::async_trait;
use bcs_storage_api::ByteStream;
use serde::{Deserialize, Serialize};

use super::{ApplicationError, AuthenticatedCaller, DeleteResult};

/// Default time-to-live (15 days) for the no-auth share link minted when an
/// upload completes. The system-message download URL points at this share link.
pub const UPLOAD_COMPLETION_SHARE_TTL_SECONDS: u64 = 15 * 86_400;

/// Builds internal-collaboration download URLs for session files.
///
/// The upload-completion notification links to a share link instead of the
/// authenticated content endpoint so message receivers (including other bots)
/// can fetch the file without credentials. Core logic stays transport-agnostic:
/// the concrete public-facing base is supplied by the delivery adapter that
/// implements this trait.
pub trait SessionFileInternalContentUrlProjector: Send + Sync {
    /// Returns the full public URL for consuming the shared file content
    /// behind `token`.
    fn shared_content_url(&self, token: &str) -> String;
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SessionFileActorKind {
    Human,
    Bot,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SessionFileStatus {
    Pending,
    Ready,
    Deleting,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionFileActor {
    pub actor_kind: SessionFileActorKind,
    pub actor_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionFileView {
    pub file_id: String,
    pub session_id: String,
    pub file_name: String,
    pub mime_type: String,
    pub size: u64,
    pub sha256: Option<String>,
    pub owner: SessionFileActor,
    pub storage_backend: String,
    pub status: SessionFileStatus,
    pub created_at: u64,
    pub updated_at: u64,
}

#[derive(Debug, Clone)]
pub struct PrepareSessionFile {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_name: String,
    pub size: u64,
    pub mime_type: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PrepareSessionFileResult {
    pub file: SessionFileView,
    /// Existing upload target shape. Delivery adapters project only BCN proxy
    /// URLs and leave direct storage presigned URLs untouched.
    pub upload_target: serde_json::Value,
    pub expires_at: u64,
    pub proxy_upload: bool,
}

pub struct UploadSessionFileContent {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
    pub part_number: Option<u16>,
    pub body: ByteStream,
    pub content_length: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UploadSessionFileResult {
    pub file_id: String,
    pub status: SessionFileStatus,
}

#[derive(Debug, Clone)]
pub struct CompleteSessionFile {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
}

#[derive(Debug, Clone)]
pub struct DeleteSessionFile {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
}

#[derive(Debug, Clone)]
pub struct GetSessionFile {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
}

#[derive(Debug, Clone)]
pub struct ListSessionFiles {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub prefix: Option<String>,
    pub status: Option<SessionFileStatus>,
    pub limit: u32,
    pub offset: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionFilePage {
    pub items: Vec<SessionFileView>,
    pub total: u64,
}

#[derive(Debug, Clone)]
pub struct DownloadSessionFile {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
    pub show: bool,
}

#[derive(Debug, Clone)]
pub struct ShareSessionFile {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
    pub ttl_seconds: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ShareSessionFileResult {
    pub share_token: String,
    pub expires_at: u64,
}

#[derive(Debug, Clone)]
pub struct DownloadSharedSessionFile {
    pub token: String,
    pub show: bool,
}

/// URL-only download request: resolves the presigned content address without
/// opening a byte stream. Serves fetch-style consumers whose browser cannot
/// read a cross-origin redirect chain (a cross-origin redirect away from an
/// already cross-origin hop serializes `Origin: null`, which storage CORS
/// allowlists reject) — the JSON body is not subject to that limitation.
#[derive(Debug, Clone)]
pub struct DownloadSessionFileUrl {
    pub caller: AuthenticatedCaller,
    pub session_id: String,
    pub file_id: String,
    pub show: bool,
}

/// Presigned content address. `expires_at` is the storage ticket's expiry
/// (unix seconds); consumers should fetch the bytes themselves, no cookies.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionFileUrlView {
    pub url: String,
    pub expires_at: u64,
}

/// Fully authorized content outcome. Streaming is returned directly so the
/// HTTP adapter never needs an authorization-bypassing second lookup.
pub enum SessionFileContent {
    Redirect {
        download_url: String,
        expires_at: u64,
    },
    Stream {
        file: SessionFileView,
        body: ByteStream,
        inline: bool,
    },
}

#[async_trait]
pub trait SessionFileApplicationService: Send + Sync {
    async fn prepare(
        &self,
        command: PrepareSessionFile,
    ) -> Result<PrepareSessionFileResult, ApplicationError>;

    async fn upload_content(
        &self,
        command: UploadSessionFileContent,
    ) -> Result<UploadSessionFileResult, ApplicationError>;

    async fn complete(
        &self,
        command: CompleteSessionFile,
    ) -> Result<SessionFileView, ApplicationError>;

    async fn delete(&self, command: DeleteSessionFile) -> Result<DeleteResult, ApplicationError>;

    async fn get(&self, command: GetSessionFile) -> Result<SessionFileView, ApplicationError>;

    async fn list(&self, command: ListSessionFiles) -> Result<SessionFilePage, ApplicationError>;

    async fn download(
        &self,
        command: DownloadSessionFile,
    ) -> Result<SessionFileContent, ApplicationError>;

    /// Same admission as `download`, but hands back the presigned address as
    /// JSON instead of a 302/byte stream. Returns `NotFound` when the storage
    /// backend streams directly and has no external address to hand out.
    async fn download_url(
        &self,
        command: DownloadSessionFileUrl,
    ) -> Result<SessionFileUrlView, ApplicationError>;

    async fn share(
        &self,
        command: ShareSessionFile,
    ) -> Result<ShareSessionFileResult, ApplicationError>;

    async fn download_shared(
        &self,
        command: DownloadSharedSessionFile,
    ) -> Result<SessionFileContent, ApplicationError>;
}

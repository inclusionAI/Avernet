//! OpenAPI V1 session-file application facade.

use std::sync::Arc;

use async_trait::async_trait;
use bcs_domain::{
    ActorKind, ActorRef, FileStatus, Participant, Session, SessionFile, SystemMessageEvent,
};
use bcs_service_api::application::session::SessionManagementService;
use bcs_service_api::application::session_files::{
    DeleteFileCommand, PrepareUploadCommand, SessionFileService as LegacySessionFileService,
    SessionFileUseCaseError, ShareMintCommand,
};
use bcs_service_api::application::v1::{
    ApplicationError, AuthenticatedCaller, CompleteSessionFile, DeleteResult,
    DeleteSessionFile, DownloadSessionFile, DownloadSessionFileUrl,
    DownloadSharedSessionFile, GetSessionFile,
    IdentityPolicy, ListSessionFiles, PrepareSessionFile, PrepareSessionFileResult,
    Principal, resolve_authorized_principal, SessionFileActor, SessionFileActorKind,
    SessionFileApplicationService, SessionFileContent,
    SessionFileInternalContentUrlProjector, SessionFilePage, SessionFileStatus,
    SessionFileUrlView, SessionFileView, ShareSessionFile, ShareSessionFileResult,
    UPLOAD_COMPLETION_SHARE_TTL_SECONDS, UploadSessionFileContent,
    UploadSessionFileResult, select_principal,
};
use bcs_service_api::port::bot_authority::BotAuthorityPort;
use bcs_service_api::{
    BotRegistryCoreService, GroupCoreService, ServiceError, SystemMessageService,
};

pub struct SessionFileApplicationServiceImpl {
    files: Arc<dyn LegacySessionFileService>,
    bot_authority: Option<Arc<dyn BotAuthorityPort>>,
    sessions: Arc<dyn SessionManagementService>,
    groups: Arc<dyn GroupCoreService>,
    registry: Arc<dyn BotRegistryCoreService>,
    system_message: Arc<dyn SystemMessageService>,
    internal_content_projector: Arc<dyn SessionFileInternalContentUrlProjector>,
}

impl SessionFileApplicationServiceImpl {
    pub fn new(
        files: Arc<dyn LegacySessionFileService>,
        sessions: Arc<dyn SessionManagementService>,
        groups: Arc<dyn GroupCoreService>,
        registry: Arc<dyn BotRegistryCoreService>,
        system_message: Arc<dyn SystemMessageService>,
        internal_content_projector: Arc<dyn SessionFileInternalContentUrlProjector>,
    ) -> Self {
        Self {
            files,
            bot_authority: None,
            sessions,
            groups,
            registry,
            system_message,
            internal_content_projector,
        }
    }

    /// Wire the authority hook (bot-authority plan Task 6.3).
    pub fn with_bot_authority_hook(
        mut self,
        bot_authority: Arc<dyn BotAuthorityPort>,
    ) -> Self {
        self.bot_authority = Some(bot_authority);
        self
    }

    /// The wired authority hook; failing to wire one is a
    /// composition error and must fail closed (never deny-as-Ok).
    fn authority(&self) -> Result<&dyn BotAuthorityPort, ApplicationError> {
        self.bot_authority
            .as_deref()
            .ok_or_else(|| {
                ApplicationError::internal(
                    "bot authority hook is not wired",
                )
            })
    }

    /// Row 7 Human→Bot control leg: a live `can_manage`
    /// edge; the historical `created_by` no longer
    /// authorizes anything here.
    async fn human_controls_bot(
        &self,
        user_id: &str,
        bot_id: &str,
    ) -> Result<bool, ApplicationError> {
        match self.authority()?.can_manage(user_id, bot_id).await {
            Ok(result) => Ok(result),
            Err(ServiceError::Forbidden(message)) => {
                Err(ApplicationError::forbidden(message))
            }
            Err(other) => Err(ApplicationError::internal(format!(
                "bot authority lookup failed: {other}"
            ))),
        }
    }

    /// Row 7: replaces the claim-local `HumanOrOwnedBot`
    /// selection with the live-edge resolver for the
    /// authenticated Bot; pure Bot / pure Human credentials
    /// keep their existing selection.
    async fn resolve_principal(
        &self,
        caller: &AuthenticatedCaller,
    ) -> Result<Principal, ApplicationError> {
        match &caller.bot {
            Some(bot) => {
                resolve_authorized_principal(
                    caller,
                    IdentityPolicy::HumanOrAuthorizedBot {
                        bot_id: bot.bot_uuid.clone(),
                    },
                    self.authority()?,
                )
                .await
            }
            None => select_principal(caller, IdentityPolicy::HumanOrOwnedBot),
        }
    }

    async fn load_member(
        &self,
        caller: &AuthenticatedCaller,
        session_id: &str,
    ) -> Result<(Principal, Session), ApplicationError> {
        let principal = self.resolve_principal(caller).await?;
        let session = self
            .sessions
            .get(session_id)
            .await
            .map_err(map_session_error)?
            .ok_or_else(|| {
                ApplicationError::not_found(
                    "session_not_found",
                    format!("Session '{session_id}' was not found"),
                )
            })?;
        self.groups
            .try_get(&session.group_id)
            .await
            .map_err(map_service_error)?
            .ok_or_else(|| {
                ApplicationError::not_found(
                    "group_not_found",
                    format!("Group '{}' was not found", session.group_id),
                )
            })?;
        if !self.is_member(&principal, &session).await? {
            return Err(ApplicationError::forbidden(
                "The effective Actor is not a Session Participant",
            ));
        }
        Ok((principal, session))
    }

    async fn is_member(
        &self,
        principal: &Principal,
        session: &Session,
    ) -> Result<bool, ApplicationError> {
        let actor_id = principal.actor_id();
        if session.participants.iter().any(|participant| {
            participant.bot_uuid == actor_id
                && match principal {
                    Principal::Human(_) => participant.is_human(),
                    Principal::Bot(_) => participant.is_bot(),
                }
        }) {
            return Ok(true);
        }
        let Principal::Human(human) = principal else {
            return Ok(false);
        };
        // Row 7 membership leg: the Human is a member
        // through a participant Bot it CURRENTLY
        // controls (live `can_manage` per participant,
        // never a creator-list whitelist).
        for participant in session.participants.iter().filter(|p| p.is_bot()) {
            if self
                .human_controls_bot(&human.subject.id, &participant.bot_uuid)
                .await?
            {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Identity expansion for the legacy delegate contract
    /// (`caller_identities = [caller.actor_id] + controlled bot
    /// UUIDs`, row 7). The controlled-bot legs are the CURRENT
    /// `can_manage` edges: a Human's expansion is itself plus
    /// the Session's Bot participants it currently controls
    /// (preserving the Session-rights boundary of the legacy
    /// delegate, row 19 — the delegate's own rules are
    /// unchanged). `extra` appends one user-specified actor
    /// (e.g. a file owner) with the same live-control check.
    async fn caller_identities_with_extra(
        &self,
        principal: &Principal,
        session: Option<&Session>,
        extra: Option<&str>,
    ) -> Result<Vec<String>, ApplicationError> {
        match principal {
            Principal::Bot(bot) => Ok(vec![bot.bot_uuid.clone()]),
            Principal::Human(human) => {
                let mut identities = vec![principal.actor_id()];
                let mut candidates: Vec<String> = session
                    .map(|session| {
                        session
                            .participants
                            .iter()
                            .filter(|participant| participant.is_bot())
                            .map(|participant| participant.bot_uuid.clone())
                            .collect()
                    })
                    .unwrap_or_default();
                if let Some(extra) = extra {
                    if !candidates.iter().any(|id| id == extra) {
                        candidates.push(extra.to_string());
                    }
                }
                for candidate in candidates {
                    if self
                        .human_controls_bot(&human.subject.id, &candidate)
                        .await?
                    {
                        identities.push(candidate);
                    }
                }
                identities.sort();
                identities.dedup();
                Ok(identities)
            }
        }
    }


    async fn ensure_upload_mutation(
        &self,
        principal: &Principal,
        file: &SessionFile,
    ) -> Result<(), ApplicationError> {
        if file.owner.actor_id == principal.actor_id() {
            return Ok(());
        }
        let Principal::Human(human) = principal else {
            return Err(upload_owner_mismatch());
        };
        if file.owner.actor_kind != ActorKind::Bot {
            return Err(upload_owner_mismatch());
        }
        // Row 7 mutation leg: a Human may mutate a file
        // owned by a Bot it CURRENTLY controls (live
        // `can_manage`); the historical `created_by` no
        // longer authorizes.
        let controlled = self
            .human_controls_bot(&human.subject.id, &file.owner.actor_id)
            .await?;
        if controlled {
            Ok(())
        } else {
            Err(upload_owner_mismatch())
        }
    }

    async fn authorized_file(
        &self,
        caller: &AuthenticatedCaller,
        session_id: &str,
        file_id: &str,
        mutation: bool,
    ) -> Result<(Principal, Session, SessionFile), ApplicationError> {
        let (principal, session) = self.load_member(caller, session_id).await?;
        let file = self
            .files
            .get(session_id, file_id)
            .await
            .map_err(map_file_error)?;
        if mutation {
            self.ensure_upload_mutation(&principal, &file).await?;
        }
        Ok((principal, session, file))
    }

    async fn content(
        &self,
        session_id: &str,
        file_id: &str,
        show: bool,
    ) -> Result<SessionFileContent, ApplicationError> {
        let (file, route) = self
            .files
            .download_route(session_id, file_id, None, show)
            .await
            .map_err(map_file_error)?;
        if let Some(ticket) = route.presign {
            return Ok(SessionFileContent::Redirect {
                download_url: ticket.download_url,
                expires_at: ticket.expires_at,
            });
        }
        let (_, body) = self
            .files
            .get_stream(session_id, file_id)
            .await
            .map_err(map_file_error)?;
        Ok(SessionFileContent::Stream {
            file: project_file(file),
            body,
            inline: show,
        })
    }

    /// Mints a no-auth share link for the just-completed file and returns the
    /// public shared-content URL to embed in the upload-completion notification.
    /// Returns `None` on any failure (logged) so the caller can skip the
    /// notification instead of sending an unusable link.
    async fn mint_completion_share_url(
        &self,
        principal: &Principal,
        session: &Session,
        file: &SessionFile,
    ) -> Option<String> {
        // The identity expansion is a live-control set:
        // the Session's Bot participants the Human
        // CURRENTLY controls (row 7).
        let caller_identities = match self
            .caller_identities_with_extra(principal, Some(session), None)
            .await
        {
            Ok(identities) => identities,
            Err(error) => {
                tracing::warn!(
                    session_id = %session.id,
                    file_id = %file.file_id,
                    error = %error,
                    "failed to resolve caller identities for upload completion share link",
                );
                return None;
            }
        };
        match self
            .files
            .share_mint(ShareMintCommand {
                session_id: session.id.clone(),
                file_id: file.file_id.clone(),
                caller: actor_ref(principal),
                ttl_seconds: Some(UPLOAD_COMPLETION_SHARE_TTL_SECONDS),
                caller_identities,
                session_participants: session
                    .participants
                    .iter()
                    .map(|participant| participant.bot_uuid.clone())
                    .collect(),
            })
            .await
        {
            Ok(result) => Some(
                self.internal_content_projector
                    .shared_content_url(&result.share_token),
            ),
            Err(error) => {
                tracing::warn!(
                    session_id = %session.id,
                    file_id = %file.file_id,
                    error = %error,
                    "failed to mint share link for upload completion notification",
                );
                None
            }
        }
    }

    async fn notify_completed(
        &self,
        principal: &Principal,
        session: &Session,
        file: &SessionFile,
        content_url: &str,
    ) {
        let (prefix, name) = match principal {
            Principal::Bot(bot) => {
                let name = self
                    .registry
                    .get(&bot.bot_uuid)
                    .await
                    .and_then(|registered| registered.capabilities.name)
                    .unwrap_or_else(|| bot.bot_uuid.clone());
                ("Bot", name)
            }
            Principal::Human(human) => (
                "用户",
                human
                    .subject
                    .display_name
                    .clone()
                    .or_else(|| human.subject.full_name.clone())
                    .unwrap_or_else(|| human.subject.username.clone()),
            ),
        };
        let message = format!(
            "{} {} 上传了一个文件 {} ({}，{})，下载链接：{}",
            prefix,
            name,
            file.file_name,
            file.file_id,
            human_readable_size(file.size),
            content_url,
        );
        let uploader = principal.actor_id();
        let receivers = session
            .participants
            .iter()
            .filter(|participant| participant.is_bot() && participant.bot_uuid != uploader)
            .cloned()
            .collect::<Vec<Participant>>();
        if receivers.is_empty() {
            return;
        }
        let event = SystemMessageEvent::GenericNotification {
            group_id: session.group_id.clone(),
            message,
            receivers,
        };
        if let Err(error) = self
            .system_message
            .notify(&session.group_id, event, &session.id, &session.participants)
            .await
        {
            tracing::warn!(
                session_id = %session.id,
                file_id = %file.file_id,
                error = %error,
                "failed to send best-effort session file completion notification"
            );
        }
    }
}

#[async_trait]
impl SessionFileApplicationService for SessionFileApplicationServiceImpl {
    async fn prepare(
        &self,
        command: PrepareSessionFile,
    ) -> Result<PrepareSessionFileResult, ApplicationError> {
        let (principal, _) = self
            .load_member(&command.caller, &command.session_id)
            .await?;
        let result = self
            .files
            .prepare_upload(PrepareUploadCommand {
                session_id: command.session_id,
                file_name: command.file_name,
                size: command.size,
                mime_type: command.mime_type,
                caller: actor_ref(&principal),
            })
            .await
            .map_err(map_file_error)?;
        Ok(PrepareSessionFileResult {
            file: project_file(result.file),
            upload_target: result.client_target_json,
            expires_at: result.expires_at,
            proxy_upload: result.proxy_upload,
        })
    }

    async fn upload_content(
        &self,
        command: UploadSessionFileContent,
    ) -> Result<UploadSessionFileResult, ApplicationError> {
        self.authorized_file(&command.caller, &command.session_id, &command.file_id, true)
            .await?;
        self.files
            .stream_upload(
                &command.session_id,
                &command.file_id,
                command.part_number,
                command.body,
                command.content_length.unwrap_or(0),
            )
            .await
            .map_err(map_file_error)?;
        Ok(UploadSessionFileResult {
            file_id: command.file_id,
            status: SessionFileStatus::Pending,
        })
    }

    async fn complete(
        &self,
        command: CompleteSessionFile,
    ) -> Result<SessionFileView, ApplicationError> {
        let (principal, session, _) = self
            .authorized_file(&command.caller, &command.session_id, &command.file_id, true)
            .await?;
        let file = self
            .files
            .complete_upload(&command.session_id, &command.file_id)
            .await
            .map_err(map_file_error)?;
        // The system-message download URL points at a no-auth share link instead
        // of the authenticated content endpoint, so every receiver (including
        // other bots) can fetch the file. The link is minted with the
        // upload-completion TTL (15 days). Minting is best-effort: on failure we
        // log and skip the notification rather than advertising a broken link.
        if let Some(share_url) = self
            .mint_completion_share_url(&principal, &session, &file)
            .await
        {
            self.notify_completed(&principal, &session, &file, &share_url)
                .await;
        }
        Ok(project_file(file))
    }

    async fn delete(&self, command: DeleteSessionFile) -> Result<DeleteResult, ApplicationError> {
        let (principal, session) = self
            .load_member(&command.caller, &command.session_id)
            .await?;
        // The delete metadata contract is idempotent (F6): the
        // file may already be gone by the time a retry arrives.
        // The `load_member` gate above still decides whether the
        // CURRENT caller may touch this Session at all; only the
        // "metadata is already absent" fact shortcuts to success.
        // Every other read failure (storage, internal) propagates.
        let file = match self
            .files
            .get(&command.session_id, &command.file_id)
            .await
        {
            Ok(file) => file,
            Err(SessionFileUseCaseError::NotFound(_)) => {
                return Ok(DeleteResult { deleted: true });
            }
            Err(other) => return Err(map_file_error(other)),
        };
        let group = self
            .groups
            .try_get(&session.group_id)
            .await
            .map_err(map_service_error)?
            .ok_or_else(|| {
                ApplicationError::not_found(
                    "group_not_found",
                    format!("Group '{}' was not found", session.group_id),
                )
            })?;
        self.files
            .delete_file(DeleteFileCommand {
                session_id: command.session_id,
                file_id: command.file_id,
                caller: actor_ref(&principal),
                // Identity expansion stays a live-control
                // set: session participants (plus the file
                // owner as an explicit candidate) through
                // the CURRENT `can_manage` edges.
                caller_identities: self
                    .caller_identities_with_extra(
                        &principal,
                        Some(&session),
                        Some(&file.owner.actor_id),
                    )
                    .await?,
                session_creator: session.created_by,
                driver_bot: Some(group.driver_bot),
            })
            .await
            .map_err(map_file_error)?;
        Ok(DeleteResult { deleted: true })
    }

    async fn get(&self, command: GetSessionFile) -> Result<SessionFileView, ApplicationError> {
        self.load_member(&command.caller, &command.session_id)
            .await?;
        self.files
            .get(&command.session_id, &command.file_id)
            .await
            .map(project_file)
            .map_err(map_file_error)
    }

    async fn list(&self, command: ListSessionFiles) -> Result<SessionFilePage, ApplicationError> {
        self.load_member(&command.caller, &command.session_id)
            .await?;
        let page = self
            .files
            .list(
                &command.session_id,
                bcs_service_api::port::repo::SessionFileListParams {
                    prefix: command.prefix,
                    status: command.status.map(domain_status),
                    limit: command.limit,
                    offset: command.offset,
                },
            )
            .await
            .map_err(map_file_error)?;
        Ok(SessionFilePage {
            items: page.items.into_iter().map(project_file).collect(),
            total: page.total,
        })
    }

    async fn download(
        &self,
        command: DownloadSessionFile,
    ) -> Result<SessionFileContent, ApplicationError> {
        self.load_member(&command.caller, &command.session_id)
            .await?;
        self.content(&command.session_id, &command.file_id, command.show)
            .await
    }

    async fn download_url(
        &self,
        command: DownloadSessionFileUrl,
    ) -> Result<SessionFileUrlView, ApplicationError> {
        // Same member admission as `download`: the address is as sensitive as
        // the bytes — both are fully authorized content outcomes.
        self.load_member(&command.caller, &command.session_id)
            .await?;
        let (_file, route) = self
            .files
            .download_route(&command.session_id, &command.file_id, None, command.show)
            .await
            .map_err(map_file_error)?;
        match route.presign {
            Some(ticket) => Ok(SessionFileUrlView {
                url: ticket.download_url,
                expires_at: ticket.expires_at,
            }),
            // Stream-only storages have no external address to hand out. The
            // fetch-style consumer treats 404 as "endpoint not usable here"
            // and falls back to the streaming content route, which callers
            // behind a same-origin proxy read directly.
            None => Err(ApplicationError::not_found(
                "session_file_url_unavailable",
                "This storage backend serves content directly and has no external URL",
            )),
        }
    }

    async fn share(
        &self,
        command: ShareSessionFile,
    ) -> Result<ShareSessionFileResult, ApplicationError> {
        let (principal, session) = self
            .load_member(&command.caller, &command.session_id)
            .await?;
        let result = self
            .files
            .share_mint(ShareMintCommand {
                session_id: command.session_id,
                file_id: command.file_id,
                caller: actor_ref(&principal),
                ttl_seconds: command.ttl_seconds,
                // Row 7: `can_share` separates the caller
                // identities from the Session participants;
                // a Human whose membership passed through a
                // controlled participant Bot must carry that
                // Bot identity too (the bounded
                // `caller_identities_with_extra` shape the
                // load/ensure paths use) — the bare Human
                // identity alone would fail the
                // participants intersection.
                caller_identities: self
                    .caller_identities_with_extra(
                        &principal,
                        Some(&session),
                        None,
                    )
                    .await?,
                session_participants: session
                    .participants
                    .iter()
                    .map(|participant| participant.bot_uuid.clone())
                    .collect(),
            })
            .await
            .map_err(map_file_error)?;
        Ok(ShareSessionFileResult {
            share_token: result.share_token,
            expires_at: result.expires_at,
        })
    }

    async fn download_shared(
        &self,
        command: DownloadSharedSessionFile,
    ) -> Result<SessionFileContent, ApplicationError> {
        let consumed = self
            .files
            .share_consume(&command.token)
            .await
            .map_err(map_shared_file_error)?;
        self.content(
            &consumed.file.session_id,
            &consumed.file.file_id,
            command.show,
        )
        .await
        .map_err(map_shared_content_error)
    }
}

fn actor_ref(principal: &Principal) -> ActorRef {
    ActorRef {
        actor_kind: match principal {
            Principal::Human(_) => ActorKind::Human,
            Principal::Bot(_) => ActorKind::Bot,
        },
        actor_id: principal.actor_id(),
    }
}

fn project_file(file: SessionFile) -> SessionFileView {
    SessionFileView {
        file_id: file.file_id,
        session_id: file.session_id,
        file_name: file.file_name,
        mime_type: file.mime_type,
        size: file.size,
        sha256: file.sha256,
        owner: SessionFileActor {
            actor_kind: match file.owner.actor_kind {
                ActorKind::Human => SessionFileActorKind::Human,
                ActorKind::Bot => SessionFileActorKind::Bot,
            },
            actor_id: file.owner.actor_id,
        },
        storage_backend: file.storage_backend,
        status: project_status(file.status),
        created_at: file.created_at,
        updated_at: file.updated_at,
    }
}

fn project_status(status: FileStatus) -> SessionFileStatus {
    match status {
        FileStatus::Pending => SessionFileStatus::Pending,
        FileStatus::Ready => SessionFileStatus::Ready,
        FileStatus::Deleting => SessionFileStatus::Deleting,
        FileStatus::Failed => SessionFileStatus::Failed,
    }
}

fn domain_status(status: SessionFileStatus) -> FileStatus {
    match status {
        SessionFileStatus::Pending => FileStatus::Pending,
        SessionFileStatus::Ready => FileStatus::Ready,
        SessionFileStatus::Deleting => FileStatus::Deleting,
        SessionFileStatus::Failed => FileStatus::Failed,
    }
}

fn upload_owner_mismatch() -> ApplicationError {
    ApplicationError::forbidden_code(
        "file_upload_owner_mismatch",
        "The effective Actor may not modify this file upload",
    )
}

fn shared_file_not_found() -> ApplicationError {
    ApplicationError::not_found("shared_file_not_found", "Shared file was not found")
}

fn map_shared_file_error(error: SessionFileUseCaseError) -> ApplicationError {
    match error {
        SessionFileUseCaseError::Backend | SessionFileUseCaseError::Internal(_) => {
            map_file_error(error)
        }
        _ => shared_file_not_found(),
    }
}

fn map_shared_content_error(error: ApplicationError) -> ApplicationError {
    match error {
        ApplicationError::BadGateway { .. } | ApplicationError::Internal(_) => error,
        _ => shared_file_not_found(),
    }
}

fn map_file_error(error: SessionFileUseCaseError) -> ApplicationError {
    match error {
        SessionFileUseCaseError::NotFound(message) => {
            ApplicationError::not_found("session_file_not_found", message)
        }
        SessionFileUseCaseError::Forbidden(message) => ApplicationError::forbidden(message),
        SessionFileUseCaseError::InvalidInput(message) => {
            ApplicationError::invalid("invalid_request", message)
        }
        SessionFileUseCaseError::PayloadTooLarge(message) => {
            ApplicationError::payload_too_large("file_too_large", message)
        }
        SessionFileUseCaseError::Conflict(message) => {
            ApplicationError::conflict("file_upload_not_pending", message)
        }
        SessionFileUseCaseError::InvalidState(message) => {
            ApplicationError::unprocessable("file_upload_incomplete", message)
        }
        SessionFileUseCaseError::Backend => ApplicationError::bad_gateway(
            "storage_backend_unavailable",
            "Storage backend is unavailable",
        ),
        SessionFileUseCaseError::Internal(error) => ApplicationError::internal(error.to_string()),
    }
}

fn map_session_error(
    error: bcs_service_api::application::session::SessionUseCaseError,
) -> ApplicationError {
    use bcs_service_api::application::session::SessionUseCaseError;
    match error {
        SessionUseCaseError::NotFound(session_id) => ApplicationError::not_found(
            "session_not_found",
            format!("Session '{session_id}' was not found"),
        ),
        SessionUseCaseError::InvalidParams(message) => {
            ApplicationError::invalid("invalid_request", message)
        }
        SessionUseCaseError::Conflict(message) => ApplicationError::conflict("conflict", message),
        SessionUseCaseError::Internal(error) => map_service_error(error),
    }
}

fn map_service_error(error: ServiceError) -> ApplicationError {
    match error {
        ServiceError::SessionNotFound(id) => ApplicationError::not_found(
            "session_not_found",
            format!("Session '{id}' was not found"),
        ),
        ServiceError::GroupNotFound(id) => {
            ApplicationError::not_found("group_not_found", format!("Group '{id}' was not found"))
        }
        ServiceError::BotNotFound(id) | ServiceError::BotNotRegistered(id) => {
            ApplicationError::not_found("bot_not_found", format!("Bot '{id}' was not found"))
        }
        ServiceError::Unauthorized(_) => ApplicationError::Unauthenticated,
        ServiceError::Forbidden(message) => ApplicationError::forbidden(message),
        ServiceError::Conflict(message) => ApplicationError::conflict("conflict", message),
        other => ApplicationError::internal(other.to_string()),
    }
}

fn human_readable_size(bytes: u64) -> String {
    const UNITS: [&str; 5] = ["B", "KB", "MB", "GB", "TB"];
    if bytes < 1024 {
        return format!("{bytes} B");
    }
    let mut size = bytes as f64;
    let mut unit = 0usize;
    while size >= 1024.0 && unit < UNITS.len() - 1 {
        size /= 1024.0;
        unit += 1;
    }
    if size.fract() == 0.0 {
        format!("{:.0} {}", size, UNITS[unit])
    } else {
        format!("{:.1} {}", size, UNITS[unit])
    }
}

#[cfg(test)]
mod shared_error_tests {
    use bcs_service_api::ServiceError;
    use bcs_service_api::application::session_files::SessionFileUseCaseError;
    use bcs_service_api::application::v1::ApplicationError;

    use super::{map_shared_content_error, map_shared_file_error};

    #[test]
    fn shared_file_failures_hide_token_and_file_state() {
        for error in [
            SessionFileUseCaseError::InvalidInput("invalid token".into()),
            SessionFileUseCaseError::InvalidState("expired token".into()),
            SessionFileUseCaseError::NotFound("file missing".into()),
        ] {
            assert_eq!(map_shared_file_error(error).code(), "shared_file_not_found");
        }
    }

    #[test]
    fn shared_file_failures_preserve_infrastructure_categories() {
        assert!(matches!(
            map_shared_file_error(SessionFileUseCaseError::Backend),
            ApplicationError::BadGateway { .. }
        ));
        assert!(matches!(
            map_shared_file_error(SessionFileUseCaseError::Internal(
                ServiceError::InternalError("database unavailable".into()),
            )),
            ApplicationError::Internal(_)
        ));
        assert!(matches!(
            map_shared_content_error(ApplicationError::bad_gateway(
                "storage_backend_unavailable",
                "Storage backend is unavailable",
            )),
            ApplicationError::BadGateway { .. }
        ));
        assert_eq!(
            map_shared_content_error(ApplicationError::unprocessable(
                "file_upload_incomplete",
                "File is not Ready",
            ))
            .code(),
            "shared_file_not_found",
        );
    }
}

#[cfg(test)]
mod tests {
    use super::human_readable_size;

    #[test]
    fn human_readable_size_formats_bytes() {
        assert_eq!(human_readable_size(0), "0 B");
        assert_eq!(human_readable_size(500), "500 B");
        assert_eq!(human_readable_size(1023), "1023 B");
        assert_eq!(human_readable_size(1024), "1 KB");
        assert_eq!(human_readable_size(12288), "12 KB");
        assert_eq!(human_readable_size(12345), "12.1 KB");
        assert_eq!(human_readable_size(1_048_576), "1 MB");
        assert_eq!(human_readable_size(1_572_864), "1.5 MB");
    }
}

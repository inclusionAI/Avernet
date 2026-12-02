//! Group A2A operation contracts on the v1 HTTP adapter (group A2A
//! publication spec section 5, T4): negotiation of the versioned caller
//! extension, the two per-operation carriers, the strict section 5 error
//! matrix bodies, the capability answers, the publication precedence and
//! the execution-seam recording through the shared contract harness.
//! Case modules live under `cases/`; this module exposes the composed
//! router and the request builders they share.

pub use std::sync::Arc;

pub use async_trait::async_trait;
pub use axum::body::{Body, to_bytes};
pub use axum::http::{HeaderMap, Request, StatusCode};
pub use serde_json::{Value, json};
pub use tower::ServiceExt;

pub use bcs_api_http::{ApiState, PrincipalVerificationError, PrincipalVerifier, VerifiedRequestIdentity, router};
pub use bcs_service_api::application::group_a2a::GroupOperation;
pub use bcs_service_api::application::group_publication::{
    GroupPublicationService, PublishedGroup, PublicationError,
};
pub use bcs_service_api::application::v1::{
    AcceptFriendRequest, AcceptInvitation, AddGroupParticipant, AddSessionParticipant,
    ApplicationError, BotRegistration, CompleteSession, CreateBotFriendRequest, CreateGroup,
    CreateGroupInvitation, CreateSession, CreateSessionInvitation, CreateSessionOutcome,
    DeleteBotFriendship, DeleteGroup, DeleteGroupParticipant, DeleteResult, DeleteSession,
    DeleteSessionParticipant, FriendRequest, Friendship, FriendshipService, GetGroup, GetSession,
    GroupDetail, GroupService, Invitation, InvitationAcceptResult, InvitationService,
    IssueRegisterToken, ListBotFriendRequests, ListBotFriendships, ListGroups, ListSessionMessages,
    ListSessions, Page, PreviewInvitation, RegisterBot, RegisterService, RegisterTokenView,
    RejectFriendRequest, SessionCompletionResult, SessionDetail, SessionMessageService,
    SessionParticipant, SessionService, SessionSummary, UpdateGroup, UpdateGroupParticipant,
    UpdateSession, UpdateSessionParticipant,
};
pub use bcs_service_api::types::catalog_labels::CatalogLabels;
pub use bcs_test_support::contract::group_a2a::{
    GROUP_CALLER_URI, PROGRESS_URI, RecordingGroupExecution, assert_a2a_error_contract,
    assert_activated_extensions,
};

// ---------------------------------------------------------------------------
// Noop services for every surface these tests never exercise.
// ---------------------------------------------------------------------------

pub struct NoopGroupService;
#[async_trait]
impl GroupService for NoopGroupService {
    async fn list_groups(&self, _: ListGroups) -> Result<Page<bcs_service_api::application::v1::GroupSummary>, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn create(&self, _: CreateGroup) -> Result<GroupDetail, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn get(&self, _: GetGroup) -> Result<GroupDetail, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn update(&self, _: UpdateGroup) -> Result<GroupDetail, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn delete(&self, _: DeleteGroup) -> Result<DeleteResult, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn add_participant(&self, _: AddGroupParticipant) -> Result<bcs_service_api::application::v1::Participant, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn update_participant(&self, _: UpdateGroupParticipant) -> Result<bcs_service_api::application::v1::Participant, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
    async fn delete_participant(&self, _: DeleteGroupParticipant) -> Result<DeleteResult, ApplicationError> {
        Err(ApplicationError::internal("group not configured"))
    }
}

pub struct NoopSessionService;
#[async_trait]
impl SessionService for NoopSessionService {
    async fn create(&self, _: CreateSession) -> Result<CreateSessionOutcome, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn list(&self, _: ListSessions) -> Result<Page<SessionSummary>, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn get(&self, _: GetSession) -> Result<SessionDetail, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn update(&self, _: UpdateSession) -> Result<SessionDetail, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn delete(&self, _: DeleteSession) -> Result<DeleteResult, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn complete(&self, _: CompleteSession) -> Result<SessionCompletionResult, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn collect(&self, _: bcs_service_api::application::v1::CollectSession) -> Result<bcs_service_api::application::v1::SessionCollectionResult, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn uncollect(&self, _: bcs_service_api::application::v1::UncollectSession) -> Result<bcs_service_api::application::v1::SessionCollectionResult, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn add_participant(&self, _: AddSessionParticipant) -> Result<SessionParticipant, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn update_participant(&self, _: UpdateSessionParticipant) -> Result<SessionParticipant, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
    async fn delete_participant(&self, _: DeleteSessionParticipant) -> Result<DeleteResult, ApplicationError> {
        Err(ApplicationError::internal("session not configured"))
    }
}

pub struct NoopSessionMessageService;
#[async_trait]
impl SessionMessageService for NoopSessionMessageService {
    async fn list(&self, _: ListSessionMessages) -> Result<Vec<bcs_service_api::GroupMessage>, ApplicationError> {
        Err(ApplicationError::internal("session messages not configured"))
    }
}

pub struct NoopFriendshipService;
#[async_trait]
impl FriendshipService for NoopFriendshipService {
    async fn list_bot_friendships(&self, _: ListBotFriendships) -> Result<Page<Friendship>, ApplicationError> {
        Err(ApplicationError::internal("friendship not configured"))
    }
    async fn delete_bot_friendship(&self, _: DeleteBotFriendship) -> Result<DeleteResult, ApplicationError> {
        Err(ApplicationError::internal("friendship not configured"))
    }
    async fn create_bot_friend_request(&self, _: CreateBotFriendRequest) -> Result<FriendRequest, ApplicationError> {
        Err(ApplicationError::internal("friendship not configured"))
    }
    async fn list_bot_friend_requests(&self, _: ListBotFriendRequests) -> Result<Page<FriendRequest>, ApplicationError> {
        Err(ApplicationError::internal("friendship not configured"))
    }
    async fn accept_friend_request(&self, _: AcceptFriendRequest) -> Result<FriendRequest, ApplicationError> {
        Err(ApplicationError::internal("friendship not configured"))
    }
    async fn reject_friend_request(&self, _: RejectFriendRequest) -> Result<FriendRequest, ApplicationError> {
        Err(ApplicationError::internal("friendship not configured"))
    }
}

pub struct NoopRegisterService;
#[async_trait]
impl RegisterService for NoopRegisterService {
    async fn issue_register_token(&self, _: IssueRegisterToken) -> Result<RegisterTokenView, ApplicationError> {
        Err(ApplicationError::internal("register not configured"))
    }
    async fn register_bot(&self, _: RegisterBot) -> Result<BotRegistration, ApplicationError> {
        Err(ApplicationError::internal("register not configured"))
    }
}

pub struct NoopInvitationService;
#[async_trait]
impl InvitationService for NoopInvitationService {
    async fn preview_invitation(&self, _: PreviewInvitation) -> Result<bcs_service_api::application::v1::InvitationPreview, ApplicationError> {
        Err(ApplicationError::internal("invitation not configured"))
    }
    async fn create_group_invitation(&self, _: CreateGroupInvitation) -> Result<Invitation, ApplicationError> {
        Err(ApplicationError::internal("invitation not configured"))
    }
    async fn create_session_invitation(&self, _: CreateSessionInvitation) -> Result<Invitation, ApplicationError> {
        Err(ApplicationError::internal("invitation not configured"))
    }
    async fn accept_invitation(&self, _: AcceptInvitation) -> Result<InvitationAcceptResult, ApplicationError> {
        Err(ApplicationError::internal("invitation not configured"))
    }
}

#[derive(Clone)]
pub struct PermissiveVerifier;

#[async_trait]
impl PrincipalVerifier for PermissiveVerifier {
    async fn verify(&self, _headers: &HeaderMap) -> Result<VerifiedRequestIdentity, PrincipalVerificationError> {
        Err(PrincipalVerificationError::Missing)
    }
}

// ---------------------------------------------------------------------------
// Composition for THIS suite: the production call use case
// (`GroupCallServiceImpl`) over a stubbed publication plane and the
// shared recording seam.
// ---------------------------------------------------------------------------

pub struct StubPublication {
    pub published_ids: Vec<String>,
    pub unavailable: bool,
}

impl StubPublication {
    pub fn publishing(id: &str) -> Arc<Self> {
        Arc::new(Self { published_ids: vec![id.to_string()], unavailable: false })
    }
}

#[async_trait]
impl GroupPublicationService for StubPublication {
    async fn published(&self, group: &str) -> Result<PublishedGroup, PublicationError> {
        if self.unavailable {
            return Err(PublicationError::DependencyUnavailable(
                "store unreadable".to_string(),
            ));
        }
        if self.published_ids.iter().any(|id| id == group) {
            Ok(PublishedGroup {
                group_id: group.to_string(),
                display_name: String::new(),
                labels: CatalogLabels::default(),

            })
        } else {
            Err(PublicationError::NotPublished)
        }
    }
}

/// The adapter-boundary double of the call use case: the production
/// composition (`bcs-app-group`'s `GroupCallServiceImpl`, covered by its
/// own unit tests and the bootstrap suite) reads publication BEFORE the
/// seam; this local mirror keeps the adapter suite architecture-clean
/// (the versioned adapter must not depend on an application crate) while
/// exercising exactly that ordering view.
pub struct ComposedCall {
    publication: Arc<dyn GroupPublicationService>,
    execution: Arc<dyn ::bcs_service_api::application::group_a2a::GroupExecutionService>,
}

#[async_trait]
impl ::bcs_service_api::application::group_a2a::GroupCallService for ComposedCall {
    async fn call(
        &self,
        group: &str,
        who: &::bcs_service_api::application::group_a2a::DeclaredCaller,
        operation: GroupOperation,
    ) -> Result<
        ::bcs_service_api::application::group_a2a::GroupReply,
        ::bcs_service_api::application::group_a2a::GroupCallError,
    > {
        match self.publication.published(group).await {
            Ok(_) => {}
            Err(PublicationError::NotPublished) => {
                return Err(::bcs_service_api::application::group_a2a::GroupCallError::NotPublished)
            }
            Err(PublicationError::DependencyUnavailable(detail)) => {
                return Err(
                    ::bcs_service_api::application::group_a2a::GroupCallError::PublicationUnavailable(
                        detail,
                    ),
                )
            }
        }
        self.execution
            .execute(group, who, operation)
            .await
            .map_err(::bcs_service_api::application::group_a2a::GroupCallError::Seam)
    }
}

pub fn test_router(
    publication: Arc<dyn GroupPublicationService>,
    execution: Arc<dyn ::bcs_service_api::application::group_a2a::GroupExecutionService>,
) -> axum::Router {
    let state = ApiState::new(
        Arc::new(NoopGroupService),
        Arc::new(NoopSessionService),
        Arc::new(NoopSessionMessageService),
        Arc::new(NoopInvitationService),
        Arc::new(NoopRegisterService),
        Arc::new(NoopFriendshipService),
        Arc::new(PermissiveVerifier),
    )
    .with_group_publication(publication.clone(), "https://gateway.example.test".to_string(), None)
    .with_group_call(Arc::new(ComposedCall {
        publication,
        execution,
    }));
    router(state)
}

/// The group root on the final binding.
pub const GROUP: &str = "/api/v1/collaboration/a2a/groups/orders";

pub fn request(
    method: &str,
    uri: &str,
    headers: &[(&str, &str)],
    body: Option<Value>,
) -> Request<Body> {
    let mut builder = Request::builder().method(method).uri(uri);
    for (name, value) in headers {
        builder = builder.header(*name, *value);
    }
    match body {
        Some(value) => builder.body(Body::from(value.to_string())).expect("request"),
        None => builder.body(Body::empty()).expect("request"),
    }
}

/// The minimal legal send request (extension negotiated, caller declared).
pub fn send_request(metadata_extension: Value, extra_headers: &[(&str, &str)]) -> Request<Body> {
    let body = json!({
        "message": {
            "messageId": "order-42",
            "role": "ROLE_USER",
            "parts": [{"text": "检查订单"}],
            "contextId": "ctx-41",
        },
        "metadata": metadata_extension,
    });
    let mut headers: Vec<(&str, &str)> = vec![
        ("content-type", "application/a2a+json"),
        ("a2a-version", "1.0"),
        ("a2a-extensions", GROUP_CALLER_URI),
    ];
    headers.extend_from_slice(extra_headers);
    request("POST", &format!("{GROUP}/message:send"), &headers, Some(body))
}

pub async fn body_json(response: axum::response::Response) -> Value {
    let bytes = to_bytes(response.into_body(), usize::MAX).await.expect("body");
    serde_json::from_slice(&bytes).expect("JSON body")
}

pub fn activated(response: &axum::response::Response) -> Option<&str> {
    response
        .headers()
        .get("a2a-extensions")
        .and_then(|value| value.to_str().ok())
}

// ---------------------------------------------------------------------------
// Send: negotiation, carriers, progress, errors and the seam.
// ---------------------------------------------------------------------------


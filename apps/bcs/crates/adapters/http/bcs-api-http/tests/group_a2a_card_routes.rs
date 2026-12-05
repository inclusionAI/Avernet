//! V1 group A2A Card route contracts, mirrored locally (group A2A
//! publication spec §4, T3): anonymous mount, the 404/503 mapping of the
//! application contract, both content-negotiation arms serving the same
//! Card with `Vary: Accept`, and the base/documented URL never following
//! request data. The composition, store and fetcher legs live in the
//! bootstrap suite; these tests pin the adapter's routing behavior.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use axum::body::{Body, to_bytes};
use axum::http::{HeaderMap, Request, StatusCode};
use serde_json::{Value, json};
use tower::ServiceExt;

use bcs_api_http::{ApiState, PrincipalVerificationError, PrincipalVerifier, VerifiedRequestIdentity, router};
use bcs_service_api::application::group_publication::{
    GroupPublicationService, PublishedGroup, PublicationError,
};
use bcs_service_api::application::v1::{
    AcceptFriendRequest, AcceptInvitation, AddGroupParticipant, AddSessionParticipant,
    ApplicationError, BotRegistration, CompleteSession, CreateBotFriendRequest,
    CreateGroup, CreateGroupInvitation, CreateSession, CreateSessionInvitation,
    CreateSessionOutcome, DeleteBotFriendship, DeleteGroup, DeleteGroupParticipant, DeleteResult,
    DeleteSession, DeleteSessionParticipant, FriendRequest, Friendship, FriendshipService,
    GetGroup, GetSession, GroupDetail, GroupService, Invitation, InvitationAcceptResult,
    InvitationService, IssueRegisterToken, ListBotFriendRequests, ListBotFriendships, ListGroups,
    ListSessionMessages, ListSessions, Page, PreviewInvitation, RegisterBot, RegisterService,
    RegisterTokenView, RejectFriendRequest, SessionCompletionResult, SessionDetail,
    SessionMessageService, SessionParticipant, SessionService, SessionSummary, UpdateGroup,
    UpdateGroupParticipant, UpdateSession, UpdateSessionParticipant,
};
use bcs_service_api::types::catalog_labels::CatalogLabels;

const PUBLIC_BASE: &str = "https://gateway.example.test";
const DOCUMENTATION_URL: &str = "https://gateway.example.test/docs/group-a2a";
// The negotiated extension URIs are the normative-doc URLs (the
// single-encoder constants); the parameter Schema `$id`s are ONLY the
// `params.metadataSchema.$ref` values, so the roles stay distinct.
use bcs_group_a2a_card::{
    CALL_METADATA_EXTENSION_URI as P, CALL_METADATA_SCHEMA_ID as P_SCHEMA,
    GROUP_CALLER_EXTENSION_URI as U, GROUP_CALLER_SCHEMA_ID as U_SCHEMA,
};
const CARD_PATH: &str = "/api/v1/collaboration/a2a/groups/orders/agent-card.json";

// ---------------------------------------------------------------------------
// Noop services for the rest of the V1 surface (these tests only read the
// anonymous Card route).
// ---------------------------------------------------------------------------

struct NoopGroupService;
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

struct NoopSessionService;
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

struct NoopSessionMessageService;
#[async_trait]
impl SessionMessageService for NoopSessionMessageService {
    async fn list(&self, _: ListSessionMessages) -> Result<Vec<bcs_service_api::GroupMessage>, ApplicationError> {
        Err(ApplicationError::internal("session messages not configured"))
    }
}

struct NoopFriendshipService;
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

struct NoopRegisterService;
#[async_trait]
impl RegisterService for NoopRegisterService {
    async fn issue_register_token(&self, _: IssueRegisterToken) -> Result<RegisterTokenView, ApplicationError> {
        Err(ApplicationError::internal("register not configured"))
    }
    async fn register_bot(&self, _: RegisterBot) -> Result<BotRegistration, ApplicationError> {
        Err(ApplicationError::internal("register not configured"))
    }
}

struct NoopInvitationService;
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
struct PermissiveVerifier;

#[async_trait]
impl PrincipalVerifier for PermissiveVerifier {
    async fn verify(&self, _headers: &HeaderMap) -> Result<VerifiedRequestIdentity, PrincipalVerificationError> {
        Err(PrincipalVerificationError::Missing)
    }
}

// ---------------------------------------------------------------------------
// Publication service stub.
// ---------------------------------------------------------------------------

enum Verdict {
    Published(PublishedGroup),
    NotPublished,
    Unavailable,
}

#[derive(Default)]
struct StubPublication {
    verdicts: Mutex<HashMap<String, Verdict>>,
}

impl StubPublication {
    fn published(id: &str) -> Self {
        let mut verdicts = HashMap::new();
        verdicts.insert(
            id.to_string(),
            Verdict::Published(PublishedGroup {
                group_id: id.to_string(),
                display_name: String::new(),
                labels: CatalogLabels::default(),

            }),
        );
        Self { verdicts: Mutex::new(verdicts) }
    }

    fn with(id: &str, verdict: Verdict) -> Self {
        let mut verdicts = HashMap::new();
        verdicts.insert(id.to_string(), verdict);
        Self { verdicts: Mutex::new(verdicts) }
    }
}

#[async_trait]
impl GroupPublicationService for StubPublication {
    async fn published(&self, group: &str) -> Result<PublishedGroup, PublicationError> {
        match self.verdicts.lock().expect("verdicts").get(group) {
            Some(Verdict::Published(published)) => Ok(published.clone()),
            Some(Verdict::NotPublished) => Err(PublicationError::NotPublished),
            Some(Verdict::Unavailable) => Err(PublicationError::DependencyUnavailable(
                "store unreadable".to_string(),
            )),
            None => Err(PublicationError::NotPublished),
        }
    }
}

fn test_router(service: Arc<dyn GroupPublicationService>) -> axum::Router {
    let state = ApiState::new(
        Arc::new(NoopGroupService),
        Arc::new(NoopSessionService),
        Arc::new(NoopSessionMessageService),
        Arc::new(NoopInvitationService),
        Arc::new(NoopRegisterService),
        Arc::new(NoopFriendshipService),
        Arc::new(PermissiveVerifier),
    )
    .with_group_publication(service, PUBLIC_BASE.to_string(), Some(DOCUMENTATION_URL.to_string()));
    router(state)
}

fn bare_router() -> axum::Router {
    router(ApiState::new(
        Arc::new(NoopGroupService),
        Arc::new(NoopSessionService),
        Arc::new(NoopSessionMessageService),
        Arc::new(NoopInvitationService),
        Arc::new(NoopRegisterService),
        Arc::new(NoopFriendshipService),
        Arc::new(PermissiveVerifier),
    ))
}

fn card_request(accept: Option<&[&str]>) -> Request<Body> {
    let mut builder = Request::builder().method("GET").uri(CARD_PATH);
    if let Some(values) = accept {
        for value in values {
            builder = builder.header("accept", *value);
        }
    }
    builder.body(Body::empty()).expect("request")
}

async fn body_json(response: axum::response::Response) -> Value {
    let bytes = to_bytes(response.into_body(), usize::MAX).await.expect("body");
    serde_json::from_slice(&bytes).expect("JSON body")
}

#[tokio::test]
async fn the_anonymous_card_serves_both_accept_arms_from_one_projection() {
    let service = test_router(Arc::new(StubPublication::published("orders")));
    let json = service.clone().oneshot(card_request(Some(&["application/json"]))).await.expect("json arm");
    assert_eq!(json.status(), StatusCode::OK);
    assert_eq!(json.headers()["content-type"], "application/json");
    assert_eq!(json.headers()["vary"], "Accept");
    assert_eq!(json.headers()["cache-control"], "no-store");
    let json_body = body_json(json).await;

    let a2a = service.oneshot(card_request(Some(&["application/a2a+json"]))).await.expect("a2a arm");
    assert_eq!(a2a.status(), StatusCode::OK);
    assert_eq!(a2a.headers()["content-type"], "application/a2a+json");
    assert_eq!(a2a.headers()["vary"], "Accept");
    let a2a_body = body_json(a2a).await;
    assert_eq!(json_body, a2a_body, "one Card for both arms");

    // The published Card content (spec §4) — one shared-projection card:
    // final binding at public base + G, one group.execute skill, streaming,
    // U/P each declared once, no security, no tenant, LOCAL never appears.
    assert_eq!(
        a2a_body["supportedInterfaces"],
        json!([{"url": format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders"),
            "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"}])
    );
    assert_eq!(a2a_body["skills"][0]["id"], "group.execute");
    assert_eq!(a2a_body["capabilities"]["streaming"], true);
    assert_eq!(a2a_body["name"], "orders", "blank display name falls back to the group ID");
    assert_eq!(a2a_body["documentationUrl"], DOCUMENTATION_URL);
    for (uri, schema_id, required) in [(U, U_SCHEMA, json!(true)), (P, P_SCHEMA, json!(false))] {
        let declared: Vec<&Value> = a2a_body["capabilities"]["extensions"]
            .as_array()
            .expect("extensions")
            .iter()
            .filter(|extension| extension["uri"].as_str() == Some(uri))
            .collect();
        assert_eq!(declared.len(), 1, "{uri}");
        assert_eq!(declared[0]["required"], required, "{uri}");
        assert_eq!(
            declared[0]["params"]["metadataSchema"]["$ref"].as_str(),
            Some(schema_id),
            "{uri}: the $ref names the parameter Schema $id, not the URI"
        );
    }
    let text = a2a_body.to_string();
    assert!(!text.contains("security"));
    assert!(!text.contains("tenant"));
    assert!(!text.contains("LOCAL"));

    // A host header never participates in the served base.
    let tampered = test_router(Arc::new(StubPublication::published("orders")))
        .oneshot({
            let mut request = card_request(Some(&["application/json"]));
            request.headers_mut().insert("host", "evil.example.test".parse().unwrap());
            request
        })
        .await
        .expect("tampered request");
    let tampered_body = body_json(tampered).await;
    assert_eq!(
        tampered_body["supportedInterfaces"][0]["url"].as_str().unwrap(),
        format!("{PUBLIC_BASE}/api/v1/collaboration/a2a/groups/orders")
    );
}

#[tokio::test]
async fn not_published_answers_404_and_dependency_faults_answer_503() {
    let service = test_router(Arc::new(StubPublication::default()));
    let missing = service
        .clone()
        .oneshot(card_request(Some(&["application/json"])))
        .await
        .expect("missing group");
    assert_eq!(missing.status(), StatusCode::NOT_FOUND);
    let missing_body = body_json(missing).await;
    assert_eq!(missing_body["error"]["code"], 404);
    assert_eq!(missing_body["error"]["status"], "NOT_FOUND");
    assert_eq!(missing_body["error"]["details"][0]["reason"], "GROUP_NOT_PUBLISHED");
    assert_eq!(missing_body["error"]["details"][0]["domain"], "bcs.avernet.com");

    let service = test_router(Arc::new(StubPublication::with("orders", Verdict::Unavailable)));
    let unavailable = service
        .oneshot(card_request(Some(&["application/json"])))
        .await
        .expect("unreadable store");
    assert_eq!(unavailable.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(unavailable.headers()["cache-control"], "no-store");
    let unavailable_body = body_json(unavailable).await;
    assert_eq!(unavailable_body["error"]["details"][0]["reason"], "PUBLICATION_UNAVAILABLE");
    assert_eq!(unavailable_body["error"]["status"], "UNAVAILABLE");
    assert!(
        !serde_json::to_string(&unavailable_body).unwrap().contains("store unreadable"),
        "the dependency detail must not leak into the public body"
    );
}

#[tokio::test]
async fn card_ranks_representations_by_effective_quality() {
    let service = test_router(Arc::new(StubPublication::published("orders")));
    for (accept, expected) in [
        (["application/json;q=0.1", "application/*;q=1"], "application/a2a+json"),
        (["application/*;q=1", "application/a2a+json;q=0.1"], "application/json"),
        (["application/json;q=1", "application/a2a+json;q=1"], "application/a2a+json"),
    ] {
        let response = service.clone().oneshot(card_request(Some(&accept))).await.unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(response.headers()["content-type"], expected);
        assert_eq!(response.headers()["vary"], "Accept");
    }
}

#[tokio::test]
async fn an_unacceptable_accept_list_is_rejected_with_406() {
    let service = test_router(Arc::new(StubPublication::published("orders")));
    for accept in ["image/png", "application/json;q=0, application/a2a+json;q=0, */*;q=1"] {
        let response = service.clone().oneshot(card_request(Some(&[accept]))).await.unwrap();
        assert_eq!(response.status(), StatusCode::NOT_ACCEPTABLE);
        assert_eq!(response.headers()["vary"], "Accept");
        let body = body_json(response).await;
        assert_eq!(body["error"]["details"][0]["reason"], "CONTENT_TYPE_NOT_SUPPORTED");
        assert_eq!(body["error"]["details"][0]["domain"], "a2a-protocol.org");
    }
}

#[tokio::test]
async fn without_the_publication_service_the_route_stays_unmounted() {
    let response = bare_router()
        .oneshot(card_request(Some(&["application/json"])))
        .await
        .expect("request without the publication entry");
    assert_eq!(response.status(), StatusCode::NOT_FOUND);
}

#[tokio::test]
async fn no_identity_is_required_on_the_card_route() {
    // The route serves anonymous GETs: no principal header at all.
    let service = test_router(Arc::new(StubPublication::published("orders")));
    let response = service
        .oneshot(card_request(Some(&["application/json"])))
        .await
        .expect("anonymous request");
    assert_eq!(response.status(), StatusCode::OK);
}

use std::sync::Arc;

use async_trait::async_trait;
use axum::body::{Body, to_bytes};
use axum::http::{HeaderMap, Request, StatusCode};
use bcs_api_http::{ApiState, PrincipalVerificationError, PrincipalVerifier, router};
use bcs_app_group_context::GroupContextApplicationServiceImpl;
use bcs_group_context_store::MemoryGroupContextRepo;
use bcs_service_api::application::v1::{
    ActorKind, AddGroupContext, AuthenticatedCaller, AuthenticatedUserIdentity,
    GroupContextApplicationService, GroupContextPolicy, GroupContextRequestContext,
    ParticipantMode, ParticipantRole, ScopeLevel, SessionDetail, SessionKind,
    SessionParticipant, SessionStatus,
};
use super::{
    NoopFriendshipService, NoopGroupService, NoopInvitationService, NoopMessageService,
    NoopRegisterService, NoopSessionService,
};
use serde_json::Value;
use tower::ServiceExt;

struct TestPrincipalVerifier;

#[async_trait]
impl PrincipalVerifier for TestPrincipalVerifier {
    async fn verify(
        &self,
        headers: &HeaderMap,
    ) -> Result<AuthenticatedCaller, PrincipalVerificationError> {
        let id = match headers.get("authorization").and_then(|value| value.to_str().ok()) {
            Some("Bearer seat-a-credential") => "a",
            Some("Bearer seat-b-credential") => "b",
            Some("Bearer observer-credential") => "observer",
            _ => return Err(PrincipalVerificationError::Missing),
        };
        Ok(AuthenticatedCaller {
            user: Some(AuthenticatedUserIdentity {
                id: id.into(),
                username: id.into(),
                display_name: None,
                full_name: None,
            }),
            tenant: None,
            bot: None,
            app: None,
            access_key: None,
        })
    }
}

async fn get(app: &axum::Router, route: &str, credential: Option<&str>) -> (StatusCode, HeaderMap, Value) {
    let mut request = Request::builder().uri(format!("/api/v1/collaboration/groupcontext/{route}"));
    if let Some(credential) = credential {
        request = request.header("authorization", format!("Bearer {credential}"));
    }
    let response = app.clone().oneshot(request.body(Body::empty()).expect("request"))
        .await.expect("router responds");
    let (parts, body) = response.into_parts();
    let bytes = to_bytes(body, usize::MAX).await.expect("read response");
    (parts.status, parts.headers, serde_json::from_slice(&bytes).expect("JSON response"))
}

#[tokio::test]
async fn private_entries_use_verified_human_and_session_scope() {
    let service = Arc::new(GroupContextApplicationServiceImpl::new(Arc::new(MemoryGroupContextRepo::new())));
    let words = [("a", "ref-a", "苹果"), ("b", "ref-b", "梨子")];
    for (id, name, word) in words {
        service.add(AddGroupContext {
            actor_id: "referee".into(),
            request_context: GroupContextRequestContext {
                session_id: Some("game-one".into()), ..Default::default()
            },
            scope_level: ScopeLevel::Session,
            name: name.into(),
            content: word.into(),
            visible_to: GroupContextPolicy::users([format!("human_{id}")]),
            collect_from: None,
            valid_from: None,
            valid_to: None,
        }).await.expect("seed private entry");
    }
    let session = SessionDetail {
        session_id: "game-one".into(),
        version: 1,
        group_id: "room".into(),
        status: SessionStatus::Running,
        kind: SessionKind::Chat,
        title: None,
        input: None,
        meta: None,
        participants: ["human_a", "human_b"].into_iter().map(|actor| SessionParticipant {
            actor_id: actor.into(),
            actor_kind: ActorKind::Human,
            name: None,
            role: ParticipantRole::Observer,
            tags: Vec::new(),
            mode: ParticipantMode::Present,
            message_view_scope: bcs_domain::MessageViewScope::Full,
            joined_at: None,
        }).collect(),
        caller_principal: None,
        created_by: None,
        created_at: 1,
        updated_at: 1,
        state_machine_run_id: None,
        state_machine_run: None,
    };
    let second_session = SessionDetail { session_id: "game-two".into(), ..session.clone() };
    let mut state = ApiState::new(
        Arc::new(NoopGroupService), Arc::new(NoopSessionService(vec![session, second_session])), Arc::new(NoopMessageService),
        Arc::new(NoopInvitationService), Arc::new(NoopRegisterService), Arc::new(NoopFriendshipService),
        Arc::new(TestPrincipalVerifier),
    );
    state.group_context_service = Some(service);
    let app = router(state);
    for (id, _, _) in words {
        let credential = format!("seat-{id}-credential");
        let (status, headers, body) = get(&app, "me", Some(&credential)).await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(headers["cache-control"], "no-store");
        assert_eq!(body["data"]["actor_id"], format!("human_{id}"));
        for (owner, name, word) in words {
            let route = format!("session-entry?session_id=game-one&name={name}");
            let (status, headers, body) = get(&app, &route, Some(&credential)).await;
            if owner == id {
                assert_eq!(status, StatusCode::OK);
                assert_eq!(headers["cache-control"], "no-store");
                assert_eq!(body["data"]["actor_id"], format!("human_{id}"));
                assert_eq!(body["data"]["content"], word);
            } else {
                assert_eq!(status, StatusCode::FORBIDDEN);
                assert!(!body.to_string().contains(word));
            }
        }
    }
    let (status, _, _) = get(&app, "session-entry?session_id=game-two&name=ref-a", Some("seat-a-credential")).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    let (status, _, _) = get(&app, "session-entry?session_id=game-one&name=ref-a&actor_id=human_a", Some("seat-b-credential")).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    let (status, _, _) = get(&app, "session-entry?session_id=game-one&name=ref-a", None).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, _, _) = get(&app, "session-entry?session_id=game-one&name=ref-a", Some("observer-credential")).await;
    assert_eq!(status, StatusCode::FORBIDDEN);
}

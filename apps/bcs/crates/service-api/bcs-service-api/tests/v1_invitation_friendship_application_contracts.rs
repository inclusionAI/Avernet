use async_trait::async_trait;
use bcs_service_api::application::v1::{
    AcceptInvitation, ApplicationError, AuthenticatedCaller,
    AuthenticatedUserIdentity, CreateGroupInvitation,
    CreateSessionInvitation, Invitation,
    InvitationAcceptResult, InvitationService, InvitationState, InvitationTargetType,
};

fn human_caller() -> AuthenticatedCaller {
    AuthenticatedCaller {
        tenant: Some("tenant-a".into()),
        user: Some(AuthenticatedUserIdentity {
            id: "staff-1".into(),
            username: "alice".into(),
            display_name: None,
            full_name: None,
        }),
        bot: None,
        app: None,
        access_key: None,
    }
}

struct NoopInvitationService;

#[async_trait]
impl InvitationService for NoopInvitationService {
    async fn preview_invitation(
        &self,
        _query: bcs_service_api::application::v1::PreviewInvitation,
    ) -> Result<bcs_service_api::application::v1::InvitationPreview, ApplicationError> {
        Err(ApplicationError::internal("invitation preview not configured"))
    }

    async fn create_group_invitation(
        &self,
        _command: CreateGroupInvitation,
    ) -> Result<Invitation, ApplicationError> {
        Err(ApplicationError::internal("not implemented"))
    }

    async fn create_session_invitation(
        &self,
        _command: CreateSessionInvitation,
    ) -> Result<Invitation, ApplicationError> {
        Err(ApplicationError::internal("not implemented"))
    }

    async fn accept_invitation(
        &self,
        _command: AcceptInvitation,
    ) -> Result<InvitationAcceptResult, ApplicationError> {
        Err(ApplicationError::internal("not implemented"))
    }
}


#[test]
fn invitation_service_is_object_safe() {
    fn accepts_service(_: &dyn InvitationService) {}
    accepts_service(&NoopInvitationService);
}


#[test]
fn invitation_commands_carry_caller_and_no_raw_credentials() {
    let caller = human_caller();
    let create_group = CreateGroupInvitation {
        caller: caller.clone(),
        group_id: "g1".into(),
        expires_in_seconds: Some(3600),
    };
    let create_session = CreateSessionInvitation {
        caller: caller.clone(),
        session_id: "s1".into(),
        expires_in_seconds: None,
    };
    let accept = AcceptInvitation {
        caller: caller.clone(),
        token: "tok-1".into(),
        message_view_scope: None,
    };
    for cmd in [
        &create_group.caller,
        &create_session.caller,
        &accept.caller,
    ] {
        let s = format!("{cmd:?}");
        assert!(!s.contains("Cookie") && !s.contains("Bearer") && !s.contains("sender"));
    }
    assert_eq!(create_group.group_id, "g1");
    assert_eq!(create_group.expires_in_seconds, Some(3600));
    assert_eq!(create_session.session_id, "s1");
    assert_eq!(accept.token, "tok-1");
}


#[test]
fn invitation_target_type_serializes_snake_case() {
    let group = serde_json::to_value(InvitationTargetType::Group).expect("serialize Group");
    let session = serde_json::to_value(InvitationTargetType::Session).expect("serialize Session");
    assert_eq!(group, "group");
    assert_eq!(session, "session");
    for raw in ["\"group\"", "\"session\""] {
        let parsed: InvitationTargetType =
            serde_json::from_str(raw).expect("deserialize InvitationTargetType");
        assert_eq!(serde_json::to_string(&parsed).unwrap(), raw);
    }
}

#[test]
fn invitation_state_serializes_snake_case() {
    let pending = serde_json::to_value(InvitationState::Pending).expect("serialize Pending");
    let accepted = serde_json::to_value(InvitationState::Accepted).expect("serialize Accepted");
    let expired = serde_json::to_value(InvitationState::Expired).expect("serialize Expired");
    assert_eq!(pending, "pending");
    assert_eq!(accepted, "accepted");
    assert_eq!(expired, "expired");
    for raw in ["\"pending\"", "\"accepted\"", "\"expired\""] {
        let parsed: InvitationState =
            serde_json::from_str(raw).expect("deserialize InvitationState");
        assert_eq!(serde_json::to_string(&parsed).unwrap(), raw);
    }
}


#[test]
fn invitation_serializes_with_v1_field_names() {
    let invitation = Invitation {
        token: "tok-1".into(),
        target_type: InvitationTargetType::Group,
        target_id: "g1".into(),
        state: InvitationState::Pending,
        expires_at: Some(3600),
        created_at: 42,
    };
    let json = serde_json::to_value(&invitation).expect("serialize Invitation");
    assert_eq!(json["token"], "tok-1");
    assert_eq!(json["target_type"], "group");
    assert_eq!(json["target_id"], "g1");
    assert_eq!(json["state"], "pending");
    assert_eq!(json["expires_at"], 3600);
    assert_eq!(json["created_at"], 42);

    let without_expiry = Invitation {
        expires_at: None,
        ..invitation
    };
    let json = serde_json::to_value(&without_expiry).expect("serialize Invitation without expiry");
    assert!(json.get("expires_at").is_none());
}

#[test]
fn invitation_accept_result_serializes_with_v1_field_names() {
    let result = InvitationAcceptResult {
        target_type: InvitationTargetType::Session,
        target_id: "s1".into(),
        joined: true,
        already_joined: Some(false),
    };
    let json = serde_json::to_value(&result).expect("serialize InvitationAcceptResult");
    assert_eq!(json["target_type"], "session");
    assert_eq!(json["target_id"], "s1");
    assert_eq!(json["joined"], true);
    assert_eq!(json["already_joined"], false);

    let first_accept = InvitationAcceptResult {
        already_joined: None,
        ..result
    };
    let json = serde_json::to_value(&first_accept).expect("serialize first accept");
    assert!(json.get("already_joined").is_none());
}



#[test]
fn authenticated_caller_can_be_carried_in_invitation_command() {
    let command = AcceptInvitation {
        caller: human_caller(),
        token: "tok-1".into(),
        message_view_scope: None,
    };
    assert_eq!(command.caller.user.expect("User").id, "staff-1");
    assert_eq!(command.token, "tok-1");
}

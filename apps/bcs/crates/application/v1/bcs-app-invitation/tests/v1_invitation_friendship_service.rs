//! Integration tests for the V1 Invitation + Friend-Connection facade.
//!
//! Exercises the `InvitationService`, `FriendConnectionService` and Bot Owner
//! roster impls against the real in-memory store stack (GroupCore / BotCore /
//! SessionManagementService), mirroring the sibling `bcs-app-group` /
//! `bcs-app-session` test harnesses. The friend-connection cases inject the
//! shared `FakeConnectService` fake (see `tests/support`) because the facade
//! is converged onto the edge-permission connect use case.

mod support;

use std::sync::Arc;

use async_trait::async_trait;
use bcs_bot::BotCore;
use bcs_bot_store::MemoryBotRepo;
use bcs_domain::{
    edge_permission::{FriendListEntry, PermissionRequest, RequestKind, RequestStatus},
    invite_token_encode, InviteTargetType, InviteTokenPayload,
};
use bcs_group::application::invite::InviteServiceImpl;
use bcs_group::{GroupCore, MemoryGroupRepo};
use bcs_service_api::application::invite::{CreateInviteTokenCommand, InviteService};
use bcs_service_api::application::session::{CreateOrReactivateCommand, SessionManagementService};
use bcs_service_api::application::v1::{
    AcceptInvitation, ApplicationError, AuthenticatedCaller,
    AuthenticatedUserIdentity,
    CreateGroupInvitation, CreateSessionInvitation, InvitationService,
    InvitationState, InvitationTargetType,
};
use bcs_service_api::port::repo::{GroupRepoPort, NewSessionParams, SessionRepoPort};
use bcs_service_api::{
    BotCapabilities, BotRegistryCoreService, Group, GroupCoreService,
    GroupKind, GroupStatus, GroupStrategy, Participant, ParticipantRole, SessionKind,
};
use bcs_service_api::{RequestAuthHeaders, ServiceError, ServiceResult};
use bcs_session::SessionManagementServiceImpl;
use bcs_session_store::MemorySessionRepo;
use bcs_test_support::NoopSystemMessageService;

use bcs_app_invitation::{
    InvitationFriendshipServiceConfig, InvitationFriendshipServiceImpl,
};
use support::FakeConnectService;

const SECRET: &[u8] = b"test-invite-secret-32-bytes-long!!";

struct Fixture {
    service: InvitationFriendshipServiceImpl,
    groups: Arc<GroupCore>,
    bots: Arc<BotCore>,
    sessions: Arc<SessionManagementServiceImpl>,
    invite: Arc<dyn InviteService>,
    authority_repo: Arc<MemoryBotRepo>,
    connect: Arc<FakeConnectService>,
}

impl Fixture {
    async fn new() -> Self {
        let group_repo: Arc<dyn GroupRepoPort> = Arc::new(MemoryGroupRepo::new());
        let groups = Arc::new(GroupCore::with_repo(group_repo.clone()));
        let bots = Arc::new(BotCore::memory());
        let session_repo: Arc<dyn SessionRepoPort> = Arc::new(MemorySessionRepo::new());
        let sessions = Arc::new(SessionManagementServiceImpl::new(
            session_repo.clone(),
            group_repo.clone(),
        ));
        // Legacy `InviteService` implementation: V1 `accept_invitation` pivoted
        // to delegate `join_*_by_invite` here (Vcj6H) so the accept path
        // creates a Human Participant exactly the way legacy invite links do.
        // `NoopSystemMessageService` covers the `join_session_by_invite`
        // notification path without forcing a real dispatcher into the
        // fixture.
        let authority_repo = Arc::new(MemoryBotRepo::new());
        let invite: Arc<dyn InviteService> = Arc::new(InviteServiceImpl {
            registry: bots.clone(),
            group: groups.clone(),
            session: sessions.clone(),
            system_message: Arc::new(NoopSystemMessageService),
            token_secret: SECRET.to_vec(),
            default_ttl_seconds: 3600,
            base_url: None,
            group_link_url: None,
            session_link_url: None,
            bot_authority: Some(
                bcs_test_support::authority_hook_for(
                    authority_repo.clone(),
                ),
            ),
        });
        let connect = Arc::new(FakeConnectService::new());
        let service = InvitationFriendshipServiceImpl::new(
            groups.clone(),
            sessions.clone(),
            bots.clone(),
            invite.clone(),
            SECRET.to_vec(),
            InvitationFriendshipServiceConfig {
                default_ttl_seconds: 3600,
            },
        )
        .with_bot_authority_hook(
            bcs_test_support::authority_hook_for(authority_repo.clone()),
        )
        .with_friend_connection_service(connect.clone());
        Self {
            service,
            groups,
            bots,
            sessions,
            invite,
            authority_repo,
            connect,
        }
    }

    async fn add_bot(&self, bot_uuid: &str) {
        self.add_bot_with_visibility(bot_uuid, "public").await;
    }

    async fn add_bot_with_visibility(&self, bot_uuid: &str, visibility: &str) {
        let owner = Self::bot_owner(bot_uuid);
        self.bots
            .register(
                bot_uuid.to_string(),
                BotCapabilities {
                    name: Some(bot_uuid.to_string()),
                    visibility: visibility.into(),
                    ..Default::default()
                },
            )
            .await
            .expect("register bot");
        self.bots
            .save_created_by(bot_uuid, owner, true)
            .await
            .expect("assign test Bot owner");
        // Row 11: the CURRENT owner edge replaces the
        // historical `created_by` fact.
        bcs_test_support::grant_owner_edge(&self.authority_repo, bot_uuid, owner)
            .await;
    }

    async fn store_group(&self, group_id: &str, driver: &str) {
        let mut group = Group::new(
            group_id,
            driver,
            vec![Participant::bot(driver, ParticipantRole::Driver)],
        );
        group.originator = Some(Self::human_actor_id("staff-1"));
        group.label = Some(group_id.to_string());
        group.group_strategy = GroupStrategy::Chat;
        self.groups.upsert(group).await.expect("store group");
    }

    async fn store_legacy_group(
        &self,
        group_id: &str,
        driver_bot: &str,
        originator_actor: &str,
    ) {
        let mut group = Group::new(
            group_id,
            driver_bot,
            vec![Participant::bot(driver_bot, ParticipantRole::Driver)],
        );
        group.originator = Some(originator_actor.to_string());
        group.label = Some(group_id.to_string());
        group.group_strategy = GroupStrategy::Chat;
        self.groups.upsert(group).await.expect("store legacy group");
    }

    /// Helper for Vcj6P: store a group whose `status` is set to a non-active
    /// value so the V1 group mint path rejects with `conflict`.
    async fn store_group_with_status(
        &self,
        group_id: &str,
        driver: &str,
        status: GroupStatus,
    ) {
        let mut group = Group::new(
            group_id,
            driver,
            vec![Participant::bot(driver, ParticipantRole::Driver)],
        );
        group.originator = Some(Self::human_actor_id("staff-1"));
        group.label = Some(group_id.to_string());
        group.group_strategy = GroupStrategy::Chat;
        group.status = status;
        self.groups.upsert(group).await.expect("store group");
    }

    /// Helper for Vcj6M: store a DM parent group so a session invitation mint
    /// is rejected with `forbidden`.
    async fn store_dm_group(&self, group_id: &str, driver: &str, other: &str) {
        let mut group = Group::new(
            group_id,
            driver,
            vec![
                Participant::bot(driver, ParticipantRole::Driver),
                Participant::bot(other, ParticipantRole::Consultant),
            ],
        );
        group.originator = Some(Self::human_actor_id("staff-1"));
        group.label = Some(group_id.to_string());
        group.group_strategy = GroupStrategy::Chat;
        group.group_kind = GroupKind::Dm;
        self.groups.upsert(group).await.expect("store dm group");
    }

    async fn set_group_status(&self, group_id: &str, status: GroupStatus) {
        let mut group = self.groups.get(group_id).await.expect("group present");
        group.status = status;
        self.groups.upsert(group).await.expect("update group status");
    }

    async fn create_session(&self, group_id: &str, driver: &str) -> String {
        self.create_session_with_participants(
            group_id,
            driver,
            vec![Participant::bot(driver, ParticipantRole::Driver)],
        )
        .await
    }

    /// Like `create_session`, but seeds the session with the given
    /// participants (the driver is always included first).
    async fn create_session_with_participants(
        &self,
        group_id: &str,
        driver: &str,
        participants: Vec<Participant>,
    ) -> String {
        let group = self
            .groups
            .get(group_id)
            .await
            .expect("group exists for session");
        let params = NewSessionParams {
            session_kind: SessionKind::Chat,
            participants,
            group_version: Some(group.version),
            caller_id: Some(driver.to_string()),
            caller_principal: Some(driver.to_string()),
            input: None,
            created_by: Some(driver.to_string()),
            session_title: Some(format!("{group_id}-session")),
            id: None,
            meta: None,
            message_visibility_version: 1,
        };
        let outcome = self
            .sessions
            .create_or_reactivate(CreateOrReactivateCommand {
                group_id: group_id.to_string(),
                session_id: None,
                params,
            })
            .await
            .expect("create session");
        outcome.session.id
    }

    fn bot_owner(bot_uuid: &str) -> &str {
        match bot_uuid {
            "bot-a" => "staff-1",
            "bot-b" => "staff-2",
            "bot-c" => "staff-3",
            "bot-x" => "staff-x",
            _ => "staff-owner",
        }
    }

    fn bot_principal(bot_uuid: &str) -> AuthenticatedCaller {
        Self::human_principal(Self::bot_owner(bot_uuid))
    }

    fn human_principal(subject_id: &str) -> AuthenticatedCaller {
        AuthenticatedCaller {
            tenant: Some("dev".into()),
            user: Some(AuthenticatedUserIdentity {
                id: subject_id.to_string(),
                username: subject_id.to_string(),
                display_name: None,
                full_name: None,
            }),
            bot: None,
            app: None,
            access_key: None,
        }
    }

    fn human_principal_with_display(subject_id: &str, display_name: &str) -> AuthenticatedCaller {
        AuthenticatedCaller {
            tenant: Some("dev".into()),
            user: Some(AuthenticatedUserIdentity {
                id: subject_id.to_string(),
                username: subject_id.to_string(),
                display_name: Some(display_name.to_string()),
                full_name: None,
            }),
            bot: None,
            app: None,
            access_key: None,
        }
    }

    fn bot_only_caller(bot_uuid: &str) -> AuthenticatedCaller {
        AuthenticatedCaller {
            tenant: Some("dev".into()),
            user: None,
            bot: Some(bcs_service_api::application::v1::AuthenticatedBotIdentity {
                bot_uuid: bot_uuid.into(),
                owner_id: "staff-1".into(),
                app_id: 1,
                agent_code: "agent".into(),
            }),
            app: None,
            access_key: None,
        }
    }

    /// Actor ID legacy `ensure_human` records for the given staff_no. Used in
    /// tests to assert the joining Human participant lands under
    /// `human_<staff_no>` matching legacy convention.
    fn human_actor_id(staff_no: &str) -> String {
        format!("human_{staff_no}")
    }
}

fn assert_code(error: ApplicationError, expected: &str) {
    assert_eq!(error.code(), expected);
}

fn now_secs() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

// ── InvitationService ─────────────────────────────────────────────────

#[tokio::test]
async fn create_group_invitation_manager_ok() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let invitation = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: Some(1800),
        })
        .await
        .expect("manager may create invitation");

    assert_eq!(invitation.target_type, InvitationTargetType::Group);
    assert_eq!(invitation.target_id, "grp-1");
    assert_eq!(invitation.state, InvitationState::Pending);
    assert!(invitation.expires_at.is_some());
    assert!(invitation.created_at > 0);

    // The token must decode to a V1 payload carrying target_type = Group.
    let payload = bcs_domain::invite_token_decode_and_verify(&invitation.token, SECRET)
        .expect("token decodes");
    assert_eq!(payload.id, "grp-1");
    assert_eq!(payload.target_type, Some(InviteTargetType::Group));
}

#[tokio::test]
async fn human_owner_of_legacy_group_originator_bot_can_create_group_invitation() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;
    fx.store_legacy_group("grp-1", "bot-b", "bot-a")
        .await;

    let invitation = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::human_principal("staff-1"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect("Human owner may act for the group originator Bot");

    assert_eq!(invitation.target_type, InvitationTargetType::Group);
    assert_eq!(invitation.target_id, "grp-1");
}

#[tokio::test]
async fn create_group_invitation_non_manager_forbidden() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;
    fx.store_group("grp-1", "bot-a").await;

    let error = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-b"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect_err("non-manager is forbidden");

    assert!(matches!(error, ApplicationError::Forbidden(_)));
}

#[tokio::test]
async fn create_group_invitation_dm_group_rejected() {
    // VaGQI: DM (DirectMessage) groups are pairwise (participant_count=2);
    // minting an invitation would let a third participant join via accept, so
    // the facade must reject the mint, mirroring the legacy invite service.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;

    // Seed a DM group whose driver is bot-a (the manager).
    let mut group = Group::new(
        "dm-1",
        "bot-a",
        vec![
            Participant::bot("bot-a", ParticipantRole::Driver),
            Participant::bot("bot-b", ParticipantRole::Consultant),
        ],
    );
    group.originator = Some("bot-a".to_string());
    group.label = Some("dm-1".to_string());
    group.group_strategy = GroupStrategy::Chat;
    group.group_kind = GroupKind::Dm;
    fx.groups.upsert(group).await.expect("store dm group");

    let error = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "dm-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect_err("DM groups reject invitation minting");

    // Legacy invite service rejects DM with Forbidden; V1 mirrors it.
    assert!(
        matches!(error, ApplicationError::Forbidden(_)),
        "expected Forbidden, got {error:?}",
    );
    assert_eq!(error.code(), "forbidden");
}

#[tokio::test]
async fn create_session_invitation_session_participant_ok() {
    // Session invitations are gated on session membership only: a Human
    // Consultant participant — not the group driver, originator, or a bot
    // owner — may mint. staff-9 holds no group-level privilege on grp-1.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;
    let session_id = fx
        .create_session_with_participants(
            "grp-1",
            "bot-a",
            vec![
                Participant::bot("bot-a", ParticipantRole::Driver),
                Participant::human(
                    Fixture::human_actor_id("staff-9"),
                    ParticipantRole::Consultant,
                ),
            ],
        )
        .await;

    let invitation = fx
        .service
        .create_session_invitation(CreateSessionInvitation {
            caller: Fixture::human_principal("staff-9"),
            session_id: session_id.clone(),
            expires_in_seconds: None,
        })
        .await
        .expect("session participant may create session invitation");

    assert_eq!(invitation.target_type, InvitationTargetType::Session);
    assert_eq!(invitation.target_id, session_id);

    let payload = bcs_domain::invite_token_decode_and_verify(&invitation.token, SECRET)
        .expect("token decodes");
    assert_eq!(payload.id, session_id);
    assert_eq!(payload.target_type, Some(InviteTargetType::Session));
}

#[tokio::test]
async fn create_session_invitation_human_owner_of_participant_bot_ok() {
    // A Human caller who is not itself a session participant may still mint
    // when one of the Human's owned Bots participates in the session.
    // staff-1 owns bot-a (see `Fixture::bot_owner`), which is the session's
    // driver participant.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_legacy_group("grp-1", "bot-a", "human_other")
        .await;
    let session_id = fx.create_session("grp-1", "bot-a").await;

    let invitation = fx
        .service
        .create_session_invitation(CreateSessionInvitation {
            caller: Fixture::human_principal("staff-1"),
            session_id: session_id.clone(),
            expires_in_seconds: None,
        })
        .await
        .expect("owner of a participant Bot may create session invitation");

    assert_eq!(invitation.target_type, InvitationTargetType::Session);
    assert_eq!(invitation.target_id, session_id);
}

#[tokio::test]
async fn create_session_invitation_non_participant_forbidden() {
    // A Human caller with no session membership of its own and no owned Bot in
    // the session is forbidden; group-level privilege does not substitute for
    // session membership.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_legacy_group("grp-1", "bot-a", "human_other")
        .await;
    let session_id = fx.create_session("grp-1", "bot-a").await;

    let error = fx
        .service
        .create_session_invitation(CreateSessionInvitation {
            caller: Fixture::human_principal("staff-9"),
            session_id: session_id.clone(),
            expires_in_seconds: None,
        })
        .await
        .expect_err("non-participant without a participant Bot is forbidden");

    assert!(
        matches!(error, ApplicationError::Forbidden(_)),
        "expected Forbidden, got {error:?}",
    );
    assert_eq!(error.code(), "forbidden");
}

#[tokio::test]
async fn create_group_invitation_inactive_group_rejected() {
    // Vcj6P: legacy `create_group_invite_token` L151-153 rejects "group is not
    // active". V1 mirrors it so a Completed/Closed/Error group cannot mint an
    // invitation token.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group_with_status("grp-1", "bot-a", GroupStatus::Completed).await;

    let error = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect_err("inactive group rejects mint");

    assert!(
        matches!(error, ApplicationError::Conflict { .. }),
        "expected Conflict, got {error:?}",
    );
    assert_eq!(error.code(), "conflict");
}

#[tokio::test]
async fn create_session_invitation_dm_parent_group_rejected() {
    // Vcj6M: legacy `create_session_invite_token` L186-189 rejects DM parent
    // groups. V1 mirrors it so session invitations on pairwise DM targets are
    // not minted (a third participant cannot join a DM).
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;
    fx.store_dm_group("dm-1", "bot-a", "bot-b").await;
    let session_id = fx.create_session("dm-1", "bot-a").await;

    let error = fx
        .service
        .create_session_invitation(CreateSessionInvitation {
            caller: Fixture::bot_principal("bot-a"),
            session_id: session_id.clone(),
            expires_in_seconds: None,
        })
        .await
        .expect_err("DM parent group rejects session invitation mint");

    assert!(
        matches!(error, ApplicationError::Forbidden(_)),
        "expected Forbidden, got {error:?}",
    );
    assert_eq!(error.code(), "forbidden");
}

#[tokio::test]
async fn create_session_invitation_allows_non_active_parent_group() {
    // Vcj6P: legacy `create_session_invite_token` never checks the parent
    // Group's lifecycle status. V1 follows the same precedent so terminal or
    // paused Groups can still share their Sessions.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;
    let session_id = fx.create_session("grp-1", "bot-a").await;

    for status in [
        GroupStatus::Inactive,
        GroupStatus::Completed,
        GroupStatus::Closed,
        GroupStatus::Error,
    ] {
        fx.set_group_status("grp-1", status).await;

        let invitation = fx
            .service
            .create_session_invitation(CreateSessionInvitation {
                caller: Fixture::bot_principal("bot-a"),
                session_id: session_id.clone(),
                expires_in_seconds: None,
            })
            .await
            .expect("non-active parent group still allows session invitation mint");

        assert_eq!(invitation.target_type, InvitationTargetType::Session);
        assert_eq!(invitation.target_id, session_id);
    }
}

#[tokio::test]
async fn accept_invitation_human_joins_group() {
    // Vcj6H: V1 accept pivoted to legacy Human-only. A Human Principal accepts
    // via `staff_no` (subject id); the legacy `join_group_by_invite` path
    // creates a Human Participant (Consultant role, Present mode), not a Bot.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let invitation = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect("create invitation");

    let result = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token: invitation.token,
            message_view_scope: None,
        })
        .await
        .expect("human accepts");

    assert_eq!(result.target_type, InvitationTargetType::Group);
    assert_eq!(result.target_id, "grp-1");
    assert!(result.joined);
    assert_eq!(result.already_joined, Some(false));

    let group = fx.groups.get("grp-1").await.expect("group present");
    let actor = Fixture::human_actor_id("staff-1");
    let joined_as = group
        .participants
        .iter()
        .find(|p| p.bot_uuid == actor)
        .expect("human participant is now a member");
    assert_eq!(joined_as.role, ParticipantRole::Consultant);
    assert_eq!(joined_as.actor_kind, bcs_service_api::ActorKind::Human);
    assert_eq!(
        joined_as.mode,
        Some(bcs_service_api::ParticipantMode::Present)
    );
}

#[tokio::test]
async fn accept_invitation_human_display_name_provides_nick_name() {
    // Vcj6H (companion): when the Human Principal carries a `display_name`, the
    // V1 facade forwards it as `nick_name` to the legacy `JoinByInviteCommand`,
    // and the legacy `join_group_by_invite` writes the Participant `bot_name`
    // from that nick_name — not from the staff_no or fallback username.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let invitation = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect("create invitation");

    let result = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal_with_display("staff-1", "Alice"),
            token: invitation.token,
            message_view_scope: None,
        })
        .await
        .expect("human accepts with display_name");
    assert!(result.joined);

    let group = fx.groups.get("grp-1").await.expect("group present");
    let joined_as = group
        .participants
        .iter()
        .find(|p| p.bot_uuid == Fixture::human_actor_id("staff-1"))
        .expect("alice is now a participant");
    assert_eq!(joined_as.bot_name.as_deref(), Some("Alice"));
    assert_eq!(joined_as.actor_kind, bcs_service_api::ActorKind::Human);
}

#[tokio::test]
async fn accept_invitation_caller_without_user_rejected() {
    // Vcj6H: a valid Caller without User may not accept invitations. In
    // particular, Bot owner_id is not a Human fallback.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;
    fx.store_group("grp-1", "bot-a").await;

    let invitation = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect("create invitation");

    let error = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::bot_only_caller("bot-b"),
            token: invitation.token,
            message_view_scope: None,
        })
        .await
        .expect_err("caller without User rejected");

    assert!(
        matches!(error, ApplicationError::Forbidden(_)),
        "expected Forbidden, got {error:?}",
    );
    assert_eq!(error.code(), "forbidden");

    // Regression guard: no participant landed on the group.
    let group = fx.groups.get("grp-1").await.expect("group present");
    assert!(
        !group
            .participants
            .iter()
            .any(|p| p.bot_uuid == "bot-b" || p.bot_uuid == "human_bot-b"),
        "bot principal accept must not write a participant, got {group:?}",
    );
}

#[tokio::test]
async fn accept_invitation_expired_is_gone() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let expired = invite_token_encode(
        &InviteTokenPayload {
            v: 1,
            id: "grp-1".to_string(),
            exp: 1, // far in the past
            target_type: Some(InviteTargetType::Group),
        },
        SECRET,
    );

    let error = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token: expired,
            message_view_scope: None,
        })
        .await
        .expect_err("expired token is Gone");

    assert!(matches!(error, ApplicationError::Gone { .. }));
    assert_eq!(error.code(), "invitation_expired");
}

#[tokio::test]
async fn accept_invitation_legacy_token_without_target_type_rejected() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let legacy = invite_token_encode(
        &InviteTokenPayload {
            v: 1,
            id: "grp-1".to_string(),
            exp: now_secs() + 3600,
            target_type: None,
        },
        SECRET,
    );

    let error = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token: legacy,
            message_view_scope: None,
        })
        .await
        .expect_err("legacy token rejected");

    assert_code(error, "invalid_request");
}

#[tokio::test]
async fn accept_invitation_accepts_legacy_route_group_token() {
    // Compatibility: the legacy `bcs-http` invite routes now mint tokens that
    // carry `target_type`, so a token from `create_group_invite_link` is
    // accepted and routed by V1 `acceptInvitation`.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let legacy = fx
        .invite
        .create_group_invite_token(CreateInviteTokenCommand {
            caller_actor_id: Some("bot-a".to_string()),
            caller_staff_no: None,
            target_id: "grp-1".to_string(),
            ttl_seconds: None,
        })
        .await
        .expect("legacy group invite link");

    let result = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-9"),
            token: legacy.invite_token,
            message_view_scope: None,
        })
        .await
        .expect("V1 accepts the legacy-route group token");

    assert_eq!(result.target_type, InvitationTargetType::Group);
    assert_eq!(result.target_id, "grp-1");
    assert!(result.joined);

    let group = fx.groups.get("grp-1").await.expect("group present");
    let actor = Fixture::human_actor_id("staff-9");
    assert!(group.participants.iter().any(|p| p.bot_uuid == actor));
}

#[tokio::test]
async fn accept_invitation_accepts_legacy_route_session_token() {
    // Compatibility: a token from the legacy `create_session_invite_link`
    // route carries `target_type: session` and is accepted by V1
    // `acceptInvitation`, joining the human to the session.
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;
    let session_id = fx.create_session("grp-1", "bot-a").await;

    let legacy = fx
        .invite
        .create_session_invite_token(CreateInviteTokenCommand {
            caller_actor_id: Some("bot-a".to_string()),
            caller_staff_no: None,
            target_id: session_id.clone(),
            ttl_seconds: None,
        })
        .await
        .expect("legacy session invite link");

    let result = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-9"),
            token: legacy.invite_token,
            message_view_scope: None,
        })
        .await
        .expect("V1 accepts the legacy-route session token");

    assert_eq!(result.target_type, InvitationTargetType::Session);
    assert_eq!(result.target_id, session_id);
    assert!(result.joined);

    let session = fx
        .sessions
        .get(&session_id)
        .await
        .expect("session lookup")
        .expect("session present");
    let actor = Fixture::human_actor_id("staff-9");
    assert!(session.participants.iter().any(|p| p.bot_uuid == actor));
}

#[tokio::test]
async fn accept_invitation_already_member_is_idempotent() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;

    let invitation = fx
        .service
        .create_group_invitation(CreateGroupInvitation {
            caller: Fixture::bot_principal("bot-a"),
            group_id: "grp-1".to_string(),
            expires_in_seconds: None,
        })
        .await
        .expect("create invitation");

    fx.service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token: invitation.token.clone(),
            message_view_scope: None,
        })
        .await
        .expect("first accept");

    let result = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token: invitation.token,
            message_view_scope: None,
        })
        .await
        .expect("second accept is idempotent");

    assert!(!result.joined);
    assert_eq!(result.already_joined, Some(true));
}

#[tokio::test]
async fn accept_invitation_session_target_joins() {
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.store_group("grp-1", "bot-a").await;
    // staff-9 is the session participant who mints; staff-1 is the invitee.
    let session_id = fx
        .create_session_with_participants(
            "grp-1",
            "bot-a",
            vec![
                Participant::bot("bot-a", ParticipantRole::Driver),
                Participant::human(
                    Fixture::human_actor_id("staff-9"),
                    ParticipantRole::Consultant,
                ),
            ],
        )
        .await;

    let invitation = fx
        .service
        .create_session_invitation(CreateSessionInvitation {
            caller: Fixture::human_principal("staff-9"),
            session_id: session_id.clone(),
            expires_in_seconds: None,
        })
        .await
        .expect("create session invitation");

    let result = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token: invitation.token,
            message_view_scope: None,
        })
        .await
        .expect("human joins session");

    assert_eq!(result.target_type, InvitationTargetType::Session);
    assert!(result.joined);
    let session = fx
        .sessions
        .get(&session_id)
        .await
        .expect("session lookup")
        .expect("session present");
    let actor = Fixture::human_actor_id("staff-1");
    assert!(session.participants.iter().any(|p| p.bot_uuid == actor));
    let joined = session
        .participants
        .iter()
        .find(|p| p.bot_uuid == actor)
        .expect("human participant present");
    assert_eq!(joined.role, ParticipantRole::Consultant);
    assert_eq!(joined.actor_kind, bcs_service_api::ActorKind::Human);
}

#[tokio::test]
async fn accept_invitation_target_group_deleted_returns_invitation_not_found() {
    // V1 `acceptInvitation` 404 contract declares only `invitation_not_found`;
    // when the invitation token points at a Group that no longer exists, the
    // facade must NOT surface a `group_not_found` code (which would leak the
    // target type and expose an undeclared error code).
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;

    // Mint a V1 invitation token against a group id that was never stored,
    // simulating "target deleted before accept".
    let token = invite_token_encode(
        &InviteTokenPayload {
            v: 1,
            id: "grp-deleted".to_string(),
            exp: now_secs() + 3600,
            target_type: Some(InviteTargetType::Group),
        },
        SECRET,
    );

    let error = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token,
            message_view_scope: None,
        })
        .await
        .expect_err("missing group target is invitation_not_found");

    assert!(
        matches!(error, ApplicationError::NotFound { .. }),
        "expected ApplicationError::NotFound, got {error:?}",
    );
    assert_eq!(error.code(), "invitation_not_found");
    // Regression guard: the old code path surfaced `group_not_found`. Ensure
    // the target-type leak does not silently return.
    assert_ne!(error.code(), "group_not_found");
}

#[tokio::test]
async fn accept_invitation_target_session_deleted_returns_invitation_not_found() {
    // V1 `acceptInvitation` 404 contract declares only `invitation_not_found`;
    // when the invitation token points at a Session that no longer exists, the
    // facade must NOT surface a `session_not_found` code (which would leak the
    // target type and expose an undeclared error code).
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;

    // Mint a V1 invitation token against a session id that was never stored,
    // simulating "target deleted before accept".
    let token = invite_token_encode(
        &InviteTokenPayload {
            v: 1,
            id: "session-deleted".to_string(),
            exp: now_secs() + 3600,
            target_type: Some(InviteTargetType::Session),
        },
        SECRET,
    );

    let error = fx
        .service
        .accept_invitation(AcceptInvitation {
            caller: Fixture::human_principal("staff-1"),
            token,
            message_view_scope: None,
        })
        .await
        .expect_err("missing session target is invitation_not_found");

    assert!(
        matches!(error, ApplicationError::NotFound { .. }),
        "expected ApplicationError::NotFound, got {error:?}",
    );
    assert_eq!(error.code(), "invitation_not_found");
    // Regression guard: the old code path surfaced `session_not_found`. Ensure
    // the target-type leak does not silently return.
    assert_ne!(error.code(), "session_not_found");
}

// The fake models a paged service; the facade must not page/filter a second time.
#[derive(Default)]
struct FriendListConnect {
    fail: bool,
    total_override: Option<u64>,
}

#[async_trait]
impl bcs_service_api::application::connect::ConnectService for FriendListConnect {
    async fn create_connect(&self, _: &str, _: &str, _: Option<String>, _: Option<RequestAuthHeaders>) -> ServiceResult<bcs_service_api::application::connect::ConnectResult> { unreachable!() }
    async fn approve(&self, _: &str, _: &str, _: Option<RequestAuthHeaders>) -> ServiceResult<Vec<u64>> { unreachable!() }
    async fn reject(&self, _: &str, _: &str, _: Option<String>) -> ServiceResult<()> { unreachable!() }
    async fn cancel(&self, _: &str) -> ServiceResult<()> { unreachable!() }
    async fn get_request(&self, _: &str) -> ServiceResult<PermissionRequest> { unreachable!() }
    async fn revoke_friend(&self, _: &str, _: &str, _: Option<RequestAuthHeaders>) -> ServiceResult<Vec<u64>> { unreachable!() }
    async fn list_requests(&self, _: &str, _: bcs_service_api::application::connect::RequestDirection, _: Option<RequestStatus>, _: u32, _: u32) -> ServiceResult<bcs_service_api::application::connect::RequestsPage> { unreachable!() }
    async fn list_friends(&self, _: &str) -> ServiceResult<Vec<FriendListEntry>> {
        panic!("V1 must not fetch the full friend list")
    }
    async fn list_friends_paginated(
        &self,
        actor: &str,
        query: bcs_service_api::application::connect::FriendListQuery,
    ) -> ServiceResult<bcs_service_api::application::connect::FriendEntriesPage> {
        assert_eq!(actor, "bot-1");
        if self.fail {
            return Err(ServiceError::InternalError("friend read failed".into()));
        }
        let mut items: Vec<_> = [
            ("human_2002", bcs_domain::ActorKind::Human),
            ("bot-2", bcs_domain::ActorKind::Bot),
            ("human_1001", bcs_domain::ActorKind::Human),
        ].into_iter().map(|(id, kind)| FriendListEntry {
            actor_id: id.into(), kind, name: None, summary: None, is_online: false,
        }).filter(|entry| query.target_type.is_none_or(|kind| entry.kind == kind)).collect();
        items.sort_by(|a, b| a.actor_id.cmp(&b.actor_id));
        let total = self.total_override.unwrap_or(items.len() as u64);
        let items = items.into_iter().skip(query.offset as usize).take(query.limit as usize).collect();
        Ok(bcs_service_api::application::connect::FriendEntriesPage { items, total })
    }
}

#[tokio::test]
async fn friend_connections_forward_filter_and_pagination() {
    use bcs_service_api::application::v1::{FriendConnectionService, FriendConnectionActor, FriendConnectionActorType as Kind, ListFriendConnections};
    let fixture = Fixture::new().await;
    let service = fixture.service.with_friend_connection_service(Arc::new(FriendListConnect::default()));
    let command = |target_type, page, page_size| ListFriendConnections {
        caller: Fixture::bot_only_caller("bot-1"),
        actor: FriendConnectionActor { actor_type: Kind::Bot, id: "bot-1".into() },
        target_type, page, page_size,
    };
    let first = service.list_friend_connections(command(Some(Kind::Human), 1, 1)).await.unwrap();
    assert_eq!((first.total, first.page, first.page_size), (2, 1, 1));
    assert_eq!(first.items.len(), 1);
    assert_eq!(first.items[0].actor, FriendConnectionActor { actor_type: Kind::Human, id: "1001".into() });
    let second = service.list_friend_connections(command(Some(Kind::Human), 2, 1)).await.unwrap();
    assert_eq!(second.total, 2);
    assert_eq!(second.items[0].actor.id, "2002");
    let bots = service.list_friend_connections(command(Some(Kind::Bot), 1, 20)).await.unwrap();
    assert_eq!(bots.total, 1);
    assert_eq!(bots.items[0].actor.actor_type, Kind::Bot);
    let all = service.list_friend_connections(command(None, 1, 20)).await.unwrap();
    assert_eq!(all.total, 3);
    assert_eq!(all.items.len(), 3);
    for page in [3, u32::MAX] {
        let empty = service.list_friend_connections(command(Some(Kind::Human), page, 100)).await.unwrap();
        assert_eq!(empty.total, 2);
        assert!(empty.items.is_empty());
    }
    for (page, size) in [(0, 20), (1, 0), (1, 101)] {
        assert_eq!(service.list_friend_connections(command(None, page, size)).await.unwrap_err().code(), "invalid_request");
    }
    let mut unauthorized = command(None, 1, 20);
    unauthorized.actor.id = "another-bot".into();
    assert_eq!(service.list_friend_connections(unauthorized).await.unwrap_err().code(), "forbidden");
}

#[tokio::test]
async fn friend_connections_propagate_read_errors_and_count_overflow() {
    use bcs_service_api::application::v1::{FriendConnectionService, FriendConnectionActor, FriendConnectionActorType, ListFriendConnections};
    for connect in [
        FriendListConnect { fail: true, total_override: None },
        FriendListConnect { fail: false, total_override: Some(u64::from(u32::MAX) + 1) },
    ] {
        let fixture = Fixture::new().await;
        let service = fixture.service.with_friend_connection_service(Arc::new(connect));
        let error = service.list_friend_connections(ListFriendConnections {
            caller: Fixture::bot_only_caller("bot-1"),
            actor: FriendConnectionActor { actor_type: FriendConnectionActorType::Bot, id: "bot-1".into() },
            target_type: None, page: 1, page_size: 20,
        }).await.unwrap_err();
        assert_eq!(error.code(), "internal_error");
    }
}

// ── Friend-connection forwarding / authorization regressions ─────────────
//
// The retired V1 friendship suites kept three still-applicable behaviors: the
// caller's inbound auth reaches the connect use case (owner notifications act
// as the acting Human), a decided request is re-read from the connect store
// (never a facade listing), and the receiver/creator authorization legs.

/// The V1 friend-connection commands forward the caller's inbound principal to
/// the connect use case, so downstream owner notifications authenticate as the
/// acting human. It is transport context only — the wire contract is unchanged.
#[tokio::test]
async fn friend_connection_commands_forward_the_inbound_request_auth() {
    use bcs_service_api::application::v1::{
        AcceptFriendConnectionRequest, CreateFriendConnectionRequest, FriendConnectionActor,
        FriendConnectionActorType as Kind, FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;

    let actor = |id: &str| FriendConnectionActor { actor_type: Kind::Bot, id: id.into() };
    let create_auth = RequestAuthHeaders {
        authorization: Some("Bearer user-token".to_string()),
        cookie: Some("session=abc".to_string()),
        forwarded_headers: vec![(
            "x-avernet-principal".to_string(),
            "principal-token".to_string(),
        )],
    };
    let created = fx
        .service
        .create_friend_connection_request(CreateFriendConnectionRequest {
            caller: Fixture::bot_principal("bot-a"),
            from_actor: Some(actor("bot-a")),
            to_actor: actor("bot-b"),
            message: None,
            request_auth: Some(create_auth.clone()),
        })
        .await
        .expect("create request");

    let accept_auth = RequestAuthHeaders {
        authorization: Some("Bearer owner-token".to_string()),
        cookie: None,
        forwarded_headers: Vec::new(),
    };
    fx.service
        .accept_friend_connection_request(AcceptFriendConnectionRequest {
            caller: Fixture::bot_principal("bot-b"),
            request_id: created.request_ids[0].clone(),
            request_auth: Some(accept_auth.clone()),
        })
        .await
        .expect("receiver accepts");

    assert_eq!(
        fx.connect.request_auths(),
        vec![
            ("create", Some(create_auth)),
            ("approve", Some(accept_auth)),
        ],
        "the V1 commands must forward request_auth verbatim to the connect use case"
    );
}

/// The decided request view is re-read from the connect store (F4): the
/// response carries the store row's identity, status and timestamps, so a
/// durable decision never projects stale or synthesized fields.
#[tokio::test]
async fn accept_returns_decided_request_from_the_connect_store() {
    use bcs_service_api::application::v1::{
        AcceptFriendConnectionRequest, FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;

    fx.connect.seed(PermissionRequest {
        request_id: "forward-1".to_string(),
        edge_id: None,
        env: "dev".to_string(),
        from_id: "bot-b".to_string(),
        to_id: "bot-a".to_string(),
        request_kind: RequestKind::Connect,
        requested_ref_id: None,
        requested_rules: None,
        message: None,
        status: RequestStatus::Pending,
        decision_reason: None,
        created_by: "bot-b".to_string(),
        decided_by: None,
        decided_at: None,
        created_at: 900,
        updated_at: 900,
    });

    let accepted = fx
        .service
        .accept_friend_connection_request(AcceptFriendConnectionRequest {
            caller: Fixture::bot_principal("bot-a"),
            request_id: "forward-1".to_string(),
            request_auth: None,
        })
        .await
        .expect("deciding the row must not fail after the mutation");

    assert_eq!(accepted.request_id, "forward-1");
    assert_eq!(accepted.from_actor.id, "bot-b");
    assert_eq!(accepted.to_actor.id, "bot-a");
    assert_eq!(
        accepted.status,
        bcs_service_api::application::v1::FriendConnectionRequestStatus::Approved
    );
    assert_eq!(
        accepted.decided_by.expect("decider recorded").id,
        "bot-a",
        "the view carries the connect-store decision record, not a synthesized one"
    );
    assert_eq!(
        fx.connect.status_of("forward-1"),
        Some(RequestStatus::Approved),
        "the store row carries the durable decision"
    );
}

/// Only the request receiver may decide: an unrelated owner gets `forbidden`
/// and the request stays pending; the cancel ASSET leg (row 12) keeps
/// `created_by` authorization — the receiver cannot cancel, the requester-side
/// owner can.
#[tokio::test]
async fn friend_connection_decision_and_cancel_keep_their_authorization_legs() {
    use bcs_service_api::application::v1::{
        AcceptFriendConnectionRequest, CancelFriendConnectionRequest, FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-a").await;
    fx.add_bot("bot-b").await;
    fx.add_bot("bot-x").await;

    let seed = |request_id: &str| PermissionRequest {
        request_id: request_id.to_string(),
        edge_id: None,
        env: "dev".to_string(),
        from_id: "bot-a".to_string(),
        to_id: "bot-b".to_string(),
        request_kind: RequestKind::Connect,
        requested_ref_id: None,
        requested_rules: None,
        message: None,
        status: RequestStatus::Pending,
        decision_reason: None,
        created_by: "bot-a".to_string(),
        decided_by: None,
        decided_at: None,
        created_at: 900,
        updated_at: 900,
    };

    // A caller managing a THIRD bot cannot accept bot-b's inbound request.
    fx.connect.seed(seed("decide-1"));
    let denied = fx
        .service
        .accept_friend_connection_request(AcceptFriendConnectionRequest {
            caller: Fixture::bot_principal("bot-x"),
            request_id: "decide-1".to_string(),
            request_auth: None,
        })
        .await
        .expect_err("non-receiver is denied");
    assert_code(denied, "forbidden");
    assert_eq!(
        fx.connect.status_of("decide-1"),
        Some(RequestStatus::Pending),
        "a denied accept must not decide the row"
    );

    // The receiver-side owner cannot cancel; the requester-side owner can.
    fx.connect.seed(seed("cancel-1"));
    let denied = fx
        .service
        .cancel_friend_connection_request(CancelFriendConnectionRequest {
            caller: Fixture::bot_principal("bot-b"),
            request_id: "cancel-1".to_string(),
        })
        .await
        .expect_err("the receiver is not the request asset owner");
    assert_code(denied, "forbidden");
    let cancelled = fx
        .service
        .cancel_friend_connection_request(CancelFriendConnectionRequest {
            caller: Fixture::bot_principal("bot-a"),
            request_id: "cancel-1".to_string(),
        })
        .await
        .expect("the requester-side owner cancels its own request");
    assert_eq!(
        cancelled.status,
        bcs_service_api::application::v1::FriendConnectionRequestStatus::Cancelled
    );
    assert_eq!(
        fx.connect.status_of("cancel-1"),
        Some(RequestStatus::Cancelled)
    );
}

// ── Owner-initiated friend removal (bot friend roster) ─────────────────
//
// `DeleteFriendConnection.actor` present switches the V1 delete from the
// caller-side self-removal to a managed-Bot Owner removal: the caller must
// be the Bot's CURRENT owner (`require_owner`), and the revoke runs through
// `ConnectService::revoke_friend_as_owner` in the orientation the durable
// implementation needs for its RemovedByOwner notice. The fake records the
// orientation through the inherited default body (which delegates to
// `revoke_friend`).

#[tokio::test]
async fn delete_friend_connection_without_actor_stays_caller_self_removal() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-9").await;
    fx.connect.add_friendship("human_staff-2", "bot-9");

    let deleted = fx
        .service
        .delete_friend_connection(DeleteFriendConnection {
            caller: Fixture::human_principal("staff-2"),
            actor: None,
            target_actor: FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-9".into(),
            },
            request_auth: None,
        })
        .await
        .expect("caller-side self-removal");
    assert!(deleted.deleted);
    assert_eq!(
        fx.connect.revoke_calls(),
        vec![("human_staff-2".to_string(), "bot-9".to_string())],
        "no actor keeps the byte-identical self-removal orientation"
    );
}

#[tokio::test]
async fn owner_remove_human_friend_orients_human_first() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // owner staff-2
    fx.connect.add_friendship("human_1001", "bot-b");

    let deleted = fx
        .service
        .delete_friend_connection(DeleteFriendConnection {
            caller: Fixture::human_principal("staff-2"),
            actor: Some(FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-b".into(),
            }),
            target_actor: FriendConnectionActor {
                actor_type: Kind::Human,
                id: "1001".into(),
            },
            request_auth: None,
        })
        .await
        .expect("owner removes the human friend");
    assert!(deleted.deleted);
    assert_eq!(
        fx.connect.revoke_calls(),
        vec![("human_1001".to_string(), "bot-b".to_string())],
        "human target → revoke_friend_as_owner(human_<id>, bot)"
    );
}

#[tokio::test]
async fn owner_remove_bot_friend_orients_managed_bot_first() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // owner staff-2
    fx.connect.add_friendship("bot-b", "friend-bot");

    let deleted = fx
        .service
        .delete_friend_connection(DeleteFriendConnection {
            caller: Fixture::human_principal("staff-2"),
            actor: Some(FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-b".into(),
            }),
            target_actor: FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "friend-bot".into(),
            },
            request_auth: None,
        })
        .await
        .expect("owner removes the bot friend");
    assert!(deleted.deleted);
    assert_eq!(
        fx.connect.revoke_calls(),
        vec![("bot-b".to_string(), "friend-bot".to_string())],
        "bot target → revoke_friend_as_owner(managed bot, friend bot)"
    );
}

#[tokio::test]
async fn owner_remove_empty_revocation_reports_not_deleted() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // owner staff-2

    let deleted = fx
        .service
        .delete_friend_connection(DeleteFriendConnection {
            caller: Fixture::human_principal("staff-2"),
            actor: Some(FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-b".into(),
            }),
            target_actor: FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "never-friended".into(),
            },
            request_auth: None,
        })
        .await
        .expect("empty revocation is not an error");
    assert!(
        !deleted.deleted,
        "no transitioned edge → deleted:false (idempotent re-remove)"
    );
}

#[tokio::test]
async fn owner_remove_requires_the_current_owner() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // owner staff-2
    bcs_test_support::grant_manager_edge(&fx.authority_repo, "bot-b", "staff-9").await;
    fx.connect.add_friendship("bot-b", "friend-bot");

    for caller in [
        Fixture::human_principal("staff-9"), // manager: can_manage, not owner
        Fixture::human_principal("staff-1"), // stranger for bot-b
    ] {
        let error = fx
            .service
            .delete_friend_connection(DeleteFriendConnection {
                caller,
                actor: Some(FriendConnectionActor {
                    actor_type: Kind::Bot,
                    id: "bot-b".into(),
                }),
                target_actor: FriendConnectionActor {
                    actor_type: Kind::Bot,
                    id: "friend-bot".into(),
                },
                request_auth: None,
            })
            .await
            .expect_err("removal is Owner-only");
        assert_code(error, "forbidden");
    }
    assert!(
        fx.connect.revoke_calls().is_empty(),
        "a denied caller must never reach the connect revoke"
    );
}

#[tokio::test]
async fn owner_remove_requires_a_human_caller_and_a_known_bot() {
    use bcs_service_api::application::v1::{
        AuthenticatedCaller, DeleteFriendConnection, FriendConnectionActor,
        FriendConnectionActorType as Kind, FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // owner staff-2
    let anonymous = AuthenticatedCaller {
        tenant: Some("dev".into()),
        user: None,
        bot: None,
        app: None,
        access_key: None,
    };
    let target = || FriendConnectionActor {
        actor_type: Kind::Bot,
        id: "friend-bot".into(),
    };

    let error = fx
        .service
        .delete_friend_connection(DeleteFriendConnection {
            caller: anonymous,
            actor: Some(FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-b".into(),
            }),
            target_actor: target(),
            request_auth: None,
        })
        .await
        .expect_err("anonymous cannot remove through a managed Bot");
    assert_code(error, "unauthenticated");

    let error = fx
        .service
        .delete_friend_connection(DeleteFriendConnection {
            caller: Fixture::human_principal("staff-2"),
            actor: Some(FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "ghost-bot".into(),
            }),
            target_actor: target(),
            request_auth: None,
        })
        .await
        .expect_err("the managed Bot must exist");
    assert_code(error, "bot_not_found");
    assert!(
        fx.connect.revoke_calls().is_empty(),
        "neither rejection may reach the connect revoke"
    );
}

// ── 免审批 origin friend removal: real durable stack ─────────────────────
//
// Review Focus #7 (Task 5 Step 5): a friendship created under
// `friend_check_in_strategy=open` (no approval round) lives in the same edge
// store, shows up in the V1 list, and is removable through the Owner-removal
// path. Wired the real `DbConnectService` (in-memory edge stores) behind the
// facade instead of the command-recording fake so the facade → durable
// service → store path runs end to end.

/// BotActorConfig read that flips every seeded Bot to the no-approval
/// `open` friend check-in strategy (the in-memory store projects the
/// product default `APPROVAL`).
struct OpenStrategyBotConfig {
    inner: bcs_edge_permission_store::memory::MemoryBotActorConfigStore,
}

#[async_trait]
impl bcs_service_api::port::repo::BotActorConfigRepoPort for OpenStrategyBotConfig {
    async fn get(
        &self,
        bot_id: &str,
        env: &str,
    ) -> Option<bcs_domain::edge_permission::BotActorConfig> {
        bcs_service_api::port::repo::BotActorConfigRepoPort::get(&self.inner, bot_id, env)
            .await
            .map(|mut cfg| {
                cfg.friend_check_in_strategy = "open".to_string();
                cfg
            })
    }
}

#[tokio::test]
async fn owner_remove_lists_and_revokes_open_strategy_friendships() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService, ListFriendConnections,
    };
    use bcs_service_api::application::{ConnectService, ConnectStatus};

    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // managed Bot, owner staff-2
    fx.add_bot("bot-a").await; // friend Bot, owner staff-1 (different owner)

    let profiles = Arc::new(bcs_edge_permission_store::memory::MemoryPermissionProfileStore::new());
    let edge_grants = Arc::new(bcs_edge_permission_store::memory::MemoryEdgeGrantStore::new(profiles.clone()));
    let connect = Arc::new(bcs_edge_permission::DbConnectService::new(
        edge_grants.clone(),
        profiles,
        Arc::new(bcs_edge_permission_store::memory::MemoryPermissionRequestStore::for_connect(
            edge_grants,
        )),
        Arc::new(OpenStrategyBotConfig {
            inner: bcs_edge_permission_store::memory::MemoryBotActorConfigStore::new(fx.bots.clone()),
        }),
        None,
        Arc::new(bcs_service_api::NoopFriendConnectNotificationPort),
        Arc::new(bcs_service_api::NoopFriendAuthSyncPort),
        "dev".to_string(),
    ));
    // The facade's default `connect` fake is replaced with the real durable
    // service; both share the fixture's Bot registry + authority wiring.
    let service = fx.service.with_friend_connection_service(connect.clone());

    // 免审批建友（无审批轮）:human→bot and bot→bot friendships, both
    // auto-approved by the `open` strategy without any owner decision.
    let human = connect
        .create_connect("human_1001", "bot-b", None, None)
        .await
        .expect("open strategy auto-approves the human friendship");
    assert_eq!(human.status, ConnectStatus::Approved);
    assert_eq!(human.request_ids.len(), 1, "approved request snapshot, no decision needed");
    let bot = connect
        .create_connect("bot-b", "bot-a", None, None)
        .await
        .expect("open strategy auto-approves the bot friendship");
    assert_eq!(bot.status, ConnectStatus::Approved);

    // The V1 list (owner acting-as-Bot) shows both open-strategy friends.
    let page = service
        .list_friend_connections(ListFriendConnections {
            caller: Fixture::human_principal("staff-2"),
            actor: FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-b".into(),
            },
            target_type: None,
            page: 1,
            page_size: 100,
        })
        .await
        .expect("owner lists the bot's friends");
    let friends: Vec<(Kind, &str)> = page
        .items
        .iter()
        .map(|view| (view.actor.actor_type, view.actor.id.as_str()))
        .collect();
    assert_eq!(page.total, 2, "both 免审批 friends are listed");
    assert!(friends.contains(&(Kind::Human, "1001")));
    assert!(friends.contains(&(Kind::Bot, "bot-a")));

    // Owner removal through the new path revokes each friendship exactly
    // once; a repeat delete is an idempotent deleted:false.
    for target in [
        FriendConnectionActor {
            actor_type: Kind::Human,
            id: "1001".into(),
        },
        FriendConnectionActor {
            actor_type: Kind::Bot,
            id: "bot-a".into(),
        },
    ] {
        let deleted = service
            .delete_friend_connection(DeleteFriendConnection {
                caller: Fixture::human_principal("staff-2"),
                actor: Some(FriendConnectionActor {
                    actor_type: Kind::Bot,
                    id: "bot-b".into(),
                }),
                target_actor: target.clone(),
                request_auth: None,
            })
            .await
            .expect("owner removes an open-strategy friend");
        assert!(deleted.deleted, "first owner removal transitions the edge");
        let again = service
            .delete_friend_connection(DeleteFriendConnection {
                caller: Fixture::human_principal("staff-2"),
                actor: Some(FriendConnectionActor {
                    actor_type: Kind::Bot,
                    id: "bot-b".into(),
                }),
                target_actor: target,
                request_auth: None,
            })
            .await
            .expect("repeat removal is an Ok no-op");
        assert!(!again.deleted, "already removed → deleted:false");
    }
    let page = service
        .list_friend_connections(ListFriendConnections {
            caller: Fixture::human_principal("staff-2"),
            actor: FriendConnectionActor {
                actor_type: Kind::Bot,
                id: "bot-b".into(),
            },
            target_type: None,
            page: 1,
            page_size: 100,
        })
        .await
        .expect("owner lists after the removals");
    assert_eq!(page.total, 0, "all friendships revoked");
}

#[tokio::test]
async fn owner_remove_rejects_a_human_actor_or_empty_bot_id() {
    use bcs_service_api::application::v1::{
        DeleteFriendConnection, FriendConnectionActor, FriendConnectionActorType as Kind,
        FriendConnectionService,
    };
    let fx = Fixture::new().await;
    fx.add_bot("bot-b").await; // owner staff-2
    let target = || FriendConnectionActor {
        actor_type: Kind::Bot,
        id: "friend-bot".into(),
    };

    for actor in [
        FriendConnectionActor {
            actor_type: Kind::Human,
            id: "staff-2".into(),
        },
        FriendConnectionActor {
            actor_type: Kind::Bot,
            id: String::new(),
        },
    ] {
        let error = fx
            .service
            .delete_friend_connection(DeleteFriendConnection {
                caller: Fixture::human_principal("staff-2"),
                actor: Some(actor),
                target_actor: target(),
                request_auth: None,
            })
            .await
            .expect_err("actor must be a concrete Bot");
        assert_code(error, "invalid_request");
    }
    assert!(
        fx.connect.revoke_calls().is_empty(),
        "defense-in-depth rejects must never reach the connect revoke"
    );
}

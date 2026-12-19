//! F5: the TC-origin delete guard is INTRINSIC to the Bot record.
//!
//! The legacy TeamClaw delete restriction classifies a Bot by its
//! own persisted `created_by` against the `<prefix>:<staff_no>`
//! owner-suffix convention — never by the requester's staff id.
//! Before this cut, a current MANAGER (or a new owner after an
//! ownership transfer) did not suffix-match the id and could
//! retire a TC-origin Bot through the ordinary path. Permission
//! still comes from the CURRENT authority (`require_manage`);
//! origin classification comes from the record.

use std::sync::Arc;

use bcs_bot::{Bot, BotCore};
use bcs_bot_store::MemoryBotRepo;
use bcs_service_api::{
    BotCapabilities, BotLeaveCommand, BotManagementService, BotRegistryCoreService,
    BotUseCaseError,
};
use tempfile::TempDir;

struct Fixture {
    registry: Arc<BotCore>,
    authority: Arc<bcs_test_support::LazySeedAuthorityHook>,
    _data_dir: TempDir,
}

impl Fixture {
    fn new() -> Self {
        let data_dir = tempfile::tempdir().expect("temp data dir");
        // ONE shared memory store: the authority hook sees the
        // edges it seeds AND the registry's store-level retirement
        // re-verifies the same operator edge in its atomic span.
        let bot_repo = Arc::new(MemoryBotRepo::with_base_dir(
            data_dir.path().to_path_buf(),
        ));
        let chain = bcs_test_support::lazy_authority_chain_with_repo(bot_repo.clone());
        let registry = Arc::new(BotCore::with_repo(bot_repo));
        Self {
            registry,
            authority: chain.hook,
            _data_dir: data_dir,
        }
    }

    fn service(&self) -> Bot {
        let registry: Arc<dyn BotRegistryCoreService> = self.registry.clone();
        Bot::new(registry, Arc::new(bcs_test_support::NoopEdgeGrantRepo))
            .with_bot_core(self.registry.clone())
            .with_bot_authority(self.authority.clone())
    }

    /// Persist a Bot with the historical origin marker
    /// (`created_by`) intact; the CURRENT edges are seeded
    /// separately per scenario.
    async fn register(&self, bot_id: &str, created_by: Option<&str>) {
        self.registry
            .register(
                bot_id.to_string(),
                BotCapabilities {
                    name: Some(bot_id.into()),
                    visibility: "public".into(),
                    ..Default::default()
                },
            )
            .await
            .expect("register bot");
        if let Some(staff_no) = created_by {
            self.registry
                .save_created_by(bot_id, staff_no, true)
                .await
                .expect("save creator");
        }
    }
}

fn delete_as(_service: &Bot, staff_no: &str, bot_id: &str) -> BotLeaveCommand {
    BotLeaveCommand {
        caller_actor_id: Some(format!("human_{staff_no}")),
        human_actor_id: Some(format!("human_{staff_no}")),
        bot_id: bot_id.to_string(),
    }
}

#[tokio::test]
async fn tc_origin_bot_rejects_every_current_owner_and_manager_delete() {
    let fixture = Fixture::new();
    let service = fixture.service();
    fixture.register("teamclaw-bot:alice", Some("alice")).await;
    fixture.authority.seed_owner("teamclaw-bot:alice", "alice");
    fixture.authority.seed_manager("teamclaw-bot:alice", "bob");

    let owner = service
        .leave_bot(delete_as(&service, "alice", "teamclaw-bot:alice"))
        .await
        .expect_err("the current owner can never delete a TC-origin Bot here");
    assert!(matches!(
        owner,
        BotUseCaseError::Forbidden(message) if message.contains("TC")
    ));

    // F5 (the reported bypass): the requester's staff id used to
    // classify the Bot — a manager suffix-mismatched and fell
    // through to the ordinary retire. The intrinsic guard denies.
    let manager = service
        .leave_bot(delete_as(&service, "bob", "teamclaw-bot:alice"))
        .await
        .expect_err("the current manager can never delete a TC-origin Bot here");
    assert!(matches!(
        manager,
        BotUseCaseError::Forbidden(message) if message.contains("TC")
    ));
    assert!(
        fixture.registry.get("teamclaw-bot:alice").await.is_some(),
        "the denied attempts leave Bot and authority state untouched"
    );
}

#[tokio::test]
async fn tc_origin_survives_ownership_transfer() {
    let fixture = Fixture::new();
    let service = fixture.service();
    fixture.register("teamclaw-bot:alice", Some("alice")).await;
    fixture.authority.seed_owner("teamclaw-bot:alice", "alice");

    // Handover: a new CURRENT owner edge (and a manager) — the
    // persisted origin marker does not move, so neither can use
    // the ordinary delete.
    fixture.authority.seed_owner("teamclaw-bot:alice", "carol");
    fixture.authority.seed_manager("teamclaw-bot:alice", "dave");
    for (staff, role) in [("carol", "new owner"), ("dave", "manager")] {
        let denied = service
            .leave_bot(delete_as(&service, staff, "teamclaw-bot:alice"))
            .await
            .expect_err(&format!("the {role} can never delete a TC-origin Bot"));
        assert!(matches!(
            denied,
            BotUseCaseError::Forbidden(message) if message.contains("TC")
        ));
    }
    assert!(fixture.registry.get("teamclaw-bot:alice").await.is_some());
}

#[tokio::test]
async fn ordinary_bots_keep_the_ordinary_delete_matrix() {
    let fixture = Fixture::new();
    let service = fixture.service();

    // Plain bot: current owner deletes, current manager deletes,
    // a stranger is denied by the authority gate itself.
    fixture.register("plain-bot", Some("alice")).await;
    fixture.authority.seed_owner("plain-bot", "alice");
    fixture.authority.seed_manager("plain-bot", "bob");

    let stranger = service
        .leave_bot(delete_as(&service, "eve", "plain-bot"))
        .await
        .expect_err("a stranger has no CURRENT manage edge");
    assert!(matches!(
        stranger,
        BotUseCaseError::Forbidden(message) if message.contains("owner or manager")
    ));

    let manager_left = service
        .leave_bot(delete_as(&service, "bob", "plain-bot"))
        .await
        .expect("the current manager keeps the ordinary delete (§8 删除)");
    assert!(manager_left.left);

    fixture.register("owner-bot", Some("alice")).await;
    fixture.authority.seed_owner("owner-bot", "alice");
    let owner_left = service
        .leave_bot(delete_as(&service, "alice", "owner-bot"))
        .await
        .expect("the current owner keeps the ordinary delete");
    assert!(owner_left.left);
}

#[tokio::test]
async fn suffix_mismatch_and_missing_creator_are_not_tc_origin() {
    let fixture = Fixture::new();
    let service = fixture.service();

    // A TC-SHAPED id whose persisted creator does NOT match the
    // suffix is not a TC-origin Bot by the documented rule.
    fixture.register("teamclaw-bot:alice", Some("bob")).await;
    fixture.authority.seed_owner("teamclaw-bot:alice", "bob");
    let left = service
        .leave_bot(delete_as(&service, "bob", "teamclaw-bot:alice"))
        .await
        .expect("suffix/creator mismatch takes the ordinary path");
    assert!(left.left);

    // A MISSING creator cannot prove origin by this rule (such
    // legacy rows need their own data investigation); the guard
    // never invents one.
    fixture.register("teamclaw-bot:orphan", None).await;
    fixture.authority.seed_owner("teamclaw-bot:orphan", "alice");
    let left = service
        .leave_bot(delete_as(&service, "alice", "teamclaw-bot:orphan"))
        .await
        .expect("a creator-less legacy record falls to the ordinary path");
    assert!(left.left);
}

#[tokio::test]
async fn cold_registration_is_not_missing_and_creator_is_not_retirement_authority() {
    use bcs_service_api::{
        BotRepoPort, ServiceError,
        types::bot_authority::{AuthorityActor, AuthorityMutation},
    };
    let dir = tempfile::tempdir().unwrap();
    let first = MemoryBotRepo::with_base_dir(dir.path().into());
    first
        .register_with_owner_and_token("offline".into(), Default::default(), "alice", "test-token")
        .await
        .unwrap();
    drop(first);
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    repo.set_legacy_created_by_fallback(true);
    let registry = Arc::new(BotCore::with_repo(repo.clone()));
    let app = Bot::new(registry.clone(), Arc::new(bcs_test_support::NoopEdgeGrantRepo))
        .with_bot_core(registry)
        .with_bot_authority(bcs_test_support::bot_authority::authority_hook_for(
            repo.clone(),
        ));
    assert!(matches!(
        app.leave_bot(delete_as(&app, "alice", "offline")).await,
        Err(BotUseCaseError::Forbidden(_))
    ));
    let retire = |id: &str| AuthorityMutation {
        actor: AuthorityActor::Human {
            user_id: "alice".into(),
        },
        mutation_id: id.into(),
    };
    assert!(matches!(
        repo.retire_with_authority("offline", retire("deny")).await,
        Err(ServiceError::Forbidden(_))
    ));
    assert!(matches!(
        repo.retire_with_authority("missing", retire("missing"))
            .await,
        Err(ServiceError::BotNotFound(_))
    ));
    assert!(
        repo.try_get_for_delivery("offline")
            .await
            .unwrap()
            .is_some()
    );
}

#[tokio::test]
async fn restored_current_authority_can_retire_without_a_live_connection() {
    use bcs_service_api::core::registry::TrustedBotRegistration;
    use bcs_service_api::{
        BotRepoPort,
        types::bot_authority::{AuthorityActor, AuthorityMutation, OwnershipInitialization},
    };
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let first = BotCore::with_repo(repo.clone());
    let registration = first
        .register_with_ownership(TrustedBotRegistration {
            capabilities: BotCapabilities {
                name: Some("Offline Bot".into()),
                ..Default::default()
            },
            initialization: OwnershipInitialization {
                owner_user_id: "alice".into(),
                initial_manager_user_ids: Vec::new(),
                mutation: AuthorityMutation {
                    mutation_id: "register".into(),
                    actor: AuthorityActor::Human {
                        user_id: "alice".into(),
                    },
                },
            },
        })
        .await
        .unwrap();
    let id = registration.bot_uuid;
    let authority = repo.authority_state().read().await.clone();
    drop((first, repo));
    let cold = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    // Simulate an independently restored authority snapshot; the Bot profile is
    // still disk-only. No owner or manager is inferred from that profile.
    *cold.authority_state().write().await = authority;
    cold.ensure_human_actor("alice", "Alice").await.unwrap();
    let registry = Arc::new(BotCore::with_repo(cold.clone()));
    let app = Bot::new(registry.clone(), Arc::new(bcs_test_support::NoopEdgeGrantRepo))
        .with_bot_core(registry)
        .with_bot_authority(bcs_test_support::bot_authority::authority_hook_for(
            cold.clone(),
        ));
    use bcs_service_api::port::repo::BotAuthorityRepoPort;
    assert_eq!(cold.ownership(&id).await.unwrap().owner_user_id, "alice");
    let owners = cold.ownerships_for(std::slice::from_ref(&id)).await.unwrap();
    assert_eq!(owners[0].as_ref().unwrap().owner_user_id, "alice");
    assert!(cold.get(&id).await.is_none());
    assert!(matches!(
        app.leave_bot(delete_as(&app, "eve", &id)).await,
        Err(BotUseCaseError::Forbidden(_))
    ));
    assert!(
        app.leave_bot(delete_as(&app, "alice", &id))
            .await
            .unwrap()
            .left
    );
    let next = MemoryBotRepo::with_base_dir(dir.path().into());
    assert!(next.try_get_for_delivery(&id).await.unwrap().is_none());
}

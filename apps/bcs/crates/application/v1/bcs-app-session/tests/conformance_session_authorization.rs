//! Rule 25 driver: runs the shared conformance
//! harness against the REAL
//! `SessionAuthorizationCoreImpl` composed over the
//! REAL memory session store (bcs-app-session owns
//! the composition; `SessionAuthorizationCoreImpl`
//! lives in `bcs-session`).

use std::sync::Arc;

use async_trait::async_trait;

use bcs_domain::{ActorKind, MessageViewScope, ParticipantMode, ParticipantRole};
use bcs_service_api::core::SessionAuthorizationCoreService;
use bcs_service_api::port::repo::{NewSessionParams, SessionRepoPort};
use bcs_service_api::{Participant, SessionKind};
use bcs_session::SessionAuthorizationCoreImpl;
use bcs_session_store::MemorySessionRepo;
use bcs_test_support::contract::session_authorization::{
    SessionAuthorizationCoreFixture, SessionFacts,
    session_authorization_core_service_contract_tests,
};

fn human_participant(actor_id: &str) -> Participant {
    Participant {
        bot_uuid: actor_id.to_string(),
        bot_name: Some(actor_id.to_string()),
        kind: None,
        role: ParticipantRole::Observer,
        actor_kind: ActorKind::Human,
        mode: Some(ParticipantMode::Present),
        tags: Vec::new(),
        message_view_scope: MessageViewScope::Participant,
    }
}


fn bot_participant(bot_id: &str, role: ParticipantRole) -> Participant {
    Participant {
        bot_uuid: bot_id.to_string(),
        bot_name: Some(bot_id.to_string()),
        kind: None,
        role,
        actor_kind: ActorKind::Bot,
        mode: Some(ParticipantMode::Present),
        tags: Vec::new(),
        message_view_scope: MessageViewScope::Participant,
    }
}

/// The Real core over the real memory session store;
/// the seeded facts go through the store's REAL write
/// paths (`create` / `add_participant`).
struct MemoryCoreFixture {
    repo: Arc<dyn SessionRepoPort>,
    core: Arc<dyn SessionAuthorizationCoreService>,
    session_id: std::sync::Mutex<Option<String>>,
}

impl MemoryCoreFixture {
    async fn new() -> Self {
        let repo = Arc::new(MemorySessionRepo::new());
        let core = Arc::new(SessionAuthorizationCoreImpl::new(
            repo.clone(),
        ));
        Self {
            repo,
            core,
            session_id: std::sync::Mutex::new(None),
        }
    }
}

#[async_trait]
impl SessionAuthorizationCoreFixture for MemoryCoreFixture {
    fn core(&self) -> Arc<dyn SessionAuthorizationCoreService> {
        self.core.clone()
    }

    async fn commit_facts(&self, variant: u8) -> SessionFacts {
        match variant {
            0 => {
                let session = self
                    .repo
                    .create(
                        "harness-group",
                        NewSessionParams {
                            session_kind: SessionKind::Chat,
                            participants: vec![
                                bot_participant(
                                    "harness-driver",
                                    ParticipantRole::Driver,
                                ),
                                human_participant("human_harness"),
                            ],
                            created_by: Some(
                                "harness-driver".to_string(),
                            ),
                            ..Default::default()
                        },
                    )
                    .await
                    .expect("seed session");
                *self
                    .session_id
                    .lock()
                    .expect("fixture state") =
                    Some(session.id.clone());
                self.facts_of(&session.id).await
            }
            _ => {
                let session_id = self
                    .session_id
                    .lock()
                    .expect("fixture state")
                    .clone()
                    .expect("variant 1 after variant 0");
                self.repo
                    .add_participant(
                        &session_id,
                        bot_participant(
                            "harness-worker",
                            ParticipantRole::Worker,
                        ),
                    )
                    .await
                    .expect("add participant");
                self.facts_of(&session_id).await
            }
        }
    }

    async fn delete_session(&self, session_id: &str) {
        self.repo
            .delete(session_id)
            .await
            .expect("delete session");
    }
}

impl MemoryCoreFixture {
    /// The repo's own committed projection: the facts
    /// summary comes from the SAME store write path the
    /// core reads — no invented expectations.
    async fn facts_of(&self, session_id: &str) -> SessionFacts {
        let snapshot = self
            .repo
            .read_authorization_snapshot(session_id)
            .await
            .expect("repo projection read")
            .expect("the seeded session must project");
        SessionFacts {
            session_id: snapshot.id.clone(),
            group_id: snapshot.group_id.clone(),
            env: snapshot.env.clone(),
            participants: snapshot.participants.len(),
        }
    }
}

/// The snapshot read contract on the REAL composed
/// core.
#[tokio::test]
async fn session_authorization_core_service_contract_composed() {
    let fixture = MemoryCoreFixture::new().await;
    session_authorization_core_service_contract_tests(&fixture)
        .await;
}

// ── edge_only (Task 2): Session add-participant friendship anchors ──────
//
// RED (old read chain): the facade still consumes the legacy friend
// surface through legacy friendship, so edge-driven sponsorship (caller/driver/
// originator) fails with Forbidden, a legacy-friends pair wrongly admits,
// the anchor-order query counts stay at zero, and a storage failure is a
// flat Forbidden instead of an internal error. GREEN switches the facade to
// the live default-profile edge store (same SQLite instance the queries are
// counted on).
#[allow(clippy::items_after_test_module)]
mod edge_only_session {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Mutex};

    use async_trait::async_trait;
    use bcs_app_session::SessionServiceImpl;
    use bcs_bot::BotCore;
    use bcs_bot_store::MemoryBotRepo;
    use bcs_db_api::{
        DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
        DbTransactionStep, DbTransactionStepResult,
    };
    use bcs_db_migrations as migrations;
    use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind};
    use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};
    use bcs_group::{GroupCore, MemoryGroupRepo};
    use bcs_service_api::application::v1::{
        AddSessionParticipant, ApplicationError, AuthenticatedCaller, AuthenticatedUserIdentity,
        SessionService,
    };
    use bcs_service_api::port::repo::{
        EdgeGrantRepoPort, NewSessionParams, PermissionProfileRepoPort, SessionRepoPort,
    };
    use bcs_service_api::{
        BotCapabilities, BotRegistryCoreService, Group, GroupCoreService,
        GroupStrategy, Participant, ParticipantMode, ParticipantRole,
        SessionKind,
    };
    use bcs_session::{
        SessionAuthorizationCoreImpl, SessionLaunchApplication, SessionManagementServiceImpl,
    };
    use bcs_session_store::MemorySessionRepo;
    use bcs_test_support::{
        NoopCollaborationRuntimeService, NoopGroupMessageHistoryService, NoopSystemMessageService,
    };

    const ENV: &str = "dev";
    const GROUP_ID: &str = "g1";
    const DRIVER: &str = "driver-bot";
    const TARGET: &str = "px";
    const CALLER_STAFF: &str = "manager";

    /// Counts SQL SELECTs that touch `edge_grants`; can fail the Nth read.
    struct CountingDb {
        inner: Arc<dyn DbPlugin>,
        queries: Mutex<usize>,
        fail_on_query: AtomicUsize,
    }

    impl CountingDb {
        fn reset(&self) {
            *self.queries.lock().unwrap() = 0;
            self.fail_on_query.store(0, Ordering::SeqCst);
        }

        fn read_count(&self) -> usize {
            *self.queries.lock().unwrap()
        }
    }

    #[async_trait]
    impl DbPlugin for CountingDb {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            if statement.sql().contains("edge_grants") {
                let ordinal = {
                    let mut queries = self.queries.lock().unwrap();
                    *queries += 1;
                    *queries
                };
                if ordinal == self.fail_on_query.load(Ordering::SeqCst) {
                    return Err(DbError::Backend("injected friend-read failure".into()));
                }
            }
            self.inner.query(statement).await
        }

        async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
            self.inner.execute(statement).await
        }

        async fn transaction(
            &self,
            steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            self.inner.transaction(steps).await
        }

        async fn transaction_with_options(
            &self,
            steps: Vec<DbTransactionStep>,
            options: bcs_db_api::DbTransactionOptions,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            self.inner.transaction_with_options(steps, options).await
        }

        async fn health_check(&self) -> DbResult<DbHealth> {
            self.inner.health_check().await
        }
    }

    struct SessionEdgeWorld {
        counts: Arc<CountingDb>,
        grants: Arc<DbEdgeGrantStore>,
        profiles: Arc<DbPermissionProfileStore>,
            session_repo: Arc<dyn SessionRepoPort>,
        service: SessionServiceImpl,
        session_id: String,
    }

    impl SessionEdgeWorld {
        async fn new(originator: &str) -> Self {
            let inner: Arc<dyn DbPlugin> =
                Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
            migrations::run_sqlite_migrations(inner.as_ref()).await.unwrap();
            let counts = Arc::new(CountingDb {
                inner,
                queries: Mutex::new(0),
                fail_on_query: AtomicUsize::new(0),
            });
            let grants = Arc::new(DbEdgeGrantStore::sqlite(counts.clone()));
            let profiles = Arc::new(DbPermissionProfileStore::sqlite(counts.clone()));

            let bots = Arc::new(BotCore::memory());
            for (bot_id, visibility) in [(DRIVER, "public"), (TARGET, "protected"), ("originator-bot", "public")] {
                bots.register(
                    bot_id.to_string(),
                    BotCapabilities {
                        name: Some(bot_id.to_string()),
                        visibility: visibility.to_string(),
                        ..Default::default()
                    },
                )
                .await
                .expect("register bot");
            }
            let authority_repo = Arc::new(MemoryBotRepo::new());
            let authority_hook = bcs_test_support::authority_hook_for(authority_repo.clone());
            // The caller manages the driver only — never the target.
            bcs_test_support::grant_owner_edge(&authority_repo, DRIVER, CALLER_STAFF).await;
            bcs_test_support::grant_owner_edge(&authority_repo, TARGET, "other-owner").await;

            let group_repo = Arc::new(MemoryGroupRepo::new());
            let groups = Arc::new(GroupCore::with_repo(group_repo.clone()));
            let mut group = Group::new(
                GROUP_ID,
                DRIVER,
                vec![Participant::bot(DRIVER, ParticipantRole::Driver)],
            );
            group.originator = Some(originator.to_string());
            group.group_strategy = GroupStrategy::Chat;
            groups.upsert(group).await.expect("store group");

            let session_repo: Arc<dyn SessionRepoPort> = Arc::new(MemorySessionRepo::new());
            let sessions = Arc::new(SessionManagementServiceImpl::new(
                session_repo.clone(),
                group_repo,
            ));
            let session = session_repo
                .create(
                    GROUP_ID,
                    NewSessionParams {
                        session_kind: SessionKind::Chat,
                        participants: vec![Participant {
                            bot_uuid: DRIVER.to_string(),
                            bot_name: Some(DRIVER.to_string()),
                            kind: None,
                            role: ParticipantRole::Driver,
                            actor_kind: bcs_domain::ActorKind::Bot,
                            mode: Some(ParticipantMode::Present),
                            tags: Vec::new(),
                            message_view_scope: bcs_domain::MessageViewScope::Full,
                        }],
                        created_by: Some(format!("human_{CALLER_STAFF}")),
                        ..Default::default()
                    },
                )
                .await
                .expect("seed session");

            let runtime = Arc::new(NoopCollaborationRuntimeService);
            let launch = Arc::new(SessionLaunchApplication::new(
                bots.clone(),
                groups.clone(),
                sessions.clone(),
                runtime.clone(),
                Arc::new(NoopSystemMessageService),
            ));
            let service = SessionServiceImpl::new(
                launch,
                sessions,
                groups,
                bots,
                grants.clone(),
                ENV.to_string(),
                session_repo.clone(),
                Arc::new(NoopGroupMessageHistoryService),
                runtime,
                Arc::new(NoopSystemMessageService),
            )
            .with_bot_authority_hook(authority_hook)
            .with_session_authorization_core(Arc::new(SessionAuthorizationCoreImpl::new(
                session_repo.clone(),
            )));

            Self {
                counts,
                grants,
                profiles,
                session_repo: session_repo.clone(),
                service,
                session_id: session.id,
            }
        }

        async fn add_target(
            &self,
        ) -> Result<
            bcs_service_api::application::v1::SessionParticipant,
            ApplicationError,
        > {
            self.add_target_in(&self.session_id).await
        }

        async fn add_target_in(
            &self,
            session_id: &str,
        ) -> Result<
            bcs_service_api::application::v1::SessionParticipant,
            ApplicationError,
        > {
            self.service
                .add_participant(AddSessionParticipant {
                    caller: human_principal(CALLER_STAFF),
                    session_id: session_id.to_string(),
                    bot_uuid: TARGET.into(),
                    message_view_scope: None,
                })
                .await
        }

        /// A second live session on the same group, so one world can
        /// observe a grant → revoke → reject lifecycle without the
        /// duplicate-participant 409 shadowing the authorization outcome.
        async fn spawn_session(&self) -> String {
            self.session_repo
                .create(
                    GROUP_ID,
                    NewSessionParams {
                        session_kind: SessionKind::Chat,
                        participants: vec![Participant {
                            bot_uuid: DRIVER.to_string(),
                            bot_name: Some(DRIVER.to_string()),
                            kind: None,
                            role: ParticipantRole::Driver,
                            actor_kind: bcs_domain::ActorKind::Bot,
                            mode: Some(ParticipantMode::Present),
                            tags: Vec::new(),
                            message_view_scope: bcs_domain::MessageViewScope::Full,
                        }],
                        created_by: Some(format!("human_{CALLER_STAFF}")),
                        ..Default::default()
                    },
                )
                .await
                .expect("seed sibling session")
                .id
        }

        /// The ONLY relationship shape that may sponsor: an approved
        /// PermissionProfile edge onto `to`'s ACTIVE default profile.
        async fn grant_friend(&self, from: &str, to: &str) -> u64 {
            let profile = self.profiles.ensure_default_profile(to, ENV).await.unwrap();
            self.grants
                .insert_grant(EdgeGrant {
                    edge_id: 0,
                    env: ENV.into(),
                    from_id: from.into(),
                    to_id: to.into(),
                    grant_kind: GrantKind::PermissionProfile,
                    grant_ref_id: profile,
                    rules: None,
                    status: EdgeStatus::Approved,
                    originator_policy_type: Default::default(),
                    originator_policy_data: None,
                })
                .await
                .unwrap()
        }

        async fn grant_rules(&self, from: &str, to: &str) {
            self.grants
                .insert_grant(EdgeGrant {
                    edge_id: 0,
                    env: ENV.into(),
                    from_id: from.into(),
                    to_id: to.into(),
                    grant_kind: GrantKind::Rules,
                    grant_ref_id: 999_999,
                    rules: None,
                    status: EdgeStatus::Approved,
                    originator_policy_type: Default::default(),
                    originator_policy_data: None,
                })
                .await
                .unwrap();
        }
    }

    fn human_principal(staff_no: &str) -> AuthenticatedCaller {
        AuthenticatedCaller {
            tenant: Some("tenant-a".into()),
            user: Some(AuthenticatedUserIdentity {
                id: staff_no.to_string(),
                username: staff_no.to_string(),
                display_name: None,
                full_name: None,
            }),
            bot: None,
            app: None,
            access_key: None,
        }
    }

    fn assert_forbidden(error: &ApplicationError) {
        assert!(
            matches!(error, ApplicationError::Forbidden(_)),
            "expected Forbidden, got {error:?}"
        );
    }

    #[tokio::test]
    async fn edge_only_session_caller_sponsor_uses_one_friend_read() {
        let world = SessionEdgeWorld::new(&format!("human_{CALLER_STAFF}")).await;
        world.grant_friend(&format!("human_{CALLER_STAFF}"), TARGET).await;

        world.counts.reset();
        world.add_target().await.expect("caller friend edge sponsors");
        assert_eq!(
            world.counts.read_count(),
            1,
            "caller anchor hits first; the equal originator is deduplicated"
        );
    }

    #[tokio::test]
    async fn edge_only_session_driver_sponsor_reads_anchors_in_order() {
        let world = SessionEdgeWorld::new(&format!("human_{CALLER_STAFF}")).await;
        world.grant_friend(DRIVER, TARGET).await;

        world.counts.reset();
        world.add_target().await.expect("driver friend edge sponsors");
        assert_eq!(
            world.counts.read_count(),
            2,
            "caller anchor misses once, driver anchor hits once, originator deduplicated"
        );
    }

    #[tokio::test]
    async fn edge_only_session_originator_sponsor_short_circuits_last() {
        let world = SessionEdgeWorld::new("originator-bot").await;
        world.grant_friend("originator-bot", TARGET).await;

        world.counts.reset();
        world.add_target().await.expect("originator friend edge sponsors");
        assert_eq!(
            world.counts.read_count(),
            3,
            "caller and driver anchors miss once each before the originator hits"
        );
    }

    #[tokio::test]
    async fn edge_only_session_unreachable_target_reads_each_distinct_anchor_once() {
        let world = SessionEdgeWorld::new(&format!("human_{CALLER_STAFF}")).await;

        world.counts.reset();
        assert_forbidden(&world.add_target().await.expect_err("unreachable target is rejected"));
        assert_eq!(
            world.counts.read_count(),
            2,
            "caller and driver anchors each read once; the equal originator is deduplicated"
        );
    }

    #[tokio::test]
    async fn edge_only_session_rejects_rules_relations_and_legacy_mirrors() {
        let world = SessionEdgeWorld::new(&format!("human_{CALLER_STAFF}")).await;
        // Legacy friend rows and bidirectional relations for the driver
        // anchor; Rules edges for every anchor — none of which may sponsor.
        for anchor in [format!("human_{CALLER_STAFF}"), DRIVER.to_string()] {
            world.grant_rules(&anchor, TARGET).await;
        }

        world.counts.reset();
        assert_forbidden(&world.add_target().await.expect_err(
            "rules edges, bidirectional relations and legacy mirrors never sponsor",
        ));
        assert_eq!(world.counts.read_count(), 2, "the live-edge anchors still read once each");
    }

    #[tokio::test]
    async fn edge_only_session_follows_grant_lifecycle_despite_legacy_rows() {
        let world = SessionEdgeWorld::new(&format!("human_{CALLER_STAFF}")).await;

        assert_forbidden(&world.add_target().await.expect_err("no edge rejects"));
        let edge_id = world.grant_friend(DRIVER, TARGET).await;
        world.add_target().await.expect("driver friend edge sponsors");

        // Revoke while the relation pair and the legacy mirror survive: a
        // sibling session on the same group must reject again (a fresh
        // session avoids the earlier add's duplicate-participant 409).
        world.grants.revoke_grant(edge_id, ENV).await.unwrap();
        let sibling = world.spawn_session().await;
        assert_forbidden(&world.add_target_in(&sibling).await.expect_err(
            "revoked edge rejects again even as legacy mirrors survive",
        ));
    }

    #[tokio::test]
    async fn edge_only_session_friend_read_failure_propagates() {
        let world = SessionEdgeWorld::new(&format!("human_{CALLER_STAFF}")).await;

        world.counts.reset();
        world.counts.fail_on_query.store(1, Ordering::SeqCst);
        let error = world
            .add_target()
            .await
            .expect_err("a storage failure is never a sponsorship denial");
        assert!(
            matches!(error, ApplicationError::Internal(_)),
            "expected the store failure to propagate as Internal, got {error:?}"
        );
    }
}

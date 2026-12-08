//! `edge_only` (Task 2): V1 Group DM admission friendship reads.
//!
//! RED (old read chain): the facade still consumes the legacy friend
//! surface, so default-profile edge seeds fail with Forbidden, a legacy
//! friends pair wrongly admits both judgment layers, the pair-read counts
//! stay at zero, and a storage failure collapses into a flat Forbidden.
//! GREEN rewires the facade and the delegated DM guard to the live edge
//! store (same SQLite instance the pair reads are counted on).

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use bcs_bot::BotCore;
use bcs_bot_store::MemoryBotRepo;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult,
};
use bcs_db_migrations as migrations;
use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind};
use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};
use bcs_group::{GroupConfig, GroupCore, GroupManagement, MemoryGroupRepo};
use bcs_relation::RelationCore;
use bcs_service_api::application::v1::{
    ApplicationError, AuthenticatedCaller, AuthenticatedUserIdentity, CreateDirectMessageGroup,
    CreateGroup, CreateGroupSpec, GroupDetail, GroupService,
};
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};
use bcs_service_api::{BotCapabilities, BotRegistryCoreService};
use bcs_session::SessionManagementServiceImpl;
use bcs_session_store::MemorySessionRepo;
use bcs_test_support::NoopSystemMessageService;

const ENV: &str = "dev";
const CALLER_STAFF: &str = "alice";
const HUMAN: &str = "human_alice";
const TARGET: &str = "dm-member";

/// Counts SQL SELECTs that touch `edge_grants`; can fail the Nth such read.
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

struct GroupEdgeWorld {
    counts: Arc<CountingDb>,
    grants: Arc<DbEdgeGrantStore>,
    profiles: Arc<DbPermissionProfileStore>,
    service: bcs_app_group::GroupServiceImpl,
}

impl GroupEdgeWorld {
    async fn new() -> Self {
        let inner: Arc<dyn DbPlugin> = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
        migrations::run_sqlite_migrations(inner.as_ref()).await.unwrap();
        let counts = Arc::new(CountingDb {
            inner,
            queries: Mutex::new(0),
            fail_on_query: AtomicUsize::new(0),
        });
        let grants = Arc::new(DbEdgeGrantStore::sqlite(counts.clone()));
        let profiles = Arc::new(DbPermissionProfileStore::sqlite(counts.clone()));

        let group_repo = Arc::new(MemoryGroupRepo::new());
        let groups = Arc::new(GroupCore::with_repo(group_repo.clone()));
        let bots = Arc::new(BotCore::memory());
        bots.register(
            TARGET.to_string(),
            BotCapabilities {
                name: Some(TARGET.to_string()),
                visibility: "protected".into(),
                ..Default::default()
            },
        )
        .await
        .expect("register target bot");
        let relation = Arc::new(RelationCore::memory());
        let sessions = Arc::new(SessionManagementServiceImpl::new(
            Arc::new(MemorySessionRepo::new()),
            group_repo,
        ));
        let system_message: Arc<dyn bcs_service_api::SystemMessageService> =
            Arc::new(NoopSystemMessageService);
        let authority_repo = Arc::new(MemoryBotRepo::new());
        let management = Arc::new(
            GroupManagement::new(
                groups.clone(),
                bots.clone(),
                grants.clone(),
                relation,
                GroupConfig::default(),
                sessions.clone(),
                system_message,
            )
            .with_bot_authority(bcs_test_support::authority_hook_for(authority_repo.clone()))
            .for_v1_openapi(),
        );
        let service = bcs_app_group::GroupServiceImpl::new(
            groups,
            bots,
            grants.clone(),
            "dev".to_string(),
            sessions,
            management,
        )
        .with_bot_authority_hook(bcs_test_support::authority_hook_for(authority_repo.clone()));
        Self {
            counts,
            grants,
            profiles,
            service,
        }
    }

    fn v1_dm_request(&self) -> CreateGroup {
        CreateGroup {
            caller: AuthenticatedCaller {
                tenant: None,
                user: Some(AuthenticatedUserIdentity {
                    id: CALLER_STAFF.into(),
                    username: CALLER_STAFF.into(),
                    display_name: None,
                    full_name: None,
                }),
                bot: None,
                app: None,
                access_key: None,
            },
            group: CreateGroupSpec::DirectMessage(CreateDirectMessageGroup {
                catalog_labels: None,
                name: None,
                context: None,
                target_actor_id: TARGET.into(),
            }),
        }
    }

    async fn create_dm(&self) -> Result<GroupDetail, ApplicationError> {
        self.service.create(self.v1_dm_request()).await
    }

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
}

fn expect_forbidden(outcome: &Result<GroupDetail, ApplicationError>) {
    assert!(
        matches!(outcome, Err(ApplicationError::Forbidden(_))),
        "expected Forbidden, got {outcome:?}"
    );
}

#[tokio::test]
async fn edge_only_v1_dm_requires_live_default_edge_despite_legacy_rows() {
    let world = GroupEdgeWorld::new().await;

    // 1) Nothing anywhere -> rejection, and no friend read is emitted.
    world.counts.reset();
    expect_forbidden(&world.create_dm().await);
    assert_eq!(world.counts.read_count(), 1, "one pair read per principal check");

    // 2) Legacy friends pair (and its relation mirror) -> still rejected.
    expect_forbidden(&world.create_dm().await);

    // 3) Live default-profile edge -> admitted on the facade AND the
    //    delegated DM guard (two pair reads: facade + DM guard).
    let edge_id = world.grant_friend(HUMAN, TARGET).await;
    world.counts.reset();
    world
        .create_dm()
        .await
        .expect("a live default-profile edge admits the V1 Human DM");
    assert_eq!(
        world.counts.read_count(),
        2,
        "the facade eligibility check and the DM guard each read the live edge once",
    );

    // 4) Revoke while the legacy pair survives -> rejection again.
    world.grants.revoke_grant(edge_id, ENV).await.unwrap();
    expect_forbidden(&world.create_dm().await);
}

#[tokio::test]
async fn edge_only_v1_dm_friend_read_failure_propagates() {
    let world = GroupEdgeWorld::new().await;

    world.counts.reset();
    world.counts.fail_on_query.store(1, Ordering::SeqCst);
    let error = world
        .create_dm()
        .await
        .expect_err("a storage failure is never a friendship denial");
    assert!(
        matches!(error, ApplicationError::Internal(_)),
        "expected the store failure to propagate as Internal, got {error:?}"
    );
}

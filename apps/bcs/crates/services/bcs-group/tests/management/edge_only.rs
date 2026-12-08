//! `edge_only` (Task 2): collaboration admission friendship is the live
//! default-profile edge ONLY. These cases seed the remaining relationship
//! surfaces — bidirectional `bcs_actor_relations`, Rules edges, legacy
//! `bcs_friendships` rows — and prove none of them authorize, while one
//! active default-profile edge does.
//!
//! RED (old read chain): the service still consumes the legacy friend
//! surface, so every edge-driven positive below fails with Forbidden /
//! BotNotFound, the bidirectional-relation and legacy-row negatives wrongly
//! pass admission, and the batched edge-read query counts stay at zero.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult, DbValue,
};
use bcs_db_migrations as migrations;
use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind};
use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};
use bcs_relation::RelationCore;
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};
use bcs_service_api::{
    DmCreateCommand, GroupManagementService, GroupUseCaseError, ServiceError,
};

use super::builders::{bot, create_cmd, human, participant};
use super::registry_support::FakeRegistry;
use super::session_support::{StaticSessionManagement, test_session};
use super::{GroupConfig, GroupManagement, GroupStore};

const ENV: &str = "dev";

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

struct EdgeFixture {
    db: Arc<CountingDb>,
    grants: Arc<DbEdgeGrantStore>,
    profiles: Arc<DbPermissionProfileStore>,
    groups: Arc<GroupStore>,
    registry: Arc<FakeRegistry>,
    relation: Arc<RelationCore>,
    authority: Arc<bcs_test_support::LazySeedAuthorityHook>,
}

impl EdgeFixture {
    async fn new() -> Self {
        let inner: Arc<dyn DbPlugin> = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
        migrations::run_sqlite_migrations(inner.as_ref()).await.unwrap();
        let db = Arc::new(CountingDb {
            inner,
            queries: Mutex::new(0),
            fail_on_query: AtomicUsize::new(0),
        });
        Self {
            grants: Arc::new(DbEdgeGrantStore::sqlite(db.clone())),
            profiles: Arc::new(DbPermissionProfileStore::sqlite(db.clone())),
            db,
            groups: Arc::new(GroupStore::new()),
            registry: Arc::new(FakeRegistry::default()),
            relation: Arc::new(RelationCore::memory()),
            authority: bcs_test_support::lazy_authority_chain().hook,
        }
    }

    fn with_bot(&self, bot_uuid: &str, visibility: &str, created_by: Option<&str>) -> &Self {
        self.registry.insert(bot(bot_uuid, bot_uuid, visibility, created_by));
        if let Some(owner) = created_by {
            self.authority.seed_owner(bot_uuid, owner);
        }
        self
    }

    fn with_human(&self, actor_id: &str) -> &Self {
        self.registry.insert(human(actor_id, actor_id));
        self
    }

    fn service(&self) -> GroupManagement {
        let session_management = Arc::new(StaticSessionManagement::new(test_session(
            "group-under-test:abcdef12",
            "group-under-test",
            Vec::new(),
        )));
        GroupManagement::new(
            self.groups.clone(),
            self.registry.clone(),
            self.grants.clone(),
            self.relation.clone(),
            GroupConfig { max_group_members: 20, max_groups_as_driver: 10, max_groups_as_member: 50, relation_env: ENV.to_string() },
            session_management,
            Arc::new(bcs_test_support::NoopSystemMessageService),
        )
        .with_bot_authority(self.authority.clone())
    }

    /// The ONLY relationship shape that may authorize: an approved
    /// PermissionProfile edge onto `to`'s ACTIVE default profile.
    async fn grant_friend(&self, from: &str, to: &str) -> u64 {
        let profile = self.profiles.ensure_default_profile(to, ENV).await.unwrap();
        self.grants
            .insert_grant(edge(from, to, profile, GrantKind::PermissionProfile))
            .await
            .unwrap()
    }

    async fn grant_rules(&self, from: &str, to: &str) {
        self.grants
            .insert_grant(edge(from, to, 999_999, GrantKind::Rules))
            .await
            .unwrap();
    }

    /// A legacy-table mirror row; must never participate in admission.
    /// The retired bootstrap never creates the table, so this stale
    /// counterexample constructs the frozen legacy schema explicitly.
    async fn write_legacy_row(&self, left: &str, right: &str) {
        self.db
            .execute(DbStatement::new(
                "CREATE TABLE IF NOT EXISTS bcs_friendships (\
                    id INTEGER PRIMARY KEY AUTOINCREMENT, \
                    gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
                    gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
                    left_bot TEXT NOT NULL, \
                    right_bot TEXT NOT NULL, \
                    env TEXT NOT NULL DEFAULT 'dev')",
            ))
            .await
            .unwrap();
        self.db
            .execute(DbStatement::with_params(
                "INSERT INTO bcs_friendships (left_bot, right_bot, env) VALUES (?, ?, ?)",
                vec![DbValue::from(left), DbValue::from(right), DbValue::from(ENV)],
            ))
            .await
            .unwrap();
    }
}

fn edge(from: &str, to: &str, ref_id: u64, kind: GrantKind) -> EdgeGrant {
    EdgeGrant {
        edge_id: 0,
        env: ENV.into(),
        from_id: from.into(),
        to_id: to.into(),
        grant_kind: kind,
        grant_ref_id: ref_id,
        rules: None,
        status: EdgeStatus::Approved,
        originator_policy_type: Default::default(),
        originator_policy_data: None,
    }
}

fn dm_command(target: &str) -> DmCreateCommand {
    DmCreateCommand {
        group_id: None,
        caller_actor_id: Some("human_bob".into()),
        driver_bot: None,
        target_actor_id: target.into(),
        label: None,
        topic: None,
        context: None,
        provisioning: false,
    }
}

#[tokio::test]
async fn edge_only_group_creation_admits_multi_member_default_edges_with_single_batch_read() {
    let fixture = EdgeFixture::new().await;
    fixture
        .with_bot("driver", "public", None)
        .with_bot("member-a", "protected", None)
        .with_bot("member-b", "protected", None)
        .with_bot("member-c", "protected", None);
    for member in ["member-a", "member-b", "member-c"] {
        fixture.grant_friend("driver", member).await;
    }
    // Stale legacy mirrors around a live edge must not expand admission.
    fixture.write_legacy_row("driver", "member-a").await;
    let service = fixture.service();

    fixture.db.reset();
    let detail = service
        .create_group(create_cmd(
            Some("driver"),
            "driver",
            vec![
                participant("driver", Some("driver")),
                participant("member-a", None),
                participant("member-b", None),
                participant("member-c", None),
            ],
        ))
        .await
        .expect("live default-profile edges admit every protected member");
    assert_eq!(detail.participants.len(), 4);
    assert_eq!(
        fixture.db.read_count(),
        1,
        "one batched friend-edge read covers the remaining candidates (3 in flight, chunk <= 100)",
    );
}

#[tokio::test]
async fn edge_only_group_protected_member_follows_grant_lifecycle_despite_legacy_rows() {
    let fixture = EdgeFixture::new().await;
    fixture
        .with_bot("driver", "public", None)
        .with_bot("member", "protected", None);
    let service = fixture.service();
    let create = || {
        create_cmd(
            Some("driver"),
            "driver",
            vec![participant("driver", Some("driver")), participant("member", None)],
        )
    };

    // 1) No edge anywhere -> rejection.
    fixture.db.reset();
    assert!(matches!(
        service.create_group(create()).await,
        Err(GroupUseCaseError::Forbidden(_))
    ));
    assert_eq!(fixture.db.read_count(), 1, "the batch read ran once for the lone candidate");

    // 2) Default-profile edge -> admission.
    let edge_id = fixture.grant_friend("driver", "member").await;
    assert!(service.create_group(create()).await.is_ok());

    // 3) Revoke the edge; leave bidirectional relations and a legacy row in
    //    place -> rejection again.
    fixture.grants.revoke_grant(edge_id, ENV).await.unwrap();
    fixture.write_legacy_row("driver", "member").await;
    fixture.db.reset();
    assert!(matches!(
        service.create_group(create()).await,
        Err(GroupUseCaseError::Forbidden(_))
    ));
    assert_eq!(fixture.db.read_count(), 1);
}

#[tokio::test]
async fn edge_only_group_creation_rejects_rules_non_default_and_other_env_edges() {
    let fixture = EdgeFixture::new().await;
    fixture
        .with_bot("driver", "public", None)
        .with_bot("member-rules", "protected", None)
        .with_bot("member-stale", "protected", None)
        .with_bot("member-env", "protected", None);
    // Rules edge: admission-wide acceptance, never friendship.
    fixture.grant_rules("driver", "member-rules").await;
    // Edge pointing at a profile that is not the active default.
    fixture
        .grants
        .insert_grant(edge("driver", "member-stale", 424_242, GrantKind::PermissionProfile))
        .await
        .unwrap();
    // Same ids, different environment.
    let profile = fixture.profiles.ensure_default_profile("member-env", "prod").await.unwrap();
    fixture
        .grants
        .insert_grant(EdgeGrant { env: "prod".into(), ..edge("driver", "member-env", profile, GrantKind::PermissionProfile) })
        .await
        .unwrap();
    let service = fixture.service();

    fixture.db.reset();
    for member in ["member-rules", "member-stale", "member-env"] {
        assert!(
            matches!(
                service
                    .create_group(create_cmd(
                        Some("driver"),
                        "driver",
                        vec![participant("driver", Some("driver")), participant(member, None)],
                    ))
                    .await,
                Err(GroupUseCaseError::Forbidden(_)),
            ),
            "{member} must not be admitted by anything but an active default-profile edge"
        );
    }
    assert_eq!(fixture.db.read_count(), 3, "one candidate read per create attempt");
}

#[tokio::test]
async fn edge_only_group_friend_read_failure_propagates_instead_of_swallowing() {
    let fixture = EdgeFixture::new().await;
    fixture
        .with_bot("driver", "public", None)
        .with_bot("member", "protected", None);
    let service = fixture.service();

    fixture.db.reset();
    fixture.db.fail_on_query.store(1, Ordering::SeqCst);
    let error = service
        .create_group(create_cmd(
            Some("driver"),
            "driver",
            vec![participant("driver", Some("driver")), participant("member", None)],
        ))
        .await
        .expect_err("a storage failure is never a friendship denial");
    assert!(
        matches!(error, GroupUseCaseError::Service(ServiceError::InternalError(_))),
        "expected the store failure to propagate, got {error:?}"
    );
}

#[tokio::test]
async fn edge_only_human_dm_requires_live_default_edge_and_ignores_legacy_surfaces() {
    let fixture = EdgeFixture::new().await;
    fixture
        .with_human("human_bob")
        .with_bot("protected-target", "protected", Some("owner"))
        .with_bot("private-target", "private", Some("owner"));
    let service = fixture.service();

    // 1) No relationship anywhere -> rejection.
    assert!(matches!(
        service.create_dm(dm_command("protected-target")).await,
        Err(GroupUseCaseError::Forbidden(_))
    ));

    // 2) Bidirectional `bcs_actor_relations` only -> still rejection. (The
    //    legacy DM branch read these; they must no longer authorize.)
    assert!(matches!(
        service.create_dm(dm_command("protected-target")).await,
        Err(GroupUseCaseError::Forbidden(_)),
    ));

    // 3) Rules edge only -> still rejection.
    fixture.grant_rules("human_bob", "protected-target").await;
    assert!(matches!(
        service.create_dm(dm_command("protected-target")).await,
        Err(GroupUseCaseError::Forbidden(_)),
    ));

    // 4) Legacy mirror row only -> still rejection.
    fixture.write_legacy_row("human_bob", "protected-target").await;
    assert!(matches!(
        service.create_dm(dm_command("protected-target")).await,
        Err(GroupUseCaseError::Forbidden(_)),
    ));

    // 5) A live default-profile Human -> Bot edge -> admission.
    let edge_id = fixture.grant_friend("human_bob", "protected-target").await;
    service
        .create_dm(dm_command("protected-target"))
        .await
        .expect("a live default-profile edge admits the Human DM");

    // 6) Revoke while the relation rows and the legacy mirror survive ->
    //    rejection again.
    fixture.grants.revoke_grant(edge_id, ENV).await.unwrap();
    assert!(matches!(
        service.create_dm(dm_command("protected-target")).await,
        Err(GroupUseCaseError::Forbidden(_)),
    ));

    // 7) Private target: a live default edge still reaches it.
    fixture.grant_friend("human_bob", "private-target").await;
    service
        .create_dm(dm_command("private-target"))
        .await
        .expect("a live default-profile edge admits the private DM");
}

#[tokio::test]
async fn edge_only_human_dm_friend_read_failure_propagates_instead_of_deny_as_false() {
    let fixture = EdgeFixture::new().await;
    fixture
        .with_human("human_bob")
        .with_bot("protected-target", "protected", Some("owner"));
    let service = fixture.service();

    fixture.db.reset();
    fixture.db.fail_on_query.store(1, Ordering::SeqCst);
    let error = service
        .create_dm(dm_command("protected-target"))
        .await
        .expect_err("a storage failure is never a friendship denial");
    assert!(
        matches!(error, GroupUseCaseError::Service(ServiceError::InternalError(_))),
        "expected the store failure to propagate, got {error:?}"
    );
}

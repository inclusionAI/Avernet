use super::*;
use std::sync::atomic::{AtomicUsize, Ordering};
use bcs_service_api::port::{FriendAuthSyncAction, FriendAuthSyncCommand, FriendAuthSyncPort};
use bcs_edge_permission_store::{DbBotActorConfigStore, DbEdgeGrantStore, DbPermissionProfileStore, DbPermissionRequestStore};
use tokio::sync::Barrier;

#[derive(Default)]
struct RecordingSync {
    commands: tokio::sync::Mutex<Vec<FriendAuthSyncCommand>>,
}

#[async_trait]
impl FriendAuthSyncPort for RecordingSync {
    async fn sync(&self, command: FriendAuthSyncCommand) -> ServiceResult<()> {
        self.commands.lock().await.push(command);
        Ok(())
    }
}

struct FailStatementDb {
    inner: Arc<dyn DbPlugin>,
    needle: &'static str,
    fail_at: usize,
    seen: AtomicUsize,
}

impl FailStatementDb {
    fn new(inner: Arc<dyn DbPlugin>, needle: &'static str, fail_at: usize) -> Self {
        Self { inner, needle, fail_at, seen: AtomicUsize::new(0) }
    }

    fn should_fail(&self, sql: &str) -> bool {
        sql.contains(self.needle) && self.seen.fetch_add(1, Ordering::SeqCst) + 1 == self.fail_at
    }
}

#[async_trait]
impl DbPlugin for FailStatementDb {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        if self.should_fail(statement.sql()) {
            return Err(bcs_db_api::DbError::InvalidInput("injected statement failure".into()));
        }
        self.inner.execute(statement).await
    }

    async fn transaction(
        &self,
        mut steps: Vec<bcs_db_api::DbTransactionStep>,
    ) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        for step in &mut steps {
            let statement = match step {
                bcs_db_api::DbTransactionStep::Execute(statement)
                | bcs_db_api::DbTransactionStep::ExecuteChecked { statement, .. } => statement,
                bcs_db_api::DbTransactionStep::Query(_) => continue,
            };
            if self.should_fail(statement.sql()) {
                *statement = DbStatement::new("INVALID injected statement failure");
            }
        }
        self.inner.transaction(steps).await
    }

    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> {
        self.inner.health_check().await
    }
}

fn service_on_db(
    db: Arc<dyn DbPlugin>,
    sync: Arc<RecordingSync>,
    notification: Arc<dyn FriendConnectNotificationPort>,
) -> DbConnectService {
    DbConnectService::new(
        Arc::new(DbEdgeGrantStore::sqlite(db.clone())),
        Arc::new(DbPermissionProfileStore::sqlite(db.clone())),
        Arc::new(DbPermissionRequestStore::sqlite(db.clone())),
        Arc::new(DbBotActorConfigStore::sqlite(db)),
        None,
        notification,
        sync,
        "dev".into(),
    )
}

async fn bot_friend_fixture() -> (
    Arc<LocalSqliteDbPlugin>,
    Arc<RecordingSync>,
    Arc<RecordingFriendConnectNotificationPort>,
) {
    let (_eg, _pp, _rq, _bc, db) = assemble().await;
    seed_bot(&db, "atomic:a", "protected", "protected", "OPEN", "online", Some("owner-a")).await;
    seed_bot(&db, "atomic:b", "protected", "protected", "OPEN", "online", Some("owner-b")).await;
    (db, Arc::new(RecordingSync::default()), Arc::new(RecordingFriendConnectNotificationPort::default()))
}

async fn raw_grant_statuses(db: &Arc<LocalSqliteDbPlugin>) -> Vec<String> {
    db.query(DbStatement::new("SELECT status FROM edge_grants ORDER BY id"))
        .await
        .expect("read grants after failure")
        .iter()
        .map(|row| row.get_string("status").unwrap().expect("status"))
        .collect()
}

#[tokio::test]
async fn revoke_reverse_read_failure_is_not_an_empty_success_for_self_or_owner() {
    for owner in [false, true] {
        let (db, sync, notification) = bot_friend_fixture().await;
        let service = service_on_db(db.clone(), sync.clone(), notification.clone());
        let created = service.create_connect("atomic:a", "atomic:b", None, None).await.unwrap();
        assert_eq!(created.edge_ids.len(), 2);
        db.execute(DbStatement::new("DROP TABLE permission_profiles")).await.unwrap();

        let result = if owner {
            service.revoke_friend_as_owner("atomic:a", "atomic:b", None).await
        } else {
            service.revoke_friend("atomic:a", "atomic:b", None).await
        };
        assert!(result.is_err(), "owner={owner}: a failed authority read became {result:?}");
        assert_eq!(raw_grant_statuses(&db).await, ["approved", "approved"]);
        assert!(notification.events.lock().await.is_empty());
        assert!(sync.commands.lock().await.is_empty());
    }
}

#[tokio::test]
async fn revoke_second_edge_failure_rolls_back_both_directions_for_self_and_owner() {
    for owner in [false, true] {
        let (db, sync, notification) = bot_friend_fixture().await;
        let service = service_on_db(db.clone(), sync.clone(), notification.clone());
        let created = service.create_connect("atomic:a", "atomic:b", None, None).await.unwrap();
        assert_eq!(created.edge_ids.len(), 2);
        let nonfriend = DbEdgeGrantStore::sqlite(db.clone()).insert_grant(EdgeGrant {
            edge_id: 0,
            env: "dev".into(),
            from_id: "atomic:a".into(),
            to_id: "atomic:b".into(),
            grant_kind: GrantKind::PermissionProfile,
            grant_ref_id: 999_999,
            rules: None,
            status: EdgeStatus::Approved,
            originator_policy_type: OriginatorPolicyType::Any,
            originator_policy_data: None,
        }).await.unwrap();
        assert!(nonfriend > 0);

        let failing = Arc::new(FailStatementDb::new(
            db.clone(),
            "UPDATE edge_grants SET status = 'revoked'",
            2,
        ));
        let service = service_on_db(failing, sync.clone(), notification.clone());
        let result = if owner {
            service.revoke_friend_as_owner("atomic:a", "atomic:b", None).await
        } else {
            service.revoke_friend("atomic:a", "atomic:b", None).await
        };
        assert!(result.is_err(), "owner={owner}: injected mid-write failure returned {result:?}");
        assert_eq!(raw_grant_statuses(&db).await, ["approved", "approved", "approved"]);
        assert!(notification.events.lock().await.is_empty());
        assert!(sync.commands.lock().await.is_empty());
    }
}

#[tokio::test]
async fn revoke_one_way_two_way_and_absent_relations_return_actual_transitions() {
    for owner in [false, true] {
        let (db, sync, notification) = bot_friend_fixture().await;
        let service = service_on_db(db.clone(), sync, notification.clone());
        assert!(!service.create_connect("atomic:a", "atomic:b", None, None).await.unwrap().edge_ids.is_empty());
        DbEdgeGrantStore::sqlite(db.clone()).revoke_grant(2, "dev").await.unwrap();

        let first = if owner {
            service.revoke_friend_as_owner("atomic:a", "atomic:b", None).await.unwrap()
        } else {
            service.revoke_friend("atomic:a", "atomic:b", None).await.unwrap()
        };
        assert_eq!(first.len(), 1, "only the live direction changes");
        let replay = if owner {
            service.revoke_friend_as_owner("atomic:a", "atomic:b", None).await.unwrap()
        } else {
            service.revoke_friend("atomic:a", "atomic:b", None).await.unwrap()
        };
        assert!(replay.is_empty());
        if owner {
            assert_eq!(notification.events.lock().await.len(), 1);
        }
    }

    let (db, sync, notification) = bot_friend_fixture().await;
    let service = service_on_db(db, sync, notification);
    let created = service.create_connect("atomic:a", "atomic:b", None, None).await.unwrap();
    assert_eq!(service.revoke_friend("atomic:a", "atomic:b", None).await.unwrap().len(), 2);
    assert_eq!(created.edge_ids.len(), 2);
}

struct LateApprovalRequests {
    inner: Arc<dyn PermissionRequestRepoPort>,
    request_id: String,
    entered: Arc<Barrier>,
    release: Arc<Barrier>,
    block_after_enter: bool,
    reads: AtomicUsize,
}

#[async_trait]
impl PermissionRequestRepoPort for LateApprovalRequests {
    async fn insert(&self, request: PermissionRequest) -> ServiceResult<()> {
        self.inner.insert(request).await
    }

    async fn create_connect_requests(
        &self,
        requests: Vec<PermissionRequest>,
        approval_edges: Vec<EdgeGrant>,
    ) -> ServiceResult<Vec<u64>> {
        self.inner.create_connect_requests(requests, approval_edges).await
    }

    async fn get(&self, request_id: &str, env: &str) -> Option<PermissionRequest> {
        self.inner.get(request_id, env).await
    }

    async fn get_strict(&self, request_id: &str, env: &str) -> ServiceResult<Option<PermissionRequest>> {
        let result = self.inner.get_strict(request_id, env).await;
        if request_id == self.request_id && self.reads.fetch_add(1, Ordering::SeqCst) == 0 {
            self.entered.wait().await;
            if self.block_after_enter {
                self.release.wait().await;
            }
        }
        result
    }

    async fn decide_connect(
        &self,
        command: bcs_service_api::port::repo::ConnectDecisionCommand,
    ) -> ServiceResult<bcs_service_api::port::repo::ConnectDecisionOutcome> {
        self.inner.decide_connect(command).await
    }

    async fn find_generated_reverse_connect(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        self.inner.find_generated_reverse_connect(from_id, to_id, env).await
    }

    async fn find_request(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: bcs_domain::edge_permission::RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> Option<PermissionRequest> {
        self.inner.find_request(from_id, to_id, env, request_kind, status, created_by).await
    }

    async fn find_request_strict(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: bcs_domain::edge_permission::RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        self.inner.find_request_strict(from_id, to_id, env, request_kind, status, created_by).await
    }

    async fn list_inbox(&self, to_id: &str, env: &str, status: Option<RequestStatus>) -> ServiceResult<Vec<PermissionRequest>> {
        self.inner.list_inbox(to_id, env, status).await
    }

    async fn list_sent(&self, from_id: &str, env: &str, status: Option<RequestStatus>) -> ServiceResult<Vec<PermissionRequest>> {
        self.inner.list_sent(from_id, env, status).await
    }

    async fn decide(&self, request_id: &str, env: &str, status: RequestStatus, decided_by: &str, reason: Option<&str>) -> ServiceResult<()> {
        self.inner.decide(request_id, env, status, decided_by, reason).await
    }

    async fn backfill_edge_id(&self, request_id: &str, env: &str, edge_id: u64) -> ServiceResult<()> {
        self.inner.backfill_edge_id(request_id, env, edge_id).await
    }
}

struct OwnedBotConfig {
    inner: Arc<dyn BotActorConfigRepoPort>,
}

#[async_trait]
impl BotActorConfigRepoPort for OwnedBotConfig {
    async fn get(&self, bot_id: &str, env: &str) -> Option<bcs_domain::edge_permission::BotActorConfig> {
        let mut config = self.inner.get(bot_id, env).await?;
        config.created_by = Some("memory-owner".into());
        Some(config)
    }
}

async fn assert_late_approval_does_not_resurrect(human: bool) {
    let (_eg, profiles, requests, bot_config, db) = assemble().await;
    let caller = if human { "human_race" } else { "race:a" };
    let target = if human { "race:target" } else { "race:b" };
    seed_bot(&db, target, "protected", "protected", "APPROVAL", "online", Some("race-owner")).await;
    if !human {
        seed_bot(&db, caller, "protected", "protected", "APPROVAL", "online", Some("other-owner")).await;
    }
    let sync = Arc::new(RecordingSync::default());
    let notifications = Arc::new(RecordingFriendConnectNotificationPort::default());
    let pending = DbConnectService::new(
        Arc::new(DbEdgeGrantStore::sqlite(db.clone())), profiles.clone(), requests.clone(), bot_config.clone(),
        None, notifications.clone(), sync.clone(), "dev".into(),
    ).create_connect(caller, target, None, None).await.unwrap();

    let entered = Arc::new(Barrier::new(3));
    let release = Arc::new(Barrier::new(2));
    let plain_requests = Arc::new(LateApprovalRequests {
        inner: requests.clone(), request_id: pending.request_ids[0].clone(), entered: entered.clone(), release: release.clone(),
        block_after_enter: false,
        reads: AtomicUsize::new(0),
    });
    let gated_requests = Arc::new(LateApprovalRequests {
        inner: requests.clone(), request_id: pending.request_ids[0].clone(), entered: entered.clone(), release: release.clone(),
        block_after_enter: true,
        reads: AtomicUsize::new(0),
    });
    let plain_service = Arc::new(DbConnectService::new(
        Arc::new(DbEdgeGrantStore::sqlite(db.clone())), profiles.clone(), plain_requests, bot_config.clone(),
        None, notifications.clone(), sync.clone(), "dev".into(),
    ));
    let late_service = Arc::new(DbConnectService::new(
        Arc::new(DbEdgeGrantStore::sqlite(db.clone())), profiles, gated_requests, bot_config,
        None, notifications.clone(), sync.clone(), "dev".into(),
    ));
    let service = plain_service;
    let edges = Arc::new(DbEdgeGrantStore::sqlite(db.clone()));
    let request_id = pending.request_ids[0].clone();
    let first = {
        let service = service.clone();
        let request_id = request_id.clone();
        tokio::spawn(async move { service.approve(&request_id, "owner", None).await })
    };
    let second = {
        let service = late_service.clone();
        let request_id = request_id.clone();
        tokio::spawn(async move { service.approve(&request_id, "owner", None).await })
    };
    entered.wait().await;
    first.await.expect("first approval task").expect("first approval");
    let revoked = service.revoke_friend(caller, target, None).await.expect("revoke winner");
    assert_eq!(revoked.len(), if human { 1 } else { 2 });
    release.wait().await;
    second.await.expect("late approval task").expect("late approval replay");

    assert!(!edges.has_friend_edge(caller, target, "dev").await.unwrap(),
        "a request read as pending before winner+revoke must not recreate its edge");
    assert_eq!(requests.get(&request_id, "dev").await.unwrap().status, RequestStatus::Approved);
    let commands = sync.commands.lock().await;
    assert_eq!(commands.iter().filter(|cmd| cmd.action == FriendAuthSyncAction::Grant).count(), usize::from(human));
    drop(commands);
    let notification_events = notifications.events.lock().await;
    assert_eq!(notification_events.len(), 1, "B must emit no extra notification");
    assert_eq!(notification_events[0].kind, FriendConnectNotificationKind::ApprovalRequested);
    drop(notification_events);

    let renewed = service.create_connect(caller, target, None, None).await.expect("new request after revoke");
    assert_ne!(renewed.request_ids[0], request_id);
    service.approve(&renewed.request_ids[0], "owner", None).await.expect("new request can be approved");
    assert!(edges.has_friend_edge(caller, target, "dev").await.unwrap());
}

#[tokio::test]
async fn late_human_approval_cannot_resurrect_a_revoked_edge() {
    assert_late_approval_does_not_resurrect(true).await;
}

#[tokio::test]
async fn late_bot_approval_cannot_resurrect_revoked_edges() {
    assert_late_approval_does_not_resurrect(false).await;
}

#[tokio::test]
async fn approval_backfill_failure_rolls_back_request_and_edges() {
    let (_eg, _pp, _rq, _bc, db) = assemble().await;
    seed_bot(&db, "rollback:target", "protected", "protected", "APPROVAL", "online", Some("owner")).await;
    let service = service_on_db(db.clone(), Arc::new(RecordingSync::default()), Arc::new(RecordingFriendConnectNotificationPort::default()));
    let pending = service.create_connect("human_rollback", "rollback:target", None, None).await.unwrap();
    let failing = Arc::new(FailStatementDb::new(db.clone(), "SET edge_id = ?", 1));
    let sync = Arc::new(RecordingSync::default());
    let service = service_on_db(failing, sync.clone(), Arc::new(RecordingFriendConnectNotificationPort::default()));

    let result = service.approve(&pending.request_ids[0], "owner", None).await;
    assert!(result.is_err(), "injected backfill failure returned {result:?}");
    let request = DbPermissionRequestStore::sqlite(db.clone()).get(&pending.request_ids[0], "dev").await.unwrap();
    assert_eq!(request.status, RequestStatus::Pending);
    assert!(request.edge_id.is_none());
    assert!(DbEdgeGrantStore::sqlite(db.clone()).list_active_grants("human_rollback", "rollback:target", "dev").await.is_empty(),
        "edge created before the failed backfill must roll back");
    assert!(sync.commands.lock().await.is_empty());
}


#[tokio::test]
async fn bot_reverse_backfill_failure_rolls_back_both_requests_and_edges() {
    let (_eg, _pp, _rq, _bc, db) = assemble().await;
    for bot in ["rollback:a", "rollback:b"] {
        seed_bot(&db, bot, "protected", "protected", "APPROVAL", "online", Some("owner")).await;
    }
    let service = service_on_db(db.clone(), Arc::new(RecordingSync::default()), Arc::new(RecordingFriendConnectNotificationPort::default()));
    let pending = service.create_connect("rollback:a", "rollback:b", None, None).await.unwrap();
    let failing = Arc::new(FailStatementDb::new(db.clone(), "edge_id = ?", 2));
    let sync = Arc::new(RecordingSync::default());
    let service = service_on_db(failing, sync.clone(), Arc::new(RecordingFriendConnectNotificationPort::default()));

    let result = service.approve(&pending.request_ids[0], "owner", None).await;
    assert!(result.is_err(), "injected reverse backfill failure returned {result:?}");
    let requests = DbPermissionRequestStore::sqlite(db.clone());
    for request_id in pending.request_ids {
        let request = requests.get(&request_id, "dev").await.unwrap();
        assert_eq!(request.status, RequestStatus::Pending, "{request_id}");
        assert!(request.edge_id.is_none(), "{request_id}");
    }
    let edges = DbEdgeGrantStore::sqlite(db.clone());
    assert!(edges.list_active_grants("rollback:a", "rollback:b", "dev").await.is_empty());
    assert!(edges.list_active_grants("rollback:b", "rollback:a", "dev").await.is_empty());
    assert!(sync.commands.lock().await.is_empty());
}

async fn assert_memory_late_approval_does_not_resurrect(human: bool) {
    use bcs_bot::BotCore;
    use bcs_edge_permission_store::memory::{
        MemoryBotActorConfigStore, MemoryEdgeGrantStore, MemoryPermissionProfileStore,
        MemoryPermissionRequestStore,
    };

    use bcs_service_api::BotRegistryCoreService;

    let caller = if human { "human_memory_race" } else { "memory:a" };
    let target = if human { "memory:target" } else { "memory:b" };
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let live_edges = Arc::new(MemoryEdgeGrantStore::new(profiles.clone()));
    let requests = Arc::new(MemoryPermissionRequestStore::for_connect(live_edges.clone()));
    let registry = Arc::new(BotCore::memory());
    for bot in [caller, target].into_iter().filter(|id| !id.starts_with("human_")) {
        registry.register(bot.to_string(), bcs_service_api::BotCapabilities {
            visibility: "protected".into(), ..Default::default()
        }).await.unwrap();
    }
    let bot_config = Arc::new(OwnedBotConfig { inner: Arc::new(MemoryBotActorConfigStore::new(registry)) });
    let sync = Arc::new(RecordingSync::default());
    let notifications = Arc::new(RecordingFriendConnectNotificationPort::default());
    let pending = DbConnectService::new(
        live_edges.clone(), profiles.clone(), requests.clone(), bot_config.clone(), None,
        notifications.clone(), sync.clone(), "dev".into(),
    ).create_connect(caller, target, None, None).await.unwrap();

    let entered = Arc::new(Barrier::new(3));
    let release = Arc::new(Barrier::new(2));
    let plain_requests = Arc::new(LateApprovalRequests {
        inner: requests.clone(), request_id: pending.request_ids[0].clone(),
        entered: entered.clone(), release: release.clone(),
        block_after_enter: false,
        reads: AtomicUsize::new(0),
    });
    let gated = Arc::new(LateApprovalRequests {
        inner: requests.clone(), request_id: pending.request_ids[0].clone(),
        entered: entered.clone(), release: release.clone(),
        block_after_enter: true,
        reads: AtomicUsize::new(0),
    });
    let plain_service = Arc::new(DbConnectService::new(
        live_edges.clone(), profiles.clone(), plain_requests, bot_config.clone(), None,
        notifications.clone(), sync.clone(), "dev".into(),
    ));
    let late_service = Arc::new(DbConnectService::new(
        live_edges.clone(), profiles, gated, bot_config, None,
        notifications.clone(), sync.clone(), "dev".into(),
    ));
    let service = plain_service;
    let request_id = pending.request_ids[0].clone();
    let first = {
        let service = service.clone();
        let id = request_id.clone();
        tokio::spawn(async move { service.approve(&id, "owner", None).await })
    };
    let second = {
        let service = late_service.clone();
        let id = request_id.clone();
        tokio::spawn(async move { service.approve(&id, "owner", None).await })
    };
    entered.wait().await;
    first.await.expect("memory first approval").expect("memory approval");
    assert_eq!(service.revoke_friend(caller, target, None).await.unwrap().len(), if human { 1 } else { 2 });
    release.wait().await;
    second.await.expect("memory late approval").expect("memory late replay");
    assert!(!live_edges.has_friend_edge(caller, target, "dev").await.unwrap());
    assert_eq!(requests.get(&request_id, "dev").await.unwrap().status, RequestStatus::Approved);
    assert_eq!(sync.commands.lock().await.iter().filter(|cmd| cmd.action == FriendAuthSyncAction::Grant).count(), usize::from(human));
    let notification_events = notifications.events.lock().await;
    assert_eq!(notification_events.len(), 1, "B must emit no extra notification");
    assert_eq!(notification_events[0].kind, FriendConnectNotificationKind::ApprovalRequested);
    drop(notification_events);

    let renewed = service.create_connect(caller, target, None, None).await.unwrap();
    assert_ne!(renewed.request_ids[0], request_id);
    service.approve(&renewed.request_ids[0], "owner", None).await.unwrap();
    assert!(live_edges.has_friend_edge(caller, target, "dev").await.unwrap());
}

#[tokio::test]
async fn memory_late_human_approval_cannot_resurrect_a_revoked_edge() {
    assert_memory_late_approval_does_not_resurrect(true).await;
}

#[tokio::test]
async fn memory_late_bot_approval_cannot_resurrect_revoked_edges() {
    assert_memory_late_approval_does_not_resurrect(false).await;
}


struct TextIdsDb {
    inner: Arc<dyn DbPlugin>,
    transactions: AtomicUsize,
}

#[async_trait]
impl DbPlugin for TextIdsDb {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn transaction(&self, mut steps: Vec<bcs_db_api::DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        self.transactions.fetch_add(1, Ordering::SeqCst);
        for step in &mut steps {
            let bcs_db_api::DbTransactionStep::Query(statement) = step else { continue };
            let rewritten = statement.sql()
                .replace("SELECT g.id FROM edge_grants g", "SELECT CAST(g.id AS TEXT) AS id FROM edge_grants g")
                .replace("SELECT id FROM edge_grants WHERE", "SELECT CAST(id AS TEXT) AS id FROM edge_grants WHERE");
            if rewritten != statement.sql() {
                *statement = DbStatement::with_params(rewritten, statement.params().to_vec())
                    .with_transaction_u64_columns(["id"]);
            }
        }
        self.inner.transaction(steps).await
    }

    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> {
        self.inner.health_check().await
    }
}

#[tokio::test]
async fn revoke_second_row_decode_failure_rolls_back_both_edges() {
    let (db, sync, notification) = bot_friend_fixture().await;
    let service = service_on_db(db.clone(), sync.clone(), notification.clone());
    let created = service.create_connect("atomic:a", "atomic:b", None, None).await.unwrap();
    assert_eq!(created.edge_ids.len(), 2);
    let text_ids = Arc::new(TextIdsDb { inner: db.clone(), transactions: AtomicUsize::new(0) });
    let service = service_on_db(text_ids.clone(), sync.clone(), notification.clone());
    let result = service.revoke_friend("atomic:a", "atomic:b", None).await;
    assert!(result.is_err(), "decode failure returned {result:?}");
    assert_eq!(text_ids.transactions.load(Ordering::SeqCst), 1, "the real inner transaction must execute");
    assert_eq!(raw_grant_statuses(&db).await, ["approved", "approved"]);
    assert!(notification.events.lock().await.is_empty());
}

#[tokio::test]
async fn pending_reverse_insert_failure_leaves_no_forward_request() {
    let (_eg, _pp, _rq, _bc, db) = assemble().await;
    for bot in ["create-pending:a", "create-pending:b"] {
        seed_bot(&db, bot, "protected", "protected", "APPROVAL", "online", Some("owner")).await;
    }
    let failing = Arc::new(FailStatementDb::new(db.clone(), "INSERT INTO permission_requests", 2));
    let service = service_on_db(failing, Arc::new(RecordingSync::default()), Arc::new(RecordingFriendConnectNotificationPort::default()));

    let result = service.create_connect("create-pending:a", "create-pending:b", None, None).await;
    assert!(result.is_err(), "injected reverse request insert returned {result:?}");
    let remaining = db.query(DbStatement::new(
        "SELECT request_id FROM permission_requests WHERE env = 'dev' AND ((from_id = 'create-pending:a' AND to_id = 'create-pending:b') OR (from_id = 'create-pending:b' AND to_id = 'create-pending:a'))",
    )).await.unwrap();
    assert!(remaining.is_empty(), "forward request must roll back with its reverse: {remaining:?}");
}

#[tokio::test]
async fn approved_snapshot_failures_leave_no_requests_or_friend_edges() {
    for fail_at in [1, 2] {
        let (_eg, _pp, _rq, _bc, db) = assemble().await;
        for bot in ["create-auto:a", "create-auto:b"] {
            seed_bot(&db, bot, "protected", "protected", "OPEN", "online", Some("owner")).await;
        }
        let failing = Arc::new(FailStatementDb::new(db.clone(), "INSERT INTO permission_requests", fail_at));
        let service = service_on_db(failing, Arc::new(RecordingSync::default()), Arc::new(RecordingFriendConnectNotificationPort::default()));

        let result = service.create_connect("create-auto:a", "create-auto:b", None, None).await;
        assert!(result.is_err(), "injected approved snapshot {fail_at} returned {result:?}");
        let requests = db.query(DbStatement::new(
            "SELECT request_id FROM permission_requests WHERE env = 'dev' AND created_by = 'create-auto:a'",
        )).await.unwrap();
        assert!(requests.is_empty(), "snapshot {fail_at}: approved snapshots must roll back");
        let edges = DbEdgeGrantStore::sqlite(db.clone());
        assert!(edges.list_active_grants("create-auto:a", "create-auto:b", "dev").await.is_empty());
        assert!(edges.list_active_grants("create-auto:b", "create-auto:a", "dev").await.is_empty());
    }
}

#[tokio::test]
async fn approval_second_row_decode_failure_rolls_back_request_and_edge() {
    let (_eg, _pp, _rq, _bc, db) = assemble().await;
    seed_bot(&db, "decode:target", "protected", "protected", "APPROVAL", "online", Some("owner")).await;
    let service = service_on_db(db.clone(), Arc::new(RecordingSync::default()), Arc::new(RecordingFriendConnectNotificationPort::default()));
    let pending = service.create_connect("human_decode", "decode:target", None, None).await.unwrap();
    let sync = Arc::new(RecordingSync::default());
    let text_ids = Arc::new(TextIdsDb { inner: db.clone(), transactions: AtomicUsize::new(0) });
    let service = service_on_db(text_ids.clone(), sync.clone(), Arc::new(RecordingFriendConnectNotificationPort::default()));
    let result = service.approve(&pending.request_ids[0], "owner", None).await;
    assert!(result.is_err(), "decode failure returned {result:?}");
    assert_eq!(text_ids.transactions.load(Ordering::SeqCst), 1, "the real inner transaction must execute");
    let request = DbPermissionRequestStore::sqlite(db.clone()).get(&pending.request_ids[0], "dev").await.unwrap();
    assert_eq!(request.status, RequestStatus::Pending);
    assert!(request.edge_id.is_none());
    assert!(DbEdgeGrantStore::sqlite(db.clone()).list_active_grants("human_decode", "decode:target", "dev").await.is_empty());
    assert!(sync.commands.lock().await.is_empty());
}

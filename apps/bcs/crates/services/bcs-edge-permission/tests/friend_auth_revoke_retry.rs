//! Repeated DELETE retries TC teardown only with durable, transition-bound Revoke tokens.
use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
use async_trait::async_trait;
use bcs_db_api::{DbPlugin, DbStatement, DbValue};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission::DbConnectService;
use bcs_service_api::application::connect::ConnectService;
use bcs_service_api::port::{
    FriendAuthSyncAction, FriendAuthSyncCommand, FriendAuthSyncPort,
    FriendConnectNotificationCommand, FriendConnectNotificationKind, FriendConnectNotificationPort,
};
use bcs_service_api::{RequestAuthHeaders, ServiceError, ServiceResult};
use tokio::sync::Mutex;

#[path = "support/friend_auth.rs"]
mod support;
const HUMAN: &str = "human_88123";
const BOT: &str = "abc123:85020";

#[derive(Default)]
struct Effects {
    syncs: Mutex<Vec<FriendAuthSyncCommand>>,
    notices: Mutex<Vec<FriendConnectNotificationCommand>>,
    fail_revoke: AtomicBool,
}
#[async_trait]
impl FriendAuthSyncPort for Effects {
    async fn sync(&self, command: FriendAuthSyncCommand) -> ServiceResult<()> {
        let revoke = command.action == FriendAuthSyncAction::Revoke;
        self.syncs.lock().await.push(command);
        if revoke && self.fail_revoke.swap(false, Ordering::SeqCst) {
            return Err(ServiceError::InternalError("TC deletion failed".into()));
        }
        Ok(())
    }
}
#[async_trait]
impl FriendConnectNotificationPort for Effects {
    async fn notify(&self, command: FriendConnectNotificationCommand) -> ServiceResult<()> {
        self.notices.lock().await.push(command);
        Ok(())
    }
}
fn auth(principal: &str) -> RequestAuthHeaders {
    RequestAuthHeaders {
        authorization: None, cookie: None,
        forwarded_headers: vec![("x-avernet-principal".into(), principal.into())],
    }
}
struct Fixture {
    service: DbConnectService,
    db: Arc<LocalSqliteDbPlugin>,
    effects: Arc<Effects>,
}
impl Fixture {
    async fn new(strategy: &str) -> Self {
        let (edges, profiles, requests, bots, db) = support::assemble().await;
        support::seed_bot(&db, BOT, strategy).await;
        let effects = Arc::new(Effects::default());
        let service = DbConnectService::new(
            edges, profiles, requests, bots, None, effects.clone(), effects.clone(), "dev".into(),
        );
        Self { service, db, effects }
    }
    async fn revoke(&self, owner: bool, principal: &str) -> ServiceResult<Vec<u64>> {
        if owner {
            self.service.revoke_friend_as_owner(HUMAN, BOT, Some(auth(principal))).await
        } else {
            self.service.revoke_friend(HUMAN, BOT, Some(auth(principal))).await
        }
    }
    async fn removed_notices(&self) -> usize {
        self.effects.notices.lock().await.iter()
            .filter(|n| n.kind == FriendConnectNotificationKind::RemovedByOwner).count()
    }
    async fn execute(&self, sql: &str, params: Vec<DbValue>) {
        self.db.execute(DbStatement::with_params(sql, params)).await.unwrap();
    }
}
fn service_for_db(f: &Fixture, sync: Arc<dyn FriendAuthSyncPort>) -> DbConnectService {
    DbConnectService::new(
        Arc::new(bcs_edge_permission_store::DbEdgeGrantStore::sqlite(f.db.clone())),
        Arc::new(bcs_edge_permission_store::DbPermissionProfileStore::sqlite(f.db.clone())),
        Arc::new(bcs_edge_permission_store::DbPermissionRequestStore::sqlite(f.db.clone())),
        Arc::new(bcs_edge_permission_store::DbBotActorConfigStore::sqlite(f.db.clone())),
        None, f.effects.clone(), sync, "dev".into(),
    )
}

async fn retry_failed_revoke(owner: bool, manual: bool) {
    let mut f = Fixture::new(if manual { "APPROVAL" } else { "OPEN" }).await;
    let connect = f.service.create_connect(HUMAN, BOT, None, Some(auth("applicant"))).await.unwrap();
    let edge_ids = if manual {
        f.service.approve(&connect.request_ids[0], "85020", Some(auth("approver"))).await.unwrap()
    } else { connect.edge_ids };
    f.effects.fail_revoke.store(true, Ordering::SeqCst);
    assert_eq!(f.revoke(owner, "first-delete").await.unwrap(), edge_ids,
        "TC failure must not undo the removal or fail DELETE");
    assert!(f.service.list_friends(HUMAN).await.unwrap().is_empty());
    assert_eq!(f.removed_notices().await, usize::from(owner));
    // Rebuild with the same stores: the retry must not need a process-local flag.
    f.service = service_for_db(&f, f.effects.clone());
    assert!(f.revoke(owner, "retry-delete").await.unwrap().is_empty());
    assert!(f.revoke(owner, "idempotent-delete").await.unwrap().is_empty());
    assert_eq!(f.removed_notices().await, usize::from(owner), "no duplicate RemovedByOwner");
    let syncs = f.effects.syncs.lock().await;
    assert_eq!(syncs.len(), 3, "grant, failed revoke, retry; no replay after success");
    for (command, principal) in syncs[1..].iter().zip([
        "first-delete", "retry-delete",
    ]) {
        assert_eq!(command.action, FriendAuthSyncAction::Revoke);
        assert_eq!(command.env, "dev");
        assert_eq!(command.bot_id, BOT);
        assert_eq!(command.human_work_no, "88123");
        assert_eq!(command.request_id, None);
        assert_eq!(command.request_auth, Some(auth(principal)));
    }
}
#[tokio::test]
async fn human_delete_retries_failed_tc_revoke_after_restart() {
    retry_failed_revoke(false, false).await;
    retry_failed_revoke(false, true).await;
}
#[tokio::test]
async fn owner_delete_retries_failed_tc_revoke_without_duplicate_notice() {
    retry_failed_revoke(true, false).await;
    retry_failed_revoke(true, true).await;
}
#[tokio::test]
async fn never_friend_and_unapproved_requests_do_not_revoke_tc_auth() {
    for owner in [false, true] {
        let f = Fixture::new("APPROVAL").await;
        assert!(f.revoke(owner, "stranger").await.unwrap().is_empty());
        let pending = f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
        assert!(f.revoke(owner, "pending").await.unwrap().is_empty());
        f.service.reject(&pending.request_ids[0], "85020", None).await.unwrap();
        assert!(f.revoke(owner, "rejected").await.unwrap().is_empty());
        let pending = f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
        f.service.cancel(&pending.request_ids[0]).await.unwrap();
        assert!(f.revoke(owner, "cancelled").await.unwrap().is_empty());
        assert!(f.effects.syncs.lock().await.is_empty());
        assert_eq!(f.removed_notices().await, 0);
    }
}
#[tokio::test]
async fn unrelated_or_unlinked_approved_history_does_not_revoke_tc_auth() {
    for owner in [false, true] {
        for assignment in [
            "from_id = 'human_someone_else'", "to_id = 'another:85020'", "env = 'prod'",
            "created_by = 'human_someone_else'", "edge_id = NULL", "request_kind = 'permission_profile'",
            "from_id = 'human_88123 '", "to_id = 'ABC123:85020'", "env = 'DEV'",
        ] {
            let f = Fixture::new("OPEN").await;
            f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
            f.revoke(owner, "initial").await.unwrap();
            f.execute(&format!("UPDATE permission_requests SET {assignment}"), vec![]).await;
            f.effects.syncs.lock().await.clear();
            assert!(f.revoke(owner, "unrelated").await.unwrap().is_empty());
            assert!(f.effects.syncs.lock().await.is_empty(), "{assignment}");
            assert_eq!(f.removed_notices().await, usize::from(owner));
        }
    }
}
#[tokio::test]
async fn non_friend_grants_do_not_authorize_destructive_tc_sync() {
    for owner in [false, true] {
        let f = Fixture::new("OPEN").await;
        f.execute(
            "INSERT INTO edge_grants (env, from_id, to_id, grant_kind, grant_ref_id) \
             VALUES ('dev', ?, ?, 'rules', 0)", vec![HUMAN.into(), BOT.into()],
        ).await;
        assert!(f.revoke(owner, "rule-only").await.unwrap().is_empty());
        assert!(f.effects.syncs.lock().await.is_empty());
        assert_eq!(f.removed_notices().await, 0);
    }
}
#[tokio::test]
async fn unavailable_revoke_storage_fails_closed() {
    for owner in [false, true] {
        let f = Fixture::new("OPEN").await;
        f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
        f.revoke(owner, "first").await.unwrap();
        f.execute("DROP TABLE permission_requests", vec![]).await;
        f.effects.syncs.lock().await.clear();
        assert!(f.revoke(owner, "retry").await.is_err());
        assert!(f.effects.syncs.lock().await.is_empty());
        assert_eq!(f.removed_notices().await, usize::from(owner));
    }
}

#[tokio::test]
async fn migrated_edge_without_connect_history_retries_only_until_success() {
    for owner in [false, true] {
        let f = Fixture::new("OPEN").await;
        let created = f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
        f.execute("DELETE FROM permission_requests", vec![]).await;
        f.effects.syncs.lock().await.clear();
        f.effects.fail_revoke.store(true, Ordering::SeqCst);
        assert_eq!(f.revoke(owner, "first").await.unwrap(), created.edge_ids);
        assert!(f.revoke(owner, "retry").await.unwrap().is_empty());
        assert!(f.revoke(owner, "after-success").await.unwrap().is_empty());
        assert_eq!(f.effects.syncs.lock().await.len(), 2);
        assert_eq!(f.removed_notices().await, usize::from(owner));
    }
}

#[tokio::test]
async fn token_write_failure_rolls_back_real_friend_revoke() {
    let f = Fixture::new("OPEN").await;
    f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
    f.execute("DROP TABLE permission_requests", vec![]).await;
    f.effects.syncs.lock().await.clear();
    assert!(f.revoke(false, "first").await.is_err());
    assert_eq!(f.service.list_friends(HUMAN).await.unwrap().len(), 1);
    assert!(f.effects.syncs.lock().await.is_empty());
}

#[tokio::test]
async fn owner_notice_survives_postcommit_claim_and_finish_write_failures() {
    for phase in ["claim", "finish"] {
        let f = Fixture::new("OPEN").await;
        f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
        let (operation, condition) = if phase == "claim" { ("UPDATE", "NEW.decided_by IS NOT NULL") }
            else { ("DELETE", "1 = 1") };
        f.execute(&format!("CREATE TRIGGER fail_sync_write BEFORE {operation} ON permission_requests \
            WHEN OLD.request_kind = 'revoke' AND {condition} \
            BEGIN SELECT RAISE(FAIL, 'postcommit sync write failed'); END"), vec![]).await;
        assert!(f.revoke(true, "owner").await.is_err(), "surface {phase} persistence failure");
        assert!(f.service.list_friends(HUMAN).await.unwrap().is_empty());
        assert_eq!(f.removed_notices().await, 1, "{phase} must not lose the real-transition notice");
        f.execute("DROP TRIGGER fail_sync_write", vec![]).await;
        // Recover a finish failure without waiting for the abandoned lease.
        f.execute("UPDATE permission_requests SET decided_at = datetime('now', '-31 seconds') \
            WHERE request_kind = 'revoke'", vec![]).await;
        assert!(f.revoke(true, "owner-retry").await.unwrap().is_empty());
        assert_eq!(f.removed_notices().await, 1);
    }
}

struct SkippedResourceSync;
#[async_trait]
impl FriendAuthSyncPort for SkippedResourceSync {
    fn supports_revoke(&self, _bot_id: &str) -> bool { false }
    async fn sync(&self, _command: FriendAuthSyncCommand) -> ServiceResult<()> {
        panic!("a skipped resource must not call the sync port");
    }
}

#[tokio::test]
async fn noop_and_non_tc_revoke_need_no_request_storage_or_sync_io() {
    for owner in [false, true] {
        let ports: Vec<(&str, Arc<dyn FriendAuthSyncPort>)> = vec![
            (BOT, Arc::new(bcs_service_api::port::NoopFriendAuthSyncPort)),
            ("native-bot", Arc::new(SkippedResourceSync)),
        ];
        for (bot, port) in ports {
            let mut f = Fixture::new("OPEN").await;
            if bot != BOT { support::seed_bot(&f.db, bot, "OPEN").await; }
            let created = f.service.create_connect(HUMAN, bot, None, None).await.unwrap();
            f.service = service_for_db(&f, port);
            f.execute("DROP TABLE permission_requests", vec![]).await;
            let revoked = if owner { f.service.revoke_friend_as_owner(HUMAN, bot, None).await }
                else { f.service.revoke_friend(HUMAN, bot, None).await };
            assert_eq!(revoked.unwrap(), created.edge_ids);
            assert!(f.service.list_friends(HUMAN).await.unwrap().is_empty());
            assert_eq!(f.removed_notices().await, usize::from(owner));
        }
    }
}

#[tokio::test]
async fn successful_revoke_deletes_private_token_instead_of_accumulating_history() {
    for owner in [false, true] {
        let f = Fixture::new("OPEN").await;
        for _ in 0..3 {
            f.service.create_connect(HUMAN, BOT, None, None).await.unwrap();
            assert_eq!(f.revoke(owner, "owner").await.unwrap().len(), 1);
            let tokens = f.db.query(DbStatement::new(
                "SELECT request_id FROM permission_requests WHERE request_kind = 'revoke'",
            )).await.unwrap();
            assert!(tokens.is_empty(), "ACK leaves no permanent delivery history");
        }
        assert_eq!(f.removed_notices().await, if owner { 3 } else { 0 });
    }
}

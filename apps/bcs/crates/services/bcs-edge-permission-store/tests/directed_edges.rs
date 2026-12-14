#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::Arc;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission_store::DbDirectedEdgeStore;
use bcs_service_api::{ServiceError, port::repo::directed_edge::DirectedEdgeRepoPort, types::directed_edge::*};


mod directed_support;
use directed_support::*;

#[tokio::test]
async fn directional_round_trip_repeated_writes_and_cleanup() {
    let (db, store) = fixture().await;
    let ab = command("A", "B"); let ba = command("B", "A");
    assert_eq!(state(&store, &ab).await, DirectedEdgeState::Absent);
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Absent));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(state(&store, &ab).await, DirectedEdgeState::Approved);
    assert_eq!(state(&store, &ba).await, DirectedEdgeState::Absent);
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Unchanged));
    store.execute(&ba, DirectedEdgeAction::Grant).await.unwrap();
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Revoked));
    assert_eq!(state(&store, &ab).await, DirectedEdgeState::Revoked);
    assert_eq!(state(&store, &ba).await, DirectedEdgeState::Approved);
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Unchanged));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Reactivated));
    for c in [&ab, &ba] {
        store.execute(c, DirectedEdgeAction::Revoke).await.unwrap();
        assert_eq!(state(&store, c).await, DirectedEdgeState::Revoked);
    }
    assert_eq!(count(db.as_ref(), "edge_grants").await, 2); // retained tombstones, not extra rows
}

#[tokio::test]
async fn failed_edge_insert_rolls_back_the_new_default() {
    let (db, store) = fixture().await;
    db.execute(DbStatement::new("CREATE TRIGGER fail_edge BEFORE INSERT ON edge_grants BEGIN SELECT RAISE(ABORT, 'injected'); END")).await.unwrap();
    assert!(store.execute(&command("A","B"), DirectedEdgeAction::Grant).await.is_err());
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
    assert_eq!(count(db.as_ref(), "edge_grants").await, 0);
    db.execute(DbStatement::new("DROP TRIGGER fail_edge")).await.unwrap();
    assert_eq!(store.execute(&command("A","B"), DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    store.execute(&command("A","B"), DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(state(&store, &command("A","B")).await, DirectedEdgeState::Revoked);
}

#[tokio::test]
async fn default_is_preserved_and_malformed_edges_are_not_repaired() {
    let (db, store) = fixture().await; let c = command("A","B");
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    db.execute(DbStatement::new("UPDATE permission_profiles SET rules_template='[]', revision=8, digest='custom'")).await.unwrap();
    store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    let row = &db.query(DbStatement::new("SELECT rules_template, revision, digest FROM permission_profiles")).await.unwrap()[0];
    assert_eq!(row.get_i64("revision").unwrap(), Some(8));
    assert_eq!(row.get_string("digest").unwrap().as_deref(), Some("custom"));
    assert_eq!(row.get_string("rules_template").unwrap().as_deref(), Some("[]"));
    db.execute(DbStatement::new("UPDATE edge_grants SET status='revoked', rules='[]'")).await.unwrap();
    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
        assert!(matches!(store.execute(&c, action).await, Err(ServiceError::InternalError(_))));
    }
    let row = &db.query(DbStatement::new("SELECT status,rules FROM edge_grants")).await.unwrap()[0];
    assert_eq!(row.get_string("status").unwrap().as_deref(), Some("revoked"));
    assert_eq!(row.get_string("rules").unwrap().as_deref(), Some("[]"));
}

#[tokio::test]
async fn unknown_profile_status_is_reported_not_hidden_and_not_repaired() {
    // A referenced default profile with a status the parser does not know is
    // corruption: hiding the edge would report `absent` and the next Grant would
    // seed a second profile plus edge. Every operation must fail instead.
    let (db, store) = fixture().await; let c = command("A","B");
    assert_eq!(store.execute(&c, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    db.execute(DbStatement::new("UPDATE permission_profiles SET status='inactive'")).await.unwrap();
    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Revoke, DirectedEdgeAction::Grant] {
        assert!(matches!(store.execute(&c, action).await, Err(ServiceError::InternalError(_))), "{action:?} must report the unknown status");
    }
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 1, "no replacement profile");
    assert_eq!(count(db.as_ref(), "edge_grants").await, 1, "no replacement edge");
    let row = &db.query(DbStatement::new("SELECT status FROM permission_profiles")).await.unwrap()[0];
    assert_eq!(row.get_string("status").unwrap().as_deref(), Some("inactive"));
}

#[tokio::test]
async fn deleted_default_profile_history_is_skipped_and_replaced() {
    // `deleted` is the one legitimate historical status: it stays invisible and
    // the next Grant seeds a fresh active default.
    let (db, store) = fixture().await; let c = command("A","B");
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    db.execute(DbStatement::new("UPDATE permission_profiles SET status='deleted'")).await.unwrap();
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Absent);
    assert_eq!(store.execute(&c, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 2);
}

#[tokio::test]
async fn case_variant_deleted_status_stays_visible_and_is_reported() {
    // Only the exact lowercase tombstone is history. MySQL's default collation
    // makes 'DELETED' = 'deleted', so a plain `<>` would hide this unknown value
    // and report `absent` (the pre-fix behaviour). It must reach the parser and
    // fail instead; SQLite proves the row is not filtered.
    for variant in ["DELETED", "Deleted"] {
        let (db, store) = fixture().await; let c = command("A","B");
        store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
        db.execute(DbStatement::new(format!("UPDATE permission_profiles SET status='{variant}'"))).await.unwrap();
        for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Revoke, DirectedEdgeAction::Grant] {
            assert!(matches!(store.execute(&c, action).await, Err(ServiceError::InternalError(_))),
                "{variant} must stay visible to the parser, not be filtered by {action:?}");
        }
        assert_eq!(count(db.as_ref(), "permission_profiles").await, 1, "{variant}: no replacement profile");
        assert_eq!(count(db.as_ref(), "edge_grants").await, 1, "{variant}: no replacement edge");
        let row = &db.query(DbStatement::new("SELECT status FROM permission_profiles")).await.unwrap()[0];
        assert_eq!(row.get_string("status").unwrap().as_deref(), Some(variant));
    }
}

#[tokio::test]
async fn retired_endpoint_allows_revoke_and_read_but_never_grant() {
    let (db, store) = fixture().await; let c = command("A","B");
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid='B' AND env='test'")).await.unwrap();
    db.execute(DbStatement::new("INSERT INTO bcs_provider_bot_bindings VALUES ('B','test','P','b',1)")).await.unwrap();
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Approved);
    assert!(matches!(store.execute(&c, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    assert_eq!(store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Revoked));
    assert!(matches!(store.execute(&c, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Revoked);
}

#[tokio::test]
async fn provider_environment_and_disabled_binding_are_enforced() {
    let (db, store) = fixture().await;
    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
        assert!(matches!(store.execute(&command("A","C"), action).await, Err(ServiceError::Forbidden(_))));
    }
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
    store.execute(&command("A","B"), DirectedEdgeAction::Grant).await.unwrap();
    let other = DbDirectedEdgeStore::new(db.clone(), DbSqlFlavor::Sqlite, "other".into());
    assert_eq!(state(&other, &command("A","B")).await, DirectedEdgeState::Absent);
    db.execute(DbStatement::new("INSERT INTO bcs_provider_bot_bindings VALUES ('B','test','P','b',1)")).await.unwrap();
    assert!(matches!(store.execute(&command("A","B"), DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    db.execute(DbStatement::new("UPDATE bcs_provider_bot_bindings SET disabled=0")).await.unwrap();
    store.execute(&command("A","B"), DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(state(&store, &command("A","B")).await, DirectedEdgeState::Revoked);
}

#[tokio::test]
async fn query_and_revoke_do_not_seed_profiles_and_database_failure_is_not_absence() {
    let (db, store) = fixture().await; let c = command("A","B");
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Absent);
    store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
    db.execute(DbStatement::new("DROP TABLE edge_grants")).await.unwrap();
    assert!(matches!(store.execute(&c, DirectedEdgeAction::Get).await, Err(ServiceError::InternalError(_))));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
}

struct InterleavingDb {
    inner: Arc<LocalSqliteDbPlugin>,
    reads: std::sync::atomic::AtomicUsize,
    rendezvous: tokio::sync::Barrier,
    retire_after_read: bool,
}
#[async_trait::async_trait]
impl DbPlugin for InterleavingDb {
    async fn query(&self, s: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> { self.inner.query(s).await }
    async fn execute(&self, s: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> { self.inner.execute(s).await }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.inner.health_check().await }
    async fn transaction(&self, steps: Vec<bcs_db_api::DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        let snapshot = steps.len() == 3;
        let result = self.inner.transaction(steps).await?;
        if snapshot {
            let read = self.reads.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            if self.retire_after_read && read == 0 {
                self.inner.execute(DbStatement::new("UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid='B' AND env='test'")).await?;
            } else if !self.retire_after_read && read < 2 {
                self.rendezvous.wait().await;
            }
        }
        Ok(result)
    }
}

#[tokio::test]
async fn concurrent_first_grants_share_one_default_and_one_edge() {
    let (db, _) = fixture().await;
    let concurrent = Arc::new(InterleavingDb { inner: db.clone(), reads: 0.into(), rendezvous: tokio::sync::Barrier::new(2), retire_after_read: false });
    let store = DbDirectedEdgeStore::new(concurrent, DbSqlFlavor::Sqlite, "test".into());
    let c = command("A","B");
    let (one, two) = tokio::join!(store.execute(&c, DirectedEdgeAction::Grant), store.execute(&c, DirectedEdgeAction::Grant));
    let outcomes = [one.unwrap().outcome.unwrap(), two.unwrap().outcome.unwrap()];
    assert!(outcomes.contains(&DirectedEdgeOutcome::Created));
    assert!(outcomes.contains(&DirectedEdgeOutcome::Unchanged));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
    assert_eq!(count(db.as_ref(), "edge_grants").await, 1);
    store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Revoked);
}

#[tokio::test]
async fn retirement_between_preflight_and_transaction_cannot_create_profile_or_edge() {
    let (db, _) = fixture().await;
    let racing = Arc::new(InterleavingDb { inner: db.clone(), reads: 0.into(), rendezvous: tokio::sync::Barrier::new(2), retire_after_read: true });
    let store = DbDirectedEdgeStore::new(racing, DbSqlFlavor::Sqlite, "test".into());
    let c = command("A","B");
    assert!(matches!(store.execute(&c, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
    assert_eq!(count(db.as_ref(), "edge_grants").await, 0);
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Absent);
}

#[tokio::test]
async fn concurrent_different_sources_share_target_default_without_reverse_edges() {
    let (db, _) = fixture().await;
    db.execute(DbStatement::new("INSERT INTO bcs_bots (bot_uuid,env,provider_id,provider_bot_ref) VALUES ('D','test','P','d')")).await.unwrap();
    let concurrent = Arc::new(InterleavingDb { inner: db.clone(), reads: 0.into(), rendezvous: tokio::sync::Barrier::new(2), retire_after_read: false });
    let store = DbDirectedEdgeStore::new(concurrent, DbSqlFlavor::Sqlite, "test".into());
    let ab = command("A", "B"); let db_edge = command("D", "B");
    let (one, two) = tokio::join!(store.execute(&ab, DirectedEdgeAction::Grant), store.execute(&db_edge, DirectedEdgeAction::Grant));
    assert_eq!(one.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(two.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
    assert_eq!(count(db.as_ref(), "edge_grants").await, 2);
    for c in [&ab, &db_edge] {
        assert_eq!(state(&store, &command(&c.to_bot_id, &c.from_bot_id)).await, DirectedEdgeState::Absent);
        store.execute(c, DirectedEdgeAction::Revoke).await.unwrap();
        assert_eq!(state(&store, c).await, DirectedEdgeState::Revoked);
    }
}

#[tokio::test]
async fn grant_and_revoke_from_same_snapshot_have_a_valid_serial_order() {
    for initial in [DirectedEdgeState::Approved, DirectedEdgeState::Revoked] {
        let (db, seed) = fixture().await; let c = command("A", "B");
        seed.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
        if initial == DirectedEdgeState::Revoked { seed.execute(&c, DirectedEdgeAction::Revoke).await.unwrap(); }
        let concurrent = Arc::new(InterleavingDb { inner: db.clone(), reads: 0.into(), rendezvous: tokio::sync::Barrier::new(2), retire_after_read: false });
        let store = DbDirectedEdgeStore::new(concurrent, DbSqlFlavor::Sqlite, "test".into());
        let (grant, revoke) = tokio::join!(store.execute(&c, DirectedEdgeAction::Grant), store.execute(&c, DirectedEdgeAction::Revoke));
        let grant = grant.unwrap(); let revoke = revoke.unwrap();
        let final_state = state(&store, &c).await;
        match final_state {
            DirectedEdgeState::Approved => {
                assert_eq!(grant.outcome, Some(DirectedEdgeOutcome::Reactivated));
                assert_eq!(revoke.outcome, Some(if initial == DirectedEdgeState::Approved { DirectedEdgeOutcome::Revoked } else { DirectedEdgeOutcome::Unchanged }));
            }
            DirectedEdgeState::Revoked => {
                assert_eq!(revoke.outcome, Some(DirectedEdgeOutcome::Revoked));
                assert_eq!(grant.outcome, Some(if initial == DirectedEdgeState::Approved { DirectedEdgeOutcome::Unchanged } else { DirectedEdgeOutcome::Reactivated }));
            }
            DirectedEdgeState::Absent => panic!("existing edge disappeared"),
        }
        assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
        assert_eq!(count(db.as_ref(), "edge_grants").await, 1);
        seed.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
        assert_eq!(state(&seed, &c).await, DirectedEdgeState::Revoked);
    }
}

#[tokio::test]
async fn malformed_references_and_policies_fail_without_repair() {
    for corruption in [
        "UPDATE edge_grants SET grant_ref_id=0",
        "UPDATE permission_profiles SET bot_id='C'",
        "UPDATE permission_profiles SET env='foreign'",
        "UPDATE edge_grants SET originator_policy_type='same_as_from'",
        "UPDATE edge_grants SET originator_policy_data='{}'",
        "UPDATE edge_grants SET status='pending'",
    ] {
        let (db, store) = fixture().await; let c = command("A", "B");
        store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
        db.execute(DbStatement::new(corruption)).await.unwrap();
        let sql = "SELECT grant_ref_id,status,originator_policy_type,originator_policy_data FROM edge_grants";
        let before = format!("{:?}", db.query(DbStatement::new(sql)).await.unwrap());
        for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
            assert!(matches!(store.execute(&c, action).await, Err(ServiceError::InternalError(_))), "{corruption}");
        }
        assert_eq!(format!("{:?}", db.query(DbStatement::new(sql)).await.unwrap()), before);
        assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
        assert_eq!(count(db.as_ref(), "edge_grants").await, 1);
        // Deliberately corrupt data lives only in this disposable in-memory DB.
    }
}

#[tokio::test]
async fn retired_source_is_readable_and_revocable_but_never_grantable() {
    let (db, store) = fixture().await; let c = command("A", "B");
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid='A' AND env='test'")).await.unwrap();
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Approved);
    assert!(matches!(store.execute(&c, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Revoked);
    assert!(matches!(store.execute(&c, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
}

#[tokio::test]
async fn failed_insert_with_existing_default_preserves_its_complete_record() {
    let (db, store) = fixture().await; let c = command("A", "B");
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    db.execute(DbStatement::new("DELETE FROM edge_grants")).await.unwrap();
    db.execute(DbStatement::new("UPDATE permission_profiles SET rules_template='[]',revision=8,digest='custom',description='retained'")).await.unwrap();
    let before = format!("{:?}", db.query(DbStatement::new("SELECT * FROM permission_profiles")).await.unwrap());
    db.execute(DbStatement::new("CREATE TRIGGER fail_edge BEFORE INSERT ON edge_grants BEGIN SELECT RAISE(ABORT, 'injected'); END")).await.unwrap();
    assert!(store.execute(&c, DirectedEdgeAction::Grant).await.is_err());
    assert_eq!(count(db.as_ref(), "edge_grants").await, 0);
    assert_eq!(format!("{:?}", db.query(DbStatement::new("SELECT * FROM permission_profiles")).await.unwrap()), before);
    db.execute(DbStatement::new("DROP TRIGGER fail_edge")).await.unwrap();
    store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
    store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(state(&store, &c).await, DirectedEdgeState::Revoked);
}

#[path = "support/directed_management_cases.rs"]
mod management;

#[tokio::test]
async fn current_default_history_scope_and_identity_contract() {
    let (db, _) = fixture().await;
    management::verify(db, DbSqlFlavor::Sqlite).await;
}

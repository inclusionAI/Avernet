//! Shared real MySQL cases for the isolated store test and full-chain CI gate.
//! Uses the full production migration chain, never a test-only replacement schema.
#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::{Arc, atomic::{AtomicUsize, Ordering}};
use async_trait::async_trait;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement, DbValue, DbResult, DbRow, DbExecuteResult,
    DbTransactionStep, DbTransactionStepResult, DbHealth};
use bcs_edge_permission_store::{DbDirectedEdgeStore, DbEdgeGrantStore};
use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind, OriginatorPolicyType};
use bcs_service_api::{ServiceError, port::repo::{EdgeGrantRepoPort, directed_edge::DirectedEdgeRepoPort}, types::directed_edge::*};

#[path = "directed_management_cases.rs"]
mod management;

fn command(from: &str, to: &str) -> DirectedEdgeCommand {
    DirectedEdgeCommand { from_bot_id: from.into(), to_bot_id: to.into(), provider_id: "P".into() }
}
async fn exec(db: &dyn DbPlugin, sql: &str, params: Vec<DbValue>) {
    db.execute(DbStatement::with_params(sql, params)).await.unwrap();
}
async fn count(db: &dyn DbPlugin, table: &str) -> i64 {
    db.query(DbStatement::new(format!("SELECT COUNT(*) AS n FROM {table} WHERE env='directed-life'"))).await.unwrap()[0].get_i64("n").unwrap().unwrap()
}
struct SharedSnapshot {
    inner: Arc<dyn DbPlugin>,
    reads: AtomicUsize,
    barrier: tokio::sync::Barrier,
}
#[async_trait]
impl DbPlugin for SharedSnapshot {
    async fn query(&self, s: DbStatement) -> DbResult<Vec<DbRow>> { self.inner.query(s).await }
    async fn execute(&self, s: DbStatement) -> DbResult<DbExecuteResult> { self.inner.execute(s).await }
    async fn health_check(&self) -> DbResult<DbHealth> { self.inner.health_check().await }
    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
        let snapshot = steps.len() == 3;
        let result = self.inner.transaction(steps).await?;
        if snapshot && self.reads.fetch_add(1, Ordering::SeqCst) < 2 { self.barrier.wait().await; }
        Ok(result)
    }
}

/// The caller owns a fully migrated disposable schema and its cleanup.
pub async fn verify(db: Arc<dyn DbPlugin>) {
    // Other contracts may already have rows in this schema. IDs, counts and
    // failure injection are scoped to this fixture, not the whole database.
    for (id, provider) in [("directed-lifecycle-A", "P"), ("directed-lifecycle-B", "P"), ("directed-lifecycle-C", "foreign"), ("directed-lifecycle-D", "P"), ("directed-lifecycle-E", "P")] {
        exec(db.as_ref(), "INSERT INTO bcs_bots (bot_uuid,env,name,provider_id,provider_bot_ref) VALUES (?,'directed-life',?,?,?)",
            vec![id.into(), id.into(), provider.into(), id.into()]).await;
    }
    let store = DbDirectedEdgeStore::new(db.clone(), DbSqlFlavor::Mysql, "directed-life".into());
    let ab = command("directed-lifecycle-A", "directed-lifecycle-B"); let ba = command("directed-lifecycle-B", "directed-lifecycle-A");
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Absent);
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Absent));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);

    // Force a real edge INSERT failure without requiring SUPER/binlog trigger
    // privileges. Scope the temporary constraint so existing grants remain valid.
    exec(db.as_ref(), "ALTER TABLE edge_grants ADD CONSTRAINT directed_fail_edge CHECK (env <> 'directed-life' OR status <> 'approved')", vec![]).await;
    assert!(store.execute(&ab, DirectedEdgeAction::Grant).await.is_err());
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 0, "default must roll back with failed edge");
    assert_eq!(count(db.as_ref(), "edge_grants").await, 0);
    exec(db.as_ref(), "ALTER TABLE edge_grants DROP CHECK directed_fail_edge", vec![]).await;
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Unchanged));
    assert_eq!(store.execute(&ba, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Absent);
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
    exec(db.as_ref(), "UPDATE permission_profiles SET rules_template='[]',revision=8,digest='custom' WHERE bot_id='directed-lifecycle-B' AND env='directed-life'", vec![]).await;
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Revoked));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Unchanged));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Reactivated));
    let row = db.query(DbStatement::new("SELECT revision,rules_template,digest FROM permission_profiles WHERE bot_id='directed-lifecycle-B' AND env='directed-life'")).await.unwrap().remove(0);
    assert_eq!(row.get_i64("revision").unwrap(), Some(8));
    assert_eq!(row.get_string("rules_template").unwrap().as_deref(), Some("[]"));
    assert_eq!(row.get_string("digest").unwrap().as_deref(), Some("custom"));

    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
        assert!(matches!(store.execute(&command("directed-lifecycle-A","directed-lifecycle-C"), action).await, Err(ServiceError::Forbidden(_))));
    }
    exec(db.as_ref(), "UPDATE edge_grants SET rules='[]',status='revoked' WHERE from_id='directed-lifecycle-A' AND to_id='directed-lifecycle-B' AND env='directed-life'", vec![]).await;
    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
        assert!(matches!(store.execute(&ab, action).await, Err(ServiceError::InternalError(_))));
    }
    exec(db.as_ref(), "UPDATE edge_grants SET rules=NULL WHERE from_id='directed-lifecycle-A' AND to_id='directed-lifecycle-B' AND env='directed-life'", vec![]).await;
    store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap();
    store.execute(&ba, DirectedEdgeAction::Grant).await.unwrap();
    exec(db.as_ref(), "UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid='directed-lifecycle-B' AND env='directed-life'", vec![]).await;
    assert!(matches!(store.execute(&ab, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Revoked));
    assert_eq!(store.execute(&ba, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Approved);
    store.execute(&ba, DirectedEdgeAction::Revoke).await.unwrap();

    let shared = Arc::new(SharedSnapshot { inner: db.clone(), reads: AtomicUsize::new(0), barrier: tokio::sync::Barrier::new(2) });
    let concurrent = DbDirectedEdgeStore::new(shared, DbSqlFlavor::Mysql, "directed-life".into());
    let de = command("directed-lifecycle-D", "directed-lifecycle-E");
    let (one, two) = tokio::join!(concurrent.execute(&de, DirectedEdgeAction::Grant), concurrent.execute(&de, DirectedEdgeAction::Grant));
    let outcomes = [one.unwrap().outcome.unwrap(), two.unwrap().outcome.unwrap()];
    assert!(outcomes.contains(&DirectedEdgeOutcome::Created));
    assert!(outcomes.contains(&DirectedEdgeOutcome::Unchanged));
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 3);
    assert_eq!(count(db.as_ref(), "edge_grants").await, 3);
    store.execute(&de, DirectedEdgeAction::Revoke).await.unwrap();
    for initial in [DirectedEdgeState::Approved, DirectedEdgeState::Revoked] {
        store.execute(&de, DirectedEdgeAction::Grant).await.unwrap();
        if initial == DirectedEdgeState::Revoked { store.execute(&de, DirectedEdgeAction::Revoke).await.unwrap(); }
        let shared = Arc::new(SharedSnapshot { inner: db.clone(), reads: AtomicUsize::new(0), barrier: tokio::sync::Barrier::new(2) });
        let racing = DbDirectedEdgeStore::new(shared, DbSqlFlavor::Mysql, "directed-life".into());
        let (grant, revoke) = tokio::join!(racing.execute(&de, DirectedEdgeAction::Grant), racing.execute(&de, DirectedEdgeAction::Revoke));
        let grant = grant.unwrap(); let revoke = revoke.unwrap();
        match store.execute(&de, DirectedEdgeAction::Get).await.unwrap().state {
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
        store.execute(&de, DirectedEdgeAction::Revoke).await.unwrap();
    }
    for c in [&ab, &ba, &de] {
        assert_eq!(store.execute(c, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Revoked);
    }

    // The shared runtime writer has no HTTP admission, so it must keep the
    // Bot-lock-before-edge-lock order while handling unregistered IDs and two
    // exact duplicate writers.
    let shared_store = Arc::new(DbEdgeGrantStore::new(db.clone(), DbSqlFlavor::Mysql));
    let shared_edge = EdgeGrant {
        edge_id: 0,
        env: "directed-life".into(),
        from_id: "directed-mysql-shared-A".into(),
        to_id: "directed-mysql-shared-B".into(),
        grant_kind: GrantKind::Rules,
        grant_ref_id: 917,
        rules: None,
        status: EdgeStatus::Approved,
        originator_policy_type: OriginatorPolicyType::Any,
        originator_policy_data: None,
    };
    let (first, second) = {
        let one = shared_store.clone();
        let two = shared_store.clone();
        let edge_one = shared_edge.clone();
        let edge_two = shared_edge.clone();
        tokio::join!(
            one.insert_grant(edge_one) ,
            two.insert_grant(edge_two)
        )
    };
    let first = first.unwrap(); let second = second.unwrap();
    assert_eq!(first, second, "duplicate runtime writers must resolve to one stored edge");
    shared_store.revoke_grant(first, "directed-life").await.unwrap();
    let row = db.query(DbStatement::new(
        format!("SELECT status FROM edge_grants WHERE id = {first}"),
    )).await.unwrap().remove(0);
    assert_eq!(row.get_string("status").unwrap().as_deref(), Some("revoked"));
    assert_eq!(shared_store.insert_grant(shared_edge).await.unwrap(), first);
    let row = db.query(DbStatement::new(
        format!("SELECT status FROM edge_grants WHERE id = {first}"),
    )).await.unwrap().remove(0);
    assert_eq!(row.get_string("status").unwrap().as_deref(), Some("approved"));

    management::verify(db, DbSqlFlavor::Mysql).await;
    println!("directed-mysql-gate=lifecycle completed");
}

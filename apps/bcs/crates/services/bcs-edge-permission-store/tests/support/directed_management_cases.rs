//! Relationship-only contracts shared by SQLite and the full-chain MySQL gate.
use std::sync::Arc;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement, DbValue};
use bcs_edge_permission_store::{DbDirectedEdgeStore, DbEdgeGrantStore};
use bcs_service_api::port::repo::EdgeGrantRepoPort;
use bcs_service_api::{ServiceError, port::repo::directed_edge::DirectedEdgeRepoPort, types::directed_edge::*};

const ENV: &str = "directed-history";
const A: &str = "directed-history-A";
const B: &str = "directed-history-B";
const C: &str = "directed-history-C";
fn command(from: &str, to: &str) -> DirectedEdgeCommand {
    DirectedEdgeCommand { from_bot_id: from.into(), to_bot_id: to.into(), provider_id: "P".into() }
}
async fn exec(db: &dyn DbPlugin, sql: &str, params: Vec<DbValue>) {
    db.execute(DbStatement::with_params(sql, params)).await.unwrap();
}
async fn records(db: &dyn DbPlugin, table: &str) -> String {
    format!("{:?}", db.query(DbStatement::with_params(
        format!("SELECT * FROM {table} WHERE env=? ORDER BY id"), vec![ENV.into()])).await.unwrap())
}
async fn forbidden(store: &DbDirectedEdgeStore, c: &DirectedEdgeCommand) {
    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
        match store.execute(c, action).await {
            Err(ServiceError::Forbidden(message)) => assert_eq!(message, "Endpoints are unavailable to this Provider"),
            other => panic!("expected generic Forbidden, got {other:?}"),
        }
    }
}

/// Caller supplies a disposable schema; fixture IDs/env are isolated from other contracts.
pub async fn verify(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) {
    for (id, provider) in [(A, "P"), (B, "P"), (C, "foreign")] {
        exec(db.as_ref(), "INSERT INTO bcs_bots (bot_uuid,env,name,provider_id,provider_bot_ref) VALUES (?,?,?,?,?)",
            vec![id.into(), ENV.into(), id.into(), provider.into(), id.into()]).await;
    }
    let store = DbDirectedEdgeStore::new(db.clone(), flavor, ENV.into());
    let ab = command(A, B);
    // Absence, foreign ownership, case-near-matches and missing Bot metadata all
    // expose the same error, including when a valid binding could supply identity.
    forbidden(&store, &command(A, "missing")).await;
    forbidden(&store, &command(A, C)).await;
    forbidden(&store, &command(A, &B.to_lowercase())).await;
    forbidden(&store, &command(&A.to_lowercase(), B)).await;
    let other_env = DbDirectedEdgeStore::new(db.clone(), flavor, ENV.to_uppercase());
    forbidden(&other_env, &ab).await;
    exec(db.as_ref(), "INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref) VALUES (?,?,?,?)",
        vec![B.into(), ENV.into(), "P".into(), B.into()]).await;
    exec(db.as_ref(), "UPDATE bcs_bots SET provider_id=NULL WHERE bot_uuid=? AND env=?", vec![B.into(), ENV.into()]).await;
    forbidden(&store, &ab).await;
    exec(db.as_ref(), "UPDATE bcs_bots SET provider_id='P' WHERE bot_uuid=? AND env=?", vec![B.into(), ENV.into()]).await;
    // Scope errors take precedence over the other endpoint's lifecycle details.
    exec(db.as_ref(), "UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid=? AND env=?", vec![A.into(), ENV.into()]).await;
    forbidden(&store, &command(A, C)).await;
    exec(db.as_ref(), "UPDATE bcs_bots SET is_deleted=0 WHERE bot_uuid=? AND env=?", vec![A.into(), ENV.into()]).await;
    assert_eq!(records(db.as_ref(), "permission_profiles").await, "[]");
    assert_eq!(records(db.as_ref(), "edge_grants").await, "[]");

    store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap();
    let old_profile = db.query(DbStatement::with_params(
        "SELECT id FROM permission_profiles WHERE bot_id=? AND env=? AND name='default' AND is_default=1 AND status='active'", vec![B.into(), ENV.into()])).await.unwrap()[0].get_i64("id").unwrap().unwrap();
    exec(db.as_ref(), "UPDATE permission_profiles SET status='deleted' WHERE id=?", vec![old_profile.into()]).await;
    let old_profile_record = records(db.as_ref(), "permission_profiles").await;
    // Both approved and revoked history are ignored and never resurrected.
    for status in ["approved", "revoked"] {
        exec(db.as_ref(), "UPDATE edge_grants SET status=? WHERE env=?", vec![status.into(), ENV.into()]).await;
        let history = records(db.as_ref(), "edge_grants").await;
        assert_eq!(store.execute(&ab, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Absent);
        assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Absent));
        assert_eq!(records(db.as_ref(), "edge_grants").await, history);
        assert_eq!(records(db.as_ref(), "permission_profiles").await, old_profile_record);
    }
    // Deleted profile history does not bypass lifecycle/authentication checks.
    exec(db.as_ref(), "UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid=? AND env=?", vec![B.into(), ENV.into()]).await;
    assert!(matches!(store.execute(&ab, DirectedEdgeAction::Grant).await, Err(ServiceError::Forbidden(_))));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().state, DirectedEdgeState::Absent);
    exec(db.as_ref(), "UPDATE bcs_bots SET is_deleted=0 WHERE bot_uuid=? AND env=?", vec![B.into(), ENV.into()]).await;
    let mut foreign = ab.clone(); foreign.provider_id = "foreign".into();
    forbidden(&store, &foreign).await;
    assert_eq!(records(db.as_ref(), "permission_profiles").await, old_profile_record);

    let history_sql = "SELECT * FROM edge_grants WHERE env=? AND grant_ref_id=? ORDER BY id";
    let history = format!("{:?}", db.query(DbStatement::with_params(history_sql, vec![ENV.into(), old_profile.into()])).await.unwrap());
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Approved);
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Unchanged));
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap().outcome, Some(DirectedEdgeOutcome::Revoked));
    assert_eq!(format!("{:?}", db.query(DbStatement::with_params(history_sql, vec![ENV.into(), old_profile.into()])).await.unwrap()), history);
    let profiles = db.query(DbStatement::with_params("SELECT * FROM permission_profiles WHERE id=?", vec![old_profile.into()])).await.unwrap();
    assert_eq!(format!("{profiles:?}"), old_profile_record);

    // Approved deleted history also survives current-default grant/revoke.
    exec(db.as_ref(), "UPDATE edge_grants SET status='approved' WHERE env=? AND grant_ref_id=?", vec![ENV.into(), old_profile.into()]).await;
    let approved_history = format!("{:?}", db.query(DbStatement::with_params(history_sql, vec![ENV.into(), old_profile.into()])).await.unwrap());
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap().outcome, Some(DirectedEdgeOutcome::Reactivated));
    store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(format!("{:?}", db.query(DbStatement::with_params(history_sql, vec![ENV.into(), old_profile.into()])).await.unwrap()), approved_history);

    // A broken historical reference must not disappear behind the current-default filter,
    // including case-only owner/env mismatches and MySQL's CI environment columns.
    for (column, bad, good) in [("bot_id", C, B), ("bot_id", "directed-history-b", B),
        ("env", "foreign", ENV), ("env", "DIRECTED-HISTORY", ENV)] {
        exec(db.as_ref(), &format!("UPDATE permission_profiles SET {column}=? WHERE id=?"), vec![bad.into(), old_profile.into()]).await;
        let edges = records(db.as_ref(), "edge_grants").await;
        for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
            assert!(matches!(store.execute(&ab, action).await, Err(ServiceError::InternalError(_))), "{column}={bad}");
        }
        assert_eq!(records(db.as_ref(), "edge_grants").await, edges);
        exec(db.as_ref(), &format!("UPDATE permission_profiles SET {column}=? WHERE id=?"), vec![good.into(), old_profile.into()]).await;
    }
    exec(db.as_ref(), "UPDATE edge_grants SET grant_ref_id=0 WHERE env=? AND grant_ref_id=?", vec![ENV.into(), old_profile.into()]).await;
    for action in [DirectedEdgeAction::Get, DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
        assert!(matches!(store.execute(&ab, action).await, Err(ServiceError::InternalError(_))));
    }
    exec(db.as_ref(), "UPDATE edge_grants SET grant_ref_id=? WHERE env=? AND grant_ref_id=0", vec![old_profile.into(), ENV.into()]).await;

    // Default revoke is not an all-grant revoke: retain unrelated non-default
    // permission-profile and embedded-rules grants byte for byte.
    exec(db.as_ref(), "INSERT INTO permission_profiles (bot_id,env,name,rules_template,revision,digest,is_default,status,created_by) VALUES (?,?,'custom','[]',1,'custom',0,'active','system')", vec![B.into(), ENV.into()]).await;
    let custom = db.query(DbStatement::with_params("SELECT id FROM permission_profiles WHERE bot_id=? AND env=? AND name='custom' AND is_default=0 AND status='active'", vec![B.into(), ENV.into()])).await.unwrap()[0].get_i64("id").unwrap().unwrap();
    for (kind, reference, rules) in [("permission_profile", custom, DbValue::Null), ("rules", 0, "[]".into())] {
        exec(db.as_ref(), "INSERT INTO edge_grants (env,from_id,to_id,grant_kind,grant_ref_id,rules,status,originator_policy_type) VALUES (?,?,?,?,?,?,'approved','any')",
            vec![ENV.into(), A.into(), B.into(), kind.into(), reference.into(), rules]).await;
    }
    let other_sql = "SELECT * FROM edge_grants WHERE env=? AND (grant_kind='rules' OR grant_ref_id=?) ORDER BY id";
    let other = format!("{:?}", db.query(DbStatement::with_params(other_sql, vec![ENV.into(), custom.into()])).await.unwrap());
    store.execute(&ab, DirectedEdgeAction::Grant).await.unwrap();
    store.execute(&ab, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(store.execute(&ab, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Revoked);
    assert_eq!(format!("{:?}", db.query(DbStatement::with_params(other_sql, vec![ENV.into(), custom.into()])).await.unwrap()), other);
    // Pin the intentional distinction: default relationship false is not a
    // promise of runtime denial under the unchanged all-grant authorization port.
    assert!(DbEdgeGrantStore::new(db, flavor).is_authorized(A, B, ENV).await);
}

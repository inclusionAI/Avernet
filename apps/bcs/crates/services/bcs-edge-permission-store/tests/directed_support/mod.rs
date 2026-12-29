#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::Arc;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission_store::DbDirectedEdgeStore;
use bcs_service_api::{port::repo::directed_edge::DirectedEdgeRepoPort, types::directed_edge::*};

/// Shared schema for the directed store tests, installed on any plugin.
async fn install_schema(db: &LocalSqliteDbPlugin) {
    for sql in [
        "CREATE TABLE bcs_bots (bot_uuid TEXT NOT NULL, env TEXT NOT NULL, name TEXT, provider_id TEXT, provider_bot_ref TEXT, actor_kind TEXT NOT NULL DEFAULT 'bot', is_deleted INTEGER NOT NULL DEFAULT 0, UNIQUE(bot_uuid,env))",
        "CREATE TABLE bcs_provider_bot_bindings (bot_uuid TEXT NOT NULL, env TEXT NOT NULL, provider_id TEXT NOT NULL, provider_bot_ref TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0, UNIQUE(bot_uuid,env))",
        "CREATE TABLE permission_profiles (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT NOT NULL, env TEXT NOT NULL, name TEXT NOT NULL, description TEXT, rules_template TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL, is_default INTEGER NOT NULL, status TEXT NOT NULL, created_by TEXT NOT NULL, updated_by TEXT, UNIQUE(bot_id,env,name,status))",
        "CREATE TABLE edge_grants (id INTEGER PRIMARY KEY AUTOINCREMENT, env TEXT NOT NULL, from_id TEXT NOT NULL, to_id TEXT NOT NULL, grant_kind TEXT NOT NULL, grant_ref_id INTEGER NOT NULL, rules TEXT, status TEXT NOT NULL, originator_policy_type TEXT NOT NULL, originator_policy_data TEXT, gmt_create TEXT DEFAULT CURRENT_TIMESTAMP, gmt_modified TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(from_id,to_id,env,grant_kind,grant_ref_id))",
        "INSERT INTO bcs_bots (bot_uuid,env,provider_id,provider_bot_ref) VALUES ('A','test','P','a'),('B','test','P','b'),('C','test','other','c'),('A','other','P','a'),('B','other','P','b')",
    ] { db.execute(DbStatement::new(sql)).await.unwrap(); }
}

// Each integration-test target compiles this module independently; targets
// that only take the file-backed fixture do not call this one.
#[allow(dead_code)]
pub async fn fixture() -> (Arc<LocalSqliteDbPlugin>, DbDirectedEdgeStore) {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    install_schema(&db).await;
    (db.clone(), DbDirectedEdgeStore::new(db, DbSqlFlavor::Sqlite, "test".into()))
}

/// File-backed fixture: an external connection can take the database's single
/// write lock against it, which the in-memory (single-connection) fixture
/// cannot reproduce.
pub async fn fixture_at_file(path: &std::path::Path) -> (Arc<LocalSqliteDbPlugin>, DbDirectedEdgeStore) {
    let db = Arc::new(LocalSqliteDbPlugin::new_file(path).unwrap());
    install_schema(&db).await;
    (db.clone(), DbDirectedEdgeStore::new(db, DbSqlFlavor::Sqlite, "test".into()))
}
pub fn command(from: &str, to: &str) -> DirectedEdgeCommand {
    DirectedEdgeCommand { from_bot_id: from.into(), to_bot_id: to.into(), provider_id: "P".into() }
}
pub async fn count(db: &dyn DbPlugin, table: &str) -> i64 {
    db.query(DbStatement::new(format!("SELECT COUNT(*) AS n FROM {table}"))).await.unwrap()[0].get_i64("n").unwrap().unwrap()
}
pub async fn state(store: &DbDirectedEdgeStore, c: &DirectedEdgeCommand) -> DirectedEdgeState {
    store.execute(c, DirectedEdgeAction::Get).await.unwrap().state
}

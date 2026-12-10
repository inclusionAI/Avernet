//! Rule 25 driver: runs the `EdgeGrantRepoPort` conformance suite against the
//! SQLite-backed [`DbEdgeGrantStore`].
//!
//! Mirrors the inline unit tests in `src/lib.rs::tests` for the SQLite setup
//! (`LocalSqliteDbPlugin` + `edge_grants` / `permission_profiles` table DDL)
//! but delegates the assertions to the reusable contract function in
//! `bcs_test_support::contract::repo::edge_grant`.

use std::sync::Arc;

use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};
use bcs_test_support::contract::repo::run_edge_grant_repo_contract;

#[tokio::test]
async fn edge_grant_repo_contract_sqlite() {
    let db = sqlite_with_schema().await;

    let profiles = DbPermissionProfileStore::sqlite(db.clone());
    let grants = DbEdgeGrantStore::sqlite(db);
    run_edge_grant_repo_contract(&grants, &profiles, "test", "bot_target:001", "human_1").await;
}

/// Fresh LocalSqliteDbPlugin with `edge_grants` + `permission_profiles`
/// tables (mirrors `migrations/mysql/014_edge_permission.sql` for SQLite;
/// matches the inline `sqlite_store()` helper in `src/lib.rs::tests`).
async fn sqlite_with_schema() -> Arc<dyn DbPlugin> {
    let db = Arc::new(LocalSqliteDbPlugin::new().expect("local sqlite"));
    db.execute(DbStatement::new(
        "CREATE TABLE edge_grants (\
            id INTEGER PRIMARY KEY AUTOINCREMENT, \
            env VARCHAR(32) NOT NULL, \
            from_id VARCHAR(128) NOT NULL, \
            to_id VARCHAR(128) NOT NULL, \
            grant_kind VARCHAR(32) NOT NULL, \
            grant_ref_id INTEGER NOT NULL, \
            rules TEXT, \
            status VARCHAR(16) NOT NULL DEFAULT 'approved', \
            originator_policy_type VARCHAR(32) NOT NULL DEFAULT 'any', \
            originator_policy_data TEXT, \
            gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            UNIQUE (from_id, to_id, env, grant_kind, grant_ref_id))",
    ))
    .await
    .expect("create edge_grants");
    db.execute(DbStatement::new(
        "CREATE TABLE permission_profiles (\
            id INTEGER PRIMARY KEY AUTOINCREMENT, \
            bot_id VARCHAR(128) NOT NULL, \
            env VARCHAR(32) NOT NULL, \
            name VARCHAR(128) NOT NULL DEFAULT 'default', \
            description VARCHAR(512), \
            rules_template TEXT NOT NULL, \
            revision INTEGER NOT NULL DEFAULT 1, \
            digest VARCHAR(128) NOT NULL, \
            is_default INTEGER NOT NULL DEFAULT 0, \
            status VARCHAR(16) NOT NULL DEFAULT 'active', \
            created_by VARCHAR(128) NOT NULL, \
            updated_by VARCHAR(128), \
            gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            UNIQUE (bot_id, env, is_default, status))",
    ))
    .await
    .expect("create permission_profiles");
    db
}

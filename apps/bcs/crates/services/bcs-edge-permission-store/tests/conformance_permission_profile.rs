//! Rule 25 driver: runs the `PermissionProfileRepoPort` conformance suite
//! against the SQLite-backed [`DbPermissionProfileStore`].
//!
//! Mirrors the inline unit tests in `src/lib.rs::tests` for the SQLite setup
//! (`LocalSqliteDbPlugin` + the full 14-column `permission_profiles` DDL) but
//! delegates the assertions to the reusable contract function in
//! `bcs_test_support::contract::repo::permission_profile`.

use std::sync::Arc;

use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission_store::{
    DbEdgeGrantStore, DbPermissionProfileStore, EdgeGrantRepoPort, PermissionProfileRepoPort,
};
use bcs_test_support::contract::repo::permission_profile_repo_port_contract_tests;

#[tokio::test]
async fn permission_profile_repo_contract_sqlite() {
    let db = sqlite_with_schema().await;
    let store = DbPermissionProfileStore::sqlite(db);
    permission_profile_repo_port_contract_tests(&store, "test").await;
}

#[tokio::test]
async fn differently_named_profile_with_default_flag_cannot_become_the_default() {
    let db = sqlite_with_schema().await;
    let profiles = DbPermissionProfileStore::sqlite(db.clone());
    let grants = DbEdgeGrantStore::sqlite(db.clone());
    db.execute(DbStatement::new(
        "INSERT INTO permission_profiles(bot_id,env,name,rules_template,digest,is_default,created_by) \
         VALUES('b','test','reader','{}','d',1,'test')",
    )).await.expect("name and flag are independent");
    assert!(profiles.get_active_default("b", "test").await.is_none());
    assert!(grants.get_default_profile_id("b", "test").await.is_none());
    let id = profiles.ensure_default_profile("b", "test").await.expect("seed default");
    assert_eq!(profiles.ensure_default_profile("b", "test").await.expect("reuse default"), id);
    assert_eq!(grants.get_default_profile_id("b", "test").await, Some(id));
}

/// Fresh SQLite permission_profiles table with the current name-based key.
async fn sqlite_with_schema() -> Arc<dyn DbPlugin> {
    let db = Arc::new(LocalSqliteDbPlugin::new().expect("local sqlite"));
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
            UNIQUE (bot_id, env, name, status))",
    ))
    .await
    .expect("create permission_profiles");
    db
}

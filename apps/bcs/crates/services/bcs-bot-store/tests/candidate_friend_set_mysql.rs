//! Candidate contract on a real migrated MySQL schema containing unrelated Bots.
#[path = "../../../test-support/authority_mysql_chain.rs"]
mod mysql_chain;
#[path = "support/candidate_friend_set_contract.rs"]
mod candidates;

use bcs_bot_store::PersistentBotRepo;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement, DbValue, db_get_column};
use bcs_service_api::{BotCapabilities, BotRepoPort};

#[tokio::test]
#[ignore = "requires BCS_TEST_MYSQL_URL pointing at an empty disposable database"]
async fn candidate_friend_set_with_unrelated_rows_on_full_mysql_chain() {
    let database = mysql_chain::MysqlConformanceDb::open_empty().await;
    database.apply_full_migration_chain().await;
    let repo = PersistentBotRepo::with_sql_flavor(database.plugin.clone(), DbSqlFlavor::Mysql);
    repo.create_registration_if_absent(
        "other-contract-public".into(),
        BotCapabilities {
            name: Some("Other contract public Bot".into()),
            visibility: "public".into(),
            ..Default::default()
        },
        "other-owner",
        "other-contract-public-token",
    ).await.expect("seed unrelated public Bot");
    let env = bcs_config::resolve_env_str();
    candidates::verify(&repo, &repo, &env, "mysql-candidates", candidates::SQL_KEYS).await;

    // Query plan evidence for the byte-exact identity match: the exact-ID
    // lookup (case- and trailing-space-distinct identities coexist on the
    // utf8mb4_bin, no-pad identity key) resolves through the (env, bot_uuid)
    // identity index instead of scanning bots.
    let explain = database.plugin.query(DbStatement::with_params(
        "EXPLAIN SELECT id FROM bcs_bots WHERE env = ? AND bot_uuid IN (?, ?, ?)",
        vec![
            DbValue::from(env.as_str()),
            DbValue::from("mysql-candidates-identity-eXact"),
            DbValue::from("MYSQL-CANDIDATES-IDENTITY-EXACT"),
            DbValue::from("mysql-candidates-identity-eXact "),
        ],
    )).await.expect("explain exact-id identity lookup");
    assert!(!explain.is_empty(), "the exact-id lookup must produce a plan");
    let key = db_get_column::<String>(&explain[0], "key")
        .expect("a key must be chosen for the exact-id lookup");
    assert!(!key.is_empty(), "the exact-id lookup must use the identity index, got plan row: {:?}", explain[0]);
    assert_eq!(key, "uk_bot_env", "the exact-id lookup must use the (env, bot_uuid) identity key");
    database.close().await;
}

//! `bot-policy backfill` tests against a real migration-chained SQLite file.
//!
//! 101 live entity Bots (one already carrying an explicit false policy) plus
//! controls for a same-named Bot in another environment, a Human ACTOR row and
//! a tombstoned Bot. Dry-run writes nothing, apply fills the missing rows over
//! two pages, and a repeat inserts zero.

#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::path::PathBuf;
use std::sync::Arc;

use bcs_db_api::{DbPlugin, DbStatement, DbValue};
use bcs_db_local::LocalSqliteDbPlugin;

use super::{BotPolicyCommand, run_bot_policy};
use crate::bot_authority::BotAuthorityEnvArgs;

const OLD_ENV: &str = "legacy-env";

struct Fixture {
    db_path: PathBuf,
    _dir: tempfile::TempDir,
}

fn env() -> String {
    bcs_config::resolve_env_str()
}

async fn fixture() -> Fixture {
    let dir = tempfile::tempdir().expect("temp dir");
    let path = dir.path().join("bot-policy.sqlite3");
    let db = LocalSqliteDbPlugin::new_file(&path).expect("open sqlite");
    bcs_db_migrations::run_sqlite_migrations(&db)
        .await
        .expect("migrations");

    let env = env();
    let mut statements = Vec::new();
    for index in 0..101 {
        statements.push(DbStatement::with_params(
            "INSERT INTO bcs_bots(bot_uuid,env,name,visibility) VALUES(?,?,?,?)",
            vec![
                DbValue::from(format!("bot-{index:03}")),
                DbValue::from(env.clone()),
                DbValue::from(format!("Bot {index}")),
                DbValue::from(if index % 2 == 0 { "public" } else { "protected" }),
            ],
        ));
    }
    // Explicit false on an already-initialized Bot (must not be overwritten).
    statements.push(DbStatement::with_params(
        "INSERT INTO permission_profiles \
         (bot_id,env,name,is_default,status,rules_template,revision,digest,\
          created_by,updated_by) \
         VALUES('bot-000',?,'bot_policy',0,'active',\
                '{\"allow_public_workflow_usage\":false}',1,'d','system','system')",
        vec![DbValue::from(env.clone())],
    ));
    // Controls: same name in the old environment, a Human, and a tombstone.
    statements.push(DbStatement::with_params(
        "INSERT INTO bcs_bots(bot_uuid,env,name,visibility) \
         VALUES('bot-000',?, 'Bot 0', 'public')",
        vec![DbValue::from(OLD_ENV)],
    ));
    statements.push(DbStatement::with_params(
        "INSERT INTO bcs_bots(bot_uuid,env,name,visibility,actor_kind) \
         VALUES('human-control',?, 'Human', 'public', 'human')",
        vec![DbValue::from(env.clone())],
    ));
    statements.push(DbStatement::with_params(
        "INSERT INTO bcs_bots(bot_uuid,env,name,visibility,is_deleted) \
         VALUES('deleted-control',?, 'Gone', 'public', 1)",
        vec![DbValue::from(env)],
    ));
    db.execute_batch(statements).await.expect("seed bots");
    drop(db);

    Fixture {
        db_path: path,
        _dir: dir,
    }
}

impl Fixture {
    async fn open(&self) -> Arc<LocalSqliteDbPlugin> {
        Arc::new(LocalSqliteDbPlugin::new_file(&self.db_path).expect("open sqlite"))
    }

    async fn policy_count(&self) -> u64 {
        self.policy_count_where("1 = 1").await
    }

    async fn policy_count_where(&self, predicate: &str) -> u64 {
        let db = self.open().await;
        let rows = db
            .query(DbStatement::new(format!(
                "SELECT COUNT(*) AS c FROM permission_profiles \
                 WHERE name='bot_policy' AND {predicate}"
            )))
            .await
            .expect("count policies");
        rows[0].get_i64("c").unwrap().unwrap() as u64
    }

    async fn raw_policy(&self, id: &str) -> Option<String> {
        let db = self.open().await;
        let rows = db
            .query(DbStatement::with_params(
                "SELECT rules_template FROM permission_profiles \
                 WHERE name='bot_policy' AND bot_id=? AND env=?",
                vec![DbValue::from(id), DbValue::from(env())],
            ))
            .await
            .expect("read policy");
        rows.first()
            .and_then(|row| row.get_string("rules_template").unwrap())
    }
}

async fn command(apply: bool, maintenance: bool, fixture: &Fixture) -> anyhow::Result<()> {
    let args = BotPolicyCommand::Backfill {
        apply,
        maintenance,
        sqlite_path: Some(fixture.db_path.clone()),
    };
    let env_args = BotAuthorityEnvArgs {
        config_dir: None,
        config_file: None,
        sqlite_path: Some(fixture.db_path.clone()),
    };
    run_bot_policy(&args, &env_args).await
}

#[tokio::test]
async fn bot_policy_backfill_dry_run_writes_nothing() {
    let fixture = fixture().await;
    assert_eq!(fixture.policy_count().await, 1);
    command(false, false, &fixture).await.expect("dry-run");
    assert_eq!(fixture.policy_count().await, 1);
}

#[tokio::test]
async fn bot_policy_backfill_requires_maintenance_for_writes() {
    let fixture = fixture().await;
    let error = command(true, false, &fixture)
        .await
        .expect_err("apply without maintenance must fail");
    assert!(error.to_string().contains("--maintenance"));
    assert_eq!(fixture.policy_count().await, 1);
}

#[tokio::test]
async fn bot_policy_backfill_applies_two_pages_and_is_idempotent() {
    let fixture = fixture().await;
    command(true, true, &fixture).await.expect("apply");

    // 101 live entity Bots, one already explicit false; only the 100 missing
    // rows were inserted.
    assert_eq!(fixture.policy_count().await, 101);
    assert_eq!(
        fixture.raw_policy("bot-000").await.as_deref(),
        Some("{\"allow_public_workflow_usage\":false}")
    );
    // The controls never receive a policy.
    for control in ["human-control", "deleted-control"] {
        assert!(fixture.raw_policy(control).await.is_none());
    }
    let db = fixture.open().await;
    let old = db
        .query(DbStatement::with_params(
            "SELECT id FROM permission_profiles WHERE bot_id='bot-000' AND env=?",
            vec![DbValue::from(OLD_ENV)],
        ))
        .await
        .expect("old env policy");
    assert!(old.is_empty());

    // A second full run inserts nothing and leaves the values untouched.
    command(true, true, &fixture).await.expect("second apply");
    assert_eq!(fixture.policy_count().await, 101);
    assert_eq!(
        fixture.raw_policy("bot-001").await.as_deref(),
        Some("{\"allow_public_workflow_usage\":false}")
    );
    assert_eq!(
        fixture.raw_policy("bot-002").await.as_deref(),
        Some("{\"allow_public_workflow_usage\":true}")
    );

    // Dry-run after apply reports a complete state.
    command(false, false, &fixture).await.expect("final dry-run");
    assert_eq!(fixture.policy_count().await, 101);
}

#[tokio::test]
async fn bot_policy_backfill_stops_on_invalid_records_without_writing() {
    let fixture = fixture().await;
    let db = fixture.open().await;
    // Corrupt an existing policy with a duplicate key.
    db.execute(DbStatement::new(
        "UPDATE permission_profiles SET rules_template=\
         '{\"allow_public_workflow_usage\":true,\"allow_public_workflow_usage\":false}' \
         WHERE bot_id='bot-000' AND name='bot_policy'",
    ))
    .await
    .expect("corrupt policy");
    let error = command(true, true, &fixture)
        .await
        .expect_err("invalid policy must stop the backfill");
    assert!(error.to_string().contains("invalid"));
    // The first page contained the invalid row; nothing from it was written.
    assert_eq!(fixture.policy_count().await, 1);
}

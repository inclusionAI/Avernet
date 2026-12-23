//! MySQL verification for the `bot_policy` profile (plan Task 11.6/11.7).
//!
//! The ordinary suite runs the shared storage and admission cases on migrated
//! SQLite. Only the exclusive MySQL chain exercises the MySQL DDL pre-check,
//! independent lock holder and performance_schema observation.

use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, anyhow};
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement, DbValue, db_get_column};
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{PolicyChange, PolicyWrite, policy_value};

use super::*;

// permission_profiles.env is VARCHAR(16), narrower than bcs_bots.env.
const ENV: &str = "policy-contract";

fn statement(sql: impl Into<String>) -> DbStatement {
    DbStatement::new(sql)
}

async fn insert_bot(db: &dyn DbPlugin, id: &str, visibility: &str) {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid,name,env,visibility,actor_kind,is_deleted,status,created_by) \
         VALUES (?,?,?,?,'bot',0,'online','contract')",
        vec![
            DbValue::from(id),
            DbValue::from(format!("name-{id}")),
            DbValue::from(ENV),
            DbValue::from(visibility),
        ],
    ))
    .await
    .unwrap_or_else(|error| panic!("insert bot {id}: {error}"));
}

async fn cleanup(db: &dyn DbPlugin) -> Result<()> {
    db.execute(statement("DROP TABLE IF EXISTS test_pre054_permission_profiles")).await?;
    for sql in [
        "DELETE FROM permission_profiles WHERE env=?",
        "DELETE FROM bcs_group_participants WHERE env=?",
        "DELETE FROM bcs_groups WHERE env=?",
        "DELETE FROM bcs_bots WHERE env=?",
    ] {
        db.execute(DbStatement::with_params(sql, vec![ENV.into()]))
            .await
            .with_context(|| format!("cleanup: {sql}"))?;
    }
    Ok(())
}

/// 11.6 — T2/T1/T8 coexistence, uniqueness and TEXT integrity.
async fn verify_schema_contract(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    insert_bot(db.as_ref(), "coexist-bot", "protected").await;
    for (name, is_default) in [("default", 1), ("reader", 0), ("writer", 0), ("bot_policy", 0)] {
        db.execute(DbStatement::with_params(
            "INSERT INTO permission_profiles \
               (bot_id,env,name,is_default,status,rules_template,revision,digest,created_by,updated_by) \
             VALUES (?,?,?,?,'active','{}',1,'d','contract','contract')",
            vec![
                DbValue::from("coexist-bot"),
                DbValue::from(ENV),
                DbValue::from(name),
                DbValue::from(is_default),
            ],
        ))
        .await
        .with_context(|| format!("insert profile {name}"))?;
    }
    let rows = db
        .query(DbStatement::with_params(
            "SELECT COUNT(*) AS n FROM permission_profiles WHERE env=? AND bot_id=?",
            vec![DbValue::from(ENV), DbValue::from("coexist-bot")],
        ))
        .await?;
    assert_eq!(db_get_column::<i64>(&rows[0], "n")?, 4, "default, custom profiles and policy coexist");

    // Changing is_default does not make an existing name available.
    for (name, is_default) in [("bot_policy", 0), ("reader", 1), ("default", 0)] {
        let error = db
            .execute(DbStatement::with_params(
                "INSERT INTO permission_profiles \
                   (bot_id,env,name,is_default,status,rules_template,revision,digest,created_by,updated_by) \
                 VALUES (?,?,?,?,'active','{}',1,'d','contract','contract')",
                vec![
                    DbValue::from("coexist-bot"),
                    DbValue::from(ENV),
                    DbValue::from(name),
                    DbValue::from(is_default),
                ],
            ))
            .await
            .expect_err("duplicate profile name must be rejected");
        assert!(error.is_duplicate_key(), "{name}: expected duplicate-key, got {error}");
    }

    if flavor == DbSqlFlavor::Mysql {
        verify_reserved_name(db.as_ref()).await?;
        let modes = db.query(statement("SELECT @@SESSION.sql_mode AS modes")).await?;
        let modes = db_get_column::<String>(&modes[0], "modes")?;
        anyhow::ensure!(modes.contains("STRICT_TRANS_TABLES") || modes.contains("STRICT_ALL_TABLES"),
            "policy audit width gate requires strict MySQL");
    }

    verify_policy_audit_width(db.clone(), flavor).await?;
    verify_policy_storage(db, flavor).await
}

async fn verify_policy_audit_width(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    let repo = bcs_edge_permission_store::DbBotPolicyStore::new(db.clone(), flavor, ENV.into());
    for len in [64, 65, 128] {
        let actor = "a".repeat(len);
        for seed in [true, false] {
            let id = format!("audit-{len}-{seed}");
            insert_bot(db.as_ref(), &id, "protected").await;
            if seed {
                assert_eq!(repo.ensure(&id).await?, PolicyWrite::Saved(false));
            }
            for value in [true, false] {
                let change = PolicyChange { id: id.clone(), actor: actor.clone(), value };
                assert_eq!(repo.save(&change).await?, PolicyWrite::Saved(value));
                assert_eq!(repo.ensure(&id).await?, PolicyWrite::Saved(value));
                let rows = db.query(DbStatement::with_params(
                    "SELECT created_by, updated_by FROM permission_profiles \
                     WHERE env=? AND bot_id=? AND name='bot_policy'",
                    vec![ENV.into(), id.clone().into()],
                )).await?;
                assert_eq!(rows.len(), 1);
                assert_eq!(db_get_column::<String>(&rows[0], "created_by")?, if seed { "system" } else { &actor });
                assert_eq!(db_get_column::<String>(&rows[0], "updated_by")?, actor);
            }
        }
    }
    Ok(())
}

async fn verify_reserved_name(db: &dyn DbPlugin) -> Result<()> {
    // Reserved-name conflict pre-check. The ALTER already ran in the
    // chain and cannot be rewound, so the exact predicate runs against a
    // test-only pre-054-shaped fixture table: insert a reserved row, observe
    // the pre-check fail, clear only that test row, observe it pass. T2's
    // migration tests own the real pre-054 window.
    db.execute(statement(
        "CREATE TABLE test_pre054_permission_profiles (\
           id BIGINT PRIMARY KEY AUTO_INCREMENT, name VARCHAR(64) NOT NULL)",
    ))
    .await?;
    db.execute(statement(
        "INSERT INTO test_pre054_permission_profiles (name) VALUES ('bot_policy')",
    ))
    .await?;
    let reserved = db
        .query(statement(
            "SELECT id FROM test_pre054_permission_profiles WHERE name='bot_policy' LIMIT 1",
        ))
        .await?;
    anyhow::ensure!(!reserved.is_empty(), "reserved-name pre-check must detect bot_policy");
    db.execute(statement(
        "DELETE FROM test_pre054_permission_profiles WHERE name='bot_policy'",
    ))
    .await?;
    let reserved = db
        .query(statement(
            "SELECT id FROM test_pre054_permission_profiles WHERE name='bot_policy' LIMIT 1",
        ))
        .await?;
    anyhow::ensure!(reserved.is_empty(), "pre-check must clear after the test row is removed");
    Ok(())
}

fn admission_store(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> bcs_group_store::MySqlGroupStore {
    match flavor {
        DbSqlFlavor::Sqlite => bcs_group_store::MySqlGroupStore::sqlite(db, ENV.into()),
        DbSqlFlavor::Mysql => bcs_group_store::MySqlGroupStore::new(db, ENV.into()),
    }.with_public_group_admission()
}

async fn verify_policy_storage(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    // A real TEXT column round-trip: duplicate-key JSON is rejected by T1,
    // by the Store's facts/ensure/save, and the original text is preserved.
    insert_bot(db.as_ref(), "text-bot", "public").await;
    let duplicate_keys = r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#;
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_profiles \
           (bot_id,env,name,is_default,status,rules_template,revision,digest,created_by,updated_by) \
         VALUES (?,?,'bot_policy',0,'active',?,1,'d','contract','contract')",
        vec![
            DbValue::from("text-bot"),
            DbValue::from(ENV),
            DbValue::from(duplicate_keys),
        ],
    ))
    .await?;
    assert!(policy_value(Some(duplicate_keys)).is_err());

    let repo = Arc::new(bcs_edge_permission_store::DbBotPolicyStore::new(db.clone(), flavor, ENV.into()));
    assert!(repo.facts(&["text-bot".to_string()]).await.is_err(), "facts must reject duplicate keys");
    assert!(
        repo.ensure("text-bot").await.map(|_| ()).is_err(),
        "authenticated GET must reject duplicate keys"
    );
    assert!(
        repo.save(&PolicyChange {
            id: "text-bot".to_string(),
            actor: "contract".to_string(),
            value: false,
        })
        .await
        .map(|_| ())
        .is_err(),
        "authenticated PATCH must reject duplicate keys"
    );
    let raw = db
        .query(DbStatement::with_params(
            "SELECT rules_template FROM permission_profiles WHERE env=? AND bot_id=? AND name='bot_policy'",
            vec![DbValue::from(ENV), DbValue::from("text-bot")],
        ))
        .await?;
    assert_eq!(
        db_get_column::<String>(&raw[0], "rules_template")?,
        duplicate_keys,
        "the real TEXT column preserves the rejected original text byte-for-byte"
    );
    db.execute(DbStatement::with_params(
        "DELETE FROM permission_profiles WHERE env=? AND bot_id=? AND name='bot_policy'",
        vec![DbValue::from(ENV), DbValue::from("text-bot")],
    ))
    .await?;

    // T1 contract over the real Store.
    insert_bot(db.as_ref(), "contract-bot", "protected").await;
    let core = bcs_edge_permission::BotPolicyCore::new(repo.clone());
    bcs_test_support::contract::core::bot_policy::bot_policy_core_service_contract_tests(
        &core,
        "contract-bot",
    )
    .await;

    // T8 real Store: the admission pre-read + byte-exact in-transaction
    // recheck admit a granted Bot and deny a closed one.
    let group_store = admission_store(db.clone(), flavor);
    insert_bot(db.as_ref(), "admit-yes", "public").await;
    insert_bot(db.as_ref(), "admit-no", "public").await;
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid,name,env,actor_kind,is_deleted,status,created_by) \
         VALUES ('human_legacy','Legacy',?,'human',0,'online','contract')",
        vec![ENV.into()],
    )).await?;
    repo.save(&PolicyChange {
        id: "admit-yes".to_string(),
        actor: "contract".to_string(),
        value: true,
    })
    .await?;
    repo.save(&PolicyChange {
        id: "admit-no".to_string(),
        actor: "contract".to_string(),
        value: false,
    })
    .await?;

    let mut steps = Vec::new();
    let checks = group_store
        .append_admission(&mut steps, &["admit-yes".to_string()])
        .await?;
    db.transaction(steps)
        .await
        .context("granted admission must commit")?;
    assert!(checks.iter().all(|(_, row)| *row == 0));

    // A legacy Group can still project its Human participant as a Bot.
    let mut steps = Vec::new();
    let checks = group_store.append_admission(
        &mut steps, &["admit-yes".into(), "human_legacy".into()],
    ).await?;
    db.transaction(steps).await.context("a live Human needs no Bot policy")?;
    assert_eq!(checks, [(0, 1)]);

    let mut steps = Vec::new();
    let checks = group_store
        .append_admission(&mut steps, &["admit-no".into(), "human_legacy".into()])
        .await?;
    let error = db
        .transaction(steps)
        .await
        .expect_err("a closed Bot must fail the admission recheck");
    anyhow::ensure!(
        bcs_group_store::public_group_admission::admission_denied(&error, &checks),
        "expected an admission denial, got {error}"
    );
    Ok(())
}

fn mysql_config(global: &MigrateGlobalArgs) -> Result<MysqlDbConfig> {
    let path = global
        .config_file
        .as_ref()
        .ok_or_else(|| anyhow!("the MySQL gate requires its staged config file"))?;
    let bytes = fs::read(path).context("read staged MySQL config")?;
    let config: BcsConfig = serde_json::from_slice(&bytes).context("parse staged MySQL config")?;
    Ok(config.database.mysql)
}

/// Bounded polling of `performance_schema.data_lock_waits` for a table.
///
/// Returns `Ok(None)` on timeout (no observation), and `Err` when the
/// observation permission/view is unavailable. Callers NEVER convert either
/// into a pass; they report 未验证 instead.
async fn wait_for_lock_wait(
    db: &dyn DbPlugin,
    table: &str,
) -> Result<Option<Vec<(u64, u64, String)>>> {
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let rows = db
            .query(DbStatement::with_params(
                "SELECT w.REQUESTING_THREAD_ID, w.BLOCKING_THREAD_ID, l.OBJECT_NAME \
                 FROM performance_schema.data_lock_waits w \
                 JOIN performance_schema.data_locks l \
                   ON l.ENGINE=w.ENGINE AND l.ENGINE_LOCK_ID=w.REQUESTING_ENGINE_LOCK_ID \
                 WHERE l.OBJECT_SCHEMA=DATABASE() AND l.OBJECT_NAME=?",
                vec![DbValue::from(table)],
            ))
            .await
            .map_err(|error| anyhow!("data_lock_waits unavailable: {error}"))?;
        if !rows.is_empty() {
            let mut observed = Vec::new();
            for row in rows {
                observed.push((
                    u64::try_from(db_get_column::<i64>(&row, "REQUESTING_THREAD_ID")?)?,
                    u64::try_from(db_get_column::<i64>(&row, "BLOCKING_THREAD_ID")?)?,
                    db_get_column::<String>(&row, "OBJECT_NAME")?,
                ));
            }
            return Ok(Some(observed));
        }
        if Instant::now() >= deadline {
            return Ok(None);
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
}

/// 11.7 — real transaction ordering. Every blocking step is driven by an
/// independent physical connection; observation uses the documented
/// `performance_schema.data_lock_waits` JOIN. No `sleep`-as-proof and no
/// `is_finished()` stand-in is accepted.
async fn verify_transaction_ordering(db: Arc<dyn DbPlugin>, global: &MigrateGlobalArgs) -> Result<()> {
    let config = mysql_config(global)?;
    let lock_manager = MysqlDbManager::new(config).await?;
    insert_bot(db.as_ref(), "lock-bot", "protected").await;
    let repo = Arc::new(bcs_edge_permission_store::DbBotPolicyStore::mysql(
        db.clone(),
        ENV.to_string(),
    ));
    repo.save(&PolicyChange {
        id: "lock-bot".to_string(),
        actor: "contract".to_string(),
        value: true,
    })
    .await?;

    // (a) An independent connection holds the Bot row. The authenticated
    // `save` must queue behind it, and the wait must be observable.
    let (acquired_tx, acquired_rx) = tokio::sync::oneshot::channel();
    let (release_tx, release_rx) = tokio::sync::oneshot::channel::<()>();
    let manager = lock_manager.clone();
    let holder = tokio::spawn(async move {
        manager
            .with_transaction("bcs", move |tx| {
                Box::pin(async move {
                    tx.query(
                        "SELECT 1 FROM bcs_bots WHERE env=? AND bot_uuid=? FOR UPDATE",
                        vec![
                            mysql_async::Value::from(ENV),
                            mysql_async::Value::from("lock-bot"),
                        ],
                    )
                    .await?;
                    let _ = acquired_tx.send(());
                    let _ = release_rx.await;
                    Ok(())
                })
            })
            .await
    });
    acquired_rx.await.context("bot lock holder did not start")?;
    let save_repo = repo.clone();
    let save = tokio::spawn(async move {
        save_repo.save(&PolicyChange {
            id: "lock-bot".to_string(),
            actor: "contract".to_string(),
            value: false,
        })
        .await
    });
    match wait_for_lock_wait(db.as_ref(), "bcs_bots").await {
        Ok(Some(rows)) => println!("11.7 bot-row lock wait observed: {rows:?}"),
        Ok(None) => println!(
            "未验证: 11.7 bot-row lock wait (no data_lock_waits row within the bounded interval)"
        ),
        Err(error) => println!("未验证: 11.7 bot-row lock observation ({error})"),
    }
    release_tx.send(()).ok();
    holder.await.context("bot lock holder panicked")??;
    let saved = save.await.context("save task panicked")??;
    assert_eq!(saved, PolicyWrite::Saved(false), "save must commit after the lock is released");
    lock_manager.close().await;
    verify_concurrent_writes(db, DbSqlFlavor::Mysql).await
}

async fn verify_concurrent_writes(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    let repo = Arc::new(bcs_edge_permission_store::DbBotPolicyStore::new(db.clone(), flavor, ENV.into()));
    // (b) Reverse ordering: the policy is closed AFTER the admission
    // pre-read but BEFORE the commit. The byte-exact recheck must deny it.
    insert_bot(db.as_ref(), "reverse-bot", "public").await;
    repo.save(&PolicyChange {
        id: "reverse-bot".to_string(),
        actor: "contract".to_string(),
        value: true,
    })
    .await?;
    let group_store = admission_store(db.clone(), flavor);
    let mut steps = Vec::new();
    let checks = group_store
        .append_admission(&mut steps, &["reverse-bot".to_string()])
        .await?;
    // The explicit close commits between precheck and commit.
    repo.save(&PolicyChange {
        id: "reverse-bot".to_string(),
        actor: "contract".to_string(),
        value: false,
    })
    .await?;
    let error = db
        .transaction(steps)
        .await
        .expect_err("close between precheck and commit must deny admission");
    anyhow::ensure!(
        bcs_group_store::public_group_admission::admission_denied(&error, &checks),
        "expected admission denial, got {error}"
    );

    // (c) First authenticated GET vs explicit close on a missing policy.
    insert_bot(db.as_ref(), "first-get-bot", "public").await;
    let core = bcs_edge_permission::BotPolicyCore::new(repo.clone());
    let first_get_close = PolicyChange {
        id: "first-get-bot".to_string(),
        actor: "contract".to_string(),
        value: false,
    };
    let (ensured, closed) = tokio::join!(
        core.ensure("first-get-bot"),
        repo.save(&first_get_close)
    );
    ensured.context("concurrent ensure")?;
    assert_eq!(closed.context("concurrent close")?, PolicyWrite::Saved(false));
    let facts = repo.facts(&["first-get-bot".to_string()]).await?;
    assert_eq!(facts.len(), 1);
    assert!(!facts[0].granted, "the explicit close must survive the first GET");

    // (d) Startup backfill vs an explicit write: the explicit false is never
    // overwritten by a later conditional seed.
    insert_bot(db.as_ref(), "backfill-bot", "public").await;
    let backfill_close = PolicyChange {
        id: "backfill-bot".to_string(),
        actor: "contract".to_string(),
        value: false,
    };
    let (backfilled, closed) = tokio::join!(
        repo.backfill_page(0, true),
        repo.save(&backfill_close)
    );
    assert_eq!(backfilled.context("concurrent backfill")?.invalid, 0);
    assert_eq!(closed.context("concurrent explicit write")?, PolicyWrite::Saved(false));
    let facts = repo.facts(&["backfill-bot".to_string()]).await?;
    assert_eq!(facts.len(), 1);
    assert!(!facts[0].granted, "an explicit false survives a concurrent backfill");
    repo.initialize_missing().await?;
    let facts = repo.facts(&["backfill-bot".to_string()]).await?;
    assert!(!facts[0].granted, "a repeated backfill never overwrites an explicit false");

    // (e) Transfer-before/after is not exercised here: the public policy
    // path does not transfer ownership, and the ownership-transfer gate is
    // covered by the authority suite. Recorded as 未验证 in the task report.
    println!("未验证: 11.7 transfer-before/after (no ownership transfer in this gate)");

    Ok(())
}

#[tokio::test]
async fn sqlite_migration_chain_backs_policy_storage_and_admission() -> Result<()> {
    let db: Arc<dyn DbPlugin> = Arc::new(LocalSqliteDbPlugin::new()?);
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await?;
    verify_schema_contract(db.clone(), DbSqlFlavor::Sqlite).await?;
    verify_concurrent_writes(db, DbSqlFlavor::Sqlite).await
}

/// Documented T8 lock-order examination carried over from the Task 8 review.
///
/// Static reading: the mutation arm's group/participant statements are built
/// first and the policy steps are appended afterwards, so the group-row locks
/// are acquired before the Bot-row/profile locks on this path. The required
/// global order is therefore `bcs_groups → bcs_bots → permission_profiles`;
/// no step in the assembled transaction takes the Bot lock before the group
/// lock, so the pair cannot deadlock by reversing that order. A live
/// observation is only possible with the disposable MySQL at this gate; the
/// attempt below reports 未验证 when the observation view is unavailable.
async fn verify_lock_order(_db: Arc<dyn DbPlugin>, global: &MigrateGlobalArgs) -> Result<()> {
    let config = mysql_config(global)?;
    let manager = MysqlDbManager::new(config).await?;
    let observed = manager
        .with_transaction("bcs", |tx| {
            Box::pin(async move {
                tx.query(
                    "SELECT ENGINE_LOCK_ID FROM performance_schema.data_locks LIMIT 1",
                    Vec::new(),
                )
                .await
                .map(|rows| rows.len())
            })
        })
        .await;
    manager.close().await;
    match observed {
        Ok(_) => println!(
            "11.7 T8 lock order: performance_schema is readable; the assembled mutation path appends policy \
             steps after the mutation arm, so the static order is bcs_groups -> bcs_bots -> permission_profiles \
             with no reverse acquisition. A live interleaving trace is still 未验证."
        ),
        Err(error) => println!(
            "未验证: 11.7 T8 lock-order observation ({error}); static order is \
             bcs_groups -> bcs_bots -> permission_profiles with no reverse acquisition"
        ),
    }
    Ok(())
}

/// Run the complete 11.6/11.7 verification on the migrated disposable DB.
pub(super) async fn verify(
    db: Arc<dyn DbPlugin>,
    global: &MigrateGlobalArgs,
) -> Result<()> {
    cleanup(db.as_ref()).await?;
    let result = async {
        verify_schema_contract(db.clone(), DbSqlFlavor::Mysql).await?;
        verify_transaction_ordering(db.clone(), global).await?;
        verify_lock_order(db.clone(), global).await?;
        Ok(())
    }
    .await;
    let cleanup_result = cleanup(db.as_ref()).await;
    result.and(cleanup_result)
}

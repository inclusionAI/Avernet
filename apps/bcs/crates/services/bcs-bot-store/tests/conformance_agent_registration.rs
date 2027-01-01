use std::sync::{Arc, Mutex};
use std::sync::atomic::{AtomicUsize, Ordering};

use async_trait::async_trait;
use bcs_bot_store::PersistentBotRepo;
use bcs_db_api::{DbPlugin, DbStatement, DbSqlFlavor, DbRow, DbResult, DbExecuteResult, DbHealth, DbTransactionStep, DbTransactionStepResult};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_service_api::{BotRepoPort, ServiceError};
use bcs_test_support::contract::bot_self::agent_registration_lookup_contract_tests;

#[path = "common/bot_provider.rs"]
mod database;

struct CountReads {
    db: Arc<LocalSqliteDbPlugin>,
    queries: AtomicUsize,
    rows: AtomicUsize,
    sqls: Mutex<Vec<String>>,
}

#[async_trait]
impl DbPlugin for CountReads {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.queries.fetch_add(1, Ordering::SeqCst);
        self.sqls.lock().unwrap().push(statement.sql().to_string());
        let rows = self.db.query(statement).await?;
        self.rows.fetch_add(rows.len(), Ordering::SeqCst);
        Ok(rows)
    }
    async fn execute(&self, _: DbStatement) -> DbResult<DbExecuteResult> {
        panic!("Agent registration lookup must never write")
    }
    async fn transaction(&self, _: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
        panic!("Agent registration lookup must never start a transaction")
    }
    async fn health_check(&self) -> DbResult<DbHealth> { self.db.health_check().await }
}

async fn fixture() -> (Arc<LocalSqliteDbPlugin>, Arc<CountReads>, PersistentBotRepo) {
    let db = database::sqlite().await;
    let counted = Arc::new(CountReads { db: db.clone(), queries: AtomicUsize::new(0), rows: AtomicUsize::new(0), sqls: Mutex::new(Vec::new()) });
    let repo = PersistentBotRepo::with_sql_flavor(counted.clone(), DbSqlFlavor::Sqlite);
    (db, counted, repo)
}

async fn insert(db: &dyn DbPlugin, bot_id: &str, agent_code: &str, env: &str) {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid,env,agent_code,name,bot_info,status,provider_id,provider_bot_ref) VALUES (?,?,?,?,?,?,?,?)",
        vec![bot_id.into(), env.into(), agent_code.into(), "Poolab Assistant".into(),
             r#"{"summary":"负责研发任务的 Agent","agent_token":"must-not-escape"}"#.into(),
             "hidden".into(), "provider-a".into(), bot_id.into()],
    )).await.unwrap();
}

#[tokio::test]
async fn persisted_lookup_ignores_heartbeat_and_returns_safe_provider_projection() {
    let (db, count, repo) = fixture().await;
    insert(db.as_ref(), "bot-001", "agent-001", &bcs_config::resolve_env_str()).await;
    agent_registration_lookup_contract_tests(&repo).await;
    let bot = repo.find_agent_registration("agent-001").await.unwrap().unwrap();
    assert_eq!(bot.bot_id, "bot-001");
    assert_eq!(bot.name.as_deref(), Some("Poolab Assistant"));
    assert_eq!(bot.summary.as_deref(), Some("负责研发任务的 Agent"));
    assert_eq!(bot.provider_id.as_deref(), Some("provider-a"));
    assert_eq!(bot.provider_bot_ref.as_deref(), Some("bot-001"));
    assert!(!format!("{bot:?}").contains("must-not-escape"));
    assert_eq!(count.queries.load(Ordering::SeqCst), 3);
    assert_eq!(count.rows.load(Ordering::SeqCst), 2);
    assert!(repo.find_agent_registration("never-registered").await.unwrap().is_none());
}

#[tokio::test]
async fn lookup_excludes_other_environments_tombstones_and_humans() {
    let (db, _, repo) = fixture().await;
    let env = bcs_config::resolve_env_str();
    insert(db.as_ref(), "other-env", "agent-001", &format!("{env}-other")).await;
    insert(db.as_ref(), "deleted", "agent-001", &env).await;
    insert(db.as_ref(), "human", "agent-001", &env).await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid='deleted'")).await.unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET actor_kind='human' WHERE bot_uuid='human'")).await.unwrap();
    assert!(repo.find_agent_registration("agent-001").await.unwrap().is_none());
}

#[tokio::test]
async fn agent_code_column_is_authoritative_without_legacy_json_fallback() {
    use bcs_service_api::types::agent_registration::AgentBotQuery;
    let (db, count, repo) = fixture().await;
    db.execute(DbStatement::with_params("UPDATE bcs_providers SET config = ?", vec![r#"{"downlink":{"auth_mode":"agentpass"}}"#.into()])).await.unwrap();
    let env = bcs_config::resolve_env_str();
    // 1. Legacy JSON-only single row: invisible to agent_code lookups, static token
    //    resolves the bot with empty agent_code, and load_from_storage reports None
    //    so WS reconnect backfill will not skip writing the dedicated column.
    insert(db.as_ref(), "legacy", "agent-001", &env).await;
    db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_code=NULL, session_token=?, \
         bot_info='{\"agent_code\":\"agent-001\",\"summary\":\"legacy\"}' WHERE bot_uuid='legacy'",
        vec!["legacy-static".into()],
    )).await.unwrap();
    assert!(repo.find_agent_registration("agent-001").await.unwrap().is_none());
    assert_eq!(count.queries.load(Ordering::SeqCst), 1);
    let query = AgentBotQuery {
        agent_code: "agent-001".into(), bot_uuid: None,
        provider_id: None, cursor: None, limit: 2, implicit_only: false,
    };
    assert!(repo.query_agent_bots(&query).await.unwrap().is_empty());
    assert_eq!(count.queries.load(Ordering::SeqCst), 2);
    let static_bot = repo.lookup_bot_token("legacy-static", Some("legacy")).await.unwrap().unwrap();
    assert_eq!(static_bot.bot.bot_id, "legacy");
    assert_eq!(static_bot.agent_code, "");
    let loaded_caps = repo.load_from_storage("legacy").await.unwrap();
    assert_eq!(loaded_caps.agent_code, None);

    // 2. Mixed rows (legacy JSON-only + column-populated): selects the column row
    //    instead of reporting a dual-source conflict.
    insert(db.as_ref(), "current", "agent-001", &env).await;
    assert_eq!(repo.find_agent_registration("agent-001").await.unwrap().unwrap().bot_id, "current");
    let bots = repo.query_agent_bots(&query).await.unwrap();
    assert_eq!(bots.len(), 1);
    assert_eq!(bots[0].bot.bot_id, "current");

    for sql in count.sqls.lock().unwrap().iter() {
        assert!(!sql.contains("json_extract(b.bot_info"), "unexpected legacy JSON fallback in SQL: {sql}");
        assert!(!sql.contains("JSON_EXTRACT(b.bot_info"), "unexpected legacy JSON fallback in SQL: {sql}");
        assert!(!sql.contains("b.agent_code IS NULL"), "unexpected OR NULL branch in SQL: {sql}");
        assert!(!sql.contains("COALESCE(b.is_deleted"), "unexpected COALESCE(is_deleted) in SQL: {sql}");
        assert!(!sql.contains("COALESCE(b.actor_kind"), "unexpected COALESCE(actor_kind) in SQL: {sql}");
    }
}

#[tokio::test]
async fn legacy_json_only_row_recovers_after_column_backfill_or_self_heal_save() {
    use bcs_service_api::types::agent_registration::AgentBotQuery;
    let db = database::sqlite().await;
    db.execute(DbStatement::with_params("UPDATE bcs_providers SET config = ?", vec![r#"{"downlink":{"auth_mode":"agentpass"}}"#.into()])).await.unwrap();
    let repo = PersistentBotRepo::with_sql_flavor(db.clone(), DbSqlFlavor::Sqlite);
    let env = bcs_config::resolve_env_str();

    // Unbackfilled unaffiliated legacy row (agent_code column NULL, JSON carries agent_code).
    insert(db.as_ref(), "legacy-1", "agent-upgrade", &env).await;
    db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_code=NULL, provider_id=NULL, provider_bot_ref=NULL, session_token=?, \
         bot_info='{\"agent_code\":\"agent-upgrade\",\"summary\":\"before backfill\"}' WHERE bot_uuid='legacy-1'",
        vec!["legacy-upgrade".into()],
    )).await.unwrap();
    let query = AgentBotQuery {
        agent_code: "agent-upgrade".into(), bot_uuid: None,
        provider_id: None, cursor: None, limit: 2, implicit_only: false,
    };
    assert!(repo.find_agent_registration("agent-upgrade").await.unwrap().is_none());
    assert!(repo.query_agent_bots(&query).await.unwrap().is_empty());

    // Routine save_to_storage UPDATE when caps.agent_code is None must preserve
    // the legacy bot_info.$.agent_code value instead of overwriting it with null.
    let mut caps = repo.load_from_storage("legacy-1").await.unwrap();
    assert_eq!(caps.agent_code, None);
    caps.summary = Some("updated before backfill".into());
    repo.save_to_storage("legacy-1", &caps).await.unwrap();
    let raw_rows = db.query(DbStatement::new(
        "SELECT bot_info FROM bcs_bots WHERE bot_uuid='legacy-1'",
    )).await.unwrap();
    let raw_bot_info: serde_json::Value = serde_json::from_str(
        &raw_rows[0].get_string("bot_info").unwrap().unwrap(),
    ).unwrap();
    assert_eq!(raw_bot_info["agent_code"], "agent-upgrade");
    assert_eq!(raw_bot_info["summary"], "updated before backfill");

    // Self-heal path (matching ws_dispatch::AgentCredentialBackfill for unaffiliated rows):
    // load_from_storage reports agent_code = None, so reconnect does not skip writing
    // the dedicated column.
    caps.agent_code = Some("agent-upgrade".into());
    repo.save_to_storage("legacy-1", &caps).await.unwrap();

    assert_eq!(repo.find_agent_registration("agent-upgrade").await.unwrap().unwrap().bot_id, "legacy-1");
    let bots = repo.query_agent_bots(&query).await.unwrap();
    assert_eq!(bots.len(), 1);
    assert_eq!(bots[0].bot.bot_id, "legacy-1");
    assert_eq!(bots[0].agent_code, "agent-upgrade");
    let token_bot = repo.lookup_bot_token("legacy-upgrade", Some("legacy-1")).await.unwrap().unwrap();
    assert_eq!(token_bot.agent_code, "agent-upgrade");

    // A second row backfilled via SQL with the same agent_code triggers conflict as expected.
    insert(db.as_ref(), "legacy-2", "agent-upgrade", &env).await;
    db.execute(DbStatement::new(
        "UPDATE bcs_bots SET agent_code=NULL, bot_info='{\"agent_code\":\"agent-upgrade\",\"summary\":\"row2\"}' WHERE bot_uuid='legacy-2'",
    )).await.unwrap();
    assert_eq!(repo.find_agent_registration("agent-upgrade").await.unwrap().unwrap().bot_id, "legacy-1");
    db.execute(DbStatement::new(
        "UPDATE bcs_bots SET agent_code = json_extract(bot_info, '$.agent_code') \
         WHERE agent_code IS NULL AND json_type(bot_info, '$.agent_code') = 'text'",
    )).await.unwrap();
    assert!(matches!(repo.find_agent_registration("agent-upgrade").await, Err(ServiceError::Conflict(_))));
    assert_eq!(repo.query_agent_bots(&query).await.unwrap().len(), 2);
}

#[tokio::test]
async fn backfilled_row_preserves_agent_code_column_and_json_on_none_updates() {
    use bcs_service_api::BotCapabilities;
    use bcs_service_api::types::agent_registration::AgentBotQuery;

    struct RecordWrites {
        db: Arc<LocalSqliteDbPlugin>,
        exec_sqls: Mutex<Vec<String>>,
    }

    #[async_trait]
    impl DbPlugin for RecordWrites {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            self.db.query(statement).await
        }
        async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
            self.exec_sqls.lock().unwrap().push(statement.sql().to_string());
            self.db.execute(statement).await
        }
        async fn transaction(&self, steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
            self.db.transaction(steps).await
        }
        async fn health_check(&self) -> DbResult<DbHealth> {
            self.db.health_check().await
        }
    }

    let db = database::sqlite().await;
    let recorder = Arc::new(RecordWrites {
        db: db.clone(),
        exec_sqls: Mutex::new(Vec::new()),
    });
    let repo = PersistentBotRepo::with_sql_flavor(recorder.clone(), DbSqlFlavor::Sqlite);
    let env = bcs_config::resolve_env_str();

    // Whole-document INSERT with agent_code = None omits the JSON key (skip_serializing_if)
    // rather than writing JSON null, while keeping the dedicated column NULL.
    repo.register(
        "fresh-no-identity".into(),
        BotCapabilities {
            name: Some("Fresh Bot".into()),
            summary: Some("fresh".into()),
            visibility: "protected".into(),
            agent_code: None,
            ..Default::default()
        },
    )
    .await
    .unwrap();
    let fresh_rows = db
        .query(DbStatement::new(
            "SELECT agent_code, bot_info FROM bcs_bots WHERE bot_uuid='fresh-no-identity'",
        ))
        .await
        .unwrap();
    assert_eq!(fresh_rows[0].get_string("agent_code").unwrap(), None);
    let fresh_info: serde_json::Value =
        serde_json::from_str(&fresh_rows[0].get_string("bot_info").unwrap().unwrap()).unwrap();
    assert!(
        !fresh_info.as_object().unwrap().contains_key("agent_code"),
        "INSERT whole-document serialization must omit agent_code key when None: {fresh_info}",
    );

    // Unaffiliated, already-backfilled row: both dedicated column and legacy JSON hold agent_code,
    // plus an unrelated sibling key to verify conditional JSON_SET preserves non-lifecycle fields.
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, agent_code, name, bot_info, status, actor_kind, is_deleted) \
         VALUES (?, ?, ?, ?, ?, 'online', 'bot', 0)",
        vec![
            "backfilled-plain".into(),
            env.into(),
            "agent-keep".into(),
            "Plain Bot".into(),
            r#"{"agent_code":"agent-keep","summary":"initial","custom_sibling":{"keep":true}}"#.into(),
        ],
    ))
    .await
    .unwrap();

    // Capture a stale snapshot (agent_code = None) as a caller might hold before identity binding.
    let stale_snapshot = BotCapabilities {
        name: Some("Plain Bot".into()),
        summary: Some("stale-snapshot".into()),
        visibility: "protected".into(),
        agent_code: None,
        ..Default::default()
    };

    let query = AgentBotQuery {
        agent_code: "agent-keep".into(),
        bot_uuid: None,
        provider_id: None,
        cursor: None,
        limit: 2,
        implicit_only: true,
    };

    // Cover both -session_token (cold cache register/save_to_storage/update_capabilities)
    // and +session_token (register_with_owner_and_token + subsequent warm-token writes)
    // as well as replaying the stale snapshot.
    for (label, summary) in [
        ("register_cold_no_token", "after-register-cold"),
        ("save_to_storage_no_token", "after-save-no-token"),
        ("update_capabilities_no_token", "after-update-no-token"),
        ("register_with_owner_and_token", "after-register-with-token"),
        ("register_warm_with_token", "after-register-warm"),
        ("save_to_storage_with_token", "after-save-with-token"),
        ("update_capabilities_with_token", "after-update-with-token"),
        ("stale_snapshot_save", "stale-snapshot"),
    ] {
        if label == "save_to_storage_no_token" || label == "save_to_storage_with_token" {
            // A previous mixed-type CASE may have stringified the entire object.
            db.execute(DbStatement::new(
                "UPDATE bcs_bots SET bot_info=json_quote(bot_info) WHERE bot_uuid='backfilled-plain'",
            )).await.unwrap();
        }
        recorder.exec_sqls.lock().unwrap().clear();
        let caps = if label == "stale_snapshot_save" {
            stale_snapshot.clone()
        } else {
            BotCapabilities {
                name: Some("Plain Bot".into()),
                summary: Some(summary.into()),
                visibility: "protected".into(),
                agent_code: None,
                ..Default::default()
            }
        };
        match label {
            "register_cold_no_token" | "register_warm_with_token" => {
                repo.register("backfilled-plain".into(), caps).await.unwrap()
            }
            "save_to_storage_no_token"
            | "save_to_storage_with_token"
            | "stale_snapshot_save" => {
                repo.save_to_storage("backfilled-plain", &caps).await.unwrap()
            }
            "update_capabilities_no_token" | "update_capabilities_with_token" => {
                repo.update_capabilities("backfilled-plain", caps).await.unwrap()
            }
            "register_with_owner_and_token" => {
                repo.register_with_owner_and_token(
                    "backfilled-plain".into(),
                    caps,
                    "85020",
                    "session-token-preserve",
                )
                .await
                .unwrap()
            }
            _ => unreachable!(),
        }

        let exec_sqls = recorder.exec_sqls.lock().unwrap().clone();
        assert_eq!(exec_sqls.len(), 1, "{label}: expected one UPDATE statement");
        assert!(
            !exec_sqls[0].contains("agent_code = ?"),
            "{label}: UPDATE must omit dedicated agent_code column when caps.agent_code is None: {}",
            exec_sqls[0],
        );
        assert!(
            !exec_sqls[0].contains("'$.agent_code'"),
            "{label}: UPDATE JSON_SET must omit $.agent_code when caps.agent_code is None: {}",
            exec_sqls[0],
        );
        let expect_token_clause = matches!(
            label,
            "register_with_owner_and_token"
                | "register_warm_with_token"
                | "save_to_storage_with_token"
                | "update_capabilities_with_token"
                | "stale_snapshot_save"
        );
        assert_eq!(
            exec_sqls[0].contains("session_token = ?"),
            expect_token_clause,
            "{label}: unexpected session_token clause presence in {}",
            exec_sqls[0],
        );

        let rows = db
            .query(DbStatement::new(
                "SELECT agent_code, bot_info FROM bcs_bots WHERE bot_uuid='backfilled-plain'",
            ))
            .await
            .unwrap();
        assert_eq!(
            rows[0].get_string("agent_code").unwrap().as_deref(),
            Some("agent-keep"),
            "{label}: dedicated agent_code column must not be cleared",
        );
        let raw_info: serde_json::Value =
            serde_json::from_str(&rows[0].get_string("bot_info").unwrap().unwrap()).unwrap();
        assert_eq!(
            raw_info["agent_code"], "agent-keep",
            "{label}: legacy bot_info.$.agent_code must remain in sync",
        );
        assert_eq!(
            raw_info["custom_sibling"]["keep"], true,
            "{label}: conditional JSON_SET must preserve unrelated sibling keys",
        );
        assert_eq!(raw_info["summary"], summary);
        assert_eq!(
            repo.find_agent_registration("agent-keep").await.unwrap().unwrap().bot_id,
            "backfilled-plain",
            "{label}: column lookup must still resolve bot",
        );
        let bots = repo.query_agent_bots(&query).await.unwrap();
        assert_eq!(bots.len(), 1, "{label}: query_agent_bots must still resolve bot");
        assert_eq!(bots[0].bot.bot_id, "backfilled-plain");
        assert_eq!(bots[0].agent_code, "agent-keep");
        assert_eq!(
            repo.try_get("backfilled-plain").await.unwrap().unwrap().capabilities.agent_code.as_deref(),
            Some("agent-keep"),
            "{label}: cached/loaded capabilities must keep agent_code",
        );
    }
}

#[tokio::test]
async fn multiple_mappings_conflict_with_one_bounded_query() {
    let (db, count, repo) = fixture().await;
    for index in 0..25 {
        insert(db.as_ref(), &format!("bot-{index}"), "agent-001", &bcs_config::resolve_env_str()).await;
    }
    assert!(matches!(repo.find_agent_registration("agent-001").await, Err(ServiceError::Conflict(_))));
    assert_eq!(count.queries.load(Ordering::SeqCst), 1);
    assert_eq!(count.rows.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn legacy_binding_metadata_and_unaffiliated_bots_have_explicit_projection() {
    let (db, _, repo) = fixture().await;
    let env = bcs_config::resolve_env_str();
    insert(db.as_ref(), "bot-001", "agent-001", &env).await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_id=NULL,provider_bot_ref=NULL")).await.unwrap();
    let bot = repo.find_agent_registration("agent-001").await.unwrap().unwrap();
    assert!(bot.provider_id.is_none() && bot.provider_bot_ref.is_none());
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref,disabled) VALUES ('bot-001',?,'legacy-provider','legacy-ref',1)", vec![env.into()],
    )).await.unwrap();
    let bot = repo.find_agent_registration("agent-001").await.unwrap().unwrap();
    assert_eq!(bot.provider_id.as_deref(), Some("legacy-provider"));
    assert_eq!(bot.provider_bot_ref.as_deref(), Some("legacy-ref"));
}

#[tokio::test]
async fn read_and_decode_failures_are_not_absence_and_do_not_expose_row_secrets() {
    let (db, _, repo) = fixture().await;
    insert(db.as_ref(), "bot-001", "agent-001", &bcs_config::resolve_env_str()).await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET bot_info='must-not-escape'")).await.unwrap();
    let error = repo.find_agent_registration("agent-001").await.unwrap_err();
    assert!(matches!(error, ServiceError::InternalError(_)));
    assert!(!error.to_string().contains("must-not-escape"));
    db.execute(DbStatement::new("DROP TABLE bcs_bots")).await.unwrap();
    assert!(matches!(repo.find_agent_registration("agent-001").await, Err(ServiceError::InternalError(_))));
}

#[tokio::test]
async fn corrupt_registration_metadata_fails_closed() {
    let (db, _, repo) = fixture().await;
    insert(db.as_ref(), "bot-001", "agent-001", &bcs_config::resolve_env_str()).await;
    for info in ["[]", "42", r#"{"summary":7}"#] {
        db.execute(DbStatement::with_params("UPDATE bcs_bots SET bot_info=?", vec![info.into()])).await.unwrap();
        assert!(matches!(repo.find_agent_registration("agent-001").await, Err(ServiceError::InternalError(_))));
    }
    db.execute(DbStatement::new("UPDATE bcs_bots SET bot_info='{}',provider_bot_ref=NULL")).await.unwrap();
    assert!(matches!(repo.find_agent_registration("agent-001").await, Err(ServiceError::InternalError(_))));
}

struct MismatchedIdentityRow { matched: bcs_db_api::DbValue }

#[async_trait]
impl DbPlugin for MismatchedIdentityRow {
    async fn query(&self, _: DbStatement) -> DbResult<Vec<DbRow>> {
        Ok(vec![DbRow::new(std::collections::BTreeMap::from([
            ("bot_uuid".into(), "bot-001".into()),
            ("matched_agent_code".into(), self.matched.clone()),
            ("bot_info".into(), r#"{"summary":"ok"}"#.into()),
            ("name".into(), "Bot".into()),
            ("provider_id".into(), bcs_db_api::DbValue::Null),
            ("provider_bot_ref".into(), bcs_db_api::DbValue::Null),
            ("legacy_provider_id".into(), bcs_db_api::DbValue::Null),
            ("legacy_provider_bot_ref".into(), bcs_db_api::DbValue::Null),
        ]))])
    }
    async fn execute(&self, _: DbStatement) -> DbResult<DbExecuteResult> { panic!("read only") }
    async fn transaction(&self, _: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> { panic!("read only") }
    async fn health_check(&self) -> DbResult<DbHealth> { Ok(DbHealth::healthy()) }
}

#[tokio::test]
async fn null_or_case_mismatched_column_identity_fails_closed() {
    for matched in [bcs_db_api::DbValue::Null, "AGENT-001".into()] {
        let repo = PersistentBotRepo::new(Arc::new(MismatchedIdentityRow { matched }));
        assert!(matches!(repo.find_agent_registration("agent-001").await, Err(ServiceError::InternalError(_))));
    }
}

#[tokio::test]
async fn actor_static_and_implicit_identity_reads_are_bounded() {
    use bcs_service_api::types::agent_registration::AgentBotQuery;
    let (db,count,repo)=fixture().await;
    db.execute(DbStatement::with_params("UPDATE bcs_providers SET config = ?", vec![r#"{"downlink":{"auth_mode":"agentpass"}}"#.into()])).await.unwrap();
    for i in 0..25 { insert(db.as_ref(),&format!("bot-{i:02}"),"parent",&bcs_config::resolve_env_str()).await; }
    db.execute(DbStatement::new("UPDATE bcs_bots SET session_token='static' WHERE bot_uuid='bot-00'")).await.unwrap();
    let mut query=AgentBotQuery { agent_code:"parent".into(),bot_uuid:Some("bot-00".into()),
        provider_id:None,cursor:None,limit:1,implicit_only:false };
    assert_eq!(repo.query_agent_bots(&query).await.unwrap().len(),1);
    assert_eq!(count.queries.load(Ordering::SeqCst),1);
    assert_eq!(count.rows.load(Ordering::SeqCst),1);
    assert!(repo.lookup_bot_token("static",Some("bot-00")).await.unwrap().is_some());
    assert_eq!(count.queries.load(Ordering::SeqCst),2);
    assert_eq!(count.rows.load(Ordering::SeqCst),2);
    query.bot_uuid=None;query.implicit_only=true;query.limit=2;
    assert_eq!(repo.query_agent_bots(&query).await.unwrap().len(),2);
    assert_eq!(count.queries.load(Ordering::SeqCst),3);
    assert_eq!(count.rows.load(Ordering::SeqCst),4);
}

#[tokio::test]
async fn pending_ws_token_lookup_has_bounded_reads_and_no_writes() {
    let (_db, count, repo) = fixture().await;
    let token = repo.connect_or_promote_streaming("pending".into()).await.unwrap();
    count.queries.store(0, Ordering::SeqCst);
    count.rows.store(0, Ordering::SeqCst);
    assert!(repo.lookup_bot_token(&token, None).await.unwrap().is_some());
    assert_eq!(count.queries.load(Ordering::SeqCst), 2);
    assert_eq!(count.rows.load(Ordering::SeqCst), 0);
    assert!(repo.lookup_bot_token("unknown", None).await.unwrap().is_none());
    assert_eq!(count.queries.load(Ordering::SeqCst), 3);
    repo.disconnect_streaming("pending").await;
    assert!(repo.lookup_bot_token(&token, None).await.unwrap().is_some());
    assert_eq!(count.queries.load(Ordering::SeqCst), 5);
}

#[tokio::test]
async fn registered_bot_ids_are_environment_scoped_and_batched() {
    let (db, count, repo) = fixture().await;
    let env = bcs_config::resolve_env_str();
    insert(db.as_ref(), "offline", "a", &env).await;
    insert(db.as_ref(), "elsewhere", "b", &format!("{env}-other")).await;
    insert(db.as_ref(), "person", "c", &env).await;
    db.execute(DbStatement::new(
        "UPDATE bcs_bots SET actor_kind='human' WHERE bot_uuid='person'",
    ))
    .await
    .unwrap();
    let mut ids = vec!["elsewhere".into(), "person".into(), "offline".into()];
    ids.extend((0..98).map(|i| format!("missing-{i}")));
    assert!(repo.registered_bot_ids(&[]).await.unwrap().is_empty());
    assert_eq!(
        repo.registered_bot_ids(&ids).await.unwrap(),
        ["offline".to_string()].into()
    );
    assert_eq!(count.queries.load(Ordering::SeqCst), 2);
    assert_eq!(count.rows.load(Ordering::SeqCst), 1);
}

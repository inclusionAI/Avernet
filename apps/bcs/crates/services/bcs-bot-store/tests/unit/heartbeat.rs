use super::*;
use bcs_db_local::LocalSqliteDbPlugin;

async fn database() -> Arc<dyn DbPlugin> {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new(
        "CREATE TABLE bcs_bots (agent_card TEXT,
                connection_mode TEXT DEFAULT 'plugin',
            bot_uuid TEXT NOT NULL, name TEXT, bot_info TEXT, session_token TEXT,
            created_by TEXT, visibility TEXT, status TEXT NOT NULL DEFAULT 'online',
            actor_kind TEXT NOT NULL DEFAULT 'bot', is_deleted INTEGER NOT NULL DEFAULT 0,
            agent_code TEXT DEFAULT NULL, env TEXT NOT NULL, registered_at TEXT,
            updated_at TEXT, PRIMARY KEY (bot_uuid, env)
        )",
    )).await.unwrap();
    // Registration seeds its dedicated policy in the same transaction.
    db.execute(DbStatement::new(
        "CREATE TABLE permission_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT NOT NULL,
            env TEXT NOT NULL, name TEXT NOT NULL DEFAULT 'default',
            description TEXT, rules_template TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1, digest TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active', created_by TEXT NOT NULL,
            updated_by TEXT,
            gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )",
    )).await.unwrap();
    db.execute(DbStatement::new(
        "CREATE UNIQUE INDEX uk_profile_bot_env_default ON permission_profiles(
            bot_id, env, is_default,
            CASE WHEN is_default=0 AND name='bot_policy' THEN 1 ELSE 0 END
        ) WHERE status = 'active'",
    )).await.unwrap();
    db
}

fn repository(db: Arc<dyn DbPlugin>) -> PersistentBotRepo {
    PersistentBotRepo::with_sql_flavor(db, DbSqlFlavor::Sqlite)
}

async fn register(repo: &PersistentBotRepo) {
    repo.register_with_owner_and_token(
        "heartbeat-bot".into(),
        BotCapabilities {
            name: Some("Database Helper".into()),
            summary: Some("Static SQL expertise".into()),
            skills: vec![Skill::new("sql")],
            visibility: "public".into(),
            ..Default::default()
        },
        "owner", "heartbeat-token",
    ).await.unwrap();
}

#[tokio::test]
async fn heartbeat_renews_registration_without_cache_or_retained_payload() {
    let repo = repository(database().await);
    register(&repo).await;
    // Renewal applies repeatedly, not only to newly registered bots.
    for _ in 0..2 {
        repo.bots.write().await.get_mut("heartbeat-bot").unwrap().last_heartbeat =
            Instant::now() - BOT_EXPIRY - Duration::from_secs(1);
        assert!(repo.list_active().await.is_empty());
        assert!(repo.update_status("heartbeat-bot").await);
        assert_eq!(repo.list_active().await.len(), 1);
        assert!(!repo.bots.read().await["heartbeat-bot"].is_expired());
    }
    let bot = repo.get("heartbeat-bot").await.unwrap();
    assert!(serde_json::to_value(bot).unwrap().get("dynamic_status").is_none());
    assert!(!repo.update_status("unknown").await);
    assert!(!repo.bots.read().await.contains_key("unknown"));
    assert!(repo.discover("ephemeral-only-marker").await.is_empty());
    assert_eq!(repo.discover("Static SQL").await.len(), 1);
    assert_eq!(repo.find_by_skills(&["sql"]).await.len(), 1);
}

#[tokio::test]
async fn database_fallback_and_reconnect_do_not_read_status_cache() {
    let db = database().await;
    register(&repository(db.clone())).await;
    let cold = repository(db);
    let bot = cold.try_get("heartbeat-bot").await.unwrap().unwrap();
    assert_eq!(bot.capabilities.name.as_deref(), Some("Database Helper"));
    assert!(!cold.is_connected("heartbeat-bot").await);
    let (bot_id, token) = cold.reconnect_streaming("heartbeat-token".into()).await.unwrap();
    assert_eq!(bot_id, "heartbeat-bot");
    assert_eq!(token, "heartbeat-token");
    assert!(cold.is_connected(&bot_id).await);
    assert!(!cold.bots.read().await[&bot_id].is_expired());
    assert!(serde_json::to_value(cold.get(&bot_id).await.unwrap()).unwrap().get("dynamic_status").is_none());
}

#[tokio::test]
async fn deleted_bot_name_backfill_does_not_read_status_cache() {
    let db = database().await;
    let repo = repository(db.clone());
    register(&repo).await;
    assert!(repo.soft_delete("heartbeat-bot").await);
    let cold = repository(db);
    assert!(cold.get("heartbeat-bot").await.is_none());
    let bot = cold.get_including_deleted("heartbeat-bot").await.unwrap();
    assert_eq!(bot.capabilities.name.as_deref(), Some("Database Helper"));
}

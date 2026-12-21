//! Same-token reconnect recovers a STALE (heartbeat-expired) streaming slot.
//!
//! Failure shape observed in the preprod WS fleet: when a Bot's token is
//! revoked/recycled (or its transport half-opened) the old streaming slot
//! lingers until the dead socket's own cleanup runs — and nothing in
//! production guarantees that ever happens. Refusing the new same-token
//! socket with `already_connected` then wedges the Bot offline forever.
//! Once the occupying connection's heartbeat has expired, that transport
//! can no longer prove liveness, so the very Bot the token resolves to must
//! be able to recover its slot. A LIVE connection (fresh heartbeat) is
//! still never displaced. The displaced socket's late cleanup is
//! ownership-guarded at the WS layer (`disconnect_owned`) and cannot delete
//! the newer connection.

use super::*;
use bcs_db_local::LocalSqliteDbPlugin;
use std::time::{Duration, Instant};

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
    db
}

fn repository(db: Arc<dyn DbPlugin>) -> PersistentBotRepo {
    PersistentBotRepo::with_sql_flavor(db, DbSqlFlavor::Sqlite)
}

#[tokio::test]
async fn persistent_live_streaming_slot_still_refuses_duplicate_same_token_reconnect() {
    let repo = repository(database().await);
    repo.register_with_owner_and_token(
        "live-db-bot".into(),
        BotCapabilities::default(),
        "owner",
        "live-db-token",
    )
    .await
    .unwrap();

    let (bot_id, token) = repo
        .reconnect_streaming("live-db-token".into())
        .await
        .unwrap();
    assert_eq!(bot_id, "live-db-bot");
    assert!(repo.is_connected("live-db-bot").await);

    assert!(repo.reconnect_streaming(token).await.is_err());
}

#[tokio::test]
async fn persistent_same_token_reconnect_recovers_heartbeat_expired_streaming_slot() {
    let repo = repository(database().await);
    repo.register_with_owner_and_token(
        "zombie-db-bot".into(),
        BotCapabilities::default(),
        "owner",
        "zombie-db-token",
    )
    .await
    .unwrap();

    let (bot_id, token) = repo
        .reconnect_streaming("zombie-db-token".into())
        .await
        .unwrap();
    assert_eq!(bot_id, "zombie-db-bot");
    assert!(repo.is_connected("zombie-db-bot").await);

    repo.bots.write().await.get_mut("zombie-db-bot").unwrap().last_heartbeat =
        Instant::now() - BOT_EXPIRY - Duration::from_secs(1);

    let (bot_id, recovered_token) = repo
        .reconnect_streaming("zombie-db-token".into())
        .await
        .unwrap();
    assert_eq!(bot_id, "zombie-db-bot");
    assert_eq!(recovered_token, token);
    assert!(repo.is_connected("zombie-db-bot").await);
}

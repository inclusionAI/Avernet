//! Same-token reconnect recovers a STALE (heartbeat-expired) streaming slot.
//!
//! Companion of `tests/unit/reconnect_takeover.rs` covering the memory-side
//! store; included from the memory module so the fixture can age the
//! heartbeat the same way the persistent-side sibling does.

use super::*;

#[tokio::test]
async fn memory_live_streaming_slot_still_refuses_duplicate_same_token_reconnect() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token(
        "live-bot".into(),
        BotCapabilities::default(),
        "owner",
        "live-token",
    )
    .await
    .unwrap();

    let (bot_id, token) = repo
        .reconnect_streaming("live-token".into())
        .await
        .unwrap();
    assert_eq!(bot_id, "live-bot");
    assert!(repo.is_connected("live-bot").await);

    // The occupying connection is LIVE (fresh heartbeat): the duplicate
    // same-token reconnect keeps the historical refusal contract instead of
    // displacing a healthy connection.
    assert!(repo.reconnect_streaming(token).await.is_err());
}

#[tokio::test]
async fn memory_same_token_reconnect_recovers_heartbeat_expired_streaming_slot() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token(
        "zombie-bot".into(),
        BotCapabilities::default(),
        "owner",
        "zombie-token",
    )
    .await
    .unwrap();

    let (bot_id, token) = repo
        .reconnect_streaming("zombie-token".into())
        .await
        .unwrap();
    assert_eq!(bot_id, "zombie-bot");
    assert!(repo.is_connected("zombie-bot").await);

    // The zombie shape: the occupying socket stops heartbeating (revoked
    // token / dead transport) until its registration expires.
    repo.bots.write().await.get_mut("zombie-bot").unwrap().last_heartbeat =
        Instant::now() - BOT_EXPIRY - Duration::from_secs(1);

    // The very Bot the token resolves to must be able to recover its slot.
    let (bot_id, recovered_token) = repo
        .reconnect_streaming("zombie-token".into())
        .await
        .unwrap();
    assert_eq!(bot_id, "zombie-bot");
    assert_eq!(recovered_token, token);
    assert!(repo.is_connected("zombie-bot").await);
    assert!(!repo.bots.read().await["zombie-bot"].is_expired());
}


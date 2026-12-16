use std::sync::Arc;

use bcs_bot_store::{MemoryA2aCatalogRepo, MemoryBotRepo};
use bcs_service_api::port::repo::a2a_bot::A2aCatalogRepoPort;
use bcs_service_api::types::bot_profile::{AvatarChange, ExistingProfileUpdate};
use bcs_service_api::{BotCapabilities, BotRepoPort};
use serde_json::json;

#[tokio::test]
async fn reads_persisted_card_and_empty_labels_without_exposing_management() {
    let directory = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(directory.path().into()));
    bots.create_registration_if_absent(
        "memory-card".into(),
        BotCapabilities {
            name: Some("Memory Card".into()),
            summary: Some("Original".into()),
            ..Default::default()
        },
        "owner",
        "memory-card-token",
    )
    .await
    .unwrap();
    bots.create_registration_if_absent(
        "plain-card".into(),
        BotCapabilities { name: Some("Plain Bot".into()), ..Default::default() },
        "owner", "plain-card-token",
    ).await.unwrap();
    let catalog = MemoryA2aCatalogRepo::new(bots.clone(), bcs_config::resolve_env_str());
    let empty = catalog
        .catalog_snapshot("memory-card")
        .await
        .unwrap()
        .unwrap();
    assert_eq!(empty.agent_card, None);
    assert!(empty.catalog_labels.as_map().is_empty());
    assert!(catalog.catalog_snapshot("missing").await.unwrap().is_none());

    let full_card = json!({"name":"Memory Card","description":"Generated", "version":"1.0.0",
        "supportedInterfaces":[{"url":"https://example.org/a2a/rpc","protocolBinding":"JSONRPC","tenant":"memory-card"}],
        "capabilities":{"streaming":true}});
    bots.update_profile_existing(
        "memory-card",
        ExistingProfileUpdate {
            capabilities: BotCapabilities {
                name: Some("Memory Card".into()),
                summary: Some("Generated".into()),
                ..Default::default()
            },
            avatar: AvatarChange::Keep,
            agent_card: Some(full_card.clone()),
        },
    )
    .await
    .unwrap();
    let stored = catalog
        .catalog_snapshot("memory-card")
        .await
        .unwrap()
        .unwrap();
    assert_eq!(stored.agent_card, Some(full_card.clone()));
    bcs_test_support::contract::a2a_bot::a2a_catalog_repo_port_contract_tests(
        &catalog, "missing", "plain-card", "memory-card",
        &Default::default(), &Default::default(), &full_card,
    ).await;
    assert!(stored.catalog_labels.as_map().is_empty());
}

#[tokio::test]
async fn corrupted_profile_or_non_object_card_fails_closed() {
    let directory = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(directory.path().into()));
    bots.create_registration_if_absent(
        "damaged".into(),
        BotCapabilities {
            name: Some("Damaged".into()),
            ..Default::default()
        },
        "owner",
        "damaged-token",
    )
    .await
    .unwrap();
    let catalog = MemoryA2aCatalogRepo::new(bots, bcs_config::resolve_env_str());
    let path = directory.path().join("damaged").join("bot.json");
    let mut stored: serde_json::Value =
        serde_json::from_slice(&tokio::fs::read(&path).await.unwrap()).unwrap();
    stored["agent_card"] = json!("bad-card");
    tokio::fs::write(&path, serde_json::to_vec(&stored).unwrap())
        .await
        .unwrap();
    assert!(catalog.catalog_snapshot("damaged").await.is_err());
    tokio::fs::write(&path, b"{broken").await.unwrap();
    assert!(catalog.catalog_snapshot("damaged").await.is_err());
}

#[tokio::test]
async fn ephemeral_registry_bot_without_disk_profile_still_has_generic_catalog_snapshot() {
    let directory = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(directory.path().into()));
    bots.register(
        "ephemeral".into(),
        BotCapabilities {
            name: Some("Ephemeral".into()),
            summary: Some("No committed Card".into()),
            ..Default::default()
        },
    )
    .await
    .unwrap();
    let catalog = MemoryA2aCatalogRepo::new(bots, bcs_config::resolve_env_str());
    let snapshot = catalog
        .catalog_snapshot("ephemeral")
        .await
        .unwrap()
        .unwrap();
    assert!(snapshot.agent_card.is_none());
    assert!(snapshot.catalog_labels.as_map().is_empty());
}

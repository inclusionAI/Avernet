use bcs_bot_store::MemoryBotRepo;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{BotPolicyFact, PolicyChange, PolicyWrite};
use bcs_service_api::types::bot_profile::{AvatarChange, ExistingProfileUpdate, ProfileWrite};
use bcs_service_api::{BotCapabilities, BotRepoPort};

#[tokio::test]
async fn conformance_bot_policy_memory() {
    use bcs_test_support::contract::repo::bot_policy::bot_policy_repo_port_contract_tests;
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token("b".into(), BotCapabilities {
        name:Some("B".into()), visibility:"protected".into(), ..Default::default()
    },"alice","fixture").await.unwrap();
    bot_policy_repo_port_contract_tests(&repo,"b").await;
}

fn read_record(dir: &tempfile::TempDir, id: &str) -> serde_json::Value {
    let bytes = std::fs::read(dir.path().join(id).join("bot.json")).unwrap();
    serde_json::from_slice(&bytes).unwrap()
}

fn registration(id: &str, visibility: &str) -> BotCapabilities {
    BotCapabilities {
        name: Some(id.into()),
        visibility: visibility.into(),
        ..Default::default()
    }
}

#[tokio::test]
async fn plain_register_seeds_before_first_admission_and_never_reseeds_on_reconnect() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    for (id, first, later, granted) in [("visible", "public", "protected", true), ("closed", "protected", "public", false)] {
        repo.register(id.into(), registration(id, first)).await.unwrap();
        let expected = vec![BotPolicyFact { id: id.into(), granted }];
        assert_eq!(repo.facts(&[id.into()]).await.unwrap(), expected);
        repo.register(id.into(), registration(id, later)).await.unwrap();
        assert_eq!(repo.facts(&[id.into()]).await.unwrap(), expected);
        assert!(!repo.has_been_onboarded(id).await);
        repo.update_capabilities(id, registration(id, later)).await.unwrap();
        let restarted = MemoryBotRepo::with_base_dir(dir.path().into());
        assert_eq!(restarted.facts(&[id.into()]).await.unwrap(), expected);
    }
}

#[tokio::test]
async fn first_patch_false_and_repeated_gets_do_not_rewrite() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token(
        "revoke-first".into(),
        registration("revoke-first", "public"),
        "owner",
        "tok",
    )
    .await
    .unwrap();

    // PATCH arrives before any GET: the explicit false wins over the seed.
    assert_eq!(
        repo.save(&PolicyChange {
            id: "revoke-first".into(),
            actor: "alice".into(),
            value: false,
        })
        .await
        .unwrap(),
        PolicyWrite::Saved(false),
    );
    let patched = std::fs::read(dir.path().join("revoke-first/bot.json")).unwrap();
    assert_eq!(repo.ensure("revoke-first").await.unwrap(), PolicyWrite::Saved(false));
    assert_eq!(repo.ensure("revoke-first").await.unwrap(), PolicyWrite::Saved(false));
    assert_eq!(
        std::fs::read(dir.path().join("revoke-first/bot.json")).unwrap(),
        patched,
        "an existing policy GET never rewrites revision, digest or bytes",
    );
    assert_eq!(
        repo.facts(&["revoke-first".into()]).await.unwrap(),
        vec![BotPolicyFact { id: "revoke-first".into(), granted: false }],
    );
}

#[tokio::test]
async fn policy_and_visibility_do_not_change_each_other_or_sibling_fields() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token(
        "fanout".into(),
        registration("fanout", "public"),
        "owner",
        "fanout-token",
    )
    .await
    .unwrap();
    assert_eq!(repo.ensure("fanout").await.unwrap(), PolicyWrite::Saved(true));
    assert_eq!(
        repo.update_avatar_existing("fanout", AvatarChange::Set("https://example.test/a.png".into()))
            .await
            .unwrap(),
        ProfileWrite::Updated,
    );
    assert_eq!(
        repo.update_profile_existing("fanout", ExistingProfileUpdate {
            agent_card: Some(serde_json::json!({"name": "card", "version": 3})),
            capabilities: BotCapabilities { name: Some("Renamed".into()), ..Default::default() },
            avatar: AvatarChange::Keep,
        })
        .await
        .unwrap(),
        ProfileWrite::Updated,
    );

    // Visibility moves never recompute the stored boolean.
    repo.update_visibility("fanout", "private").await.unwrap();
    assert_eq!(repo.ensure("fanout").await.unwrap(), PolicyWrite::Saved(true));
    repo.update_visibility("fanout", "public").await.unwrap();
    assert_eq!(repo.facts(&["fanout".into()]).await.unwrap()[0].granted, true);
    assert_eq!(
        repo.save(&PolicyChange {
            id: "fanout".into(),
            actor: "alice".into(),
            value: false,
        })
        .await
        .unwrap(),
        PolicyWrite::Saved(false),
    );
    repo.update_visibility("fanout", "public").await.unwrap();
    assert!(
        !repo.facts(&["fanout".into()]).await.unwrap()[0].granted,
        "visibility after an explicit false never re-grants",
    );

    let record = read_record(&dir, "fanout");
    assert_eq!(record["token"], "fanout-token");
    assert_eq!(record["avatar_url"], "https://example.test/a.png");
    assert_eq!(record["agent_card"]["name"], "card");
    assert_eq!(record["agent_card_revision"], 1);
    assert_eq!(record["visibility"], "public");
    assert_eq!(record["registration_env"], bcs_config::resolve_env_str());
    assert_eq!(
        record["bot_policy"]["rules_template"]["allow_public_workflow_usage"],
        serde_json::json!(false),
    );
}

#[tokio::test]
async fn cold_write_preserves_the_registration_and_foreign_or_corrupt_files_are_not_targets() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token(
        "cold".into(),
        registration("cold", "protected"),
        "owner",
        "cold-token",
    )
    .await
    .unwrap();
    repo.update_avatar_existing("cold", AvatarChange::Set("https://example.test/c.png".into()))
        .await
        .unwrap();
    drop(repo);

    // A cold (evicted/restarted) registration supports save without a GET.
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    assert_eq!(
        repo.save(&PolicyChange { id: "cold".into(), actor: "alice".into(), value: true })
            .await
            .unwrap(),
        PolicyWrite::Saved(true),
    );
    assert_eq!(repo.ensure("cold").await.unwrap(), PolicyWrite::Saved(true));
    let record = read_record(&dir, "cold");
    assert_eq!(record["token"], "cold-token");
    assert_eq!(record["registration_env"], bcs_config::resolve_env_str());
    assert_eq!(record["avatar_url"], "https://example.test/c.png");
    assert_eq!(
        record["bot_policy"]["rules_template"]["allow_public_workflow_usage"],
        serde_json::json!(true),
    );

    // A record for another environment is not a cold registration here.
    let mut foreign = read_record(&dir, "cold");
    foreign["registration_env"] = "other-environment".into();
    foreign["bot_policy"]["env"] = "other-environment".into();
    std::fs::write(dir.path().join("cold/bot.json"), foreign.to_string()).unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    assert!(repo.facts(&["cold".into()]).await.unwrap().is_empty());
    assert_eq!(repo.ensure("cold").await.unwrap(), PolicyWrite::Missing);
    assert_eq!(
        repo.save(&PolicyChange { id: "cold".into(), actor: "alice".into(), value: false })
            .await
            .unwrap(),
        PolicyWrite::Missing,
    );

    // Corrupt policy text is an integrity error, never a silent false.
    let mut corrupt = read_record(&dir, "cold");
    corrupt["registration_env"] = bcs_config::resolve_env_str().into();
    corrupt["bot_policy"]["env"] = bcs_config::resolve_env_str().into();
    corrupt["bot_policy"]["rules_template"]["allow_public_workflow_usage"] =
        serde_json::json!("yes");
    let corrupt_bytes = corrupt.to_string();
    std::fs::write(dir.path().join("cold/bot.json"), &corrupt_bytes).unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    assert!(repo.facts(&["cold".into()]).await.is_err());
    assert!(repo.ensure("cold").await.is_err());
    assert!(repo
        .save(&PolicyChange { id: "cold".into(), actor: "alice".into(), value: false })
        .await
        .is_err());
    assert_eq!(
        std::fs::read(dir.path().join("cold/bot.json")).unwrap(),
        corrupt_bytes.into_bytes(),
        "corrupt data is never rewritten",
    );
}

#[cfg(unix)]
#[tokio::test]
async fn failed_policy_write_keeps_the_old_file_and_memory() {
    use std::os::unix::fs::PermissionsExt;

    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token(
        "blocked".into(),
        registration("blocked", "protected"),
        "owner",
        "blocked-token",
    )
    .await
    .unwrap();
    assert_eq!(repo.ensure("blocked").await.unwrap(), PolicyWrite::Saved(false));
    let record_dir = dir.path().join("blocked");
    let path = record_dir.join("bot.json");
    let before = std::fs::read(&path).unwrap();
    let permissions = std::fs::metadata(&record_dir).unwrap().permissions();
    std::fs::set_permissions(&record_dir, std::fs::Permissions::from_mode(0o555)).unwrap();
    let result = repo
        .save(&PolicyChange { id: "blocked".into(), actor: "alice".into(), value: true })
        .await;
    std::fs::set_permissions(&record_dir, permissions).unwrap();

    assert!(result.is_err());
    assert_eq!(std::fs::read(&path).unwrap(), before);
    assert_eq!(repo.ensure("blocked").await.unwrap(), PolicyWrite::Saved(false));
    assert_eq!(
        repo.facts(&["blocked".into()]).await.unwrap(),
        vec![BotPolicyFact { id: "blocked".into(), granted: false }],
    );
}

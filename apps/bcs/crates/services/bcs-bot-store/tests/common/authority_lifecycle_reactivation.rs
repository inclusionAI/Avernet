//! Shared Provider tombstone reactivation scenarios.
use super::*;
use bcs_service_api::ProviderBotBindingRepoPort;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{
    BotPolicyFact, PolicyChange, PolicyWrite,
};

fn provider_initialization(owner: &str, managers: &[&str], id: &str) -> OwnershipInitialization {
    OwnershipInitialization {
        owner_user_id: owner.into(),
        initial_manager_user_ids: managers.iter().map(|manager| (*manager).into()).collect(),
        mutation: AuthorityMutation {
            mutation_id: id.into(),
            actor: AuthorityActor::Provider { provider_id: "provider-a".into() },
        },
    }
}

pub async fn provider_reactivation_replaces_registration_and_authority(fixture: &Fixture) {
    let mut old_channels = bcs_service_api::BindingChannels::new();
    old_channels.insert(
        "old-channel".into(),
        bcs_service_api::BindingChannel { binding_key: "old-binding".into() },
    );
    let old = provider_record("provider-reactivate", BotConnectionMode::Gateway);
    fixture.provider_repo.create_provider_admin_bot_with_ownership(
        old.clone(),
        BotCapabilities {
            name: Some("Old name".into()),
            summary: Some("old summary".into()),
            domains: vec!["old-domain".into()],
            skills: vec![bcs_service_api::Skill::new("old-skill")],
            scopes: vec!["old-scope".into()],
            binding_channels: Some(old_channels),
            visibility: "protected".into(),
            ..Default::default()
        },
        "old-owner",
        "old-runtime-token",
        provider_initialization("old-owner", &["old-manager"], "reactivate-old-initialize"),
    ).await.expect("create old registration");
    // Pre-retirement authorization: the Owner grants the public-group policy
    // explicitly. Reactivation must NOT inherit this value.
    let policy = bcs_edge_permission_store::DbBotPolicyStore::new(
        fixture.db.clone(),
        fixture.flavor,
        resolve_env(),
    );
    let grant = PolicyChange {
        id: "provider-reactivate".into(),
        actor: "old-owner".into(),
        value: true,
    };
    let old_epoch = policy.registration_epoch(&grant.id).await.unwrap();
    assert_eq!(
        policy.save(&grant).await.unwrap(),
        PolicyWrite::Saved(true),
    );
    seed_pending_transfer(fixture, "provider-reactivate", "human_transfer-target").await;
    fixture.provider_repo.retire_with_authority(ProviderRetire {
        provider_id: "provider-a".into(),
        bot_id: "provider-reactivate".into(),
        provider_bot_ref: "ref-1".into(),
        mutation: retire_mutation_provider("provider-a"),
        expected_branch: ProviderRetireBranch::Metadata,
    }).await.expect("retire old registration");

    // Ordinary strict creation keeps its tombstone conflict contract.
    assert!(fixture.provider_repo.create_provider_bot(
        old.clone(), capabilities(), "someone", "strict-create-token",
    ).await.is_err());

    let mut restored_record = old;
    restored_record.webhook_url = Some("https://new.example.test/webhook".into());
    fixture.provider_repo.restore_provider_bot_with_ownership(
        restored_record,
        BotCapabilities {
            name: Some("New name".into()),
            summary: None,
            domains: vec![],
            skills: vec![],
            scopes: vec![],
            binding_channels: None,
            visibility: "protected".into(),
            ..Default::default()
        },
        "new-owner",
        "new-runtime-token",
        provider_initialization("new-owner", &["new-manager"], "reactivate-new-initialize"),
    ).await.expect("reactivate tombstone");

    let restored = fixture.provider_repo.get_provider_bot("provider-reactivate").await.unwrap().unwrap();
    assert!(!restored.is_deleted);
    assert_eq!(restored.webhook_url.as_deref(), Some("https://new.example.test/webhook"));
    let binding = fixture.provider_repo.get_binding_by_bot_uuid("provider-reactivate").await.unwrap().unwrap();
    assert!(!binding.disabled);
    assert_eq!(binding.webhook_url, restored.webhook_url);
    assert_eq!(fixture.bot_repo.find_bot_by_token("old-runtime-token").await, None);
    assert_eq!(fixture.bot_repo.find_bot_by_token("new-runtime-token").await.as_deref(), Some("provider-reactivate"));

    let rows = fixture.db.query(DbStatement::new(
        "SELECT bot_info, created_by, ownership_version, is_deleted FROM bcs_bots \
         WHERE bot_uuid = 'provider-reactivate'",
    )).await.unwrap();
    assert_eq!(rows[0].get_string("created_by").unwrap().as_deref(), Some("new-owner"));
    assert_eq!(rows[0].get("ownership_version").unwrap().as_i64(), Some(1));
    assert_eq!(rows[0].get("is_deleted").unwrap().as_i64(), Some(0));
    let info: serde_json::Value = serde_json::from_str(&rows[0].get_string("bot_info").unwrap().unwrap()).unwrap();
    assert_eq!(info["name"], "New name");
    assert!(info["summary"].is_null());
    assert_eq!(info["domains"], serde_json::json!([]));
    assert_eq!(info["skills"], serde_json::json!([]));
    assert_eq!(info["scopes"], serde_json::json!([]));
    assert!(info.get("binding_channels").is_none() || info["binding_channels"].is_null());

    for (user, expected) in [
        ("old-owner", None),
        ("old-manager", None),
        ("new-owner", Some(BotAccessRelation::Owner)),
        ("new-manager", Some(BotAccessRelation::Manager)),
    ] {
        assert_eq!(fixture.authority.role(&format!("human_{user}"), "provider-reactivate").await.unwrap(), expected);
    }
    assert!(fixture.profile_port.get_active_default("provider-reactivate", &resolve_env()).await.is_some());
    // Even a retry that now sees the replacement's *current* revision must
    // retain the original authorization epoch. Neither GET nor PATCH may cross.
    assert_eq!(policy.save_at(&grant, old_epoch).await.unwrap(), PolicyWrite::Conflict);
    assert_eq!(policy.ensure_at(&grant.id, old_epoch).await.unwrap(), PolicyWrite::Conflict);
    // The new protected registration initialized its OWN policy value. The
    // old authorized `true` is gone (invalidation + fresh initialization),
    // and the policy row was NOT re-created as a second key.
    assert_eq!(
        policy.facts(&[grant.id.clone()]).await.unwrap(),
        vec![BotPolicyFact {
            id: grant.id,
            granted: false,
        }],
    );
    let transfers = fixture.db.query(DbStatement::new(
        "SELECT COUNT(*) AS c FROM bot_ownership_transfers WHERE bot_id = 'provider-reactivate'",
    )).await.unwrap();
    assert_eq!(transfers[0].get("c").unwrap().as_i64(), Some(0));
}

/// Two full enable -> retire -> same-ID reactivation cycles:
/// true -> false, then false -> true. Each cycle starts from the NEW
/// registration's visibility, reuses the original policy row ID (so no
/// deleted-slot unique-key collision), and any stray runtime reference to
/// that ID stays unusable because the row is still named `bot_policy`.
pub async fn provider_reactivation_toggles_policy_and_keeps_stray_edges_inert(
    fixture: &Fixture,
) {
    use bcs_edge_permission_store::EdgeGrantRepoPort;
    let bot = "provider-toggle";
    let record = provider_record_ref(bot, BotConnectionMode::Plugin, "toggle-ref");
    let mutation = |id: &str| AuthorityMutation {
        mutation_id: id.to_string(),
        actor: AuthorityActor::Provider {
            provider_id: "provider-a".into(),
        },
    };
    let capabilities = |visibility: &str| BotCapabilities {
        name: Some(format!("Toggle {visibility}")),
        visibility: visibility.into(),
        ..Default::default()
    };
    let initialization = |id: &str| OwnershipInitialization {
        owner_user_id: "toggle-owner".into(),
        initial_manager_user_ids: Vec::new(),
        mutation: mutation(id),
    };
    let policy = bcs_edge_permission_store::DbBotPolicyStore::new(
        fixture.db.clone(),
        fixture.flavor,
        resolve_env(),
    );
    let edges = bcs_edge_permission_store::DbEdgeGrantStore::new(
        fixture.db.clone(),
        fixture.flavor,
    );

    // Initial enable: public -> true.
    fixture
        .provider_repo
        .create_provider_admin_bot_with_ownership(
            record.clone(),
            capabilities("public"),
            "toggle-owner",
            "toggle-token-1",
            initialization("toggle-init-1"),
        )
        .await
        .expect("initial registration");
    let seeded = fixture
        .db
        .query(DbStatement::with_params(
            "SELECT id, revision FROM permission_profiles \
             WHERE env = ? AND bot_id = ? AND name = 'bot_policy' \
               AND is_default = 0",
            vec![resolve_env().into(), bot.into()],
        ))
        .await
        .expect("seeded policy");
    assert_eq!(seeded.len(), 1);
    let policy_id: i64 =
        bcs_db_api::db_get_column(&seeded[0], "id").unwrap();
    assert_eq!(policy.facts(&[bot.into()]).await.unwrap()[0].granted, true);

    // Cycle 1: retire (true -> inert) then reactivate as protected -> false.
    fixture
        .provider_repo
        .retire_with_authority(ProviderRetire {
            provider_id: "provider-a".into(),
            bot_id: bot.into(),
            provider_bot_ref: "toggle-ref".into(),
            mutation: mutation("toggle-retire-1"),
            expected_branch: ProviderRetireBranch::Metadata,
        })
        .await
        .expect("retire cycle 1");
    let retired = fixture
        .db
        .query(DbStatement::with_params(
            "SELECT id, revision, status, rules_template, digest \
             FROM permission_profiles WHERE env = ? AND bot_id = ? \
               AND name = 'bot_policy' AND is_default = 0",
            vec![resolve_env().into(), bot.into()],
        ))
        .await
        .expect("retired policy");
    assert_eq!(retired.len(), 1, "the tombstone keeps exactly one row");
    assert_eq!(
        bcs_db_api::db_get_column::<i64>(&retired[0], "id").unwrap(),
        policy_id,
        "retirement keeps the row ID",
    );
    assert_eq!(
        bcs_db_api::db_get_column::<String>(&retired[0], "status")
            .unwrap(),
        "deleted",
    );
    assert_eq!(
        bcs_db_api::db_get_column::<String>(&retired[0], "rules_template")
            .unwrap(),
        "{}",
        "the tombstone is the empty object, never the old keys",
    );
    assert_eq!(
        bcs_db_api::db_get_column::<String>(&retired[0], "digest")
            .unwrap(),
        bcs_edge_permission_store::lifecycle::retired_policy_digest(),
        "the digest is the real SHA-256 of {{}}",
    );
    assert_eq!(
        bcs_db_api::db_get_column::<i64>(&retired[0], "revision").unwrap(),
        2,
    );
    // A stray runtime reference to the old policy ID never surfaces.
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO edge_grants \
             (env, from_id, to_id, grant_kind, grant_ref_id, rules, status, \
              originator_policy_type) \
             VALUES (?, 'stray-actor', ?, 'permission_profile', ?, NULL, \
                     'approved', 'same_as_from')",
            vec![
                resolve_env().into(),
                bot.into(),
                policy_id.into(),
            ],
        ))
        .await
        .expect("stray edge");
    assert!(
        edges
            .list_active_grants("stray-actor", bot, &resolve_env())
            .await
            .is_empty(),
        "a retired policy ID is not a runtime template",
    );

    fixture
        .provider_repo
        .restore_provider_bot_with_ownership(
            record.clone(),
            capabilities("protected"),
            "toggle-owner",
            "toggle-token-2",
            initialization("toggle-init-2"),
        )
        .await
        .expect("reactivate cycle 1");
    assert_eq!(
        policy.facts(&[bot.into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: bot.into(),
            granted: false,
        }],
        "reactivation initializes from the NEW protected registration",
    );
    let reactivated = fixture
        .db
        .query(DbStatement::with_params(
            "SELECT id, revision, status FROM permission_profiles \
             WHERE env = ? AND bot_id = ? AND name = 'bot_policy' \
               AND is_default = 0",
            vec![resolve_env().into(), bot.into()],
        ))
        .await
        .expect("reactivated policy");
    assert_eq!(reactivated.len(), 1, "no duplicate/deleted-slot collision");
    assert_eq!(
        bcs_db_api::db_get_column::<i64>(&reactivated[0], "id").unwrap(),
        policy_id,
        "reactivation reuses the original row ID",
    );
    assert_eq!(
        bcs_db_api::db_get_column::<i64>(&reactivated[0], "revision")
            .unwrap(),
        3,
    );
    assert!(
        edges
            .list_active_grants("stray-actor", bot, &resolve_env())
            .await
            .is_empty(),
        "the reused policy ID remains excluded from runtime grants",
    );

    // Cycle 2: retire (false -> inert) then reactivate as public -> true.
    fixture
        .provider_repo
        .retire_with_authority(ProviderRetire {
            provider_id: "provider-a".into(),
            bot_id: bot.into(),
            provider_bot_ref: "toggle-ref".into(),
            mutation: mutation("toggle-retire-2"),
            expected_branch: ProviderRetireBranch::Metadata,
        })
        .await
        .expect("retire cycle 2");
    fixture
        .provider_repo
        .restore_provider_bot_with_ownership(
            record,
            capabilities("public"),
            "toggle-owner",
            "toggle-token-3",
            initialization("toggle-init-3"),
        )
        .await
        .expect("reactivate cycle 2");
    assert_eq!(
        policy.facts(&[bot.into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: bot.into(),
            granted: true,
        }],
        "the second cycle starts from the new public visibility",
    );
    let final_rows = fixture
        .db
        .query(DbStatement::with_params(
            "SELECT id, revision, status FROM permission_profiles \
             WHERE env = ? AND bot_id = ? AND name = 'bot_policy' \
               AND is_default = 0",
            vec![resolve_env().into(), bot.into()],
        ))
        .await
        .expect("final policy");
    assert_eq!(final_rows.len(), 1);
    assert_eq!(
        bcs_db_api::db_get_column::<i64>(&final_rows[0], "id").unwrap(),
        policy_id,
    );
    assert_eq!(
        bcs_db_api::db_get_column::<i64>(&final_rows[0], "revision")
            .unwrap(),
        5,
    );
    assert!(edges
        .list_active_grants("stray-actor", bot, &resolve_env())
        .await
        .is_empty());
}

pub async fn provider_reactivation_restores_legacy_binding_tombstone(fixture: &Fixture) {
    fixture.bot_repo.create_registration_if_absent(
        "legacy-reactivate".into(), capabilities(), "legacy-owner", "legacy-token",
    ).await.expect("legacy runtime Bot");
    fixture.db.execute(DbStatement::with_params(
        "INSERT INTO bcs_provider_bot_bindings \
         (bot_uuid, env, provider_id, provider_bot_ref, disabled) \
         VALUES ('legacy-reactivate', ?, 'provider-a', 'legacy-ref', 0)",
        vec![resolve_env().as_str().into()],
    )).await.expect("legacy binding");
    fixture.provider_repo.retire_with_authority(ProviderRetire {
        provider_id: "provider-a".into(),
        bot_id: "legacy-reactivate".into(),
        provider_bot_ref: "legacy-ref".into(),
        mutation: retire_mutation_provider("provider-a"),
        expected_branch: ProviderRetireBranch::BindingFallback,
    }).await.expect("retire legacy binding");

    fixture.provider_repo.restore_provider_bot_with_ownership(
        BotProviderRecord {
            bot_uuid: "legacy-reactivate".into(), provider_id: "provider-a".into(),
            provider_bot_ref: "legacy-ref".into(), connection_mode: BotConnectionMode::Plugin,
            webhook_url: None, is_deleted: false,
        },
        BotCapabilities { name: Some("Legacy plugin".into()), ..capabilities() },
        "new-owner", "legacy-new-token",
        provider_initialization("new-owner", &[], "legacy-reactivate-initialize"),
    ).await.expect("reactivate legacy tombstone");

    let restored = fixture.provider_repo.get_provider_bot_by_ref("provider-a", "legacy-ref")
        .await.unwrap().unwrap();
    assert_eq!(restored.bot_uuid, "legacy-reactivate");
    assert_eq!(restored.connection_mode, BotConnectionMode::Plugin);
    assert!(!restored.is_deleted);
    assert!(fixture.provider_repo.get_binding_by_bot_uuid("legacy-reactivate").await.unwrap().is_none());
    assert_eq!(fixture.bot_repo.find_bot_by_token("legacy-token").await, None);
    assert_eq!(fixture.bot_repo.find_bot_by_token("legacy-new-token").await.as_deref(), Some("legacy-reactivate"));
    assert_eq!(fixture.authority.role("human_new-owner", "legacy-reactivate").await.unwrap(), Some(BotAccessRelation::Owner));
}

//! Memory-store atomicity pins (bot-authority spec §5.2/§7):
//! Human/Bot survival facts and the authority writes they gate
//! share ONE atomic boundary — the memory twin of the SQL
//! store's in-transaction guards.

use std::sync::Arc;

use bcs_bot_store::MemoryBotRepo;
use bcs_bot_store::memory_authority::{MemoryAuthorityEdgeKind, MemoryAuthorityEdgeStatus};
use bcs_service_api::BotCapabilities;
use bcs_service_api::port::repo::{BotAuthorityRepoPort, BotRepoPort};
use bcs_service_api::core::provider::{ProviderRetire, ProviderRetireBranch};
use bcs_service_api::types::bot_authority::{
    AuthorityActor, AuthorityMutation, ManagerSync, human_actor_id,
};

fn mutation(id: &str, actor: AuthorityActor) -> AuthorityMutation {
    AuthorityMutation {
        mutation_id: id.to_string(),
        actor,
    }
}

fn human_operator(user: &str) -> AuthorityActor {
    AuthorityActor::Human { user_id: user.to_string() }
}

/// Seed `bot` initialized with `owner` as the approved owner and
/// ensure the owner Human actor (spec §3.1 production shape).
async fn seed_owned_bot(repo: &MemoryBotRepo, bot: &str, owner: &str) {
    repo.register(bot.to_string(), BotCapabilities::default())
        .await
        .expect("register fixture bot");
    repo.ensure_human_actor(owner, owner)
        .await
        .expect("ensure owner actor");
    let env = bcs_config::resolve_env_str();
    let mut state = repo.authority_state().write().await;
    state
        .ownership_versions
        .insert((env.clone(), bot.to_string()), 1);
    state.edges.insert(
        (
            env,
            bot.to_string(),
            human_actor_id(owner),
            MemoryAuthorityEdgeKind::Owner,
        ),
        (MemoryAuthorityEdgeStatus::Approved, 0),
    );
}

async fn grant_manager(repo: &MemoryBotRepo, bot: &str, manager: &str) {
    repo.ensure_human_actor(manager, manager)
        .await
        .expect("ensure manager actor");
    repo.authority_state().write().await.edges.insert(
        (
            bcs_config::resolve_env_str(),
            bot.to_string(),
            human_actor_id(manager),
            MemoryAuthorityEdgeKind::Manager,
        ),
        (MemoryAuthorityEdgeStatus::Approved, 0),
    );
}

/// spec §7: the operator's edge is re-verified inside the
/// retirement's atomic span — a revoked manager can neither
/// tombstone nor audit, and the already-tombstoned retry stays
/// idempotent (never a second audit).
#[tokio::test]
async fn memory_retirement_rechecks_the_operator_edge_in_transaction() {
    let repo = Arc::new(MemoryBotRepo::new());
    seed_owned_bot(&repo, "bot_mem_r1", "own").await;
    grant_manager(&repo, "bot_mem_r1", "alice").await;

    // Revoke alice BEFORE the retirement command: any stale
    // application-time check would still have passed.
    repo.authority_state().write().await.edges.insert(
        (
            bcs_config::resolve_env_str(),
            "bot_mem_r1".to_string(),
            human_actor_id("alice"),
            MemoryAuthorityEdgeKind::Manager,
        ),
        (MemoryAuthorityEdgeStatus::Revoked, 0),
    );

    let outcome = repo
        .retire_with_authority(
            "bot_mem_r1",
            mutation("retire_a1", human_operator("alice")),
        )
        .await;
    assert!(
        matches!(
            outcome,
            Err(bcs_service_api::ServiceError::Forbidden(_))
        ),
        "a revoked operator gets 403, got {outcome:?}"
    );
    assert!(
        repo.get("bot_mem_r1").await.is_some(),
        "a revoked operator must never tombstone"
    );

    let changed = repo
        .retire_with_authority(
            "bot_mem_r1",
            mutation("retire_a2", human_operator("own")),
        )
        .await
        .expect("owner retirement");
    assert!(changed, "owner transition reports changed");

    // Stranger retry on the tombstoned Bot: the idempotent
    // no-op path never demands the operator's edge.
    let again = repo
        .retire_with_authority(
            "bot_mem_r1",
            mutation("retire_a3", human_operator("stranger")),
        )
        .await
        .expect("idempotent retry");
    assert!(!again, "already-tombstoned retry reports no change");

    let audits = repo
        .authority_state()
        .read()
        .await
        .audit
        .iter()
        .filter(|row| row.action == "retire")
        .count();
    assert_eq!(audits, 1, "exactly one retire audit row");
}

/// Two racing retirements with DISTINCT mutation ids serialize
/// on the write span's in-span liveness re-check: exactly one
/// reports changed, exactly one retire audit commits.
#[tokio::test]
async fn concurrent_memory_retirement_reports_one_change_and_one_audit() {
    let repo = Arc::new(MemoryBotRepo::new());
    seed_owned_bot(&repo, "bot_mem_race", "own").await;

    // Hold the authority write guard: both retirements
    // complete their pre-reads, then queue on the guard — the
    // deterministic pre-fix race window.
    let guard = repo.authority_state().write().await;
    let first = {
        let repo = repo.clone();
        tokio::spawn(async move {
            repo.retire_with_authority(
                "bot_mem_race",
                mutation("race_a", human_operator("own")),
            )
            .await
        })
    };
    let second = {
        let repo = repo.clone();
        tokio::spawn(async move {
            repo.retire_with_authority(
                "bot_mem_race",
                mutation("race_b", human_operator("own")),
            )
            .await
        })
    };
    // Let both tasks park on the write guard (cooperative
    // scheduling — no clock dependency).
    for _ in 0..16 {
        tokio::task::yield_now().await;
    }
    drop(guard);

    let first = first.await.expect("first joins");
    let second = second.await.expect("second joins");
    let mut changes = vec![
        first.expect("first retires"),
        second.expect("second retires"),
    ];
    changes.sort();
    assert_eq!(
        changes,
        vec![false, true],
        "exactly one racing retirement reports the transition"
    );
    let audits = repo
        .authority_state()
        .read()
        .await
        .audit
        .iter()
        .filter(|row| row.action == "retire")
        .count();
    assert_eq!(audits, 1, "exactly one retire audit row");
}

/// The sync partition reads the Human registry INSIDE the
/// write span: a Human tombstoned while the command queues on
/// the authority guard is filtered out of the applied
/// remainder — never granted a fresh manager edge.
#[tokio::test]
async fn memory_sync_filters_humans_tombstoned_before_the_write_span() {
    let repo = Arc::new(MemoryBotRepo::new());
    seed_owned_bot(&repo, "bot_mem_sync", "own").await;
    grant_manager(&repo, "bot_mem_sync", "ghost").await;

    let guard = repo.authority_state().write().await;
    let sync = {
        let repo = repo.clone();
        tokio::spawn(async move {
            repo.sync_managers(ManagerSync {
                bot_id: "bot_mem_sync".to_string(),
                user_ids: vec![human_actor_id("ghost")],
                mutation: mutation(
                    "sync_a",
                    AuthorityActor::Service { app_id: 7 },
                ),
            })
            .await
        })
    };
    for _ in 0..16 {
        tokio::task::yield_now().await;
    }
    // Tombstone the Human actor while the sync waits on the
    // authority guard (deletion never waits on authority).
    repo.soft_delete(&human_actor_id("ghost")).await;
    drop(guard);

    let change = sync.await.expect("sync joins").expect("sync result");
    assert_eq!(
        (change.added, change.removed, change.total),
        (0, 1, 0),
        "the tombstoned Human is filtered from the remainder (never \
         re-added); the replace then clears their residual edge"
    );
    let approved = repo
        .authority_state()
        .read()
        .await
        .edges
        .iter()
        .any(|(key, (status, _))| {
            key.2 == human_actor_id("ghost")
                && *status == MemoryAuthorityEdgeStatus::Approved
        });
    assert!(
        !approved,
        "no approved edge may leak to a tombstoned Human"
    );
}

/// A runtime version-0 Bot carries no owner/manager register:
/// the ordinary lifecycle delete keeps its legacy contract.
#[tokio::test]
async fn memory_retirement_of_version0_runtime_keeps_working() {
    let repo = Arc::new(MemoryBotRepo::new());
    repo.register("bot_mem_v0".to_string(), BotCapabilities::default())
        .await
        .expect("register runtime bot");

    let changed = repo
        .retire_with_authority(
            "bot_mem_v0",
            mutation("retire_v0", human_operator("11111111")),
        )
        .await
        .expect("version-0 runtime retire");
    assert!(changed);
    let audits = repo
        .authority_state()
        .read()
        .await
        .audit
        .iter()
        .filter(|row| row.action == "retire")
        .count();
    assert_eq!(audits, 1, "exactly one retire audit row");
}

/// Memory parity for the policy lifecycle: retirement makes the policy
/// inert (and strips it from the durable registration), same-ID reactivation
/// starts from the NEW visibility, and the two toggle cycles never inherit
/// the previous value.
#[tokio::test]
async fn memory_retirement_and_reactivation_reset_the_policy() {
    use bcs_bot_store::MemoryProviderStore;
    use bcs_bot_store::provider::MemoryBotProviderStore;
    use bcs_service_api::bot_provider::{BotConnectionMode, BotProviderRecord};
    use bcs_service_api::port::repo::bot_provider::BotProviderRepoPort;
    use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
    use bcs_service_api::types::bot_policy::BotPolicyFact;

    let dir = tempfile::tempdir().unwrap();
    let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let store = MemoryBotProviderStore::new(
        bots.clone(),
        Arc::new(MemoryProviderStore::new()),
    );
    let record = || BotProviderRecord {
        bot_uuid: "policy-toggle".into(),
        provider_id: "provider-a".into(),
        provider_bot_ref: "toggle-ref".into(),
        connection_mode: BotConnectionMode::Plugin,
        webhook_url: None,
        is_deleted: false,
    };
    let init = |id: &str| {
        bcs_service_api::types::bot_authority::OwnershipInitialization {
            owner_user_id: "toggle-owner".into(),
            initial_manager_user_ids: Vec::new(),
            mutation: mutation(
                id,
                AuthorityActor::Provider {
                    provider_id: "provider-a".into(),
                },
            ),
        }
    };
    let caps = |visibility: &str| BotCapabilities {
        name: Some(format!("Toggle {visibility}")),
        visibility: visibility.into(),
        ..Default::default()
    };
    let retire = |id: &str| ProviderRetire {
        provider_id: "provider-a".into(),
        bot_id: "policy-toggle".into(),
        provider_bot_ref: "toggle-ref".into(),
        mutation: mutation(
            id,
            AuthorityActor::Provider {
                provider_id: "provider-a".into(),
            },
        ),
        expected_branch: ProviderRetireBranch::Metadata,
    };

    store
        .create_provider_admin_bot_with_ownership(
            record(),
            caps("public"),
            "toggle-owner",
            "toggle-token-1",
            init("toggle-init-1"),
        )
        .await
        .expect("initial memory registration");
    assert_eq!(
        bots.facts(&["policy-toggle".into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: "policy-toggle".into(),
            granted: true,
        }],
    );

    // true -> false.
    store
        .retire_with_authority(retire("toggle-retire-1"))
        .await
        .expect("retire cycle 1");
    assert!(
        bots.facts(&["policy-toggle".into()]).await.unwrap().is_empty(),
        "a retired Bot contributes no policy fact",
    );
    let retired_file: serde_json::Value = serde_json::from_slice(
        &std::fs::read(dir.path().join("policy-toggle/bot.json")).unwrap(),
    )
    .unwrap();
    assert!(
        retired_file.get("bot_policy").is_none(),
        "retirement strips the policy from the durable registration",
    );
    store
        .restore_provider_bot_with_ownership(
            record(),
            caps("protected"),
            "toggle-owner",
            "toggle-token-2",
            init("toggle-init-2"),
        )
        .await
        .expect("reactivate cycle 1");
    assert_eq!(
        bots.facts(&["policy-toggle".into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: "policy-toggle".into(),
            granted: false,
        }],
        "reactivation seeds from the NEW protected registration",
    );

    // false -> true.
    store
        .retire_with_authority(retire("toggle-retire-2"))
        .await
        .expect("retire cycle 2");
    store
        .restore_provider_bot_with_ownership(
            record(),
            caps("public"),
            "toggle-owner",
            "toggle-token-3",
            init("toggle-init-3"),
        )
        .await
        .expect("reactivate cycle 2");
    assert_eq!(
        bots.facts(&["policy-toggle".into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: "policy-toggle".into(),
            granted: true,
        }],
    );
}

#[tokio::test]
async fn only_authorized_retirement_revokes_the_offline_registration() {
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    let id = "owned-offline";
    seed_owned_bot(&repo, id, "owner").await;
    repo.save_to_storage(id, &BotCapabilities::default()).await.unwrap();
    let cold = MemoryBotRepo::with_base_dir(dir.path().into());
    assert!(repo.retire_with_authority(id, mutation("deny", human_operator("other"))).await.is_err());
    assert!(cold.try_get_for_delivery(id).await.unwrap().is_some());
    assert!(repo.retire_with_authority(id, mutation("retire", human_operator("owner"))).await.unwrap());
    assert!(cold.try_get_for_delivery(id).await.unwrap().is_none());
}

/// Bot-policy lifecycle (public-group plan AC-17): an ordinary retirement
/// leaves exactly one retained policy tombstone, and an ordinary same-ID
/// re-registration reactivates THAT row from the new registration's
/// visibility — never a second policy record, never the old value.
#[tokio::test]
async fn ordinary_reregistration_reuses_the_retained_policy_tombstone() {
    use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
    use bcs_service_api::types::bot_policy::{BotPolicyFact, PolicyWrite};

    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    let env = bcs_config::resolve_env_str();
    repo.register_with_owner_and_token(
        "bot-x".into(),
        BotCapabilities {
            visibility: "public".into(),
            ..Default::default()
        },
        "owner",
        "tok",
    )
    .await
    .expect("first registration");
    assert_eq!(repo.ensure("bot-x").await.unwrap(), PolicyWrite::Saved(true));
    let allocated = repo.profile_state().read().await.next_id_for_check();

    assert!(repo.unregister("bot-x").await, "ordinary retirement");
    repo.register_with_owner_and_token(
        "bot-x".into(),
        BotCapabilities {
            visibility: "protected".into(),
            ..Default::default()
        },
        "owner",
        "tok2",
    )
    .await
    .expect("ordinary same-ID re-registration");

    {
        let profiles = repo.profile_state().read().await;
        assert_eq!(
            profiles.records_for_bot(&env, "bot-x"),
            1,
            "the retained tombstone is reactivated, never duplicated"
        );
        assert_eq!(
            profiles.next_id_for_check(),
            allocated,
            "reactivation reuses the tombstone's row id"
        );
    }
    // The value comes from the NEW registration's visibility; the old grant
    // and the old keys never return.
    assert_eq!(repo.ensure("bot-x").await.unwrap(), PolicyWrite::Saved(false));
    assert_eq!(
        repo.facts(&["bot-x".into()]).await.unwrap(),
        vec![BotPolicyFact {
            id: "bot-x".into(),
            granted: false,
        }]
    );
    let record: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.path().join("bot-x/bot.json")).unwrap())
            .unwrap();
    assert_eq!(
        record["bot_policy"]["rules_template"]["allow_public_workflow_usage"],
        serde_json::json!(false)
    );
}

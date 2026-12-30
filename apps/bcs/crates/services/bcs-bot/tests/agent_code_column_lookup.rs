//! Core-level integration tests for column-authoritative `bcs_bots.agent_code`
//! lookup, `BotCore::protect_provider_identity` enforcement on unbackfilled rows,
//! and non-destructive `bot_info.$.agent_code` preservation on routine UPDATEs.

#[path = "../../bcs-bot-store/tests/support/agent_code_backfill.rs"]
mod agent_code_backfill;

use std::sync::Arc;

use bcs_bot::BotCore;
use bcs_bot_store::{DbProviderStore, PersistentBotRepo};
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_service_api::{BotConnectParams, BotRegistryCoreService, ConnectionKind, ServiceError};

async fn sqlite_core() -> (
    Arc<LocalSqliteDbPlugin>,
    Arc<PersistentBotRepo>,
    BotCore,
) {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .unwrap();
    let repo = Arc::new(PersistentBotRepo::with_sql_flavor(
        db.clone(),
        DbSqlFlavor::Sqlite,
    ));
    let providers = Arc::new(DbProviderStore::sqlite(db.clone()));
    let core = BotCore::with_provider_repos(
        repo.clone(),
        providers.clone(),
        providers.clone(),
        providers.clone(),
    )
    .with_bot_provider_repo(providers);
    (db, repo, core)
}

async fn read_raw_bot_info(db: &dyn DbPlugin, bot_uuid: &str) -> serde_json::Value {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT bot_info FROM bcs_bots WHERE bot_uuid = ?",
            vec![bot_uuid.into()],
        ))
        .await
        .unwrap();
    let raw = rows[0].get_string("bot_info").unwrap().unwrap();
    serde_json::from_str(&raw).unwrap()
}

async fn read_agent_code_col(db: &dyn DbPlugin, bot_uuid: &str) -> Option<String> {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT agent_code FROM bcs_bots WHERE bot_uuid = ?",
            vec![bot_uuid.into()],
        ))
        .await
        .unwrap();
    rows[0].get_string("agent_code").unwrap()
}

#[tokio::test]
async fn non_affiliated_unbackfilled_row_self_heals_via_bot_core_save_to_storage() {
    let (db, _repo, core) = sqlite_core().await;
    let env = bcs_config::resolve_env_str();

    let session_token = uuid::Uuid::new_v4().to_string();

    // Unaffiliated unbackfilled row: dedicated column is NULL, legacy JSON holds agent_code.
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, status, actor_kind, is_deleted, agent_code) \
         VALUES (?, ?, ?, ?, ?, 'online', 'bot', 0, NULL)",
        vec![
            "unaffiliated-legacy".into(),
            env.into(),
            "Unaffiliated Bot".into(),
            r#"{"agent_code":"agent-unaffiliated","summary":"legacy"}"#.into(),
            session_token.as_str().into(),
        ],
    ))
    .await
    .unwrap();

    // Invisible to column-authoritative lookup before heal.
    assert!(core
        .find_agent_registration("agent-unaffiliated")
        .await
        .unwrap()
        .is_none());

    // decode_registry_row returns agent_code = None.
    let mut caps = core
        .load_from_storage("unaffiliated-legacy")
        .await
        .expect("row exists");
    assert_eq!(caps.agent_code, None);

    // Routine UPDATE writes with caps.agent_code == None (connect_bot / save_to_storage / register)
    // must NOT overwrite bot_info.$.agent_code with null.
    let connected = core
        .connect_bot(
            BotConnectParams {
                bot_id: Some("unaffiliated-legacy".into()),
                token: Some(session_token.clone()),
                protocol_version: Some(2),
                client_kind: None,
            },
            ConnectionKind::Streaming,
        )
        .await
        .unwrap();
    assert_eq!(connected.bot_uuid, "unaffiliated-legacy");
    let info_after_connect = read_raw_bot_info(db.as_ref(), "unaffiliated-legacy").await;
    assert_eq!(info_after_connect["agent_code"], "agent-unaffiliated");
    assert_eq!(read_agent_code_col(db.as_ref(), "unaffiliated-legacy").await, None);

    caps.summary = Some("updated-via-save".into());
    core.save_to_storage("unaffiliated-legacy", &caps)
        .await
        .unwrap();
    let info_after_save = read_raw_bot_info(db.as_ref(), "unaffiliated-legacy").await;
    assert_eq!(info_after_save["agent_code"], "agent-unaffiliated");
    assert_eq!(info_after_save["summary"], "updated-via-save");
    assert_eq!(read_agent_code_col(db.as_ref(), "unaffiliated-legacy").await, None);

    caps.summary = Some("updated-via-register".into());
    core.register("unaffiliated-legacy".into(), caps.clone())
        .await
        .unwrap();
    let info_after_register = read_raw_bot_info(db.as_ref(), "unaffiliated-legacy").await;
    assert_eq!(info_after_register["agent_code"], "agent-unaffiliated");
    assert_eq!(info_after_register["summary"], "updated-via-register");
    assert_eq!(read_agent_code_col(db.as_ref(), "unaffiliated-legacy").await, None);

    // WS reconnect backfill path through BotCore::save_to_storage succeeds for unaffiliated rows.
    caps.agent_code = Some("agent-unaffiliated".into());
    core.save_to_storage("unaffiliated-legacy", &caps)
        .await
        .unwrap();

    assert_eq!(
        read_agent_code_col(db.as_ref(), "unaffiliated-legacy")
            .await
            .as_deref(),
        Some("agent-unaffiliated"),
    );
    let found = core
        .find_agent_registration("agent-unaffiliated")
        .await
        .unwrap()
        .expect("healed unaffiliated bot should be discoverable");
    assert_eq!(found.bot_id, "unaffiliated-legacy");
}

#[tokio::test]
async fn provider_affiliated_unbackfilled_row_is_rejected_by_protect_provider_identity_and_recovers_via_sql_backfill() {
    let (db, _repo, core) = sqlite_core().await;
    let env = bcs_config::resolve_env_str();

    // Seed Provider and Provider-affiliated unbackfilled Bot row.
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_providers (provider_id, env, name, config, disabled, created_by, owners) \
         VALUES ('provider-a', ?, 'Provider A', '{\"downlink\":{\"auth_mode\":\"agentpass\"}}', 0, 'owner', '[]')",
        vec![env.clone().into()],
    ))
    .await
    .unwrap();
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, status, actor_kind, is_deleted, agent_code, provider_id, provider_bot_ref, connection_mode) \
         VALUES (?, ?, ?, ?, ?, 'online', 'bot', 0, NULL, 'provider-a', 'ref-affiliated', 'plugin')",
        vec![
            "affiliated-legacy".into(),
            env.into(),
            "Affiliated Bot".into(),
            r#"{"agent_code":"agent-affiliated","summary":"legacy provider bot"}"#.into(),
            uuid::Uuid::new_v4().to_string().into(),
        ],
    ))
    .await
    .unwrap();

    assert!(core
        .find_agent_registration("agent-affiliated")
        .await
        .unwrap()
        .is_none());

    let mut caps = core
        .load_from_storage("affiliated-legacy")
        .await
        .expect("row exists");
    assert_eq!(caps.agent_code, None);

    // Routine save_to_storage with agent_code == None preserves bot_info.$.agent_code.
    caps.summary = Some("routine-save".into());
    core.save_to_storage("affiliated-legacy", &caps)
        .await
        .unwrap();
    let info_after_routine = read_raw_bot_info(db.as_ref(), "affiliated-legacy").await;
    assert_eq!(info_after_routine["agent_code"], "agent-affiliated");
    assert_eq!(info_after_routine["summary"], "routine-save");
    assert_eq!(read_agent_code_col(db.as_ref(), "affiliated-legacy").await, None);

    // WS reconnect self-heal through BotCore::save_to_storage MUST be rejected by
    // protect_provider_identity because saved.capabilities.agent_code is None.
    let mut backfill_caps = caps.clone();
    backfill_caps.agent_code = Some("agent-affiliated".into());
    let err = core
        .save_to_storage("affiliated-legacy", &backfill_caps)
        .await
        .unwrap_err();
    assert!(
        matches!(err, ServiceError::Unauthorized(ref msg) if msg.contains("Provider Bot parent identity is immutable")),
        "expected immutable provider identity error, got {err:?}",
    );
    assert_eq!(read_agent_code_col(db.as_ref(), "affiliated-legacy").await, None);
    let info_after_reject = read_raw_bot_info(db.as_ref(), "affiliated-legacy").await;
    assert_eq!(info_after_reject["agent_code"], "agent-affiliated");

    // Step 2 SQLite controlled backfill recovers the affiliated row.
    db.execute(DbStatement::new(agent_code_backfill::update(DbSqlFlavor::Sqlite)))
        .await
        .unwrap();

    assert_eq!(
        read_agent_code_col(db.as_ref(), "affiliated-legacy")
            .await
            .as_deref(),
        Some("agent-affiliated"),
    );
    let found = core
        .find_agent_registration("agent-affiliated")
        .await
        .unwrap()
        .expect("SQL-backfilled affiliated bot should be discoverable");
    assert_eq!(found.bot_id, "affiliated-legacy");
    assert_eq!(found.provider_id.as_deref(), Some("provider-a"));
    let reloaded = core
        .load_from_storage("affiliated-legacy")
        .await
        .expect("row exists");
    assert_eq!(reloaded.agent_code.as_deref(), Some("agent-affiliated"));
}

#[tokio::test]
async fn repeated_ensure_bot_preserves_agent_code_column_and_json_while_protecting_provider_identity() {
    use bcs_bot::BotOnboarding;
    use bcs_service_api::{
        BotCapabilities, BotOnboardingService, EnsureBotCommand, OnboardActorIdentity,
    };

    let (db, _repo, core) = sqlite_core().await;
    let core = Arc::new(core);
    let relation = Arc::new(bcs_relation::RelationCore::memory());
    let onboarding = BotOnboarding::new(core.clone(), relation, false, None);
    let env = bcs_config::resolve_env_str();

    // 1. Already-backfilled, unaffiliated ordinary Bot.
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, created_by, visibility, status, actor_kind, is_deleted, agent_code) \
         VALUES (?, ?, ?, ?, ?, ?, 'protected', 'online', 'bot', 0, ?)",
        vec![
            "plain-backfilled".into(),
            env.clone().into(),
            "Plain Backfilled Bot".into(),
            r#"{"agent_code":"agent-plain-001","summary":"plain summary"}"#.into(),
            uuid::Uuid::new_v4().to_string().into(),
            "85020".into(),
            "agent-plain-001".into(),
        ],
    ))
    .await
    .unwrap();

    // Call ensure_bot twice with only the original owner's staff_no.
    for attempt in 1..=2 {
        let result = onboarding
            .ensure_bot(EnsureBotCommand {
                bot_uuid: "plain-backfilled".into(),
                name: "plain-backfilled".into(),
                summary: None,
                visibility: String::new(),
                actor_identity: Some(OnboardActorIdentity {
                    staff_no: "85020".into(),
                    nick_name: None,
                }),
            })
            .await
            .unwrap();
        assert!(result.ensured, "attempt {attempt}: ensured should be true");
        assert!(!result.created, "attempt {attempt}: created should be false");
        assert_eq!(
            read_agent_code_col(db.as_ref(), "plain-backfilled").await.as_deref(),
            Some("agent-plain-001"),
            "attempt {attempt}: dedicated agent_code column must be preserved",
        );
        let raw = read_raw_bot_info(db.as_ref(), "plain-backfilled").await;
        assert_eq!(
            raw["agent_code"], "agent-plain-001",
            "attempt {attempt}: bot_info.$.agent_code must remain in sync",
        );
        let implicit = core
            .resolve_agent_bot("agent-plain-001", None)
            .await
            .unwrap()
            .expect("implicit AgentPass lookup must still resolve bot");
        assert_eq!(implicit.bot.bot_id, "plain-backfilled");
        assert_eq!(implicit.agent_code, "agent-plain-001");
        let explicit = core
            .resolve_agent_bot("agent-plain-001", Some("plain-backfilled"))
            .await
            .unwrap()
            .expect("explicit Actor AgentPass lookup must still resolve bot");
        assert_eq!(explicit.bot.bot_id, "plain-backfilled");
        assert_eq!(explicit.agent_code, "agent-plain-001");
    }

    // Direct register / save_to_storage / update_capabilities / register_with_owner_and_token
    // with caps.agent_code = None (both -session_token and +session_token, plus stale snapshot
    // captured before identity binding) must preserve both column and JSON.
    let stale_snapshot = BotCapabilities {
        name: Some("Plain Backfilled Bot".into()),
        summary: Some("stale-pre-bind-snapshot".into()),
        visibility: "protected".into(),
        agent_code: None,
        ..Default::default()
    };
    core.register("plain-backfilled".into(), stale_snapshot.clone())
        .await
        .unwrap();
    core.save_to_storage("plain-backfilled", &stale_snapshot)
        .await
        .unwrap();
    core.update_capabilities("plain-backfilled", stale_snapshot.clone())
        .await
        .unwrap();
    core.register_with_owner_and_token(
        "plain-backfilled".into(),
        stale_snapshot.clone(),
        "85020",
        "plain-backfilled-live-token",
    )
    .await
    .unwrap();
    // Repeated ensure_bot with +session_token now cached in memory must still preserve both.
    let warm_ensure = onboarding
        .ensure_bot(EnsureBotCommand {
            bot_uuid: "plain-backfilled".into(),
            name: "plain-backfilled".into(),
            summary: None,
            visibility: String::new(),
            actor_identity: Some(OnboardActorIdentity {
                staff_no: "85020".into(),
                nick_name: None,
            }),
        })
        .await
        .unwrap();
    assert!(warm_ensure.ensured && !warm_ensure.created);
    core.save_to_storage("plain-backfilled", &stale_snapshot)
        .await
        .unwrap();
    assert_eq!(
        read_agent_code_col(db.as_ref(), "plain-backfilled").await.as_deref(),
        Some("agent-plain-001"),
    );
    assert_eq!(
        read_raw_bot_info(db.as_ref(), "plain-backfilled").await["agent_code"],
        "agent-plain-001",
    );
    let after_stale = core
        .resolve_agent_bot("agent-plain-001", None)
        .await
        .unwrap()
        .expect("bot must still resolve after stale snapshot and +session_token ensure");
    assert_eq!(after_stale.bot.bot_id, "plain-backfilled");
    let caps_without_identity = stale_snapshot;

    // 2. Backfilled Provider-affiliated Bot: repeated ensure preserves identity,
    //    while reparenting through register/save_to_storage remains blocked.
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_providers (provider_id, env, name, config, disabled, created_by, owners) \
         VALUES ('provider-ensure', ?, 'Provider Ensure', '{\"downlink\":{\"auth_mode\":\"agentpass\"}}', 0, '85020', '[]')",
        vec![env.clone().into()],
    ))
    .await
    .unwrap();
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, created_by, visibility, status, actor_kind, is_deleted, agent_code, provider_id, provider_bot_ref, connection_mode) \
         VALUES (?, ?, ?, ?, ?, ?, 'protected', 'online', 'bot', 0, ?, 'provider-ensure', 'ref-ensure', 'plugin')",
        vec![
            "provider-backfilled".into(),
            env.into(),
            "Provider Backfilled Bot".into(),
            r#"{"agent_code":"agent-provider-001","summary":"provider summary"}"#.into(),
            uuid::Uuid::new_v4().to_string().into(),
            "85020".into(),
            "agent-provider-001".into(),
        ],
    ))
    .await
    .unwrap();

    let result = onboarding
        .ensure_bot(EnsureBotCommand {
            bot_uuid: "provider-backfilled".into(),
            name: "provider-backfilled".into(),
            summary: None,
            visibility: String::new(),
            actor_identity: Some(OnboardActorIdentity {
                staff_no: "85020".into(),
                nick_name: None,
            }),
        })
        .await
        .unwrap();
    assert!(result.ensured && !result.created);
    assert_eq!(
        read_agent_code_col(db.as_ref(), "provider-backfilled").await.as_deref(),
        Some("agent-provider-001"),
    );
    assert_eq!(
        read_raw_bot_info(db.as_ref(), "provider-backfilled").await["agent_code"],
        "agent-provider-001",
    );

    let mut reparent = caps_without_identity;
    reparent.agent_code = Some("agent-hijack".into());
    let err = core
        .register("provider-backfilled".into(), reparent)
        .await
        .unwrap_err();
    assert!(
        matches!(err, ServiceError::Unauthorized(ref msg) if msg.contains("Provider Bot parent identity is immutable")),
        "expected immutable provider identity error, got {err:?}",
    );
}

#[tokio::test]
async fn sqlite_agent_code_rollout_checks_and_backfill() {
    let (db, _, _) = sqlite_core().await;
    agent_code_backfill::verify(db.as_ref(), DbSqlFlavor::Sqlite).await;
}

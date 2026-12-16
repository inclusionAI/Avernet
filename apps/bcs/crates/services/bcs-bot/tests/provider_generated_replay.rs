//! SQL-backed regressions for generated Card registration on existing Bots.
use std::sync::Arc;
use bcs_bot::{BotCore, ProviderCore};
use bcs_bot_store::{a2a::DbA2aBotStore, DbProviderStore, PersistentBotRepo};
use bcs_db_api::{DbPlugin, DbRow, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_service_api::{BotCapabilities, BotRegistryCoreService, BotRepoPort, ProviderAuthMode,
    ProviderBotBindingRepoPort, ProviderBotConnectionMode, ProviderBotCoreService, ProviderCoreService,
    RegisterProviderBotParams, ServiceError};
use bcs_service_api::port::repo::{a2a_bot::A2aBotRepoPort, bot_provider::BotProviderRepoPort};
use bcs_service_api::types::{bot_authority::{AuthorityActor, AuthorityMutation, OwnershipInitialization},
    generated_agent_card::AgentCardTemplate, a2a_bot::a2a_card_bcs_interfaces::BcsInterfacePolicy};

struct Fixture {
    db: Arc<LocalSqliteDbPlugin>,
    repo: Arc<PersistentBotRepo>,
    metadata: Arc<DbProviderStore>,
    cards: Arc<DbA2aBotStore>,
    registry: Arc<BotCore>,
    core: ProviderCore,
    provider: String,
    token: String,
}
impl Fixture {
    async fn new() -> Self {
        let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
        bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
        let repo = Arc::new(PersistentBotRepo::with_sql_flavor(db.clone(), bcs_db_api::DbSqlFlavor::Sqlite));
        let metadata = Arc::new(DbProviderStore::sqlite(db.clone()));
        let cards = Arc::new(DbA2aBotStore::sqlite(db.clone(), bcs_config::resolve_env_str()));
        let registry = Arc::new(BotCore::with_provider_repos(repo.clone(), metadata.clone(), metadata.clone(), metadata.clone())
            .with_bot_provider_repo(metadata.clone()).with_a2a_cards(cards.clone()));
        let core = ProviderCore::new(metadata.clone(), metadata.clone(), metadata.clone(), registry.clone())
            .with_bot_provider_repo(metadata.clone()).with_agent_card_template(
                AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.test/a2a/rpc".into()).unwrap(), Arc::new(BcsInterfacePolicy::disabled()));
        let registered = core.register_provider("Generated replay".into(), Some("https://example.test/hook".into()),
            ProviderAuthMode::StaticBearer, "alice".into(), None, None).await.unwrap();
        Self { db, repo, metadata, cards, registry, core, provider: registered.provider.provider_id,
            token: registered.provider_admin_token }
    }
    fn params(id: &str, name: &str, mode: ProviderBotConnectionMode) -> RegisterProviderBotParams {
        RegisterProviderBotParams { bot_uuid: Some(id.into()), provider_bot_ref: format!("ref-{id}"),
            bot_name: name.into(), summary: Some("description".into()), owners: vec!["alice".into()],
            connection_mode: mode, ..Default::default() }
    }
    async fn register(&self, params: RegisterProviderBotParams) -> Result<(), ServiceError> {
        self.core.register_provider_bot_with_generated_card(&self.provider, &self.token, params, vec![]).await.map(|_| ())
    }
    async fn seed_plugin(&self, id: &str) {
        self.repo.ensure_human_actor("alice", "Alice").await.unwrap();
        self.repo.create_registration_if_absent_with_ownership(id.into(), BotCapabilities {
            name: Some("Original".into()), ..Default::default()
        }, "alice", "existing-runtime-token", OwnershipInitialization {
            owner_user_id: "alice".into(), initial_manager_user_ids: vec![],
            mutation: AuthorityMutation { mutation_id: format!("seed-{id}"), actor: AuthorityActor::Human { user_id: "alice".into() } },
        }).await.unwrap();
    }
    async fn state(&self, id: &str) -> DbRow {
        self.db.query(DbStatement::with_params(
            "SELECT name,bot_info,agent_card,agent_card_revision,provider_id,provider_bot_ref,connection_mode FROM bcs_bots WHERE bot_uuid=? AND env=?",
            vec![id.into(), bcs_config::resolve_env_str().into()],
        )).await.unwrap().remove(0)
    }
}

#[tokio::test]
async fn first_plugin_attachment_persists_membership_without_replacing_token_or_authority() {
    let f = Fixture::new().await;
    f.seed_plugin("attached").await;
    let authority = f.repo.ownership_governance_state("attached").await.unwrap();
    let params = Fixture::params("attached", "Attached", ProviderBotConnectionMode::Plugin);
    f.register(params.clone()).await.unwrap();
    let membership = f.metadata.get_provider_bot("attached").await.unwrap().expect("first attachment must persist");
    assert_eq!(membership.provider_id, f.provider);
    assert_eq!(membership.provider_bot_ref, "ref-attached");
    assert_eq!(membership.connection_mode, ProviderBotConnectionMode::Plugin);
    assert!(f.metadata.get_binding_by_bot_uuid("attached").await.unwrap().is_none());
    assert_eq!(f.metadata.collaboration_actors(&["attached".into()]).await.unwrap()[0].provider_id.as_deref(), Some(f.provider.as_str()));
    assert_eq!(f.registry.load_token("attached").await.as_deref(), Some("existing-runtime-token"));
    assert_eq!(f.repo.ownership_governance_state("attached").await.unwrap(), authority);
    let owners = f.db.query(DbStatement::with_params(
        "SELECT from_id FROM edge_grants WHERE env=? AND to_id='attached' AND grant_kind='owner' AND status='approved'",
        vec![bcs_config::resolve_env_str().into()],
    )).await.unwrap();
    assert_eq!(owners.len(), 1);
    assert_eq!(owners[0].get_string("from_id").unwrap().as_deref(), Some("human_alice"));
    assert_eq!(f.cards.get_by_name(&f.provider, "Attached").await.unwrap().unwrap().bot_uuid, "attached");
    f.register(params).await.unwrap();
    assert_eq!(f.metadata.get_provider_bot("attached").await.unwrap(), Some(membership));
    assert_eq!(f.state("attached").await.get_i64("agent_card_revision").unwrap(), Some(2));
    assert_eq!(f.registry.load_token("attached").await.as_deref(), Some("existing-runtime-token"));
    assert_eq!(f.repo.ownership_governance_state("attached").await.unwrap(), authority);
}

#[tokio::test]
async fn gateway_and_plugin_generated_replays_update_only_target_when_names_match() {
    for mode in [ProviderBotConnectionMode::Gateway, ProviderBotConnectionMode::Plugin] {
        let f = Fixture::new().await;
        let original = Fixture::params("original", "Original", mode);
        f.register(original.clone()).await.unwrap();
        f.register(Fixture::params("peer", "Shared", mode)).await.unwrap();
        f.register(original.clone()).await.unwrap();
        let revision = f.state("original").await.get_i64("agent_card_revision").unwrap().unwrap();
        let membership = f.metadata.get_provider_bot("original").await.unwrap();
        let authority = f.repo.ownership_governance_state("original").await.unwrap();
        let token = f.registry.load_token("original").await;
        let peer_before = f.state("peer").await;
        let mut renamed = original;
        renamed.bot_name = "Shared".into();
        renamed.summary = Some("Updated target".into());
        f.register(renamed).await.unwrap();
        let target = f.cards.get("original").await.unwrap().unwrap();
        assert_eq!(target.bot_uuid, "original");
        assert_eq!(target.agent_card["name"], "Shared");
        assert_eq!(target.agent_card["description"], "Updated target");
        assert_eq!(target.agent_card["supportedInterfaces"][1]["tenant"], "original");
        assert_eq!(f.state("original").await.get_string("name").unwrap().as_deref(), Some("Shared"));
        assert_eq!(f.state("original").await.get_i64("agent_card_revision").unwrap(), Some(revision + 1));
        assert_eq!(f.state("peer").await, peer_before);
        if mode == ProviderBotConnectionMode::Gateway {
            assert_eq!(f.cards.get_by_provider_ref(&f.provider, "ref-original").await.unwrap().unwrap().bot_uuid, "original");
            assert_eq!(f.cards.get_by_provider_ref(&f.provider, "ref-peer").await.unwrap().unwrap().bot_uuid, "peer");
        }
        assert_eq!(f.metadata.get_provider_bot("original").await.unwrap(), membership);
        assert_eq!(f.repo.ownership_governance_state("original").await.unwrap(), authority);
        assert_eq!(f.registry.load_token("original").await, token);
    }
}

#[tokio::test]
async fn first_attachment_generates_card_with_peer_name_without_changing_peer() {
    let f = Fixture::new().await;
    f.register(Fixture::params("peer", "Shared", ProviderBotConnectionMode::Plugin)).await.unwrap();
    let peer_before = f.state("peer").await;
    f.seed_plugin("unbound").await;
    let authority = f.repo.ownership_governance_state("unbound").await.unwrap();
    f.register(Fixture::params("unbound", "Shared", ProviderBotConnectionMode::Plugin)).await.unwrap();
    assert_eq!(f.metadata.get_provider_bot("unbound").await.unwrap().unwrap().provider_id, f.provider);
    let card = f.cards.get("unbound").await.unwrap().unwrap();
    assert_eq!(card.agent_card["name"], "Shared");
    assert_eq!(card.agent_card["supportedInterfaces"][1]["tenant"], "unbound");
    assert_eq!(f.state("peer").await, peer_before);
    assert_eq!(f.repo.ownership_governance_state("unbound").await.unwrap(), authority);
    assert_eq!(f.registry.load_token("unbound").await.as_deref(), Some("existing-runtime-token"));
    assert!(f.metadata.get_binding_by_bot_uuid("unbound").await.unwrap().is_none());
}

#[tokio::test]
async fn attachment_write_failure_propagates_before_card_write_and_retry_succeeds() {
    let f = Fixture::new().await;
    f.seed_plugin("unbound").await;
    let before = f.state("unbound").await;
    f.db.execute(DbStatement::new("CREATE TRIGGER fail_attachment BEFORE UPDATE OF provider_id ON bcs_bots BEGIN SELECT RAISE(ABORT, 'attachment failure'); END")).await.unwrap();
    let params = Fixture::params("unbound", "Attached", ProviderBotConnectionMode::Plugin);
    assert!(f.register(params.clone()).await.is_err());
    assert_eq!(f.state("unbound").await, before);
    f.db.execute(DbStatement::new("DROP TRIGGER fail_attachment")).await.unwrap();
    f.register(params).await.unwrap();
    assert_eq!(f.metadata.get_provider_bot("unbound").await.unwrap().unwrap().provider_id, f.provider);
    assert_eq!(f.cards.get("unbound").await.unwrap().unwrap().agent_card["name"], "Attached");
}

#[tokio::test]
async fn new_bot_registration_keeps_existing_name_conflict_checks() {
    for mode in [ProviderBotConnectionMode::Gateway, ProviderBotConnectionMode::Plugin] {
        let f = Fixture::new().await;
        f.register(Fixture::params("peer", "Shared", mode)).await.unwrap();
        let before = f.state("peer").await;
        assert!(matches!(f.register(Fixture::params("new", "Shared", mode)).await, Err(ServiceError::Conflict(_))));
        assert!(f.registry.try_get("new").await.unwrap().is_none());
        assert!(f.metadata.get_provider_bot("new").await.unwrap().is_none());
        assert!(f.metadata.get_binding_by_bot_uuid("new").await.unwrap().is_none());
        assert_eq!(f.state("peer").await, before);
    }
}

#[tokio::test]
async fn profile_failure_after_attachment_is_reported_and_affiliated_retry_completes() {
    let f = Fixture::new().await;
    f.seed_plugin("unbound").await;
    f.db.execute(DbStatement::new("CREATE TRIGGER fail_card BEFORE UPDATE OF agent_card ON bcs_bots BEGIN SELECT RAISE(ABORT, 'Card write failure'); END")).await.unwrap();
    let params = Fixture::params("unbound", "Attached", ProviderBotConnectionMode::Plugin);
    assert!(f.register(params.clone()).await.is_err());
    // These are intentionally two existing persistence operations, not a new
    // cross-store transaction. A retry must finish without replacing authority.
    assert_eq!(f.metadata.get_provider_bot("unbound").await.unwrap().unwrap().provider_id, f.provider);
    assert!(f.cards.get("unbound").await.unwrap().is_none());
    assert_eq!(f.registry.load_token("unbound").await.as_deref(), Some("existing-runtime-token"));
    f.db.execute(DbStatement::new("DROP TRIGGER fail_card")).await.unwrap();
    f.register(params).await.unwrap();
    assert_eq!(f.cards.get("unbound").await.unwrap().unwrap().agent_card["name"], "Attached");
}

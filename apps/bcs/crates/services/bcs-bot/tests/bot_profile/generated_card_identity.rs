//! A Card-only read must not impose native Provider-management admission.
use super::*;
use bcs_bot::core::a2a_bot::A2aBotCore;
use bcs_bot_store::{a2a::DbA2aBotStore, DbProviderStore};
use bcs_service_api::core::a2a_bot::A2aBotCoreService;
use bcs_service_api::port::repo::a2a_bot::A2aBotRepoPort;
use bcs_service_api::types::generated_agent_card::AgentCardTemplate;

async fn card_state(db: &LocalSqliteDbPlugin, id: &str) -> DbRow {
    db.query(DbStatement::with_params(
        "SELECT agent_card,agent_card_revision,provider_id,provider_bot_ref,connection_mode,agent_code FROM bcs_bots WHERE bot_uuid=?",
        vec![id.into()],
    )).await.unwrap().remove(0)
}

#[tokio::test]
async fn generated_cards_allow_ordinary_updates_without_repairing_provider_metadata() {
    for legacy_binding in [false, true] {
        let (db, counted, repo, _) = counted_core().await;
        let id = "generated-ordinary:owner";
        seed_avatar(&repo, id, "https://example.test/avatar").await;
        let providers = Arc::new(DbProviderStore::sqlite(db.clone()));
        let cards = Arc::new(DbA2aBotStore::sqlite(counted.clone(), bcs_config::resolve_env_str()));
        let core = BotCore::with_provider_repos(repo.clone(), providers.clone(), providers.clone(), providers.clone())
            .with_bot_provider_repo(providers.clone()).with_a2a_cards(cards.clone());
        let mut initial = profile_update("Same Name", AvatarChange::Keep);
        if legacy_binding { initial.capabilities.agent_code = Some("immutable-parent".into()); }
        core.update_profile_existing(id, initial).await.unwrap();
        let template = AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.test/a2a/rpc".into()).unwrap();
        if legacy_binding {
            db.execute(DbStatement::with_params(
                "INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref,disabled) VALUES (?,?,'provider','reference',0)",
                vec![id.into(), bcs_config::resolve_env_str().into()],
            )).await.unwrap();
            A2aBotCore::new(cards.clone(), providers).generate_card("provider", id, &template).await.unwrap();
        } else {
            let mut update = profile_update("Same Name", AvatarChange::Keep);
            update.agent_card = Some(template.build(id, "Same Name", Some("original")).unwrap());
            assert_eq!(core.update_profile_existing(id, update).await.unwrap(), ProfileWrite::Updated);
        }
        // Fixture bindings were inserted outside the adapter; start fresh
        // Provider caches as production does when loading historical rows.
        let providers = Arc::new(DbProviderStore::sqlite(db.clone()));
        let core = BotCore::with_provider_repos(repo.clone(), providers.clone(), providers.clone(), providers.clone())
            .with_bot_provider_repo(providers).with_a2a_cards(cards.clone());
        assert!(cards.get(id).await.is_err(),"native Provider-management records remain strict");
        let original = card_state(&db,id).await;
        assert_eq!(original.get_string("provider_id").unwrap(),None);
        assert_eq!(original.get_string("provider_bot_ref").unwrap(),None);
        assert_eq!(original.get_i64("agent_card_revision").unwrap(),Some(1));
        let binding_before = db.query(DbStatement::with_params(
            "SELECT * FROM bcs_provider_bot_bindings WHERE bot_uuid=?",vec![id.into()],
        )).await.unwrap();
        // This is the ordinary/no-replacement branch shared by omitted/false
        // admin onboarding. Exercise register and capabilities writers as well.
        let mut update = profile_update("Same Name", AvatarChange::Keep);
        update.capabilities.summary = Some("updated without replacing Card".into());
        assert_eq!(core.update_profile_existing(id, update.clone()).await.unwrap(), ProfileWrite::Updated);
        core.register(id.into(), update.capabilities.clone()).await.unwrap();
        core.update_capabilities(id, update.capabilities.clone()).await.unwrap();
        update.capabilities.name = None;
        core.update_capabilities(id, update.capabilities.clone()).await.unwrap();
        assert_eq!(repo.try_get(id).await.unwrap().unwrap().capabilities.name.as_deref(),Some("Same Name"));
        assert_eq!(card_state(&db,id).await,original,"ordinary updates must preserve Card and raw affiliation");
        assert_eq!(db.query(DbStatement::with_params(
            "SELECT * FROM bcs_provider_bot_bindings WHERE bot_uuid=?",vec![id.into()],
        )).await.unwrap(),binding_before);
        assert!(matches!(core.update_profile_existing(id,profile_update("Different Name",AvatarChange::Keep)).await,Err(ServiceError::Unauthorized(_))));
        if legacy_binding {
            update.capabilities.agent_code = Some("forged-parent".into());
            assert!(matches!(core.update_capabilities(id,update.capabilities).await,Err(ServiceError::Unauthorized(_))));
        }
        assert_eq!(card_state(&db,id).await,original);
    }
}

#[tokio::test]
async fn card_identity_read_stays_keyed_and_propagates_corruption_and_db_errors() {
    let (db, counted, repo, _) = counted_core().await;
    let id = "card-read:owner";
    seed_avatar(&repo,id,"https://example.test/avatar").await;
    let core = BotCore::with_repo(repo.clone()).with_a2a_cards(Arc::new(
        DbA2aBotStore::sqlite(counted.clone(),bcs_config::resolve_env_str()),
    ));
    // No Card remains a normal Bot.
    core.update_capabilities(id,profile_update("No Card",AvatarChange::Keep).capabilities).await.unwrap();
    for raw in ["{broken", "[]", "{}", r#"{"name":7}"#] {
        db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=? WHERE bot_uuid=?",vec![raw.into(),id.into()])).await.unwrap();
        let baseline = counted.queries.load(Ordering::SeqCst);
        assert!(core.update_profile_existing(id,profile_update("No Card",AvatarChange::Keep)).await.is_err());
        assert_eq!(counted.queries.load(Ordering::SeqCst)-baseline,1,"one keyed Card read, no metadata decode or write");
        assert_eq!(repo.try_get(id).await.unwrap().unwrap().capabilities.name.as_deref(),Some("No Card"));
    }
    // A store query failure must not masquerade as an absent Card.
    db.execute(DbStatement::new("ALTER TABLE bcs_bots RENAME COLUMN agent_card TO unavailable_card")).await.unwrap();
    assert!(core.update_capabilities(id,profile_update("No Card",AvatarChange::Keep).capabilities).await.is_err());
}

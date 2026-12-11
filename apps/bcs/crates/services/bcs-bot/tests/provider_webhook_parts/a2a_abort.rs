use super::*;
use bcs_db_api::{DbPlugin,DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_bot_store::a2a::DbA2aBotStore;
use bcs_service_api::{A2aGrayScene, BotRunTransportOwner, CliChatA2aGrayPolicyPort, DirectChatA2aGrayDispatchCommand, DirectChatA2aGrayPort, DirectChatA2aGrayTarget, ProviderCredentialRepoPort, ProviderRepoPort, ServiceResult};
use bcs_config_api::{CliChatA2aGrayMode, CliChatA2aGrayPolicyView};
use std::sync::atomic::{AtomicUsize, Ordering};

struct GroupPolicy;
#[async_trait::async_trait]
impl CliChatA2aGrayPolicyPort for GroupPolicy {
    fn scene_mode(&self, scene: A2aGrayScene) -> CliChatA2aGrayMode {
        if scene == A2aGrayScene::Group { CliChatA2aGrayMode::All } else { CliChatA2aGrayMode::Disable }
    }
    async fn matches_scene(&self, scene: A2aGrayScene, _: &str) -> bool { self.scene_mode(scene) == CliChatA2aGrayMode::All }
    async fn get_policy(&self, _: A2aGrayScene) -> ServiceResult<CliChatA2aGrayPolicyView> { unreachable!() }
    async fn replace_gray_bots(&self, _: A2aGrayScene, _: Vec<String>, _: String) -> ServiceResult<CliChatA2aGrayPolicyView> { unreachable!() }
    async fn clear_gray_bots_override(&self, _: A2aGrayScene, _: String) -> ServiceResult<CliChatA2aGrayPolicyView> { unreachable!() }
}

#[derive(Default)]
struct Sdk(AtomicUsize);
#[async_trait::async_trait]
impl DirectChatA2aGrayPort for Sdk {
    fn prepare_target(&self, card: &str) -> Result<DirectChatA2aGrayTarget, String> {
        self.0.fetch_add(1, Ordering::SeqCst);
        let card: serde_json::Value = serde_json::from_str(card).unwrap();
        let url = card["supportedInterfaces"][0]["url"].as_str().ok_or("missing interface")?;
        Ok(DirectChatA2aGrayTarget { selected_url: url.into(), protocol_binding: "HTTP+JSON".into(), filtered_card_json: card.to_string() })
    }
    fn prepare_test_target(&self, card: &str, url: &str) -> Result<DirectChatA2aGrayTarget, String> {
        Ok(DirectChatA2aGrayTarget { selected_url: url.into(), protocol_binding: "JSONRPC".into(), filtered_card_json: card.into() })
    }
    async fn dispatch(&self, _: DirectChatA2aGrayDispatchCommand) -> ServiceResult<()> { unreachable!() }
}

use bcs_service_api::port::repo::a2a_bot::*;

async fn bound_card_store(f: &Fixture, bound: &ProviderBotBinding) -> (Arc<LocalSqliteDbPlugin>, Arc<DbA2aBotStore>) {
    let db=Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new("CREATE TABLE bcs_bots (name TEXT, bot_info TEXT DEFAULT '{}', bot_uuid TEXT,provider_id TEXT,provider_bot_ref TEXT,env TEXT,connection_mode TEXT,is_deleted INTEGER DEFAULT 0, gmt_modified TEXT DEFAULT CURRENT_TIMESTAMP, visibility TEXT NOT NULL DEFAULT 'protected', status TEXT NOT NULL DEFAULT 'online', user_visibility TEXT NOT NULL DEFAULT 'protected', agent_code TEXT NULL)")).await.unwrap();
    for sql in bcs_db_api::split_sql_statements(&[include_str!("../../../../../migrations/sqlite/039_bot_a2a.sql"),"ALTER TABLE bcs_bots ADD COLUMN catalog_labels TEXT NULL;"].concat()).into_iter() {
        db.execute(DbStatement::new(sql)).await.unwrap();
    }
    db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,provider_id,provider_bot_ref,env,connection_mode) VALUES (?,?,?,?,?)",
        vec![bound.bot_uuid.clone().into(),f.provider_id.clone().into(),bound.provider_bot_ref.clone().into(),"test".into(),"gateway".into()])).await.unwrap();
    let cards=Arc::new(DbA2aBotStore::sqlite(db.clone(),"test".into()));
    (db, cards)
}

#[tokio::test]
async fn scene_rollout_requires_current_enabled_binding_and_eligible_card() {
    let f=fixture().await;let bound=bot(&f,"stale-card").await;
    let (db, cards) = bound_card_store(&f, &bound).await;
    let card=A2aBotRecord {
        catalog_labels:Default::default(),
        bot_uuid:bound.bot_uuid.clone(),
        provider_id:f.provider_id.clone(),
        provider_bot_ref:bound.provider_bot_ref.clone(),
        visibility:A2aRegistrationVisibility::Protected,
        status:bcs_service_api::ActorStatus::Online,
        user_visibility:bcs_service_api::UserVisibility::Protected,
        agent_id:None,
        agent_card_url:Some("https://example.org/card".into()),
        agent_card:json!({"name":"original Card","securitySchemes":{"auth":{"httpAuthSecurityScheme":{"scheme":"bearer"}}},"securityRequirements":[{"schemes":{"auth":{"list":[]}}}],"capabilities":{"extensions":[]},"supportedInterfaces":[{"url":"https://example.org/agent","protocolBinding":"HTTP+JSON","protocolVersion":"1.0"}]}),revision:1,};
    let sdk = Arc::new(Sdk::default());
    let registry = BotCore::with_provider_repos(f.bots.clone(), f.store.clone(), f.store.clone(), f.store.clone())
        .with_a2a_cards(cards.clone()).with_sdk_routing(Arc::new(GroupPolicy), Some(sdk.clone()));
    let id = &bound.bot_uuid;
    let group = Some(A2aGrayScene::Group);
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.unwrap().is_http_provider());
    assert!(cards.compare_and_set(&card, 0).await.unwrap());
    assert!(registry.resolve_delivery_target(id).await.unwrap().is_http_provider());
    assert!(registry.resolve_delivery_target_for_scene(id, Some(A2aGrayScene::DirectA2a)).await.unwrap().is_http_provider());
    assert_eq!(sdk.0.load(Ordering::SeqCst), 0);
    let selected = registry.resolve_delivery_target_for_scene(id, group).await.unwrap();
    assert!(matches!(&selected, BotDeliveryTarget::A2aSdk { target, card_revision: 1, .. } if target.selected_url == "https://example.org/agent"));
    let owner = BotRunTransportOwner::from_target(&selected);
    assert_eq!(registry.resolve_abort_target_for_owner(id, &owner).await.unwrap(), selected);
    f.store.update_credential_disabled(&f.provider_id, "downlink_bcs_to_provider", true, 2).await.unwrap();
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.is_err());
    f.store.update_credential_disabled(&f.provider_id, "downlink_bcs_to_provider", false, 3).await.unwrap();
    let previously_prepared = sdk.0.load(Ordering::SeqCst);
    f.store.update_binding_disabled(id, true, 3).await.unwrap();
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.is_err());
    assert!(registry.resolve_abort_target_for_owner(id, &owner).await.is_err());
    f.store.update_binding_disabled(id, false, 4).await.unwrap();
    f.store.update_provider_disabled(&f.provider_id, true, 5).await.unwrap();
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.is_err());
    f.store.update_provider_disabled(&f.provider_id, false, 6).await.unwrap();
    let mut config: serde_json::Value = serde_json::from_str(&f.store.get_provider(&f.provider_id).await.unwrap().unwrap().config).unwrap();
    config["downlink"]["enabled"] = json!(false);
    f.store.update_provider_metadata(&f.provider_id, None, Some(&config.to_string()), None, 7).await.unwrap();
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.is_err());
    config["downlink"]["enabled"] = json!(true);
    f.store.update_provider_metadata(&f.provider_id, None, Some(&config.to_string()), None, 8).await.unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_bot_ref='another-bot'")).await.unwrap();
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.is_err());
    assert_eq!(sdk.0.load(Ordering::SeqCst), previously_prepared, "denied targets never reach the SDK");
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET provider_bot_ref=?, agent_card=?", vec![bound.provider_bot_ref.into(), json!({"supportedInterfaces":[]}).to_string().into()])).await.unwrap();
    assert!(registry.resolve_delivery_target_for_scene(id, group).await.unwrap().is_http_provider());
}

#[tokio::test]
async fn scoped_test_user_requires_original_provider_caller_and_anonymous_streaming_jsonrpc_url() {
    use bcs_service_api::a2a_test_user::{A2aTestUserConfig, A2aTestUserSelection};
    let f = fixture().await;
    let bound = bot(&f, "smoke").await;
    let (db, cards) = bound_card_store(&f, &bound).await;
    let config = A2aTestUserConfig {
        caller_bot_id: "caller".into(), target_bot_id: bound.bot_uuid.clone(), provider_id: f.provider_id.clone(),
        interface_url: "https://gateway.example.test/agent?scope=pre".into(), header_name: "x-test-agent-user".into(),
    };
    let mut card = json!({"name":"Smoke", "capabilities":{"streaming":true}, "supportedInterfaces":[
        {"url": config.interface_url, "protocolBinding":"JSONRPC", "protocolVersion":"1.0"}
    ]});
    let save = |card: serde_json::Value| db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_card=?,agent_card_revision=1", vec![card.to_string().into()],
    ));
    save(card.clone()).await.unwrap();
    let base = BotCore::with_provider_repos(f.bots.clone(), f.store.clone(), f.store.clone(), f.store.clone())
        .with_a2a_cards(cards).with_sdk_routing(Arc::new(GroupPolicy), Some(Arc::new(Sdk::default())));
    let selection = A2aTestUserSelection::new("caller".into(), "12345678".into()).unwrap();
    let id = &bound.bot_uuid;
    assert!(base.resolve_test_user_target(id, &selection).await.is_err());
    let other_provider = A2aTestUserConfig { provider_id: "other".into(), ..config.clone() };
    assert!(base.clone().with_test_user_route(Some(other_provider)).resolve_test_user_target(id, &selection).await.is_err());
    let core = base.with_test_user_route(Some(config.clone()));
    assert!(matches!(core.resolve_test_user_target(id, &selection).await.unwrap(),
        BotDeliveryTarget::A2aSdk { target, bearer, .. } if target.selected_url == config.interface_url && bearer.expose_secret().is_empty()));
    assert!(core.resolve_delivery_target_for_scene(id, Some(A2aGrayScene::DirectA2a)).await.unwrap().is_http_provider());
    let other_caller = A2aTestUserSelection::new("other".into(), "12345678".into()).unwrap();
    assert!(core.resolve_test_user_target(id, &other_caller).await.is_err());
    assert!(core.resolve_test_user_target("other", &selection).await.is_err());
    for (pointer, replacement) in [
        ("/supportedInterfaces/0/url", json!("https://gateway.example.test/agent?scope=another")),
        ("/supportedInterfaces/0/protocolBinding", json!("HTTP+JSON")),
        ("/capabilities/streaming", json!(false)),
    ] {
        let mut changed = card.clone();
        *changed.pointer_mut(pointer).unwrap() = replacement;
        save(changed).await.unwrap();
        assert!(core.resolve_test_user_target(id, &selection).await.is_err(), "{pointer}");
    }
    card["securitySchemes"] = json!({"auth":{"httpAuthSecurityScheme":{"scheme":"bearer"}}});
    card["securityRequirements"] = json!([{"schemes":{"auth":{"list":[]}}}]);
    save(card).await.unwrap();
    assert!(core.resolve_test_user_target(id, &selection).await.is_err());
}

#[tokio::test]
async fn interfaces_are_derived_from_card_and_current_grpc_policy_without_saved_route_columns() {
    let f=fixture().await;let bound=bot(&f,"derived-route").await;
    let db=Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new("CREATE TABLE bcs_bots (name TEXT, bot_info TEXT DEFAULT '{}', bot_uuid TEXT,provider_id TEXT,provider_bot_ref TEXT,env TEXT,connection_mode TEXT,is_deleted INTEGER DEFAULT 0,gmt_modified TEXT DEFAULT CURRENT_TIMESTAMP, visibility TEXT NOT NULL DEFAULT 'protected', status TEXT NOT NULL DEFAULT 'online', user_visibility TEXT NOT NULL DEFAULT 'protected', agent_code TEXT NULL)")).await.unwrap();
    for sql in bcs_db_api::split_sql_statements(&[include_str!("../../../../../migrations/sqlite/039_bot_a2a.sql"),"ALTER TABLE bcs_bots ADD COLUMN catalog_labels TEXT NULL;"].concat()).into_iter() {db.execute(DbStatement::new(sql)).await.unwrap();}
    db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,provider_id,provider_bot_ref,env,connection_mode) VALUES (?,?,?,?,?)",
        vec![bound.bot_uuid.clone().into(),f.provider_id.clone().into(),bound.provider_bot_ref.clone().into(),"test".into(),"gateway".into()])).await.unwrap();
    let cards=Arc::new(DbA2aBotStore::sqlite(db,"test".into()));
    let raw=json!({"name":"Derived route","securitySchemes":{"auth":{"httpAuthSecurityScheme":{"scheme":"bearer"}}},"securityRequirements":[{"schemes":{"auth":{"list":[]}}}],"supportedInterfaces":[{"url":"https://example.org/grpc","protocolBinding":"GRPC","protocolVersion":"1.0"},
        {"url":"https://example.org/http","protocolBinding":"HTTP+JSON","protocolVersion":"1.0"}]});
    cards.compare_and_set(&A2aBotRecord {
        catalog_labels:Default::default(),
        bot_uuid:bound.bot_uuid.clone(),
        provider_id:f.provider_id.clone(),
        provider_bot_ref:bound.provider_bot_ref.clone(),
        visibility:A2aRegistrationVisibility::Protected,
        status:bcs_service_api::ActorStatus::Online,
        user_visibility:bcs_service_api::UserVisibility::Protected,
        agent_id:None,
        agent_card_url:None,
        agent_card:raw,
        revision:1
    },0).await.unwrap();
    let base=BotCore::with_provider_repos(f.bots.clone(),f.store.clone(),f.store.clone(),f.store.clone()).with_a2a_cards(cards);
    assert!(matches!(base.resolve_distributed_agent_target(&bound.bot_uuid).await.unwrap(),BotDeliveryTarget::A2a {interface,credential_kind,..}
        if interface.binding==A2aBinding::HttpJson && credential_kind=="downlink_bcs_to_provider"));
    let grpc=base.with_a2a_route_policy(bcs_route_security::OutboundUrlGuard::strict(),vec!["https://example.org/grpc".into()]);
    assert!(matches!(grpc.resolve_distributed_agent_target(&bound.bot_uuid).await.unwrap(),BotDeliveryTarget::A2a {interface,..} if interface.binding==A2aBinding::Grpc));
}

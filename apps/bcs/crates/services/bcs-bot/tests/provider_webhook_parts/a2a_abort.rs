use super::*;
use bcs_db_api::{DbPlugin,DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_bot_store::a2a::DbA2aBotStore;
use bcs_service_api::{ProviderCredentialRepoPort,ProviderRepoPort};
use bcs_service_api::port::repo::a2a_bot::*;

async fn plugin_gateway(id: &str, fixture: &Fixture) -> (BotCore, Arc<LocalSqliteDbPlugin>) {
    use bcs_bot_store::provider::MemoryBotProviderStore;
    use bcs_service_api::{
        BotCapabilities, bot_provider::{BotConnectionMode, BotProviderRecord},
        port::repo::bot_provider::BotProviderRepoPort,
    };
    let metadata = Arc::new(MemoryBotProviderStore::new(fixture.bots.clone(), fixture.store.clone()));
    metadata.create_provider_bot(BotProviderRecord {
        bot_uuid: id.into(), provider_id: fixture.provider_id.clone(), provider_bot_ref: "ref".into(),
        connection_mode: BotConnectionMode::Plugin, webhook_url: None, is_deleted: false,
    }, BotCapabilities::default(), "alice", "plugin-session").await.unwrap();
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let registry = BotCore::with_provider_repos(fixture.bots.clone(), fixture.store.clone(),
        fixture.store.clone(), fixture.store.clone()).with_bot_provider_repo(metadata)
        .with_a2a_cards(Arc::new(DbA2aBotStore::sqlite(db.clone(), "test".into())));
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, provider_id, provider_bot_ref, connection_mode, agent_card_revision) VALUES (?, 'test', 'Plugin', ?, 'ref', 'plugin', 3)",
        vec![id.into(), fixture.provider_id.clone().into()],
    )).await.unwrap();
    (registry, db)
}

#[tokio::test]
async fn chat_gateway_matches_the_whole_bot_segment_and_freezes_the_encoded_url() {
    use bcs_service_api::types::a2a::{ChatGatewayConfig, ChatRoute};
    let fixture = fixture().await;
    let id = "plugin:42";
    let (registry, db) = plugin_gateway(id, &fixture).await;
    let config = ChatGatewayConfig { base_url: "https://gateway.example.org/".into(), token_secret: "key".into(), ..Default::default() };
    let url = config.endpoint(id);
    assert_eq!(url, "https://gateway.example.org/a2a/agents/plugin%3A42");
    let route = ChatRoute::Gateway { url: url.clone() };
    for (segment, valid) in [
        ("plugin%3A42", true), ("plugin:42", true), ("plugin%3a42", true),
        ("plugin%253A42", false), ("plugin:420", false), ("plugin:42/more", false),
        ("plugin:42?x", false), ("plugin:42#x", false),
    ] {
        let card = json!({"supportedInterfaces":[{"protocolBinding":"JSONRPC","protocolVersion":"1.0",
            "url":format!("https://gateway.example.org/a2a/agents/{segment}")}]});
        db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
        let target = registry.resolve_chat_target(id, &route, "run").await.unwrap();
        if valid {
            assert!(matches!(target, BotDeliveryTarget::A2a { interface, .. } if interface.url == url), "{segment}");
        } else {
            assert!(matches!(target, BotDeliveryTarget::WebSocket { .. }), "{segment}");
        }
    }
}

#[tokio::test]
async fn chat_gateway_accepts_http_only_when_the_configured_origin_matches() {
    use bcs_service_api::types::a2a::{ChatGatewayConfig, ChatRoute, FrozenGateway};
    let fixture = fixture().await;
    let id = "plugin:42";
    let (registry, db) = plugin_gateway(id, &fixture).await;
    let gateway = ChatGatewayConfig { base_url: "http://gateway.example.org".into(), token_secret: "key".into(), ..Default::default() };
    let route = ChatRoute::Gateway { url: gateway.endpoint(id) };
    let secure = ChatRoute::Gateway { url: "https://gateway.example.org/a2a/agents/plugin%3A42".into() };
    for (url, tenant) in [(gateway.endpoint(id), None), ("http://gateway.example.org/rpc".into(), Some(id))] {
        let card = json!({"supportedInterfaces":[{"protocolBinding":"JSONRPC","protocolVersion":"1.0",
            "url":url,"tenant":tenant}]});
        db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
        assert!(matches!(registry.resolve_chat_target(id, &secure, "run").await.unwrap(), BotDeliveryTarget::WebSocket { .. }));
        let target = registry.resolve_chat_target(id, &route, "run").await.unwrap();
        let BotDeliveryTarget::A2a { interface, card_revision, .. } = target else { panic!("expected gateway delivery") };
        assert_eq!(interface.url, url);
        assert!(gateway.accepts_interface(id, &interface));
        let frozen = ChatRoute::FrozenGateway(FrozenGateway { interface, card_revision, extensions: vec![] });
        assert!(matches!(registry.resolve_chat_target(id, &frozen, "run").await.unwrap(),
            BotDeliveryTarget::A2a { interface, .. } if interface.url == url));
    }
}

#[tokio::test]
async fn chat_gateway_rpc_requires_the_configured_origin_and_raw_bot_tenant() {
    use bcs_service_api::types::a2a::{A2aUpdateMode, ChatRoute};
    let fixture = fixture().await;
    let id = "plugin:42";
    let (registry, db) = plugin_gateway(id, &fixture).await;
    let url = "https://gateway.example.org/a2a/agents/plugin%3A42";
    let rpc = "https://gateway.example.org/rpc";
    let route = ChatRoute::Gateway { url: url.into() };
    let mut card = json!({"capabilities":{"streaming":true},"supportedInterfaces":[
        {"url":"https://other.example.org/rpc","protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":id},
        {"url":"https://gateway.example.org/a2a/rpc","protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":id},
        {"url":rpc,"protocolBinding":"HTTP+JSON","protocolVersion":"1.0","tenant":id},
        {"url":rpc,"protocolBinding":"JSONRPC","protocolVersion":"0.3","tenant":id},
        {"url":rpc,"protocolBinding":"JSONRPC","protocolVersion":"1.0"},
        {"url":rpc,"protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":"plugin%3A42"},
        {"url":rpc,"protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":"plugin:420"}
    ]});
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
    assert!(matches!(registry.resolve_chat_target(id, &route, "run").await.unwrap(), BotDeliveryTarget::WebSocket { .. }));
    let cancel = ChatRoute::GatewayCancel { url: url.into() };
    assert!(matches!(registry.resolve_chat_target(id, &cancel, "run").await.unwrap(),
        BotDeliveryTarget::A2a { interface, .. } if interface.url == url && interface.tenant.is_none()));
    let shared = json!({"url":rpc,"protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":id});
    let agent = json!({"url":url,"protocolBinding":"JSONRPC","protocolVersion":"1.0"});
    for (interfaces, expected, tenant) in [
        (json!([shared]), rpc, Some(id)),
        (json!([shared, agent]), rpc, Some(id)),
        (json!([agent, shared]), url, None),
    ] {
        card["supportedInterfaces"] = interfaces;
        db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
        let target = registry.resolve_chat_target(id, &route, "run").await.unwrap();
        assert_eq!(registry.resolve_chat_target(id, &cancel, "run").await.unwrap(), target);
        assert!(matches!(target,
            BotDeliveryTarget::A2a { interface, .. } if interface.url == expected && interface.tenant.as_deref() == tenant
                && interface.update_mode == A2aUpdateMode::Stream));
    }
}

#[tokio::test]
async fn plugin_chat_gateway_keeps_websocket_and_revalidates_frozen_owner() {
    use bcs_service_api::{
        core::registry::ConnectorA2aPolicy,
        types::{a2a::{A2aUpdateMode, ChatRoute, ConnectorAuthMode, FrozenGateway}, a2a_auth::CHAT_GATEWAY},
    };
    let fixture = fixture().await;
    let id = "plugin-bot";
    let (registry, db) = plugin_gateway(id, &fixture).await;
    let url = "https://gateway.example.org/a2a/agents/plugin-bot";
    let route = ChatRoute::Gateway { url: url.into() };
    assert!(matches!(registry.resolve_chat_target(id, &route, "").await.unwrap(), BotDeliveryTarget::WebSocket { .. }));
    let business = "https://agent.example.org/rpc";
    let card = json!({"capabilities":{"streaming":true},"supportedInterfaces":[
        {"url":url,"protocolBinding":"JSONRPC","protocolVersion":"1.0"},
        {"url":"file:///invalid","protocolBinding":"JSONRPC","protocolVersion":"1.0"},
        {"url":business,"protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":"tenant-a"}
    ]});
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
    assert!(fixture.store.get_binding_by_bot_uuid(id).await.unwrap().is_none());
    let selected = registry.resolve_chat_target(id, &route, "run").await.unwrap();
    let BotDeliveryTarget::A2a { interface, provider_id, provider_bot_ref, credential_kind, bearer, card_revision, .. } = selected
        else { panic!("expected gateway delivery") };
    assert_eq!(provider_id, fixture.provider_id);
    assert_eq!(provider_bot_ref, "ref");
    assert_eq!(credential_kind, CHAT_GATEWAY);
    assert!(bearer.expose_secret().is_empty());
    assert_eq!(interface.url, url);
    assert_eq!(card_revision, 3);
    let mut policy = ConnectorA2aPolicy {
        auth_mode: ConnectorAuthMode::AgentCard,
        select_interface: Arc::new(move |urls| {
            assert_eq!(urls, [url, business]);
            Some(1)
        }),
    };
    assert!(matches!(registry.resolve_connector_target(id, &policy).await.unwrap(),
        BotDeliveryTarget::A2a { interface, .. } if interface.url == business
            && interface.tenant.as_deref() == Some("tenant-a") && interface.update_mode == A2aUpdateMode::Stream));
    policy.select_interface = Arc::new(|_| None);
    assert!(registry.resolve_connector_target(id, &policy).await.is_err());
    policy.select_interface = Arc::new(|_| Some(2));
    assert!(registry.resolve_connector_target(id, &policy).await.is_err());
    let frozen = ChatRoute::FrozenGateway(FrozenGateway { interface, card_revision, extensions: vec![] });
    assert!(matches!(registry.resolve_chat_target(id, &ChatRoute::Legacy, "").await.unwrap(), BotDeliveryTarget::WebSocket { .. }));
    assert!(matches!(registry.resolve_delivery_target(id).await.unwrap(), BotDeliveryTarget::WebSocket { .. }));
    assert!(!registry.has_enabled_provider_binding(id).await.unwrap());
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_bot_ref='wrong'")).await.unwrap();
    assert!(registry.resolve_chat_target(id, &route, "").await.is_err());
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_bot_ref='ref', agent_card='{\"supportedInterfaces\":[]}'")).await.unwrap();
    assert!(matches!(registry.resolve_chat_target(id, &route, "").await.unwrap(), BotDeliveryTarget::WebSocket { .. }));
    assert!(matches!(registry.resolve_chat_target(id, &frozen, "").await.unwrap(),
        BotDeliveryTarget::A2a { interface, .. } if interface.url == url));
    fixture.store.update_provider_disabled(&fixture.provider_id, true, 5).await.unwrap();
    assert!(registry.resolve_chat_target(id, &frozen, "").await.is_err());
}

#[tokio::test]
async fn chat_gateway_only_uses_the_expected_interface_and_legacy_skips_card_reads() {
    use bcs_service_api::types::{a2a::ChatRoute, a2a_auth::CHAT_GATEWAY};
    let fixture = fixture().await;
    let binding = bot(&fixture, "chat-routing").await;
    let id = &binding.bot_uuid;
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new("CREATE TABLE bcs_bots (bot_uuid TEXT,provider_id TEXT,provider_bot_ref TEXT,env TEXT,is_deleted INTEGER DEFAULT 0,agent_card TEXT,agent_card_url TEXT,agent_card_revision INTEGER DEFAULT 1,catalog_labels TEXT,visibility TEXT DEFAULT 'protected',status TEXT DEFAULT 'online',user_visibility TEXT DEFAULT 'protected',agent_code TEXT)")).await.unwrap();
    db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,provider_id,provider_bot_ref,env) VALUES (?,?,?,'test')",
        vec![id.clone().into(),binding.provider_id.clone().into(),binding.provider_bot_ref.clone().into()])).await.unwrap();
    let registry = BotCore::with_provider_repos(fixture.bots.clone(), fixture.store.clone(), fixture.store.clone(), fixture.store.clone())
        .with_a2a_cards(Arc::new(DbA2aBotStore::sqlite(db.clone(), "test".into())));
    let expected = format!("https://gateway.example.org/a2a/agents/{id}");
    let route = ChatRoute::Gateway { url: expected.clone() };
    assert!(registry.resolve_chat_target(id, &route, "run").await.unwrap().is_http_provider());
    let mut card = json!({"name":"chat","capabilities":{"streaming":true},"supportedInterfaces":[
        {"url":"https://business.example.org/agent","protocolBinding":"JSONRPC","protocolVersion":"1.0"},
        {"url":"https://gateway.example.org/a2a/agents/other","protocolBinding":"JSONRPC","protocolVersion":"1.0"},
        {"url":expected,"protocolBinding":"HTTP+JSON","protocolVersion":"1.0"},
        {"url":expected,"protocolBinding":"JSONRPC","protocolVersion":"0.3"}
    ]});
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
    assert!(registry.resolve_chat_target(id, &route, "run").await.unwrap().is_http_provider());
    card["supportedInterfaces"].as_array_mut().unwrap().push(json!({"url":expected,"protocolBinding":"JSONRPC","protocolVersion":"1.0"}));
    let dedup = bcs_a2a_binding_api::delivery::DEDUP_EXTENSION;
    card["capabilities"]["extensions"] = json!([
        {"uri":"https://business.example.org/tool"}, {"uri":dedup,"params":{"private":"skip"}}
    ]);
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET agent_card=?", vec![card.to_string().into()])).await.unwrap();
    assert!(registry.resolve_delivery_target(id).await.unwrap().is_http_provider());
    assert!(registry.resolve_abort_target(id).await.unwrap().is_http_provider());
    assert!(matches!(registry.resolve_chat_target(id, &route, "run").await.unwrap(),
        BotDeliveryTarget::A2a {interface,credential_kind,bearer,extensions,..} if interface.url == expected
            && credential_kind == CHAT_GATEWAY && bearer.expose_secret().is_empty()
            && extensions.len() == 1 && extensions[0].uri == dedup && extensions[0].params.is_null()));
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_bot_ref='different'")).await.unwrap();
    assert!(registry.resolve_chat_target(id, &route, "run").await.is_err());
    db.execute(DbStatement::new("DROP TABLE bcs_bots")).await.unwrap();
    assert!(registry.resolve_delivery_target(id).await.unwrap().is_http_provider());
    assert!(registry.resolve_abort_target(id).await.unwrap().is_http_provider());
    assert!(registry.resolve_chat_target(id, &route, "run").await.is_err());
    assert!(registry.resolve_chat_target(id, &ChatRoute::Legacy, "run").await.unwrap().is_http_provider());
}

#[tokio::test]
async fn direct_delivery_ignores_card_and_abort_preserves_provider_authority_checks() {
    let f=fixture().await;let bound=bot(&f,"stale-card").await;
    let db=Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new("CREATE TABLE bcs_bots (name TEXT, bot_info TEXT DEFAULT '{}', bot_uuid TEXT,provider_id TEXT,provider_bot_ref TEXT,env TEXT,connection_mode TEXT,is_deleted INTEGER DEFAULT 0, gmt_modified TEXT DEFAULT CURRENT_TIMESTAMP, visibility TEXT NOT NULL DEFAULT 'protected', status TEXT NOT NULL DEFAULT 'online', user_visibility TEXT NOT NULL DEFAULT 'protected', agent_code TEXT NULL)")).await.unwrap();
    for sql in bcs_db_api::split_sql_statements(&[include_str!("../../../../../migrations/sqlite/039_bot_a2a.sql"),"ALTER TABLE bcs_bots ADD COLUMN catalog_labels TEXT NULL;"].concat()).into_iter() {
        db.execute(DbStatement::new(sql)).await.unwrap();
    }
    db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,provider_id,provider_bot_ref,env,connection_mode) VALUES (?,?,?,?,?)",
        vec![bound.bot_uuid.clone().into(),f.provider_id.clone().into(),bound.provider_bot_ref.clone().into(),"test".into(),"gateway".into()])).await.unwrap();
    let cards=Arc::new(DbA2aBotStore::sqlite(db.clone(),"test".into()));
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
    assert!(cards.compare_and_set(&card,0).await.unwrap());
    let registry=BotCore::with_provider_repos(f.bots.clone(),f.store.clone(),f.store.clone(),f.store.clone()).with_a2a_cards(cards.clone());
    assert!(registry.resolve_delivery_target(&bound.bot_uuid).await.unwrap().is_http_provider());
    assert!(registry.resolve_abort_target(&bound.bot_uuid).await.unwrap().is_http_provider());
    f.store.update_binding_disabled(&bound.bot_uuid,true,3).await.unwrap();
    assert!(registry.resolve_abort_target(&bound.bot_uuid).await.is_err());
    f.store.update_binding_disabled(&bound.bot_uuid,false,4).await.unwrap();
    f.store.update_provider_disabled(&f.provider_id,true,5).await.unwrap();
    assert!(registry.resolve_abort_target(&bound.bot_uuid).await.is_err());
    f.store.update_provider_disabled(&f.provider_id,false,6).await.unwrap();
    f.store.update_credential_disabled(&f.provider_id,"downlink_bcs_to_provider",true,7).await.unwrap();
    assert!(registry.resolve_abort_target(&bound.bot_uuid).await.is_err());
    f.store.update_credential_disabled(&f.provider_id,"downlink_bcs_to_provider",false,8).await.unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_bot_ref='another-bot'")).await.unwrap();
    assert!(registry.resolve_abort_target(&bound.bot_uuid).await.unwrap().is_http_provider());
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
    assert!(base.resolve_delivery_target(&bound.bot_uuid).await.unwrap().is_http_provider());
    let policy = bcs_service_api::core::registry::ConnectorA2aPolicy {
        auth_mode: bcs_service_api::types::a2a::ConnectorAuthMode::AgentCard,
        select_interface: Arc::new(|urls| { assert_eq!(urls, ["https://example.org/http"]); Some(0) }),
    };
    assert!(matches!(base.resolve_connector_target(&bound.bot_uuid, &policy).await.unwrap(),
        BotDeliveryTarget::A2a {interface,credential_kind,..}
        if interface.binding==A2aBinding::HttpJson && credential_kind=="downlink_bcs_to_provider"));
}

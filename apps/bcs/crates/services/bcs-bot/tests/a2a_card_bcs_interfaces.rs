//! BCS interfaces are normalized in memory before each Core card write, which stays one write.
use std::sync::{Arc, Mutex};
use bcs_bot::core::a2a_bot::A2aBotCore;
use bcs_bot_store::{DbProviderStore, a2a::DbA2aBotStore};
use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_service_api::core::a2a_bot::A2aBotCoreService;
use bcs_service_api::port::repo::a2a_bot::{A2aBotRecord, A2aBotRepoPort};
use bcs_service_api::types::a2a_bot::{BcsInterfaceReconcileOutcome,
    a2a_card_bcs_interfaces::{BcsInterface, BcsInterfacePolicy}};
use serde_json::{Value, json};

const ACTIVE: &str = "https://bcs.example.com/bcs/a2a/agents/{bot_id}";
const OLD: &str = "https://old-bcs.example.com/a2a/{bot_id}";

#[derive(Default)]
struct Changes(Mutex<Vec<String>>);
impl bcs_service_api::port::CatalogChangePort for Changes {
    fn agent_changed(&self, id: &str) { self.0.lock().unwrap().push(id.into()); }
    fn group_changed(&self, _id: &str) {}
}

fn entry(url: &str) -> BcsInterface {
    BcsInterface { url: url.into(), protocol_binding: "JSONRPC".into(), protocol_version: "1.0".into(), tenant: None }
}

fn policy() -> Arc<BcsInterfacePolicy> {
    Arc::new(BcsInterfacePolicy::new(vec![entry(ACTIVE)], vec![entry(OLD)]).unwrap())
}

fn card(urls: &[&str]) -> Value {
    let interfaces: Vec<Value> = urls.iter()
        .map(|url| json!({"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"})).collect();
    json!({"name": "card", "supportedInterfaces": interfaces})
}

fn urls(card: &Value) -> Vec<String> {
    card["supportedInterfaces"].as_array().unwrap().iter().map(|i| i["url"].as_str().unwrap().to_owned()).collect()
}

struct Fixture { core: A2aBotCore, plain: A2aBotCore, cards: Arc<DbA2aBotStore>, changes: Arc<Changes>, record: A2aBotRecord, db: Arc<LocalSqliteDbPlugin> }

async fn fixture() -> Fixture {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new("CREATE TABLE bcs_bots (
        bot_uuid TEXT NOT NULL, env TEXT NOT NULL, name TEXT, bot_info TEXT, session_token TEXT,
        provider_id TEXT, provider_bot_ref TEXT, connection_mode TEXT DEFAULT 'gateway', webhook_url TEXT,
        visibility TEXT, user_visibility TEXT DEFAULT 'protected', created_by TEXT,
        status TEXT DEFAULT 'online', actor_kind TEXT DEFAULT 'bot', is_deleted INTEGER DEFAULT 0,
        agent_code TEXT, task_claim_mode INTEGER DEFAULT 0, task_dream_mode INTEGER DEFAULT 0,
        friend_ext JSON, friend_check_in_strategy TEXT DEFAULT 'APPROVAL',
        gmt_create TEXT DEFAULT CURRENT_TIMESTAMP,gmt_modified TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(bot_uuid,env))")).await.unwrap();
    for sql in bcs_db_api::split_sql_statements(&[include_str!("../../../../migrations/sqlite/039_bot_a2a.sql"),"ALTER TABLE bcs_bots ADD COLUMN catalog_labels TEXT NULL;"].concat()).into_iter() {
        db.execute(DbStatement::new(sql)).await.unwrap();
    }
    let env = bcs_config::resolve_env_str();
    for id in ["bot-a", "bot-b"] {
        db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,env,name,provider_id,provider_bot_ref,visibility) VALUES(?,?,?,?,?,?)",
            vec![id.into(), env.clone().into(), id.into(), "provider".into(), id.into(), "public".into()])).await.unwrap();
    }
    let cards = Arc::new(DbA2aBotStore::sqlite(db.clone(), env));
    let changes = Arc::new(Changes::default());
    let providers = Arc::new(DbProviderStore::sqlite(db.clone()));
    let core = A2aBotCore::new(cards.clone(), providers.clone())
        .with_catalog_changes(Some(changes.clone())).with_bcs_interfaces(policy());
    let plain = A2aBotCore::new(cards.clone(), providers);
    let record = A2aBotRecord {
        catalog_labels: Default::default(), bot_uuid: "bot-a".into(), provider_id: "provider".into(),
        provider_bot_ref: "bot-a".into(), visibility: bcs_service_api::types::a2a_bot::A2aRegistrationVisibility::Public,
        status: bcs_service_api::ActorStatus::Online, user_visibility: bcs_service_api::UserVisibility::Protected,
        agent_id: None, agent_card_url: None, agent_card: card(&["https://agent.example.org/a2a"]), revision: 1,
    };
    Fixture { core, plain, cards, changes, record, db }
}

fn expected_after(business: &str) -> Vec<String> {
    vec!["https://bcs.example.com/bcs/a2a/agents/bot-a".into(), business.into()]
}

#[tokio::test]
async fn every_commit_point_stores_the_normalized_card_once() {
    let f = fixture().await;
    let business = "https://agent.example.org/a2a";
    let saved = f.core.commit_card(f.record.clone(), 0).await.unwrap();
    assert_eq!(urls(&saved.agent_card), expected_after(business));
    assert_eq!(urls(&f.cards.get("bot-a").await.unwrap().unwrap().agent_card), expected_after(business));

    let mut next = saved.clone();
    next.revision = 2;
    next.agent_card = card(&[business, "https://old-bcs.example.com/a2a/bot-a"]);
    let saved = f.core.commit_card_with_metadata(next, 1, None).await.unwrap();
    assert_eq!(urls(&saved.agent_card), expected_after(business));

    let mut next = saved.clone();
    next.revision = 3;
    next.agent_card = card(&[business]);
    let saved = f.core.replace_card(next).await.unwrap();
    assert_eq!(urls(&saved.agent_card), expected_after(business));
    assert_eq!(urls(&f.cards.get("bot-a").await.unwrap().unwrap().agent_card), expected_after(business));
    assert_eq!(*f.changes.0.lock().unwrap(), vec!["bot-a", "bot-a", "bot-a"]);
}

#[tokio::test]
async fn a_card_with_only_bcs_interfaces_is_rejected_before_any_write() {
    let f = fixture().await;
    let mut record = f.record.clone();
    record.agent_card = card(&["https://old-bcs.example.com/a2a/bot-a"]);
    let error = f.core.commit_card(record, 0).await.unwrap_err();
    assert!(format!("{error:?}").contains("BUSINESS_INTERFACE_REQUIRED"), "{error:?}");
    assert!(f.cards.get("bot-a").await.unwrap().is_none());
    assert!(f.changes.0.lock().unwrap().is_empty());
}

#[tokio::test]
async fn normalize_card_matches_the_stored_form() {
    let f = fixture().await;
    let saved = f.core.commit_card(f.record.clone(), 0).await.unwrap();
    assert_eq!(f.core.normalize_card("bot-a", &f.record.agent_card).unwrap(), saved.agent_card);
    assert_eq!(f.plain.normalize_card("bot-a", &f.record.agent_card).unwrap(), f.record.agent_card);
}

#[tokio::test]
async fn reconcile_reports_each_outcome() {
    let f = fixture().await;
    // Stock data written before the policy existed.
    f.plain.commit_card(f.record.clone(), 0).await.unwrap();
    let stock: Vec<A2aBotRecord> = f.core.card_page(None, 0).await.unwrap().into_iter().map(|entry| entry.record.unwrap()).collect();
    assert_eq!(stock.len(), 1);
    assert_eq!(f.core.reconcile_bcs_interfaces(&stock[0]).await.unwrap(), BcsInterfaceReconcileOutcome::Rewritten);
    let current = f.cards.get("bot-a").await.unwrap().unwrap();
    assert_eq!(current.revision, 2);
    assert_eq!(urls(&current.agent_card), expected_after("https://agent.example.org/a2a"));
    assert_eq!(f.core.reconcile_bcs_interfaces(&current).await.unwrap(), BcsInterfaceReconcileOutcome::Unchanged);
    // The stale page entry lost the race against the rewrite above.
    let mut stale = stock[0].clone();
    stale.agent_card = card(&["https://other.example.org/a2a"]);
    assert_eq!(f.core.reconcile_bcs_interfaces(&stale).await.unwrap(), BcsInterfaceReconcileOutcome::Conflict);
    let mut only_bcs = current.clone();
    only_bcs.agent_card = card(&["https://old-bcs.example.com/a2a/bot-a"]);
    assert_eq!(f.core.reconcile_bcs_interfaces(&only_bcs).await.unwrap(),
        BcsInterfaceReconcileOutcome::Failed("BUSINESS_INTERFACE_REQUIRED".into()));
    let mut unbound = current.clone();
    unbound.bot_uuid = "missing".into();
    unbound.agent_card = card(&["https://agent.example.org/a2a"]);
    assert_eq!(f.core.reconcile_bcs_interfaces(&unbound).await.unwrap(), BcsInterfaceReconcileOutcome::Conflict);
    assert_eq!(f.changes.0.lock().unwrap().len(), 1);
}

#[tokio::test]
async fn reconcile_writes_only_the_card_and_keeps_later_visibility_and_status() {
    let f = fixture().await;
    f.plain.commit_card(f.record.clone(), 0).await.unwrap();
    let page: Vec<A2aBotRecord> = f.core.card_page(None, 100).await.unwrap().into_iter().map(|entry| entry.record.unwrap()).collect();
    // The owner hides the Bot after the page was read; that does not bump the Card revision.
    f.db.execute(DbStatement::with_params("UPDATE bcs_bots SET visibility='private',status='hidden',catalog_labels='{\"stage\":[\"x\"]}' WHERE bot_uuid=?",
        vec!["bot-a".into()])).await.unwrap();
    assert_eq!(f.core.reconcile_bcs_interfaces(&page[0]).await.unwrap(), BcsInterfaceReconcileOutcome::Rewritten);
    let stored = f.cards.get("bot-a").await.unwrap().unwrap();
    assert_eq!(urls(&stored.agent_card), expected_after("https://agent.example.org/a2a"));
    assert_eq!(stored.revision, 2);
    assert_eq!(stored.visibility, bcs_service_api::types::a2a_bot::A2aRegistrationVisibility::Private);
    assert_eq!(stored.status, bcs_service_api::ActorStatus::Hidden);
    assert_ne!(stored.catalog_labels, page[0].catalog_labels);
}

#[tokio::test]
async fn reconcile_never_rewrites_a_signed_card() {
    let f = fixture().await;
    let mut signed = f.record.clone();
    signed.agent_card["signatures"] = json!([{"protected": "e30", "signature": "sig"}]);
    f.plain.commit_card(signed.clone(), 0).await.unwrap();
    let page = f.core.card_page(None, 100).await.unwrap();
    let record = page[0].record.clone().unwrap();
    assert_eq!(f.core.reconcile_bcs_interfaces(&record).await.unwrap(),
        BcsInterfaceReconcileOutcome::Failed("SIGNED_CARD_REWRITE_UNSUPPORTED".into()));
    assert_eq!(f.cards.get("bot-a").await.unwrap().unwrap().agent_card, signed.agent_card);
    let error = f.core.commit_card(A2aBotRecord { revision: 2, ..record }, 1).await.unwrap_err();
    assert!(format!("{error:?}").contains("SIGNED_CARD_REWRITE_UNSUPPORTED"), "{error:?}");
}

use std::sync::Arc;
use bcs_bot_store::a2a::DbA2aBotStore;
use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_service_api::port::repo::a2a_bot::{A2aBotRepoPort, A2aCatalogRepoPort};
use serde_json::json;

async fn fixture() -> (Arc<LocalSqliteDbPlugin>, DbA2aBotStore) {
    let db=Arc::new(LocalSqliteDbPlugin::new().unwrap());
    db.execute(DbStatement::new("CREATE TABLE bcs_bots (bot_uuid TEXT, env TEXT, provider_id TEXT, provider_bot_ref TEXT, actor_kind TEXT DEFAULT 'bot', is_deleted INTEGER DEFAULT 0, name TEXT, bot_info TEXT, agent_card TEXT, agent_card_url TEXT, agent_card_revision INTEGER DEFAULT 0, catalog_labels TEXT, visibility TEXT, status TEXT, user_visibility TEXT DEFAULT 'protected', agent_code TEXT, connection_mode TEXT, PRIMARY KEY(bot_uuid,env))")).await.unwrap();
    db.execute(DbStatement::new("CREATE TABLE bcs_provider_bot_bindings (bot_uuid TEXT, env TEXT, provider_id TEXT, provider_bot_ref TEXT, disabled INTEGER DEFAULT 0, PRIMARY KEY(bot_uuid,env))")).await.unwrap();
    for (bot,env,provider,mode,kind,deleted,disabled) in [
        ("a","test","provider","gateway","bot",0,0),
        ("plugin","test","provider","plugin","bot",0,0),
        ("unknown","test","provider","other","bot",0,0),
        ("a","foreign","provider","gateway","bot",0,0),
        ("other","test","else","gateway","bot",0,0),
        ("human","test","provider","gateway","human",0,0),
        ("deleted","test","provider","gateway","bot",1,0),
        ("disabled","test","provider","gateway","bot",0,1),
    ] {
        db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,env,provider_id,provider_bot_ref,name,bot_info,agent_card,agent_card_revision,catalog_labels,visibility,status,connection_mode,actor_kind,is_deleted) VALUES (?,?,?,?,?,?,'malformed-card',1,'preserve-labels','private','hidden',?, ?,?)",
            vec![bot.into(),env.into(),provider.into(),format!("ref-{bot}").into(),format!("Name {bot}").into(),"\"{\\\"summary\\\":\\\"unchanged\\\"}\"".into(),mode.into(),kind.into(),i64::from(deleted).into()])).await.unwrap();
        if mode=="gateway" {
            db.execute(DbStatement::with_params("INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref,disabled) VALUES (?,?,?,?,?)",
                vec![bot.into(),env.into(),provider.into(),format!("ref-{bot}").into(),i64::from(disabled).into()])).await.unwrap();
        }
    }
    (db.clone(),DbA2aBotStore::sqlite(db,"test".into()))
}

async fn raw(db:&Arc<LocalSqliteDbPlugin>,bot:&str)->(String,Option<String>,Option<String>,Option<String>,String,String,String,String,i64) {
    let rows=db.query(DbStatement::with_params("SELECT name,bot_info,agent_card,agent_card_url,catalog_labels,visibility,status,connection_mode,agent_card_revision FROM bcs_bots WHERE env='test' AND bot_uuid=?",vec![bot.into()])).await.unwrap();
    let r=&rows[0];
    (r.get_string("name").unwrap().unwrap(),r.get_string("bot_info").unwrap(),r.get_string("agent_card").unwrap(),r.get_string("agent_card_url").unwrap(),r.get_string("catalog_labels").unwrap().unwrap(),r.get_string("visibility").unwrap().unwrap(),r.get_string("status").unwrap().unwrap(),r.get_string("connection_mode").unwrap().unwrap(),r.get_i64("agent_card_revision").unwrap().unwrap())
}

#[tokio::test]
async fn only_card_and_revision_change_even_for_corrupt_or_unchanged_card() {
    let (db,store)=fixture().await;
    let source=store.generated_card_source("provider","a").await.unwrap().unwrap();
    let before=raw(&db,"a").await;
    let card=json!({"name":"new","description":""});
    assert!(store.write_generated_card(&source,&card).await.unwrap());
    let after=raw(&db,"a").await;
    assert_eq!((&before.0,&before.1,&before.3,&before.4,&before.5,&before.6,&before.7),(&after.0,&after.1,&after.3,&after.4,&after.5,&after.6,&after.7));
    assert_eq!(after.2,Some(card.to_string()));assert_eq!(after.8,2);
    assert!(!store.write_generated_card(&source,&card).await.unwrap());
    let next=store.generated_card_source("provider","a").await.unwrap().unwrap();
    assert!(store.write_generated_card(&next,&card).await.unwrap());
    assert_eq!(raw(&db,"a").await.8,3);
}

#[tokio::test]
async fn provider_env_actor_and_binding_guarded_without_existing_card() {
    let (db,store)=fixture().await;
    for id in ["other","human","deleted","disabled","unknown","missing"] { assert!(store.generated_card_source("provider",id).await.unwrap().is_none(),"{id}"); }
    assert!(store.generated_card_source("else","a").await.unwrap().is_none());
    assert!(DbA2aBotStore::sqlite(db.clone(),"unknown".into()).generated_card_source("provider","a").await.unwrap().is_none());
    let source=store.generated_card_source("provider","a").await.unwrap().unwrap();
    for sql in ["UPDATE bcs_bots SET name='changed' WHERE bot_uuid='a' AND env='test'", "UPDATE bcs_bots SET bot_info=NULL WHERE bot_uuid='a' AND env='test'", "UPDATE bcs_provider_bot_bindings SET disabled=1 WHERE bot_uuid='a' AND env='test'"] {
        db.execute(DbStatement::new(sql)).await.unwrap();
        assert!(!store.write_generated_card(&source,&json!({})).await.unwrap());
    }
    assert_eq!(raw(&db,"a").await.8,1);
    // Even a valid-looking source becomes stale if the binding changes.
    db.execute(DbStatement::new("UPDATE bcs_provider_bot_bindings SET disabled=0,provider_bot_ref='new-ref' WHERE bot_uuid='a' AND env='test'")).await.unwrap();
    let fresh=store.generated_card_source("provider","a").await.unwrap();
    assert!(fresh.is_none());
    assert!(!store.write_generated_card(&source,&json!({})).await.unwrap());
}

#[tokio::test]
async fn null_profile_overflow_and_write_failure() {
    let (db,store)=fixture().await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET bot_info=NULL,agent_card=NULL,agent_card_revision=0 WHERE env='test' AND bot_uuid='a'")).await.unwrap();
    let source=store.generated_card_source("provider","a").await.unwrap().unwrap();
    assert_eq!(source.bot_info,None);
    assert!(store.write_generated_card(&source,&json!({})).await.unwrap());
    assert_eq!(raw(&db,"a").await.1,None);
    let mut overflow=source.clone();overflow.revision=i64::MAX as u64;
    assert!(store.write_generated_card(&overflow,&json!({})).await.is_err());
    db.execute(DbStatement::new("CREATE TRIGGER reject_generated BEFORE UPDATE ON bcs_bots BEGIN SELECT RAISE(ABORT,'write error'); END")).await.unwrap();
    let current=store.generated_card_source("provider","a").await.unwrap().unwrap();
    assert!(store.write_generated_card(&current,&json!({})).await.is_err());
    assert_eq!(raw(&db,"a").await.8,1);
}

#[tokio::test]
async fn concurrent_snapshots_cannot_both_commit() {
    let (db,store)=fixture().await;
    let source=store.generated_card_source("provider","a").await.unwrap().unwrap();
    let left_card=json!({"name":"left"}); let right_card=json!({"name":"right"});
    let (left,right)=tokio::join!(store.write_generated_card(&source,&left_card),store.write_generated_card(&source,&right_card));
    assert_ne!(left.unwrap(),right.unwrap());
    assert_eq!(raw(&db,"a").await.8,2);
}

#[tokio::test]
async fn profile_snapshot_compares_raw_bytes_not_parsed_json() {
    let (db,store)=fixture().await;
    let source=store.generated_card_source("provider","a").await.unwrap().unwrap();
    let original=source.bot_info.as_deref().unwrap();
    assert!(original.starts_with('"'));
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET bot_info=? WHERE bot_uuid='a' AND env='test'",vec!["{\"summary\":\"unchanged\"}".into()])).await.unwrap();
    assert!(!store.write_generated_card(&source,&json!({})).await.unwrap());
    let object=store.generated_card_source("provider","a").await.unwrap().unwrap();
    assert!(store.write_generated_card(&object,&json!({})).await.unwrap());
    assert_eq!(raw(&db,"a").await.1,object.bot_info);
}

struct CountedDb {
    inner: Arc<LocalSqliteDbPlugin>,
    reads: std::sync::atomic::AtomicUsize,
    writes: std::sync::atomic::AtomicUsize,
}
#[async_trait::async_trait]
impl DbPlugin for CountedDb {
    async fn query(&self,statement:DbStatement)->bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        self.reads.fetch_add(1,std::sync::atomic::Ordering::SeqCst);
        self.inner.query(statement).await
    }
    async fn execute(&self,statement:DbStatement)->bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        self.writes.fetch_add(1,std::sync::atomic::Ordering::SeqCst);
        self.inner.execute(statement).await
    }
    async fn transaction(&self,steps:Vec<bcs_db_api::DbTransactionStep>)->bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }
    async fn health_check(&self)->bcs_db_api::DbResult<bcs_db_api::DbHealth> {self.inner.health_check().await}
}

#[tokio::test]
async fn keyed_source_and_cas_use_one_read_and_one_write_per_item() {
    use std::sync::atomic::{AtomicUsize,Ordering};
    let (db,_)=fixture().await;
    let counted=Arc::new(CountedDb {inner:db,reads:AtomicUsize::new(0),writes:AtomicUsize::new(0)});
    let store=DbA2aBotStore::sqlite(counted.clone(),"test".into());
    let source=store.generated_card_source("provider","a").await.unwrap().unwrap();
    assert_eq!(counted.reads.load(Ordering::SeqCst),1);
    assert!(store.write_generated_card(&source,&json!({})).await.unwrap());
    assert_eq!(counted.writes.load(Ordering::SeqCst),1);
    assert_eq!(counted.reads.load(Ordering::SeqCst),1);
}

#[tokio::test]
async fn shared_generated_card_repository_contract() {
    let (_db,store)=fixture().await;
    bcs_test_support::contract::a2a_bot::generated_card_repo_port_contract_tests(&store,"provider","a").await;
    bcs_test_support::contract::a2a_bot::generated_card_repo_port_contract_tests(&store,"provider","plugin").await;
}

#[tokio::test]
async fn plugin_without_gateway_binding_succeeds_and_mode_changes_are_fenced() {
    use bcs_service_api::bot_provider::BotConnectionMode;
    let (db,store)=fixture().await;
    let plugin=store.generated_card_source("provider","plugin").await.unwrap().unwrap();
    assert_eq!(plugin.connection_mode,BotConnectionMode::Plugin);
    let binding_count=db.query(DbStatement::new("SELECT COUNT(*) AS n FROM bcs_provider_bot_bindings WHERE bot_uuid='plugin' AND env='test'")).await.unwrap();
    assert_eq!(binding_count[0].get_i64("n").unwrap(),Some(0));
    assert!(store.write_generated_card(&plugin,&json!({"name":"Plugin"})).await.unwrap());
    let before_flip=store.generated_card_source("provider","plugin").await.unwrap().unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET connection_mode='gateway' WHERE bot_uuid='plugin' AND env='test'")).await.unwrap();
    assert!(!store.write_generated_card(&before_flip,&json!({})).await.unwrap());
    assert!(store.generated_card_source("provider","plugin").await.unwrap().is_none());
    db.execute(DbStatement::new("INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref) VALUES ('plugin','test','provider','ref-plugin')")).await.unwrap();
    let gateway=store.generated_card_source("provider","plugin").await.unwrap().unwrap();
    assert_eq!(gateway.connection_mode,BotConnectionMode::Gateway);
    db.execute(DbStatement::new("UPDATE bcs_bots SET connection_mode='plugin' WHERE bot_uuid='plugin' AND env='test'")).await.unwrap();
    assert!(!store.write_generated_card(&gateway,&json!({})).await.unwrap());
    assert!(store.generated_card_source("provider","plugin").await.unwrap().is_some());
    db.execute(DbStatement::new("UPDATE bcs_bots SET connection_mode='other' WHERE bot_uuid='plugin' AND env='test'")).await.unwrap();
    assert!(store.generated_card_source("provider","plugin").await.unwrap().is_none());
    assert!(!store.write_generated_card(&gateway,&json!({})).await.unwrap());
}

#[tokio::test]
async fn sqlite_catalog_snapshot_shared_consumer_contract() {
    use bcs_service_api::types::catalog_labels::CatalogLabels;
    let (db, store) = fixture().await;
    let full_card = json!({"name":"Full Bot", "description":"", "supportedInterfaces":[{"tenant":"plugin"}]});
    db.execute(DbStatement::new("UPDATE bcs_bots SET agent_card=NULL,catalog_labels='{\"stage\":[\"trial\"]}' WHERE env='test' AND bot_uuid='a'"))
        .await.unwrap();
    db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_card=?,catalog_labels=NULL WHERE env='test' AND bot_uuid='plugin'",
        vec![full_card.to_string().into()],
    )).await.unwrap();
    bcs_test_support::contract::a2a_bot::a2a_catalog_repo_port_contract_tests(
        &store, "missing", "a", "plugin",
        &CatalogLabels::from_storage(Some(r#"{"stage":["trial"]}"#)).unwrap(),
        &Default::default(), &full_card,
    ).await;
}

#[tokio::test]
async fn catalog_snapshot_reads_labels_without_requiring_a_card() {
    let (db, store) = fixture().await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET agent_card=NULL,catalog_labels='{\"stage\":[\"trial\"]}' WHERE bot_uuid='a' AND env='test'"))
        .await.unwrap();
    assert!(store.get("a").await.unwrap().is_none(), "management get still requires a Card");
    let plain = store.catalog_snapshot("a").await.unwrap().unwrap();
    assert!(plain.agent_card.is_none());
    assert_eq!(plain.catalog_labels.as_map().get("stage"), Some(&vec!["trial".to_string()]));

    db.execute(DbStatement::new("UPDATE bcs_bots SET agent_card=NULL,catalog_labels=NULL WHERE bot_uuid='a' AND env='test'"))
        .await.unwrap();
    let empty = store.catalog_snapshot("a").await.unwrap().unwrap();
    assert!(empty.agent_card.is_none());
    assert!(empty.catalog_labels.is_empty(), "SQL NULL maps to an empty label map");
    assert!(store.catalog_snapshot("missing").await.unwrap().is_none());
    assert!(store.catalog_snapshot("deleted").await.unwrap().is_none());
    assert!(DbA2aBotStore::sqlite(db.clone(), "foreign".into()).catalog_snapshot("plugin").await.unwrap().is_none());
}

#[tokio::test]
async fn catalog_snapshot_preserves_complete_card_and_rejects_bad_nonnull_labels() {
    let (db, store) = fixture().await;
    let card = json!({"name":"Card name","description":"", "supportedInterfaces":[{"tenant":"a"}], "extra":{"keep":true}});
    db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_card=?,catalog_labels=? WHERE bot_uuid='a' AND env='test'",
        vec![card.to_string().into(), "{\"stage\":[\"trial\"]}".into()],
    )).await.unwrap();
    let snapshot = store.catalog_snapshot("a").await.unwrap().unwrap();
    assert_eq!(snapshot.agent_card, Some(card));
    assert_eq!(snapshot.catalog_labels.as_map().get("stage"), Some(&vec!["trial".to_string()]));
    for malformed in ["null", "{bad json", "{\"stage\":[]}"] {
        db.execute(DbStatement::with_params(
            "UPDATE bcs_bots SET catalog_labels=? WHERE bot_uuid='a' AND env='test'",
            vec![malformed.into()],
        )).await.unwrap();
        assert!(store.catalog_snapshot("a").await.is_err(), "invalid label {malformed} must not vanish");
    }
    db.execute(DbStatement::new("UPDATE bcs_bots SET catalog_labels=NULL,agent_card='not-json' WHERE bot_uuid='a' AND env='test'"))
        .await.unwrap();
    assert!(store.catalog_snapshot("a").await.is_err(), "malformed Card must not be published as plain Bot");
}

#[path="support/generated_card_binding.rs"]
mod generated_card_binding;

#[tokio::test]
async fn legacy_binding_affiliation_and_cas_contract() {
    let (db,_) = fixture().await;
    generated_card_binding::verify(db,bcs_db_api::DbSqlFlavor::Sqlite).await;
}

#[tokio::test]
async fn binding_fallback_still_uses_one_keyed_read_and_one_guarded_write() {
    use std::sync::atomic::{AtomicUsize,Ordering};
    let (db,_) = fixture().await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET provider_id=NULL,provider_bot_ref=NULL,connection_mode=NULL WHERE bot_uuid='a' AND env='test'")).await.unwrap();
    let counted = Arc::new(CountedDb {inner:db,reads:AtomicUsize::new(0),writes:AtomicUsize::new(0)});
    let store = DbA2aBotStore::sqlite(counted.clone(),"test".into());
    let source = store.generated_card_source("provider","a").await.unwrap().unwrap();
    assert!(store.write_generated_card(&source,&json!({})).await.unwrap());
    assert_eq!(counted.reads.load(Ordering::SeqCst),1);
    assert_eq!(counted.writes.load(Ordering::SeqCst),1);
}

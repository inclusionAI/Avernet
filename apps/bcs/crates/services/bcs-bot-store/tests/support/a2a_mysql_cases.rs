//! Shared native MySQL cases for the isolated store test and full-chain CI gate.
#[path="a2a_provider_alias.rs"]
mod provider_alias;
#[path="generated_card_binding.rs"]
mod generated_card_binding;
use std::sync::Arc;
use bcs_bot_store::a2a::DbA2aBotStore;
use bcs_chat_run_store::a2a::DbA2aRunStore;
use bcs_db_api::{DbPlugin,DbSqlFlavor,DbStatement};
use bcs_service_api::port::repo::a2a_bot::*;
use bcs_service_api::port::repo::a2a_run::*;
use bcs_test_support::contract::a2a_bot::{a2a_bot_repo_port_contract_tests,a2a_run_repo_port_contract_tests};
use serde_json::json;

fn card()->A2aBotRecord {
    A2aBotRecord {
        catalog_labels: serde_json::from_value(json!({"stage":["trial"],"region":["a","b"]})).unwrap(),
        bot_uuid: "a2a-bot".into(),
        provider_id: "provider".into(),
        provider_bot_ref: "remote".into(),
        visibility: A2aRegistrationVisibility::Protected,
        status: bcs_service_api::ActorStatus::Online,
        user_visibility: bcs_service_api::UserVisibility::Protected,
        agent_id: None,
        agent_card_url: Some("https://example.org/card".into()),
        agent_card: json!({"name":"Agent","description":"服务能力","supportedInterfaces":[{"url":"https://example.org/a2a/bots/remote","protocolBinding":"HTTP+JSON","protocolVersion":"1.0"}],
            "skills":[{"id":"refund_lookup","name":"查询","description":"完整说明 100%_exact foo~bar","tags":["invoice-tag"],"unknown":{"keep":true}}]}),
        revision:1,
    }
}
fn run()->A2aRunRecord {
    let card=card();
    let interface=select_a2a_interface(&card.agent_card,|_,_|true).unwrap();
    A2aRunRecord {run_id:"a2a-run".into(),scope:A2aContextScope {bot_id:card.bot_uuid,session_id:"session".into(),provider_id:"provider".into(),
        provider_bot_ref:"remote".into(),interface_url:interface.url.clone(),tenant:None,route_fingerprint:None},group_id:"group".into(),interface,
        credential_kind:"downlink_bcs_to_provider".into(),extensions:vec![],message_id:"initial-message".into(),request_digest:"digest".into(),
        remote_task_id:None,context_id:None,task_version:None,state:A2aRunState::Submitting,deadline_ms:121000,budget:None,pending_input:None,updated_at_ms:1000,version:1}
}

/// The caller owns a fully migrated disposable schema and its cleanup.
pub async fn verify(db:Arc<dyn DbPlugin>) {
    let columns=db.query(DbStatement::new("SELECT COLUMN_NAME AS name FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='bcs_bots' AND (COLUMN_NAME LIKE 'a2a_%' OR COLUMN_NAME LIKE 'agent_card%') ORDER BY COLUMN_NAME")).await.unwrap();
    let names=columns.iter().map(|row|row.get_string("name").unwrap().unwrap()).collect::<Vec<_>>();
    assert_eq!(names,vec!["agent_card","agent_card_revision","agent_card_url"]);

    db.execute(DbStatement::new("INSERT INTO bcs_bots (bot_uuid,name,env,provider_id,provider_bot_ref,connection_mode) VALUES ('a2a-bot','Billing %_exact','a2a-test','provider','remote','gateway')")).await.unwrap();
    let cards=DbA2aBotStore::new(db.clone(),"a2a-test".into(),DbSqlFlavor::Mysql);
    a2a_bot_repo_port_contract_tests(&cards,card()).await;
    for query in ["AGENT", "%_exact", "完整说明","100%_exact","foo~bar","invoice-tag","REFUND_LOOKUP"] {
        assert_eq!(cards.discovery_cards(&["a2a-bot".into()],Some(query),&[]).await.unwrap()["a2a-bot"],Some(card().agent_card),"{query}");
    }
    for query in ["Billing X_exact", "100X_exact","100%Xexact","fooXbar","not-present"] {
        assert_eq!(cards.discovery_cards(&["a2a-bot".into()],Some(query),&[]).await.unwrap()["a2a-bot"],None,"{query}");
    }
    assert_eq!(cards.discovery_cards(&["a2a-bot".into()],None,&["REFUND_LOOKUP".into()]).await.unwrap()["a2a-bot"],Some(card().agent_card));
    assert_eq!(cards.discovery_cards(&["a2a-bot".into()],Some("agent"),&["REFUND_LOOKUP".into()]).await.unwrap()["a2a-bot"],Some(card().agent_card));
    assert_eq!(cards.discovery_cards(&["a2a-bot".into()],Some("agent"),&["legacy-skill".into()]).await.unwrap()["a2a-bot"],None);
    assert!(DbA2aBotStore::new(db.clone(),"foreign".into(),DbSqlFlavor::Mysql).get("a2a-bot").await.unwrap().is_none());
    assert!(cards.availability_many(&["a2a-bot".into()]).await.unwrap()[0].ready);
    db.execute(DbStatement::new("ALTER TABLE bcs_bots ADD CONSTRAINT reject_a2a_card CHECK (agent_card_revision <> 2)")).await.unwrap();
    let mut update=card();update.revision=2;
    assert!(cards.compare_and_set(&update,1).await.is_err());assert_eq!(cards.get("a2a-bot").await.unwrap().unwrap().revision,1);
    db.execute(DbStatement::new("ALTER TABLE bcs_bots DROP CHECK reject_a2a_card")).await.unwrap();
    // Inline updates clear the optional source and leave periodic URL scans.
    let mut inline=card();inline.revision=2;inline.agent_card_url=None;
    assert!(cards.compare_and_set(&inline,1).await.unwrap());
    assert_eq!(cards.get("a2a-bot").await.unwrap(),Some(inline));
    assert!(cards.refreshable(None,16).await.unwrap().is_empty());
    let runs=DbA2aRunStore::new(db.clone(),"a2a-test".into(),DbSqlFlavor::Mysql);
    a2a_run_repo_port_contract_tests(&runs,run()).await;
    bcs_test_support::contract::a2a_bot::a2a_message_context_contract_tests(&runs,run()).await;
    let mut first=run();first.run_id="failed-association".into();first.scope.session_id="another-session".into();
    assert!(runs.create(&first).await.unwrap());
    db.execute(DbStatement::new("ALTER TABLE bcs_a2a_contexts ADD CONSTRAINT reject_a2a_context CHECK (context_id <> 'another-context')")).await.unwrap();
    let mut accepted=first.clone();accepted.version=2;accepted.remote_task_id=Some("another-remote-task".into());accepted.context_id=Some("another-context".into());accepted.state=A2aRunState::Running;
    assert!(runs.compare_and_set(&accepted,1).await.is_err());assert_eq!(runs.get(&first.run_id).await.unwrap(),Some(first.clone()));
    assert!(runs.context(&first.scope).await.unwrap().is_none());
    let orphan=db.query(DbStatement::new("SELECT COUNT(*) AS found FROM bcs_a2a_tasks WHERE env='a2a-test' AND remote_task_id='another-remote-task'")).await.unwrap();
    assert_eq!(orphan[0].get_i64("found").unwrap(),Some(0),"failed context association must roll back the Task reservation too");
    db.execute(DbStatement::new("ALTER TABLE bcs_a2a_contexts DROP CHECK reject_a2a_context")).await.unwrap();
    for table in ["bcs_a2a_tasks", "bcs_a2a_run_bindings", "bcs_a2a_contexts"] {
        let rows=db.query(DbStatement::new(format!("SELECT id, CAST(gmt_create AS CHAR) AS created, CAST(gmt_modified AS CHAR) AS modified FROM {table} LIMIT 1"))).await.unwrap();
        assert!(rows[0].get_i64("id").unwrap().unwrap()>0);
        assert!(rows[0].get_string("created").unwrap().is_some());
        assert!(rows[0].get_string("modified").unwrap().is_some());
    }
    bcs_test_support::contract::a2a_bot::a2a_many_run_task_contract_tests(&runs,run()).await;
    verify_generated_card_storage(db.clone()).await;
    generated_card_binding::verify(db.clone(),DbSqlFlavor::Mysql).await;
    verify_source_identity(db.clone()).await;
    provider_alias::verify(db.clone(),&bcs_bot_store::DbProviderStore::mysql(db.clone())).await;
    println!("A2A MySQL: Card/Run, JSON search, transactional failure and shared Task contracts passed");
}


async fn verify_source_identity(db:Arc<dyn DbPlugin>) {
    use bcs_service_api::types::a2a_bot::a2a_management::SOURCE_AGENT_EXTENSION;
    db.execute(DbStatement::new("INSERT INTO bcs_providers (provider_id,env,name,config,created_by,owners) VALUES ('source-provider','source-test','Source','{}','owner','[]')")).await.unwrap();
    db.execute(DbStatement::new("INSERT INTO bcs_bots (bot_uuid,name,env,provider_id,provider_bot_ref,connection_mode) VALUES ('source-a','Source A','source-test','source-provider','a','gateway'),('source-b','Source B','source-test','source-provider','b','gateway')")).await.unwrap();
    let store=DbA2aBotStore::new(db.clone(),"source-test".into(),DbSqlFlavor::Mysql);
    let mut a=card();a.bot_uuid="source-a".into();a.provider_id="source-provider".into();a.provider_bot_ref="a".into();a.agent_card["name"]=json!("Source A");
    a.agent_card["capabilities"]=json!({"extensions":[{"uri":SOURCE_AGENT_EXTENSION,"required":false,"params":{"party":"first_party"}}]});
    let mut b=a.clone();b.bot_uuid="source-b".into();b.provider_bot_ref="b".into();
    let (left,right)=tokio::join!(store.compare_and_set(&a,0),store.compare_and_set(&b,0));
    assert!(left.unwrap());assert!(right.unwrap());
    assert_eq!(store.get_by_provider_ref("source-provider","a").await.unwrap().unwrap().bot_uuid,a.bot_uuid);
    assert!(store.get_by_provider_ref("source-provider","A").await.unwrap().is_none());
    assert_eq!(store.get_by_provider_ref("source-provider","b").await.unwrap().unwrap().bot_uuid,b.bot_uuid);
    let mut changed=a;changed.agent_card["capabilities"]["extensions"]=json!([]);
    assert_eq!(store.replace(&changed).await.unwrap().agent_card,changed.agent_card);
}

async fn verify_generated_card_storage(db:Arc<dyn DbPlugin>) {
    let wrapped=serde_json::to_string(&json!({"summary":"raw"}).to_string()).unwrap();
    db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,name,env,provider_id,provider_bot_ref,connection_mode,bot_info,agent_card,catalog_labels) VALUES ('generated-bot','Current','generated-test','provider','ref','plugin',?,'not-json','{\"keep\":1}')", vec![wrapped.clone().into()])).await.unwrap();
    // Real Provider Plugin membership carries no gateway binding row.
    let binding=db.query(DbStatement::new("SELECT COUNT(*) AS n FROM bcs_provider_bot_bindings WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    assert_eq!(binding[0].get_i64("n").unwrap(),Some(0));
    let store=DbA2aBotStore::new(db.clone(),"generated-test".into(),DbSqlFlavor::Mysql);
    let source=store.generated_card_source("provider","generated-bot").await.unwrap().unwrap();
    let original=source.bot_info.clone();
    assert_eq!(original.as_deref(),Some(wrapped.as_str()));
    assert!(store.write_generated_card(&source,&json!({"description":""})).await.unwrap());
    assert!(!store.write_generated_card(&source,&json!({"description":""})).await.unwrap());
    let next=store.generated_card_source("provider","generated-bot").await.unwrap().unwrap();
    assert_eq!(next.bot_info,original);
    assert!(store.write_generated_card(&next,&json!({"description":""})).await.unwrap());
    let rows=db.query(DbStatement::new("SELECT agent_card_revision,bot_info,catalog_labels,connection_mode,name,agent_card FROM bcs_bots WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    let row=&rows[0];
    assert_eq!(row.get_i64("agent_card_revision").unwrap(),Some(2));
    assert_eq!(row.get_string("bot_info").unwrap(),original);
    // Native MySQL JSON is returned as bytes and normalizes JSON whitespace.
    // Use the same DB conversion boundary as the production catalog reader.
    let labels = bcs_db_api::db_get_column_opt::<String>(row,"catalog_labels").unwrap().unwrap();
    assert_eq!(serde_json::from_str::<serde_json::Value>(&labels).unwrap(),json!({"keep":1}));
    assert_eq!(row.get_string("connection_mode").unwrap().as_deref(),Some("plugin"));
    assert_eq!(row.get_string("name").unwrap().as_deref(),Some("Current"));
    assert_eq!(row.get_string("agent_card").unwrap().as_deref(),Some("{\"description\":\"\"}"));
    // String-wrapped JSON and object JSON are semantically equal but not byte-equal.
    db.execute(DbStatement::with_params("UPDATE bcs_bots SET bot_info=? WHERE bot_uuid='generated-bot' AND env='generated-test'",vec![json!({"summary":"raw"}).to_string().into()])).await.unwrap();
    assert!(!store.write_generated_card(&next,&json!({})).await.unwrap());
    let fresh=store.generated_card_source("provider","generated-bot").await.unwrap().unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET name='current' WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    assert!(!store.write_generated_card(&fresh,&json!({})).await.unwrap());
    let fresh=store.generated_card_source("provider","generated-bot").await.unwrap().unwrap();
    db.execute(DbStatement::new("ALTER TABLE bcs_bots ADD CONSTRAINT reject_generated_card_revision CHECK (agent_card_revision <> 3)")).await.unwrap();
    assert!(store.write_generated_card(&fresh,&json!({})).await.is_err());
    assert_eq!(store.generated_card_source("provider","generated-bot").await.unwrap().unwrap().revision,2);
    db.execute(DbStatement::new("ALTER TABLE bcs_bots DROP CHECK reject_generated_card_revision")).await.unwrap();
    // A mode switch is fenced; Gateway requires a live matching binding.
    db.execute(DbStatement::new("UPDATE bcs_bots SET connection_mode='gateway' WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    assert!(!store.write_generated_card(&fresh,&json!({})).await.unwrap());
    assert!(store.generated_card_source("provider","generated-bot").await.unwrap().is_none());
    db.execute(DbStatement::new("INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref,disabled) VALUES ('generated-bot','generated-test','provider','ref',0)")).await.unwrap();
    let gateway=store.generated_card_source("provider","generated-bot").await.unwrap().unwrap();
    db.execute(DbStatement::new("UPDATE bcs_provider_bot_bindings SET disabled=1 WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    assert!(store.generated_card_source("provider","generated-bot").await.unwrap().is_none());
    assert!(!store.write_generated_card(&gateway,&json!({})).await.unwrap());
    db.execute(DbStatement::new("UPDATE bcs_provider_bot_bindings SET disabled=0,provider_bot_ref='moved' WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    assert!(store.generated_card_source("provider","generated-bot").await.unwrap().is_none());
    assert!(!store.write_generated_card(&gateway,&json!({})).await.unwrap());
    // Exercise the shared trait contract with Plugin membership and no binding.
    db.execute(DbStatement::new("DELETE FROM bcs_provider_bot_bindings WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    db.execute(DbStatement::new("UPDATE bcs_bots SET connection_mode='plugin' WHERE bot_uuid='generated-bot' AND env='generated-test'")).await.unwrap();
    bcs_test_support::contract::a2a_bot::generated_card_repo_port_contract_tests(&store,"provider","generated-bot").await;
}

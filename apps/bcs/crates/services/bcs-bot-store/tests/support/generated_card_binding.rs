//! Same legacy affiliation/CAS matrix on SQLite and real MySQL.
use std::sync::Arc;
use bcs_bot_store::a2a::DbA2aBotStore;
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement, db_get_column_opt};
use bcs_service_api::port::repo::a2a_bot::A2aBotRepoPort;
use serde_json::json;

const ENV: &str = "generated-binding-test";
const PROVIDER: &str = "binding-owner";

async fn seed(db: &Arc<dyn DbPlugin>, id: &str, provider: Option<&str>, reference: Option<&str>,
    mode: Option<&str>, binding: Option<(&str, &str, &str, i64)>) {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid,env,name,provider_id,provider_bot_ref,connection_mode,bot_info,agent_card_url,catalog_labels,visibility,status) VALUES (?,?,?,?,?,?,?,?,'{}','private','hidden')",
        vec![id.into(),ENV.into(),id.into(),provider.into(),reference.into(),mode.into(),
            "\"{\\\"summary\\\":\\\"legacy\\\",\\\"unknown\\\":1}\"".into(),"https://example.org/retained-card".into()],
    )).await.unwrap();
    if let Some((provider, reference, env, disabled)) = binding {
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref,disabled) VALUES (?,?,?,?,?)",
            vec![id.into(),env.into(),provider.into(),reference.into(),disabled.into()],
        )).await.unwrap();
    }
}

async fn preserved(db: &Arc<dyn DbPlugin>, id: &str) -> Vec<Option<String>> {
    let fields = ["provider_id", "provider_bot_ref", "connection_mode", "name", "bot_info",
        "agent_card_url", "catalog_labels", "visibility", "status", "user_visibility"];
    let rows = db.query(DbStatement::with_params(format!(
        "SELECT {} FROM bcs_bots WHERE bot_uuid=? AND env=?", fields.join(",")
    ),vec![id.into(),ENV.into()])).await.unwrap();
    fields.iter().map(|field| db_get_column_opt::<String>(&rows[0],field).unwrap()).collect()
}

pub async fn verify(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) {
    let store = DbA2aBotStore::new(db.clone(),ENV.into(),flavor);
    for (id, provider, reference, mode, binding, accepted) in [
        ("legacy-null",None,None,None,Some((PROVIDER,"legacy-null",ENV,0)),true),
        ("legacy-empty",Some(""),Some(""),Some(""),Some((PROVIDER,"legacy-empty",ENV,0)),true),
        ("legacy-space",Some("  "),Some("  "),None,Some((PROVIDER,"legacy-space",ENV,0)),true),
        ("legacy-ref",None,Some("legacy-ref"),Some("gateway"),Some((PROVIDER,"legacy-ref",ENV,0)),true),
        ("legacy-plugin",None,None,Some("plugin"),Some((PROVIDER,"legacy-plugin",ENV,0)),true),
        ("canonical-plugin",Some(PROVIDER),Some("canonical-plugin"),Some("plugin"),None,true),
        ("canonical-gateway",Some(PROVIDER),Some("canonical-gateway"),Some("gateway"),Some((PROVIDER,"canonical-gateway",ENV,0)),true),
        ("canonical-conflict",Some("another-owner"),Some("canonical-conflict"),Some("gateway"),Some((PROVIDER,"canonical-conflict",ENV,0)),false),
        ("gateway-conflict",Some(PROVIDER),Some("gateway-conflict"),Some("gateway"),Some(("another-owner","gateway-conflict",ENV,0)),false),
        ("plugin-binding-ignored",Some(PROVIDER),Some("plugin-binding-ignored"),Some("plugin"),Some(("another-owner","plugin-binding-ignored",ENV,0)),true),
        ("legacy-ref-conflict",None,Some("canonical-ref"),None,Some((PROVIDER,"legacy-ref-conflict",ENV,0)),false),
        ("canonical-missing-ref",Some(PROVIDER),None,Some("gateway"),Some((PROVIDER,"canonical-missing-ref",ENV,0)),false),
        ("canonical-missing-mode",Some(PROVIDER),Some("canonical-missing-mode"),None,Some((PROVIDER,"canonical-missing-mode",ENV,0)),false),
        ("legacy-no-binding",None,None,None,None,false),
        ("legacy-disabled",None,None,None,Some((PROVIDER,"legacy-disabled",ENV,1)),false),
        ("legacy-foreign",None,None,None,Some(("another-owner","legacy-foreign",ENV,0)),false),
        ("legacy-other-env",None,None,None,Some((PROVIDER,"legacy-other-env","another-env",0)),false),
        ("legacy-bad-mode",None,None,Some("other"),Some((PROVIDER,"legacy-bad-mode",ENV,0)),false),
        ("legacy-blank-binding",None,None,None,Some((PROVIDER,"",ENV,0)),false),
        ("legacy-case",None,None,None,Some(("BINDING-OWNER","legacy-case",ENV,0)),false),
    ] {
        seed(&db,id,provider,reference,mode,binding).await;
        let before = preserved(&db,id).await;
        let source = store.generated_card_source(PROVIDER,id).await.unwrap();
        assert_eq!(source.is_some(),accepted,"eligibility: {id}");
        if let Some(source) = source {
            assert_eq!(source.provider_id,PROVIDER);
            assert_eq!(source.stored_provider_id.as_deref(),provider);
            assert_eq!(source.stored_provider_bot_ref.as_deref(),reference);
            assert_eq!(source.stored_connection_mode.as_deref(),mode);
            assert!(store.generated_card_source("another-owner",id).await.unwrap().is_none());
            let binding_before = db.query(DbStatement::with_params(
                "SELECT provider_id,provider_bot_ref,disabled FROM bcs_provider_bot_bindings WHERE bot_uuid=? AND env=?",
                vec![id.into(),ENV.into()],
            )).await.unwrap();
            for expected_revision in [0,1] {
                let current = store.generated_card_source(PROVIDER,id).await.unwrap().unwrap();
                assert_eq!(current.revision,expected_revision);
                assert!(store.write_generated_card(&current,&json!({"name":id,"description":"legacy"})).await.unwrap());
                assert!(!store.write_generated_card(&current,&json!({})).await.unwrap());
                assert_eq!(preserved(&db,id).await,before,"backfill must not repair affiliation: {id}");
            }
            let binding_after = db.query(DbStatement::with_params(
                "SELECT provider_id,provider_bot_ref,disabled FROM bcs_provider_bot_bindings WHERE bot_uuid=? AND env=?",
                vec![id.into(),ENV.into()],
            )).await.unwrap();
            assert_eq!(binding_before,binding_after);
        }
    }
    // Independent fresh snapshots: each membership/lifecycle change must fence
    // the Card write even though no writer touched agent_card_revision.
    for (index, (table, mutation)) in [
        ("bcs_provider_bot_bindings","disabled=1"),
        ("bcs_provider_bot_bindings","provider_id='another-owner'"),
        ("bcs_provider_bot_bindings","provider_id='BINDING-OWNER'"),
        ("bcs_provider_bot_bindings","provider_bot_ref='moved-ref'"),
        ("bcs_provider_bot_bindings","env='another-env'"),
        ("bcs_bots","provider_id='binding-owner'"),
        ("bcs_bots","provider_bot_ref='changed-ref'"),
        ("bcs_bots","connection_mode='gateway'"),
        ("bcs_bots","name='changed-name'"),
        ("bcs_bots","bot_info='{}'"),
        ("bcs_bots","is_deleted=1"),
        ("bcs_bots","actor_kind='human'"),
        ("bcs_bots","env='another-env'"),
    ].into_iter().enumerate() {
        let id = format!("legacy-race-{index}");
        seed(&db,&id,None,None,None,Some((PROVIDER,&id,ENV,0))).await;
        let source = store.generated_card_source(PROVIDER,&id).await.unwrap().unwrap();
        db.execute(DbStatement::with_params(format!("UPDATE {table} SET {mutation} WHERE bot_uuid=? AND env=?"),
            vec![id.as_str().into(),ENV.into()])).await.unwrap();
        assert!(!store.write_generated_card(&source,&json!({})).await.unwrap(),"{mutation}");
        let rows = db.query(DbStatement::with_params("SELECT agent_card,agent_card_revision FROM bcs_bots WHERE bot_uuid=?",
            vec![id.as_str().into()])).await.unwrap();
        assert!(rows[0].get_string("agent_card").unwrap().is_none());
        assert_eq!(rows[0].get_i64("agent_card_revision").unwrap(),Some(0));
    }
    seed(&db,"legacy-binding-deleted",None,None,None,Some((PROVIDER,"legacy-binding-deleted",ENV,0))).await;
    let source = store.generated_card_source(PROVIDER,"legacy-binding-deleted").await.unwrap().unwrap();
    db.execute(DbStatement::with_params("DELETE FROM bcs_provider_bot_bindings WHERE bot_uuid='legacy-binding-deleted' AND env=?",vec![ENV.into()])).await.unwrap();
    assert!(!store.write_generated_card(&source,&json!({})).await.unwrap());
    assert!(store.generated_card_source(PROVIDER,"legacy-binding-deleted").await.unwrap().is_none());
}

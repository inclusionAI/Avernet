//! HTTP -> real Provider admin auth -> application/core/SQLite -> async Fuse v2.
use std::sync::{Arc,atomic::{AtomicBool,Ordering}};
use async_trait::async_trait;
use axum::{body::{Body,to_bytes}, extract::Path, http::{Request,StatusCode}, routing::put, Json};
use bcs_bot_store::MemoryProviderStore;
use bcs_db_api::{DbPlugin,DbStatement};
use bcs_service_api::{ProviderCredential,ProviderCredentialRepoPort,ServiceResult,lifecycle::ServiceLifecycle,
    port::a2a_card::{A2aCardPort,ValidatedA2aCard}};
use bcs_test_support::contract::{
    a2a_catalog_stack::{build_a2a_catalog_stack_with_template,fuse_card_sync_worker},
    bot_registration_chain::registration_chain,
};
use bcs_service_api::types::generated_agent_card::AgentCardTemplate;
use serde_json::{json,Value};
use tower::ServiceExt;
mod register_support;

const PATH: &str="/providers/provider-a/bots:backfill";
const OLD_PATH: &str="/api/v1/collaboration/a2a/agents/agent-card:backfill";
struct NoFetch;
#[async_trait]
impl A2aCardPort for NoFetch {
    async fn validate(&self, _:Value, _:bool)->ServiceResult<ValidatedA2aCard>{panic!("backfill must not validate a remote Card")}
    async fn fetch(&self, _: &str, _:bool)->ServiceResult<ValidatedA2aCard>{panic!("backfill must not fetch a remote Card")}
}
async fn call(app:&axum::Router,method:&str,body:Value,token:Option<&str>,accept:&str)->(StatusCode,Value) {
    call_path(app, PATH, method, body, token, accept).await
}
async fn call_path(app:&axum::Router,path:&str,method:&str,body:Value,token:Option<&str>,accept:&str)->(StatusCode,Value) {
    let mut request=Request::builder().method(method).uri(path)
        .header("content-type","application/json").header("accept",accept)
        .header("x-request-id","backfill-contract-req");
    if let Some(token)=token {request=request.header("authorization",format!("Bearer {token}"));}
    let response=app.clone().oneshot(request.body(Body::from(body.to_string())).unwrap()).await.unwrap();
    let status=response.status();
    let data=to_bytes(response.into_body(),1024*1024).await.unwrap();
    (status,serde_json::from_slice(&data).expect("V1 JSON response envelope"))
}

#[tokio::test]
async fn batch_http_commits_sqlite_card_then_publishes_complete_card_to_fuse_v2() {
    let chain=registration_chain().await;
    for column in ["task_claim_mode INTEGER DEFAULT 0","task_dream_mode INTEGER DEFAULT 0",
        "friend_ext TEXT","friend_check_in_strategy TEXT"] {
        chain.db.execute(DbStatement::new(format!("ALTER TABLE bcs_bots ADD COLUMN {column}"))).await.unwrap();
    }
    let env=bcs_config::resolve_env_str();
    let raw=r#"{ "summary": "", "keep": 42 }"#;
    chain.db.execute(DbStatement::with_params("INSERT INTO bcs_bots (bot_uuid,env,name,bot_info,provider_id,provider_bot_ref,connection_mode) VALUES (?,?, 'Historical Agent', ?,'provider-a','legacy','gateway')",
        vec!["legacy".into(),env.clone().into(),raw.into()])).await.unwrap();
    chain.db.execute(DbStatement::with_params("INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref) VALUES ('legacy',?,'provider-a','legacy')",vec![env.into()])).await.unwrap();
    let credentials=Arc::new(MemoryProviderStore::new());
    credentials.insert_credential(ProviderCredential {provider_id:"provider-a".into(),credential_kind:"provider_admin".into(),
        secret_value:"admin-backfill".into(),disabled:false,created_at:0,updated_at:0}).await.unwrap();
    let template=AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.org/a2a/rpc".into()).unwrap();
    let stack=build_a2a_catalog_stack_with_template(&chain,credentials,Arc::new(NoFetch),template);
    let app=bcs_api_http::router(register_support::test_state(chain.register_service.clone())
        .with_a2a_service(Arc::new(stack.api)));
    let (tx,mut rx)=tokio::sync::mpsc::unbounded_channel();
    let fail_fuse=Arc::new(AtomicBool::new(false));
    let fail_request=fail_fuse.clone();
    let fuse=axum::Router::new().route("/api/v2/agent-cards/{id}",put(move |Path(id):Path<String>,Json(body):Json<Value>|{
        let tx=tx.clone();let fail=fail_request.clone();async move {
            tx.send((id,body)).unwrap();
            let status=if fail.load(Ordering::SeqCst) {StatusCode::SERVICE_UNAVAILABLE} else {StatusCode::ACCEPTED};
            (status,Json(json!({"saved":true,"card_version":1})))
        }
    }));
    let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr=listener.local_addr().unwrap();
    let server=tokio::spawn(async move {axum::serve(listener,fuse).await.unwrap()});
    let worker=fuse_card_sync_worker(&chain,stack.queue,stack.cards,addr.to_string());
    worker.initialize().await.unwrap();
    // The token is valid and the Bot belongs to it, but a different path
    // Provider must reject the entire batch before any Card write/publication.
    let (status,denied)=call_path(&app,"/providers/provider-b/bots:backfill","POST",
        json!({"bot_ids":["legacy"]}),Some("admin-backfill"),"application/json").await;
    assert_eq!(status,StatusCode::FORBIDDEN,"{denied}");
    assert_eq!(denied["data"]["error_code"],"PERMISSION_DENIED");
    let before=chain.db.query(DbStatement::new("SELECT agent_card,agent_card_revision FROM bcs_bots WHERE bot_uuid='legacy'")).await.unwrap();
    assert!(before[0].get_string("agent_card").unwrap().is_none());
    assert_eq!(before[0].get_i64("agent_card_revision").unwrap(),Some(0));
    assert!(rx.try_recv().is_err(),"denied backfill must not publish to Fuse");
    let (status,response)=call(&app,"POST",json!({"bot_ids":["legacy"]}),Some("admin-backfill"),"application/json").await;
    assert_eq!(status,StatusCode::OK,"{response}");
    assert_eq!(response["code"],20000);
    assert_eq!(response["request_id"],"backfill-contract-req");
    assert_eq!(response["data"]["items"],json!([{"bot_id":"legacy","success":true}]));
    assert!(response["data"].get("fuse_synced").is_none());
    let (id,published)=tokio::time::timeout(std::time::Duration::from_secs(3),rx.recv()).await.unwrap().unwrap();
    assert_eq!(id,"legacy");
    assert_eq!(published["card"]["description"],"");
    assert_eq!(published["card"]["supportedInterfaces"][0]["url"],"https://runtime.example.test/a2a/agents/legacy");
    assert!(published["card"]["supportedInterfaces"][0].get("tenant").is_none());
    assert_eq!(published["card"]["supportedInterfaces"][1]["tenant"],"legacy");
    assert_eq!(published["card"]["supportedInterfaces"][0]["protocolBinding"],"JSONRPC");
    assert_eq!(published["card"]["version"],"1.0.0");
    let rows=chain.db.query(DbStatement::new("SELECT bot_info,agent_card_revision FROM bcs_bots WHERE bot_uuid='legacy'")).await.unwrap();
    assert_eq!(rows[0].get_string("bot_info").unwrap().as_deref(),Some(raw));
    assert_eq!(rows[0].get_i64("agent_card_revision").unwrap(),Some(1));
    fail_fuse.store(true,Ordering::SeqCst);
    let (status,repeated)=call(&app,"POST",json!({"bot_ids":["legacy"]}),Some("admin-backfill"),"application/json").await;
    assert_eq!(status,StatusCode::OK,"DB commit must not await Fuse: {repeated}");
    assert_eq!(repeated["data"]["succeeded"],1);
    assert_eq!(repeated["data"].get("fuse_synced"),None);
    let latest=chain.db.query(DbStatement::new("SELECT agent_card_revision FROM bcs_bots WHERE bot_uuid='legacy'")).await.unwrap();
    assert_eq!(latest[0].get_i64("agent_card_revision").unwrap(),Some(2));
    let (replayed_id,_)=tokio::time::timeout(std::time::Duration::from_secs(3),rx.recv()).await.unwrap().unwrap();
    assert_eq!(replayed_id,"legacy");
    worker.shutdown().await.unwrap();
    server.abort();let _=server.await;
}

#[tokio::test]
async fn http_rejects_invalid_protocol_and_auth_before_storage_access() {
    let chain=registration_chain().await;
    let credentials=Arc::new(MemoryProviderStore::new());
    let stack=build_a2a_catalog_stack_with_template(&chain,credentials,Arc::new(NoFetch),
        AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.org/a2a/rpc".into()).unwrap());
    let app=bcs_api_http::router(register_support::test_state(chain.register_service.clone()).with_a2a_service(Arc::new(stack.api)));
    for (method,payload,token,accept,expected) in [
        ("GET",json!({"bot_ids":["x"]}),Some("admin"),"application/json",StatusCode::METHOD_NOT_ALLOWED),
        ("POST",json!({"bot_ids":["x"],"unknown":true}),Some("admin"),"application/json",StatusCode::BAD_REQUEST),
        ("POST",json!({"bot_ids":"x"}),Some("admin"),"application/json",StatusCode::BAD_REQUEST),
        ("POST",json!({"bot_ids":["x"]}),Some("admin"),"text/plain",StatusCode::NOT_ACCEPTABLE),
        ("POST",json!({"bot_ids":["x"]}),None,"application/json",StatusCode::UNAUTHORIZED),
    ] {
        let (status,response)=call(&app,method,payload,token,accept).await;
        assert_eq!(status,expected,"{response}");
        assert_eq!(response["request_id"],"backfill-contract-req");
        assert!(response["data"]["error_code"].is_string(),"{response}");
        assert_eq!(response["code"],u32::from(status.as_u16())*100,"{response}");
    }
}

#[tokio::test]
async fn old_agentcard_management_backfill_path_is_not_registered() {
    let chain=registration_chain().await;
    let app=bcs_api_http::router(register_support::test_state(chain.register_service.clone()));
    let response=app.oneshot(Request::post(OLD_PATH).header("content-type","application/json")
        .body(Body::from(r#"{"bot_ids":["legacy"]}"#)).unwrap()).await.unwrap();
    assert_eq!(response.status(),StatusCode::NOT_FOUND);
}

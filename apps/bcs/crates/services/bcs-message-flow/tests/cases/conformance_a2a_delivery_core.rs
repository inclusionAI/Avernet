use bcs_chat_run_store::{MemoryChatRunRepo, ChatRunRecord, ChatRunRepoPort, ChatRunCompletionPolicy};
use bcs_message_flow::a2a_delivery::A2aDeliveryCoreServiceImpl;
use std::sync::Arc;

#[tokio::test]
async fn chat_gateway_secret_is_bound_to_the_frozen_bot_and_origin() {
    use bcs_service_api::{
        core::a2a_delivery::{A2aDeliveryCoreService, A2aSubmission},
        port::{SecretAccessError, SecretAccessPort, SecretRecord},
        types::{a2a::{A2aBinding, A2aInterface, A2aUpdateMode, ChatGatewayConfig}, a2a_auth::CHAT_GATEWAY, a2a_delivery::A2aContextScope},
    };
    struct Secrets;
    #[async_trait::async_trait]
    impl SecretAccessPort for Secrets {
        async fn get_secret(&self, name: &str) -> Result<SecretRecord, SecretAccessError> {
            assert_eq!(name, "chat-secret");
            Ok(SecretRecord { name: name.into(), user: String::new(), value: " gateway-token\n".into() })
        }
    }
    let runs = Arc::new(MemoryChatRunRepo::new());
    let config = ChatGatewayConfig { base_url: "https://gateway.example.org".into(), token_secret: "chat-secret".into() };
    let url = config.endpoint("recipient");
    assert_eq!(url, "https://gateway.example.org/a2a/agents/recipient");
    let core = A2aDeliveryCoreServiceImpl::new(runs.clone(), Arc::new(bcs_message_flow::a2a_chat::ChatRunStore::with_repo(runs)))
        .with_chat_gateway(config, Arc::new(Secrets));
    let mut record = core.prepare(A2aSubmission {
        run_id: "run".into(), group_id: String::new(), deadline_ms: 1000,
        credential_kind: CHAT_GATEWAY.into(), extensions: Vec::new(),
        scope: A2aContextScope {
            bot_id: "recipient".into(), provider_id: "provider".into(), provider_bot_ref: "agent".into(),
            session_id: "session".into(), tenant: None, interface_url: url.clone(),
        },
        interface: A2aInterface { binding: A2aBinding::JsonRpc, url, protocol_version: "1.0".into(), tenant: None, update_mode: A2aUpdateMode::Poll },
    }).unwrap();
    assert_eq!(core.bearer(&record).await.unwrap().expose_secret(), "gateway-token");
    record.scope.bot_id = "wrong".into();
    assert!(core.bearer(&record).await.is_err());
    record.scope.bot_id = "recipient".into();
    record.interface.binding = A2aBinding::HttpJson;
    assert!(core.bearer(&record).await.is_err());
    record.interface.binding = A2aBinding::JsonRpc;
    record.interface.url = "https://other.example.org/a2a/agents/recipient".into();
    record.scope.interface_url = record.interface.url.clone();
    assert!(core.bearer(&record).await.is_err());

    record.interface.url = "https://gateway.example.org/rpc".into();
    record.scope.interface_url = record.interface.url.clone();
    assert!(core.bearer(&record).await.is_err());
    record.interface.tenant = Some("other".into());
    record.scope.tenant = record.interface.tenant.clone();
    assert!(core.bearer(&record).await.is_err());
    record.interface.tenant = Some(record.scope.bot_id.clone());
    assert!(core.bearer(&record).await.is_err());
    record.scope.tenant = record.interface.tenant.clone();
    assert_eq!(core.bearer(&record).await.unwrap().expose_secret(), "gateway-token");
    record.interface.url = "https://other.example.org/rpc".into();
    record.scope.interface_url = record.interface.url.clone();
    assert!(core.bearer(&record).await.is_err());
}

#[tokio::test]
async fn conformance_a2a_delivery_core() {
    let runs = Arc::new(MemoryChatRunRepo::new());
    for run_id in ["first", "second"] {
        runs.create(ChatRunRecord::new(run_id.into(), "bot".into(), "sender".into(), "session".into(),
            1000, 121000, None, bcs_service_api::ChatResponseMode::Full, ChatRunCompletionPolicy::WaitForFinal)).await.unwrap();
    }
    let core = A2aDeliveryCoreServiceImpl::new(runs.clone(), Arc::new(bcs_message_flow::a2a_chat::ChatRunStore::with_repo(runs)));
    bcs_test_support::contract::core::a2a_delivery::a2a_delivery_core_service_contract_tests(&core)
        .await;
}

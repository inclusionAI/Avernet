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
    let config = ChatGatewayConfig { base_url: "https://gateway.example.org".into(), token_secret: "chat-secret".into(), ..Default::default() };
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

#[tokio::test]
async fn caller_provided_mode_binds_session_id_and_preserves_existing_downstream_sessions() {
    use bcs_service_api::{
        core::a2a_delivery::{A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus},
        port::{SecretAccessError, SecretAccessPort, SecretRecord, repo::chat_run::ChatGatewayRepoPort},
        types::{
            a2a::{A2aBinding, A2aInterface, A2aUpdateMode, ChatGatewayConfig, ChatGatewayContextMode},
            a2a_auth::CHAT_GATEWAY,
            a2a_delivery::A2aContextScope,
        },
    };
    struct Secrets;
    #[async_trait::async_trait]
    impl SecretAccessPort for Secrets {
        async fn get_secret(&self, name: &str) -> Result<SecretRecord, SecretAccessError> {
            Ok(SecretRecord { name: name.into(), user: String::new(), value: "token".into() })
        }
    }
    let runs = Arc::new(MemoryChatRunRepo::new());
    for (run_id, session_id) in [
        ("race-1", "cli:shared"), ("race-2", "cli:shared"), ("turn-2", "cli:shared"),
        ("legacy-1", "cli:legacy"), ("legacy-2", "cli:legacy"), ("bad-ctx", "   "),
    ] {
        runs.create(ChatRunRecord::new(run_id.into(), "bot".into(), "sender".into(), session_id.into(),
            1000, 121000, None, bcs_service_api::ChatResponseMode::Full, ChatRunCompletionPolicy::WaitForFinal)).await.unwrap();
    }
    let make = |mode: ChatGatewayContextMode| {
        let config = ChatGatewayConfig {
            base_url: "https://gateway.example.org".into(),
            token_secret: "chat-secret".into(),
            context_mode: mode,
        };
        A2aDeliveryCoreServiceImpl::new(
            runs.clone(),
            Arc::new(bcs_message_flow::a2a_chat::ChatRunStore::with_repo(runs.clone())),
        )
        .with_chat_gateway(config, Arc::new(Secrets))
    };
    let submission = |run_id: &str, session_id: &str| A2aSubmission {
        run_id: run_id.into(), group_id: String::new(), deadline_ms: 121000,
        credential_kind: CHAT_GATEWAY.into(), extensions: vec![],
        scope: A2aContextScope {
            bot_id: "bot".into(), provider_id: "provider".into(), provider_bot_ref: "bot".into(),
            session_id: session_id.into(), tenant: None,
            interface_url: "https://gateway.example.org/a2a/agents/bot".into(),
        },
        interface: A2aInterface {
            binding: A2aBinding::JsonRpc, protocol_version: "1.0".into(),
            url: "https://gateway.example.org/a2a/agents/bot".into(), tenant: None, update_mode: A2aUpdateMode::Stream,
        },
    };

    // Establish an older downstream-assigned session before enabling caller_provided.
    let downstream = make(ChatGatewayContextMode::DownstreamAssigned);
    let mut legacy = downstream.prepare(submission("legacy-1", "cli:legacy")).unwrap();
    assert!(matches!(downstream.reserve(&mut legacy).await.unwrap(), SubmissionStatus::Available));
    assert_eq!(legacy.context_id, None);
    downstream.transition(&mut legacy, A2aRunChange::BindTask {
        task_id: "legacy-task-1".into(), context_id: "s0001.gz99s_abcdef0123456789".into(),
    }).await.unwrap();

    let caller_core = make(ChatGatewayContextMode::CallerProvided);
    // Blank session context fails closed before any send.
    let mut bad = caller_core.prepare(submission("bad-ctx", "   ")).unwrap();
    assert!(caller_core.reserve(&mut bad).await.is_err());

    // Two concurrent initial sends for a fresh session both supply the local session_id and both succeed.
    let mut first = caller_core.prepare(submission("race-1", "cli:shared")).unwrap();
    let mut second = caller_core.prepare(submission("race-2", "cli:shared")).unwrap();
    assert!(matches!(caller_core.reserve(&mut first).await.unwrap(), SubmissionStatus::Available));
    assert!(matches!(caller_core.reserve(&mut second).await.unwrap(), SubmissionStatus::Available));
    for record in [&first, &second] {
        assert_eq!(record.context_id.as_deref(), Some("cli:shared"));
        assert_eq!(record.context_mode, ChatGatewayContextMode::CallerProvided);
        assert!(!record.session_bound);
    }
    // Reject a gateway response that ignores caller_provided and returns a different contextId.
    assert!(caller_core.transition(&mut first, A2aRunChange::BindTask {
        task_id: "wrong-task".into(), context_id: "s0001.gz99s_other".into(),
    }).await.is_err());
    caller_core.transition(&mut first, A2aRunChange::BindTask {
        task_id: "task-1".into(), context_id: "cli:shared".into(),
    }).await.unwrap();
    caller_core.transition(&mut second, A2aRunChange::BindTask {
        task_id: "task-2".into(), context_id: "cli:shared".into(),
    }).await.unwrap();
    assert_eq!(runs.dist_session("cli:shared", "bot").await.unwrap().as_deref(), Some("cli:shared"));

    // Subsequent turns keep CallerProvided with session_bound = true.
    let mut next = caller_core.prepare(submission("turn-2", "cli:shared")).unwrap();
    assert!(matches!(caller_core.reserve(&mut next).await.unwrap(), SubmissionStatus::Available));
    assert_eq!(next.context_id.as_deref(), Some("cli:shared"));
    assert_eq!(next.context_mode, ChatGatewayContextMode::CallerProvided);
    assert!(next.session_bound);

    // Pre-existing downstream-assigned session stays on DownstreamAssigned with its saved Sid.
    let mut legacy_next = caller_core.prepare(submission("legacy-2", "cli:legacy")).unwrap();
    assert!(matches!(caller_core.reserve(&mut legacy_next).await.unwrap(), SubmissionStatus::Available));
    assert_eq!(legacy_next.context_id.as_deref(), Some("s0001.gz99s_abcdef0123456789"));
    assert_eq!(legacy_next.context_mode, ChatGatewayContextMode::DownstreamAssigned);
    assert!(legacy_next.session_bound);
}

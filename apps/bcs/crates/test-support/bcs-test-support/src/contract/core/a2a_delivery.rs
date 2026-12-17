//! Exercise persisted delivery state through the same core contract as the Task driver.
use bcs_service_api::ServiceError;
use bcs_service_api::core::a2a_delivery::{
    A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus,
};
use bcs_service_api::types::{
    a2a_auth::CHAT_GATEWAY,
    a2a_bot::{A2aBinding, A2aInterface, A2aUpdateMode},
    a2a_delivery::{A2aContextScope, A2aRunState},
};

pub async fn a2a_delivery_core_service_contract_tests(core: &dyn A2aDeliveryCoreService) {
    let scope = A2aContextScope {
        bot_id: "bot".into(),
        session_id: "session".into(),
        provider_id: "provider".into(),
        provider_bot_ref: "agent".into(),
        interface_url: "https://example.org/agent".into(),
        tenant: None,
    };
    let submission = A2aSubmission {
        run_id: "first".into(), scope: scope.clone(), group_id: String::new(),
        interface: A2aInterface { binding: A2aBinding::JsonRpc, protocol_version: "1.0".into(),
            url: scope.interface_url.clone(), tenant: None, update_mode: A2aUpdateMode::Stream },
        credential_kind: CHAT_GATEWAY.into(), extensions: vec![], request_digest: "digest".into(), deadline_ms: 121000,
    };
    assert!(matches!(core.check_submission("first", &scope, "digest").await.unwrap(), SubmissionStatus::Available));
    let mut record = core.prepare(submission).await.unwrap();
    core.reserve(&record).await.unwrap();
    assert!(core.reserve(&record).await.is_err());
    assert!(core.check_submission("first", &scope, "digest").await.is_err());
    core.transition(&mut record, A2aRunChange::BindTask { task_id: "task".into(), context_id: "session1".into() }).await.unwrap();
    assert!(matches!(core.check_submission("first", &scope, "digest").await.unwrap(), SubmissionStatus::ExistingTask));
    assert!(core.check_submission("first", &scope, "different").await.is_err());
    let mut foreign = scope.clone();
    foreign.bot_id = "foreign".into();
    assert!(core.cancel_target("first", &foreign).await.is_err());
    let mut loaded = core.cancel_target("first", &scope).await.unwrap();
    assert_eq!(loaded.remote_task_id.as_deref(), Some("task"));
    assert!(core.confirm_canceled(&mut loaded).await.unwrap());
    core.reconcile_tracking(&mut record).await.unwrap();
    assert_eq!(record.state, A2aRunState::Canceled);
    assert!(matches!(core.transition(&mut record, A2aRunChange::Failed).await, Err(ServiceError::Conflict(_))));
}

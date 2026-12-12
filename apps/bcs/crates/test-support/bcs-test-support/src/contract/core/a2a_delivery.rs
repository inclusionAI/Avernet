//! Exercise persisted delivery state through the same core contract as the Task driver.
use bcs_service_api::ServiceError;
use bcs_service_api::core::a2a_delivery::{
    A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus,
};
use bcs_service_api::types::{
    a2a_auth::ANONYMOUS,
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
        route_fingerprint: None,
    };
    let submission = |run_id: &str| A2aSubmission {
        run_id: run_id.into(),
        scope: scope.clone(),
        group_id: "group".into(),
        interface: A2aInterface {
            url: scope.interface_url.clone(),
            binding: A2aBinding::HttpJson,
            update_mode: A2aUpdateMode::Stream,
            protocol_version: "1.0".into(),
            tenant: None,
        },
        credential_kind: ANONYMOUS.into(),
        extensions: vec![],
        request_digest: "original".into(),
        deadline_ms: 5000,
        budget: None,
    };
    let mut record = core.prepare(submission("first")).await.unwrap();
    assert_eq!(record.state, A2aRunState::Submitting);
    assert!(core.bearer(&record).await.unwrap().is_none());
    assert!(matches!(
        core.check_submission("first", &scope, "original")
            .await
            .unwrap(),
        SubmissionStatus::Available
    ));
    core.reserve(&record).await.unwrap();
    assert!(core.reserve(&record).await.is_err());
    assert!(
        core.transition(
            &mut record,
            A2aRunChange::InputReceipt(serde_json::json!({}))
        )
        .await
        .is_err()
    );
    assert_eq!(record.state, A2aRunState::Submitting);
    assert!(
        core.check_submission("next", &scope, "original")
            .await
            .is_err()
    );
    assert!(
        core.check_submission("first", &scope, "changed")
            .await
            .is_err()
    );
    let binding = || A2aRunChange::BindTask {
        task_id: "task".into(),
        context_id: "context".into(),
    };
    core.transition(&mut record, binding()).await.unwrap();
    assert!(matches!(
        core.check_submission("first", &scope, "original")
            .await
            .unwrap(),
        SubmissionStatus::ExistingTask
    ));
    assert!(
        core.cancel_target(Some("first"), &scope, "different group")
            .await
            .is_err()
    );
    assert_eq!(
        core.cancel_target(None, &scope, "group").await.unwrap(),
        record
    );
    assert!(core.waiting_input("first").await.is_err());

    let mut stale = record.clone();
    core.transition(&mut record, A2aRunChange::Completed)
        .await
        .unwrap();
    assert!(matches!(
        core.transition(&mut stale, A2aRunChange::Unknown).await,
        Err(ServiceError::Conflict(_))
    ));
    // A cancel racing a previously committed terminal must acknowledge the actual winner.
    assert!(!core.confirm_canceled(&mut stale).await.unwrap());
    assert_eq!(stale, record);
    let next = core.prepare(submission("next")).await.unwrap();
    assert_eq!(next.context_id.as_deref(), Some("context"));
    assert!(matches!(
        core.check_submission("next", &scope, "original")
            .await
            .unwrap(),
        SubmissionStatus::Available
    ));
}

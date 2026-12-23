//! `BotPolicyService` application contract harness.
//!
//! Drives the dedicated Owner-only policy use cases against a real service
//! composition: the Manager is denied on BOTH operations (GET before any
//! storage read), the Owner's GET initializes/returns the saved value, and an
//! explicit PATCH round-trips through GET.

use bcs_service_api::application::v1::bot_policy::{
    BotPolicyService, GetBotPolicy, PatchBotPolicy,
};
use bcs_service_api::application::v1::AuthenticatedCaller;

pub async fn bot_policy_service_contract_tests(
    service: &dyn BotPolicyService,
    owner: AuthenticatedCaller,
    manager: AuthenticatedCaller,
    id: &str,
) {
    let query = |caller| GetBotPolicy { caller, bot_id: id.into() };
    assert_eq!(
        service
            .get_policy(query(manager.clone()))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
    let patch = |caller| PatchBotPolicy {
        caller,
        bot_id: id.into(),
        allow_public_workflow_usage: false,
    };
    assert_eq!(
        service
            .patch_policy(patch(manager))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
    assert!(
        service
            .get_policy(query(owner.clone()))
            .await
            .unwrap()
            .allow_public_workflow_usage
    );
    let saved = service.patch_policy(patch(owner.clone())).await.unwrap();
    assert!(!saved.allow_public_workflow_usage);
    assert_eq!(service.get_policy(query(owner)).await.unwrap(), saved);
}

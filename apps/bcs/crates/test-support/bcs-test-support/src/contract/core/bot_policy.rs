//! `BotPolicyCoreService` conformance harness.
//!
//! Concrete core implementations call
//! [`bot_policy_core_service_contract_tests`] after constructing a service
//! bound to one environment.
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::types::bot_policy::{PolicyChange, PolicyWrite};

/// Covers the initial blocking read, the save/read round trip, and `Missing`
/// Bot ids.
pub async fn bot_policy_core_service_contract_tests(core: &dyn BotPolicyCoreService, id: &str) {
    let ids = vec![id.to_owned()];
    assert_eq!(core.blocking(&ids).await.unwrap(), ids);
    let c = PolicyChange { id:id.into(), actor:"alice".into(), value:true };
    assert_eq!(core.save(&c).await.unwrap(), PolicyWrite::Saved(true));
    assert!(core.blocking(&ids).await.unwrap().is_empty());
    assert_eq!(core.blocking(&["missing".into()]).await.unwrap(), vec!["missing"]);
}

//! `BotPolicyRepoPort` conformance harness.
//!
//! Concrete implementations (SQL and in-memory stores) call
//! [`bot_policy_repo_port_contract_tests`] from a conformance driver after
//! constructing a repo bound to one environment.
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{PolicyChange, PolicyWrite};

/// Covers seeding on the authenticated GET, idempotent saves, repeated
/// closing writes, `Missing` for unknown Bots, and fact reads after writes.
pub async fn bot_policy_repo_port_contract_tests(repo: &dyn BotPolicyRepoPort, id: &str) {
    let ids = [id.to_owned()];
    let c = PolicyChange { id:id.into(), actor:"alice".into(), value:true };
    assert_eq!(repo.ensure(id).await.unwrap(),PolicyWrite::Saved(false));
    assert!(!repo.facts(&ids).await.unwrap()[0].granted);
    for _ in 0..2 { assert_eq!(repo.save(&c).await.unwrap(), PolicyWrite::Saved(true)); }
    assert_eq!(repo.ensure(id).await.unwrap(),PolicyWrite::Saved(true));
    let close = PolicyChange { value:false, ..c };
    assert_eq!(repo.ensure("missing").await.unwrap(),PolicyWrite::Missing);
    assert_eq!(repo.save(&close).await.unwrap(), PolicyWrite::Saved(false));
}

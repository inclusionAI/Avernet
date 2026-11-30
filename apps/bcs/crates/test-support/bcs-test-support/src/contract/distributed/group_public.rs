//! Provider-independent public group contracts. Host fixtures control only
//! publication and the live transition between the two page reads.
use super::ContractResult;
use bcs_dist_model::{GroupId, TaskScope, TaskStatus};
use bcs_service_api::application::dist_gateway::{
    GatewayCaller, GatewayError, GroupDiscoveryService, GroupGrantService,
};
use bcs_service_api::port::repo::distributed::group_listing::{GroupIndexQuery, GroupListingPort};
use std::num::NonZeroU32;

/// The configured group is readable to the authorized subject, never to a
/// caller with the same local principal but a different tenant.
pub async fn group_grant_service_contract_tests(policy: &dyn GroupGrantService, caller: &GatewayCaller, group: &GroupId) {
    assert!(policy.grants(caller, group).await.read);
    let mut other = caller.clone();
    other.tenant.0.push_str("-other");
    let denied = policy.grants(&other, group).await;
    assert!(!denied.read && !denied.invoke && !denied.cancel);
}

pub async fn group_discovery_service_contract_tests(
    discovery: &dyn GroupDiscoveryService,
    caller: &GatewayCaller,
    group: &GroupId,
    unpublish: impl FnOnce(),
) -> ContractResult {
    let card = discovery.card(caller, group).await?;
    assert_eq!(&card.group, group);
    assert!(card.streaming);
    assert!(!card.push_notifications);
    unpublish();
    assert_eq!(
        discovery.card(caller, group).await,
        Err(GatewayError::NotFound)
    );
    Ok(())
}

/// Supply two submitted tasks, then advance both; the retained cut must not change.
pub async fn group_listing_port_contract_tests(
    listing: &dyn GroupListingPort,
    scope: &TaskScope,
    group: &GroupId,
    advance: impl Future<Output = ()>,
) -> ContractResult {
    let query = GroupIndexQuery {
        statuses: vec![TaskStatus::Submitted],
        limit: NonZeroU32::MIN,
        load_rows: true,
    };
    let first = listing.first_page(scope, group, &query).await?;
    assert_eq!(first.total, 2);
    assert_eq!(first.rows.len(), 1);
    let first_id = first.rows[0].tid.clone();
    let cursor = first.next.ok_or("expected signed continuation")?;
    advance.await;
    let second = listing.continue_page(scope, group, &cursor, &[], true).await?;
    assert_eq!((second.cut, second.total), (first.cut, first.total));
    assert_eq!(second.rows.len(), 1);
    assert_ne!(second.rows[0].tid, first_id);
    assert_eq!(
        second.rows[0]
            .view
            .as_ref()
            .ok_or("expected pinned view")?
            .content
            .status,
        TaskStatus::Submitted
    );
    assert!(second.next.is_none());
    let fresh = listing.first_page(scope, group, &query).await?;
    assert_eq!(fresh.total, 0);
    Ok(())
}

/// Acceptance and replay return one scoped task. No changed digest may reuse its request ID.
pub async fn group_gateway_service_contract_tests(
    service: &dyn bcs_service_api::application::dist_gateway::GroupGatewayService,
    caller: &GatewayCaller,
    request: bcs_service_api::application::dist_gateway::SubmitInput,
) -> ContractResult {
    let bcs_dist_model::SessionTarget::Group { group } = &request.target else {
        return Err("expected group".into());
    };
    let receipt = service.group_send(caller, request.clone(), std::time::Duration::from_secs(10)).await?;
    assert_eq!(receipt, service.group_send(caller, request.clone(), std::time::Duration::from_secs(20)).await?);
    assert_eq!(
        service.get_task(caller, group, &receipt.receipt.tid).await?.sid,
        receipt.receipt.sid
    );
    let mut changed = request;
    changed.content =
        bcs_dist_model::Payload::Inline(serde_json::json!({"parts":[{"text":"conflict"}]}));
    assert_eq!(
        service.group_send(caller, changed, std::time::Duration::from_secs(10)).await,
        Err(GatewayError::Conflict)
    );
    Ok(())
}

/// An unapproved request-index lookup is never a successful or guessed task lookup.
pub async fn dist_group_agent_client_port_contract_tests(
    client: &dyn bcs_service_api::port::dist_group_agent::DistGroupAgentClientPort,
    authority: &bcs_service_api::port::dist_group_agent::GroupCallAuthority,
) -> ContractResult {
    use bcs_service_api::port::dist_agent::{QueryOutcome, RemoteQuery};
    assert!(!authority.binding.query_by_request);
    assert_eq!(
        client
            .query(
                authority,
                RemoteQuery::ByRequest(bcs_dist_model::RequestId(format!(
                    "{}:start",
                    authority.dispatch.0
                )))
            )
            .await,
        QueryOutcome::Unsupported
    );
    Ok(())
}

pub fn fsm_validator_core_service_contract_tests(
    validator: &dyn bcs_service_api::core::dist_fsm::FsmValidatorCoreService,
    config: &bcs_service_api::core::dist_fsm::FsmModeConfig,
    limits: &bcs_dist_model::SessionLimits,
    supported: &bcs_service_api::core::dist_fsm::FsmCapabilities,
) -> ContractResult {
    let first = validator.validate(config, limits, supported)?;
    assert_eq!(first.pinned, config.workflow);
    assert_eq!(first, validator.validate(config, limits, supported)?);
    let mut unsupported = config.clone();
    unsupported.participants.clear();
    assert!(validator.validate(&unsupported, limits, supported).is_err());
    Ok(())
}

//! Consumer-visible contracts for directed application, Core and repository boundaries.
use bcs_service_api::application::v1::{ApplicationError, directed_edge::{DirectedEdgeRequest, DirectedEdgeService}};
use bcs_service_api::core::directed_edge::DirectedEdgeCoreService;
use bcs_service_api::port::repo::directed_edge::DirectedEdgeRepoPort;
use bcs_service_api::types::directed_edge::*;

/// Fixture must provide two distinct Bots and a valid active Provider credential.
/// Logging context is deliberately absent: it is not a business input.
pub async fn directed_edge_service_contract_tests(service: &dyn DirectedEdgeService, token: &str, from: &str, to: &str) {
    let request = |credential: &str, target: &str| DirectedEdgeRequest {
        provider_admin_token: credential.into(), from_bot_id: from.into(), to_bot_id: target.into(),
    };
    assert!(matches!(service.execute(request("invalid-fixture-token", to), DirectedEdgeAction::Get).await,
        Err(ApplicationError::Unauthenticated)));
    assert!(matches!(service.execute(request(token, from), DirectedEdgeAction::Grant).await,
        Err(ApplicationError::InvalidInput { .. })));
    let result = service.execute(request(token, to), DirectedEdgeAction::Get).await.expect("valid Provider read");
    assert!(!result.env.is_empty());
    assert_eq!(result.outcome, None);
}

/// The caller verifies delegation with a recording repository, not a no-op Core.
pub async fn directed_edge_core_service_contract_tests(core: &dyn DirectedEdgeCoreService, command: &DirectedEdgeCommand) {
    for id in ["", "human_alice", " padded", "line\nbreak", command.from_bot_id.as_str()] {
        let mut invalid = command.clone(); invalid.to_bot_id = id.into();
        assert!(core.execute(&invalid, DirectedEdgeAction::Grant).await.is_err());
    }
    let result = core.execute(command, DirectedEdgeAction::Get).await.expect("valid Core delegation");
    assert_eq!(result.outcome, None);
}

/// Fixture starts with neither direction granted, endpoints owned by the Provider.
pub async fn directed_edge_repo_port_contract_tests(repo: &dyn DirectedEdgeRepoPort, command: &DirectedEdgeCommand) {
    let reverse = DirectedEdgeCommand { from_bot_id: command.to_bot_id.clone(), to_bot_id: command.from_bot_id.clone(), provider_id: command.provider_id.clone() };
    assert_eq!(repo.execute(command, DirectedEdgeAction::Get).await.expect("read").state, DirectedEdgeState::Absent);
    assert_eq!(repo.execute(command, DirectedEdgeAction::Grant).await.expect("grant").outcome, Some(DirectedEdgeOutcome::Created));
    assert_eq!(repo.execute(command, DirectedEdgeAction::Grant).await.expect("replay").outcome, Some(DirectedEdgeOutcome::Unchanged));
    assert_eq!(repo.execute(&reverse, DirectedEdgeAction::Get).await.expect("reverse read").state, DirectedEdgeState::Absent);
    let mut foreign = command.clone(); foreign.provider_id = "foreign-fixture-provider".into();
    assert!(repo.execute(&foreign, DirectedEdgeAction::Revoke).await.is_err());
    assert_eq!(repo.execute(command, DirectedEdgeAction::Get).await.expect("denial preserves edge").state, DirectedEdgeState::Approved);
    assert_eq!(repo.execute(command, DirectedEdgeAction::Revoke).await.expect("revoke").outcome, Some(DirectedEdgeOutcome::Revoked));
    assert_eq!(repo.execute(command, DirectedEdgeAction::Get).await.expect("revoked read").state, DirectedEdgeState::Revoked);
}

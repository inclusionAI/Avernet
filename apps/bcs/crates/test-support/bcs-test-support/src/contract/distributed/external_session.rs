use super::ContractResult;
use bcs_dist_model::{AgentId, PrincipalId, SessionTarget, Sid, TaskScope, TenantId, TimestampMillis};
use bcs_service_api::port::{
    ExternalSession, ExternalSessionDirectoryPort, repo::distributed::common::StoreError,
};

/// Use a fresh namespace. A claim fixes the full record and protects it
/// against a competing proposal and a different authenticated scope.
pub async fn external_session_directory_port_contract_tests(
    port: &dyn ExternalSessionDirectoryPort,
) -> ContractResult {
    let scope = TaskScope {
        tenant: TenantId("tenant".into()),
        principal: PrincipalId("bot:one".into()),
    };
    let target = SessionTarget::DirectAgent { agent: AgentId("agent".into()) };
    let context = "contract:customer/42";
    let winner = ExternalSession {
        scope: scope.clone(),
        target: target.clone(),
        external_context_id: context.into(),
        sid: Sid("s0001.cell-a_0123456789abcdef".into()),
        created_at: TimestampMillis(1),
        expires_at_ms: TimestampMillis(0),
    };
    assert_eq!(port.lookup(&scope, &target, context).await?, None);
    assert_eq!(port.claim(&winner).await?, winner);
    let mut retry = ExternalSession {
        sid: Sid("s0002.cell-b_fedcba9876543210".into()),
        created_at: TimestampMillis(2),
        ..winner.clone()
    };
    assert_eq!(port.claim(&retry).await?, winner);
    retry.scope.principal = PrincipalId("bot:two".into());
    let conflict = StoreError::Invalid { code: "external_session_scope_conflict".into() };
    assert_eq!(port.lookup(&retry.scope, &target, context).await, Err(conflict.clone()));
    assert_eq!(port.claim(&retry).await, Err(conflict));
    assert_eq!(port.lookup(&scope, &target, context).await?, Some(winner));
    Ok(())
}

//! Post-commit relationship changes only; never consulted by authorization.
use bcs_edge_log_context::{current_edge_log_context, record_committed_edge_change, CommittedEdgeChange};
use super::{EdgeGrant, EdgeStatus, GrantKind, edge_status_str, grant_kind_str};

pub(super) fn transition(previous: Option<&str>, status: EdgeStatus) -> Option<&'static str> {
    match (previous, status) {
        (None, EdgeStatus::Approved) => Some("created"),
        (Some("revoked"), EdgeStatus::Approved) => Some("reactivated"),
        (Some("approved"), EdgeStatus::Revoked) => Some("revoked"),
        _ => None,
    }
}

pub(super) fn log_edge_change(operation: &'static str, edge: &EdgeGrant, previous: Option<&str>) {
    if matches!(edge.grant_kind, GrantKind::Owner | GrantKind::Manager) { return; }
    let Some(change) = transition(previous, edge.status) else { return; };
    let context = current_edge_log_context();
    let trace_id = edge_trace_id(&context);
    tracing::info!(target: "bcs_edge_grants", operation, env = %edge.env,
        from_id = %edge.from_id, to_id = %edge.to_id, edge_id = edge.edge_id,
        grant_kind = grant_kind_str(edge.grant_kind), grant_ref_id = edge.grant_ref_id,
        previous_status = previous.unwrap_or("absent"), status = edge_status_str(edge.status),
        traceId = %trace_id, request_id = context.request_id(),
        actor_id = %context.actor_id(), caller_type = context.caller_type(), providerId = context.provider_id(),
        change, result = "committed", "edge relationship change committed");
    record_committed_edge_change(CommittedEdgeChange {
        env: edge.env.clone(), from_id: edge.from_id.clone(), to_id: edge.to_id.clone(), change,
        trace_id,
    });
}

pub(super) fn edge_trace_id(context: &bcs_edge_log_context::EdgeLogContext) -> String {
    context.trace_id.clone().filter(|id| !id.is_empty())
        .or_else(|| bcs_tracing_api::current_log_correlation().map(|c| c.trace_id().to_owned()))
        .unwrap_or_else(|| "missing".into())
}

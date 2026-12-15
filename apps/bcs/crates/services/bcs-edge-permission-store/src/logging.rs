//! Post-commit diagnostics only. Never consulted by permission decisions or SQL builders.
use bcs_edge_log_context::current_edge_log_context;
use super::{EdgeGrant, edge_status_str, grant_kind_str, originator_policy_type_str};

pub(super) fn log_connect_grants(operation: &'static str, edges: &[EdgeGrant], ids: &[u64]) {
    let context = current_edge_log_context();
    for (edge, edge_id) in edges.iter().zip(ids) {
        tracing::info!(target: "bcs_edge_grants", operation, env = %edge.env,
            from_id = %edge.from_id, to_id = %edge.to_id, edge_id,
            grant_kind = grant_kind_str(edge.grant_kind), grant_ref_id = edge.grant_ref_id,
            status = edge_status_str(edge.status), policy = originator_policy_type_str(edge.originator_policy_type),
            rules_present = edge.rules.is_some(), policy_data_present = edge.originator_policy_data.is_some(),
            traceId = %edge_trace_id(&context), request_id = context.request_id(),
            actor_id = %context.actor_id(), caller_type = context.caller_type(), providerId = context.provider_id(),
            change = "unknown", result = "committed", "Connect edge upsert committed");
    }
}

pub(super) fn log_friend_revoke(env: &str, edge_id: u64) {
    let context = current_edge_log_context();
    tracing::info!(target: "bcs_edge_grants", operation = "revoke_friend_relation", env, edge_id,
        traceId = %edge_trace_id(&context), request_id = context.request_id(),
        actor_id = %context.actor_id(), caller_type = context.caller_type(), providerId = context.provider_id(),
        status = "revoked", change = "revoked", result = "committed", "friend edge revoke committed");
}

pub(super) fn edge_trace_id(context: &bcs_edge_log_context::EdgeLogContext) -> String {
    context.trace_id.clone().filter(|id| !id.is_empty())
        .or_else(|| bcs_tracing_api::current_log_correlation().map(|c| c.trace_id().to_owned()))
        .unwrap_or_else(|| "missing".into())
}

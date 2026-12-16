//! Log-only summary at the shared Connect application boundary, not Core policy.
use std::future::Future;
use bcs_edge_log_context::{capture_committed_edge_changes, current_edge_log_context};

pub(super) async fn relationship_change<F: Future>(source: &'static str, future: F) -> F::Output {
    let (result, changes) = capture_committed_edge_changes(future).await;
    if let Some(first) = changes.first() {
        let context = current_edge_log_context();
        let directions: Vec<_> = changes.iter().map(|c| serde_json::json!({
            "from_id": c.from_id, "to_id": c.to_id, "change": c.change,
        })).collect();
        let change = if changes.iter().all(|c| c.change == first.change) { first.change } else { "mixed" };
        tracing::info!(target: "bcs_friend_relationships", operation = source, env = %first.env,
            from_id = %first.from_id, to_id = %first.to_id, change,
            changed_edges = changes.len(), directions = %serde_json::json!(directions),
            actor_id = %context.actor_id(), caller_type = context.caller_type(), providerId = context.provider_id(),
            request_id = context.request_id(), traceId = %first.trace_id,
            result = "committed", "friend relationship changed");
    }
    result
}

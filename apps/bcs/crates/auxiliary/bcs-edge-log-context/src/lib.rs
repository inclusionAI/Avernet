//! Log-only request attribution for edge writers. Never use this as authorization.
//! Ingress supplies a request ID and an already authenticated subject. This scope
//! carries only a trace ID snapshot, never network propagation/span state.
use std::future::Future;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EdgeLogSubject {
    User(String),
    Bot(String),
    Provider(String),
}

impl EdgeLogSubject {
    pub fn caller_type(&self) -> &'static str {
        match self { Self::User(_) => "user", Self::Bot(_) => "bot", Self::Provider(_) => "provider" }
    }

    pub fn actor_id(&self) -> String {
        match self {
            Self::User(id) => format!("human_{id}"),
            Self::Bot(id) | Self::Provider(id) => id.clone(),
        }
    }

    pub fn provider_id(&self) -> &str {
        match self { Self::Provider(id) => id, _ => "missing" }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct EdgeLogContext {
    /// HTTP request ID, NOT the persisted friendship/permission request ID.
    pub request_id: Option<String>,
    /// Trace ID selected by ingress, never a raw header or a newly generated DAL ID.
    pub trace_id: Option<String>,
    /// None means no trustworthy authenticated subject is available.
    pub subject: Option<EdgeLogSubject>,
}

impl EdgeLogContext {
    pub fn request_id(&self) -> &str { self.request_id.as_deref().unwrap_or("missing") }
    pub fn caller_type(&self) -> &str { self.subject.as_ref().map_or("missing", EdgeLogSubject::caller_type) }
    pub fn actor_id(&self) -> String { self.subject.as_ref().map_or_else(|| "missing".into(), EdgeLogSubject::actor_id) }
    pub fn provider_id(&self) -> &str { self.subject.as_ref().map_or("missing", EdgeLogSubject::provider_id) }
}

tokio::task_local! { static EDGE_LOG_CONTEXT: EdgeLogContext; }

/// No allocation of new IDs, identity lookup, thread-local guard or global state.
pub fn current_edge_log_context() -> EdgeLogContext {
    EDGE_LOG_CONTEXT.try_with(Clone::clone).unwrap_or_default()
}

/// Applies only while polling this future; restores enclosing context on every
/// exit. Detached/background tasks do not inherit a request's subject implicitly.
pub async fn with_edge_log_context<F: Future>(context: EdgeLogContext, future: F) -> F::Output {
    EDGE_LOG_CONTEXT.scope(context, future).await
}

/// Post-commit diagnostic fact, not a business result or an authorization input.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CommittedEdgeChange {
    pub env: String,
    pub from_id: String,
    pub to_id: String,
    pub change: &'static str,
    /// Diagnostic trace ID already selected for the committed DAL record.
    /// Application summaries reuse it instead of inventing a second trace.
    pub trace_id: String,
}

tokio::task_local! {
    static EDGE_CHANGES: std::cell::RefCell<Vec<CommittedEdgeChange>>;
}

/// DAL calls this only after a successful commit and only for actual changes.
/// Without an enclosing business scope this is deliberately a no-op.
pub fn record_committed_edge_change(change: CommittedEdgeChange) {
    let _ = EDGE_CHANGES.try_with(|changes| changes.borrow_mut().push(change));
}

/// One bounded relationship operation (at most two directions). Neither the
/// captured facts nor their presence may be used to decide business outcomes.
/// Nested calls and spawned tasks cannot leak facts into another operation.
pub async fn capture_committed_edge_changes<F: Future>(future: F) -> (F::Output, Vec<CommittedEdgeChange>) {
    EDGE_CHANGES.scope(std::cell::RefCell::new(Vec::new()), async {
        let result = future.await;
        let changes = EDGE_CHANGES.with(|changes| std::mem::take(&mut *changes.borrow_mut()));
        (result, changes)
    }).await
}

#[cfg(test)]
mod tests {
    use super::*;

    fn change(from: &str) -> CommittedEdgeChange {
        CommittedEdgeChange { env: "test".into(), from_id: from.into(), to_id: "target".into(), change: "created", trace_id: "trace".into() }
    }

    #[tokio::test]
    async fn nested_captures_do_not_leak_changes_to_outer_operations() {
        let (result, outer) = capture_committed_edge_changes(async {
            record_committed_edge_change(change("outer-before"));
            let (result, inner) = capture_committed_edge_changes(async {
                record_committed_edge_change(change("inner"));
                7
            }).await;
            assert_eq!(result, 7);
            assert_eq!(inner, vec![change("inner")]);
            record_committed_edge_change(change("outer-after"));
            result
        }).await;
        assert_eq!(result, 7);
        assert_eq!(outer, vec![change("outer-before"), change("outer-after")]);
    }

    #[tokio::test]
    async fn canceled_captures_do_not_leak_changes_to_later_operations() {
        let canceled = Box::pin(capture_committed_edge_changes(async {
            record_committed_edge_change(change("canceled"));
            std::future::pending::<()>().await
        }));
        tokio::select! {
            biased;
            _ = canceled => panic!("canceled capture unexpectedly completed"),
            _ = std::future::ready(()) => {}
        }
        let (_, after) = capture_committed_edge_changes(async {
            record_committed_edge_change(change("after"));
        }).await;
        assert_eq!(after, vec![change("after")]);
    }
}

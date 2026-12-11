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

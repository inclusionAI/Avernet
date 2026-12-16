//! Log-only operation observations. Never creates spans or records metrics/payloads.
use std::future::Future;
use std::time::{Duration, Instant};

#[derive(Default, serde::Serialize)]
struct Totals {
    count: u64,
    total_ms: f64,
    max_ms: f64,
    outcomes: std::collections::BTreeMap<&'static str, u64>,
}
#[derive(Clone)]
struct RequestContext {
    id: String,
    totals: Option<std::sync::Arc<std::sync::Mutex<std::collections::BTreeMap<&'static str, Totals>>>>,
}
tokio::task_local! {
    static REQUEST_CONTEXT: RequestContext;
    static CURRENT_OPERATION: uuid::Uuid;
    static UPSTREAM_TRACE: Option<String>;
    static DISPATCH: Option<DispatchContext>;
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DispatchContext {
    pub cell: Option<std::sync::Arc<str>>,
    pub dispatch_id: std::sync::Arc<str>,
}

impl DispatchContext {
    pub fn current() -> Option<Self> {
        DISPATCH.try_with(Clone::clone).ok().flatten()
    }

    pub async fn scope<T>(self, future: impl Future<Output = T>) -> T {
        DISPATCH.scope(Some(self), future).await
    }
}

pub fn current_trace_id() -> Option<String> {
    UPSTREAM_TRACE.try_with(Clone::clone).ok().flatten()
}

pub async fn with_trace_id<T>(trace_id: Option<String>, future: impl Future<Output = T>) -> T {
    let valid = trace_id.filter(|value| {
        (1..=128).contains(&value.len())
            && value.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"._:-".contains(&byte))
    });
    UPSTREAM_TRACE.scope(valid, future).await
}

pub fn current_operation_id() -> String {
    CURRENT_OPERATION.try_with(ToString::to_string).unwrap_or_default()
}

pub fn current_request_id() -> String {
    REQUEST_CONTEXT.try_with(|context| context.id.clone()).unwrap_or_default()
}

/// Displays the request ID at synchronous log emission without cloning it.
/// Use `current_request_id()` instead when capturing identity for another task.
pub struct CurrentRequestId;

impl std::fmt::Display for CurrentRequestId {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        REQUEST_CONTEXT.try_with(|context| f.write_str(&context.id)).unwrap_or(Ok(()))
    }
}

fn accumulate(context: &RequestContext, name: &'static str, outcome: &'static str, duration_ms: f64) {
    let Some(totals) = &context.totals else { return; };
    let mut totals = totals.lock().unwrap_or_else(|error| error.into_inner());
    let total = totals.entry(name).or_default();
    total.count += 1;
    total.total_ms += duration_ms;
    total.max_ms = total.max_ms.max(duration_ms);
    *total.outcomes.entry(outcome).or_default() += 1;
}

pub fn count(name: &'static str, outcome: &'static str) {
    let _ = REQUEST_CONTEXT.try_with(|context| accumulate(context, name, outcome, 0.0));
}

pub async fn with_request_context<T>(request_id: String, future: impl Future<Output = T>) -> T {
    let totals = std::sync::Arc::default();
    let context = RequestContext { id: request_id, totals: Some(std::sync::Arc::clone(&totals)) };
    let result = REQUEST_CONTEXT.scope(context.clone(), future).await;
    let totals = totals.lock().unwrap_or_else(|error| error.into_inner());
    let observations = serde_json::to_string(&*totals).expect("finite operation durations");
    drop(totals);
    tracing::info!(target: "bcs_observation", request_id = %context.id,
        observations = %observations, "http.request.operations");
    result
}

/// Correlate long-lived work with its initiating request without collecting or
/// emitting an HTTP request summary. Capture the ID before spawning/upgrading.
/// This scope never retains a span or the initiating request's totals.
pub async fn with_request_id<T>(request_id: String, future: impl Future<Output = T>) -> T {
    REQUEST_CONTEXT.scope(RequestContext { id: request_id, totals: None }, future).await
}

/// Carry log correlation into detached work without retaining or entering spans.
pub fn in_current_context<T>(future: impl Future<Output = T>) -> impl Future<Output = T> {
    use tracing::instrument::WithSubscriber;
    let future = Box::pin(future);
    let context = REQUEST_CONTEXT.try_with(Clone::clone).ok();
    let operation_id = CURRENT_OPERATION.try_with(|id| *id).ok();
    let trace_id = current_trace_id();
    let future = async move {
        match operation_id {
            Some(id) => CURRENT_OPERATION.scope(id, future).await,
            None => future.await,
        }
    };
    let future = UPSTREAM_TRACE.scope(trace_id, future.with_current_subscriber());
    let future = DISPATCH.scope(DispatchContext::current(), future);
    async move {
        match context {
            Some(context) => REQUEST_CONTEXT.scope(context, future).await,
            None => future.await,
        }
    }
}

/// An observation ends exactly once, including when its future is cancelled.
/// It does not set a deadline or change the result of the observed operation.
pub struct Operation {
    name: &'static str,
    id: uuid::Uuid,
    parent_operation_id: String,
    request_id: String,
    context: Option<RequestContext>,
    started: Instant,
    finished: bool,
    key: bool,
    log_correlation: Option<bcs_tracing_api::LogCorrelation>,
}

impl Operation {
    pub fn new(name: &'static str) -> Self {
        let id = uuid::Uuid::new_v4();
        let parent_operation_id = current_operation_id();
        let request_id = current_request_id();
        let context_data = REQUEST_CONTEXT.try_with(Clone::clone).ok();
        Self { name, id, parent_operation_id, request_id, context: context_data, started: Instant::now(), finished: false, key: false, log_correlation: None }
    }

    /// Select failures/stalls of an outer business dependency, not its phases.
    pub fn new_key(name: &'static str) -> Self {
        let mut operation = Self::new(name);
        operation.key = true;
        operation.log_correlation = bcs_tracing_api::current_log_correlation();
        operation
    }

    pub fn elapsed_ms(&self) -> f64 { self.started.elapsed().as_secs_f64() * 1000.0 }

    pub fn finish(mut self, outcome: &'static str) {
        self.record(outcome);
    }

    fn record(&mut self, outcome: &'static str) {
        if self.finished { return; }
        self.finished = true;
        let duration_ms = self.elapsed_ms();
        if let Some(context) = &self.context { accumulate(context, self.name, outcome, duration_ms); }
        if matches!(outcome, "error" | "cancelled" | "panicked") || duration_ms >= 100.0 {
            let key = self.key && matches!(outcome, "error" | "cancelled" | "panicked");
            bcs_tracing_api::with_log_correlation(self.log_correlation.clone(), || {
                tracing::warn!(target: "bcs_observation", operation = self.name, operation_id = %self.id, parent_operation_id = %self.parent_operation_id, request_id = %self.request_id, outcome,
                    log_class = key.then_some("business_key"),
                    duration_ms, "bcs.operation.finished");
            });
        } else {
            tracing::debug!(target: "bcs_observation", operation = self.name, operation_id = %self.id, parent_operation_id = %self.parent_operation_id, request_id = %self.request_id, outcome,
                duration_ms, "bcs.operation.finished");
        }
    }
}

impl Drop for Operation {
    fn drop(&mut self) {
        if !self.finished {
            self.record(if std::thread::panicking() { "panicked" } else { "cancelled" });
        }
    }
}

async fn wait<T>(operation: &Operation, future: impl Future<Output = T>) -> T {
    CURRENT_OPERATION.scope(operation.id, wait_inner(operation, future)).await
}

async fn wait_inner<T>(operation: &Operation, future: impl Future<Output = T>) -> T {
    tokio::pin!(future);
    // One warning per operation, with no per-operation spawned watchdog task.
    // This timer is diagnostic only: the original future still owns its deadline.
    let warning = tokio::time::sleep(Duration::from_secs(5));
    tokio::pin!(warning);
    let mut warned = false;
    std::future::poll_fn(|cx| {
        if let std::task::Poll::Ready(value) = future.as_mut().poll(cx) {
            return std::task::Poll::Ready(value);
        }
        if !warned && warning.as_mut().poll(cx).is_ready() {
            warned = true;
            bcs_tracing_api::with_log_correlation(operation.log_correlation.clone(), || {
                tracing::warn!(target: "bcs_observation",
                    operation = operation.name, operation_id = %operation.id, parent_operation_id = %operation.parent_operation_id, request_id = %operation.request_id, duration_ms = operation.elapsed_ms(),
                    log_class = operation.key.then_some("business_key"),
                    "bcs.operation.stalled");
            });
        }
        std::task::Poll::Pending
    }).await
}

/// Box the caller future before constructing our state machine: dependency chains
/// can otherwise multiply already large adapter futures on the executor stack.
pub fn observe_result<T, E>(name: &'static str, future: impl Future<Output = Result<T, E>>) -> impl Future<Output = Result<T, E>> {
    let future = Box::pin(future);
    async move {
        let operation = Operation::new(name);
        let result = wait(&operation, future).await;
        operation.finish(if result.is_ok() { "success" } else { "error" });
        result
    }
}

/// Like observe_result, but correlates failure/cancellation and one stalled
/// warning with the caller's network log identity. Success remains ordinary.
pub fn observe_key_result<T, E>(name: &'static str, future: impl Future<Output = Result<T, E>>) -> impl Future<Output = Result<T, E>> {
    let future = Box::pin(future);
    async move {
        let operation = Operation::new_key(name);
        let result = wait(&operation, future).await;
        operation.finish(if result.is_ok() { "success" } else { "error" });
        result
    }
}

/// Records completion, not business success; callers retain their result semantics.
pub fn observe_value<T>(name: &'static str, future: impl Future<Output = T>) -> impl Future<Output = T> {
    let future = Box::pin(future);
    async move {
        let operation = Operation::new(name);
        let result = wait(&operation, future).await;
        operation.finish("completed");
        result
    }
}

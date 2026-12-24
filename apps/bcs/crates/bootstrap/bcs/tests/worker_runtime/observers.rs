//! Default observability wiring for the public worker companion.
//!
//! The enterprise overlay installs its digest consumers on the same hooks
//! (`bcs-connector-runtime`, `bcs-worker-runtime`, `bcs-gateway-runtime`).
//! Wiring plain `tracing` logs here keeps the public runtime actually
//! exercising those observability paths when no overlay is composed, the
//! same "reproducible public behavior" rule the composition roots follow.

use bcs_dist_connector::observer::ConnectorEvent;
use bcs_dist_gateway_http::{GatewayEvent, GatewayObserver};
use bcs_dist_worker::observer::WorkerEvent;

/// Feed Connector dispatch/ownership events into `tracing`.
pub fn connector(engine: &bcs_dist_connector::ConnectorEngine) {
    engine.install_observers(None, |event| {
        match &event {
            ConnectorEvent::Dispatch(attempt) => tracing::debug!(
                target: "bcs_connector",
                did = %attempt.did.0, tid = %attempt.tid.0, agent = %attempt.agent.0,
                partition = attempt.partition, delivery = ?attempt.delivery,
                redelivered = attempt.redelivered, result = ?attempt.result,
                queue_ms = attempt.timing.queue_ms, claim_ms = attempt.claim.as_millis() as u64,
                total_ms = attempt.total.as_millis() as u64, chunks = attempt.chunks,
                callback_ms = attempt.callback_total.map(|total| total.as_millis() as u64),
                downstream_ms = attempt.downstream.map(|total| total.as_millis() as u64),
                offloaded = attempt.offloaded, "dispatch attempt finished"),
            ConnectorEvent::AtCapacity => tracing::warn!(
                target: "bcs_connector", "connector at capacity; a claim waits"),
            ConnectorEvent::Renewal { outcome, elapsed } => tracing::debug!(
                target: "bcs_connector", outcome = ?outcome,
                elapsed_ms = elapsed.as_millis() as u64, "membership renewal"),
            ConnectorEvent::Ownership { action, outcome, partition, epoch, elapsed } => tracing::debug!(
                target: "bcs_connector", action = ?action, outcome = ?outcome, partition,
                epoch, elapsed_ms = elapsed.as_millis() as u64, "partition ownership"),
        }
    }, Some(std::sync::Arc::new(|_, tid, did, recovery, signal| {
        tracing::debug!(target: "bcs_connector", tid = %tid.0, did = %did.0, recovery, ?signal, "dispatch activity");
    })));
}

#[derive(Default)]
pub struct ActivityLog {
    pub started: usize,
    pub finished: usize,
    pub recovery: std::collections::BTreeMap<String, Vec<&'static str>>,
    pub latest: std::collections::BTreeMap<String, &'static str>,
}

/// Feed Worker step/event timings into `tracing`.
pub fn worker(runtime: &bcs_dist_worker::WorkerRuntime) -> std::sync::Arc<std::sync::Mutex<ActivityLog>> {
    use bcs_dist_worker::activity::Activity;
    let observations = std::sync::Arc::new(std::sync::Mutex::new(ActivityLog::default()));
    let listener = observations.clone();
    assert!(runtime.install_activity_observer(move |event| {
        let mut log = listener.lock().unwrap();
        match event {
            Activity::Begin { stage: "visit", .. } => log.started += 1,
            Activity::End { stage: "visit", .. } => log.finished += 1,
            Activity::Recovery { tid, stage, .. } => log.recovery.entry(tid.0.clone()).or_default().push(stage),
            Activity::Task { tid, phase, .. } => { log.latest.insert(tid.0.clone(), phase); }
            _ => {}
        }
    }));
    runtime.install_observer(|event| {
        match &event {
            WorkerEvent::Step(step) => tracing::debug!(
                target: "bcs_worker", sid = %step.sid.0, tid = %step.tid.0,
                did = step.did.as_ref().map(|did| did.0.as_str()),
                direction = ?step.direction, delivery = ?step.delivery,
                queue_ms = step.timing.queue_ms,
                inbox_read_ms = step.inbox_read.as_millis() as u64,
                commit_ms = step.commit.as_millis() as u64,
                total_ms = step.total.as_millis() as u64, cas_retries = step.cas_retries,
                events_emitted = step.events_emitted as u64, offloaded = step.offloaded,
                "worker step committed"),
            WorkerEvent::Task(task) => tracing::debug!(
                target: "bcs_worker", sid = %task.sid.0, tid = %task.tid.0,
                did = task.did.as_ref().map(|did| did.0.as_str()),
                status = ?task.status, reason = task.reason,
                queue_wait_ms = task.queue_wait_ms, elapsed_ms = task.elapsed_ms,
                archive_ms = task.archive_write.map(|total| total.as_millis() as u64),
                steps = task.step_count as u64, dispatches = task.dispatch_count as u64,
                redeliveries = task.redeliver_count, "task published"),
            WorkerEvent::ScanPermit { granted } => tracing::debug!(
                target: "bcs_worker", granted, "scan permit"),
            WorkerEvent::Renewal { outcome, elapsed } => tracing::debug!(
                target: "bcs_worker", outcome = ?outcome,
                elapsed_ms = elapsed.as_millis() as u64, "shard renewal"),
            WorkerEvent::Ownership { action, outcome, shard, epoch, elapsed } => tracing::debug!(
                target: "bcs_worker", action = ?action, outcome = ?outcome,
                shard = ?shard, epoch = ?epoch,
                elapsed_ms = elapsed.as_millis() as u64, "shard ownership"),
        }
    });
    observations
}

/// The Gateway router observer: emitted as an axum `Extension`, so every
/// request path reports its route through the same hook the overlay uses.
pub fn gateway() -> GatewayObserver {
    GatewayObserver::new(|event| {
        let (name, detail) = match event {
            GatewayEvent::Method(method) => ("method", format!("{method:?}")),
            GatewayEvent::Agent(agent) => ("agent", agent.to_string()),
            GatewayEvent::Identity { session, task } => ("identity", format!("{session:?}/{task:?}")),
            GatewayEvent::Routing => ("routing", "resolve dispatch".into()),
            GatewayEvent::Local { cell } => ("local", cell.to_string()),
            GatewayEvent::Remote { cell, zone } => ("remote", format!("{cell}/{zone}")),
            GatewayEvent::Unavailable => ("unavailable", "no dispatch".into()),
            GatewayEvent::ServiceStarted(operation) => ("service_started", format!("{operation:?}")),
            GatewayEvent::ServiceEnded(operation) => ("service_ended", format!("{operation:?}")),
            GatewayEvent::ServiceError(error) => ("service_error", format!("{error:?}")),
            GatewayEvent::RpcError(code) => ("rpc_error", code.to_string()),
            GatewayEvent::RpcSuccess => ("rpc_success", "answered".into()),
            GatewayEvent::StreamOpened => ("stream_opened", "subscribe".into()),
            GatewayEvent::LiveOutput { timing, terminal, trace_id } =>
                ("live_output", format!("{}/{}/{:?}", timing.queue_ms, terminal, trace_id)),
            GatewayEvent::Frame { content } => ("frame", content.to_string()),
            GatewayEvent::ForwardStarted => ("forward_started", "cell".into()),
            GatewayEvent::ForwardHeaders(status) => ("forward_headers", status.as_u16().to_string()),
            GatewayEvent::ForwardError { timeout } => ("forward_error", timeout.to_string()),
        };
        tracing::debug!(target: "bcs_gateway", name, detail = detail.as_str(), "gateway event");
    })
}

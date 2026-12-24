use bcs_dist_model::*;
use bcs_observability::DispatchContext;
use bcs_service_api::port::repo::distributed::{
    dispatch::{CommandDelivery, HeldDispatchPort},
    ownership::Renewal,
};
use std::{
    panic::AssertUnwindSafe,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchResult {
    Finished(FinalDispatchOutcome),
    Rejected,
    Expired,
    Conflict,
    Lost,
    Yielded,
    Invalid,
    Cancelled,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeliveryKind {
    Live,
    Retry,
    Recovery,
}

#[derive(Debug)]
pub struct DispatchAttempt {
    pub did: Did,
    pub sid: Sid,
    pub tid: Tid,
    pub agent: AgentId,
    pub pool: PoolId,
    pub partition: u32,
    pub trace_id: Option<String>,
    pub delivery: DeliveryKind,
    pub timing: HopTiming,
    pub redelivered: bool,
    pub claim: Duration,
    pub total: Duration,
    pub result: DispatchResult,
    pub binding: Option<&'static str>,
    pub update_mode: Option<&'static str>,
    pub resolve: Option<Duration>,
    pub downstream: Option<Duration>,
    pub blob_read: Option<Duration>,
    pub callback_total: Option<Duration>,
    pub callback_max: Option<Duration>,
    pub chunks: u64,
    /// Confirmed binding admissions including deduplicated takeover reports.
    pub context_reports: u64,
    /// Invalid or mismatched downstream Task or context identities.
    pub identity_rejections: u64,
    pub req_bytes: Option<u64>,
    pub resp_bytes: Option<u64>,
    pub offloaded: bool,
}

#[derive(Debug, Clone, Copy)]
pub enum OwnershipAction {
    Claim,
    Takeover,
    Handoff,
}

#[derive(Debug, Clone, Copy)]
pub enum OwnershipResult {
    Confirmed,
    Conflict,
    Rejected,
    Unknown,
}

#[derive(Debug)]
pub enum ConnectorEvent {
    Dispatch(Box<DispatchAttempt>),
    AtCapacity,
    Renewal { outcome: Option<Renewal>, elapsed: Duration },
    Ownership {
        action: OwnershipAction,
        outcome: OwnershipResult,
        partition: u32,
        epoch: Option<u64>,
        elapsed: Duration,
    },
}

pub struct ConnectorCapacity {
    pub owned_partitions: usize,
    pub active_calls: usize,
    pub max_active_calls: usize,
}

#[derive(Clone)]
pub(crate) struct Observer {
    pub(crate) activity: Option<ActivityObserver>,
    pub(crate) cell: Option<Arc<str>>,
    pub(crate) callback: Arc<dyn Fn(ConnectorEvent) + Send + Sync>,
}

pub(crate) fn emit(observer: &Observer, event: ConnectorEvent) {
    let _ = std::panic::catch_unwind(AssertUnwindSafe(|| (observer.callback)(event)));
}

#[derive(Default)]
struct Measurements {
    binding: Option<&'static str>,
    update_mode: Option<&'static str>,
    resolve: Option<Duration>,
    intervals: Vec<(Instant, Instant)>,
    incomplete: bool,
    calls: u64,
    observed: u64,
    req_bytes: Option<u64>,
    resp_bytes: Option<u64>,
    callback_total: Option<Duration>,
    callback_max: Option<Duration>,
    blob_read: Option<Duration>,
    chunks: u64,
    context_reports: u64,
    identity_rejections: u64,
    offloaded: bool,
    result: Option<DispatchResult>,
}

tokio::task_local! {
    static CURRENT: Arc<Mutex<Measurements>>;
}

fn update(change: impl FnOnce(&mut Measurements)) {
    let _ = CURRENT.try_with(|metrics| {
        if let Ok(mut values) = metrics.lock() {
            change(&mut values);
        }
    });
}

pub fn observe_resolution(binding: Option<&'static str>, update_mode: Option<&'static str>, elapsed: Duration) {
    update(|values| {
        values.binding = binding.or(values.binding);
        values.update_mode = update_mode.or(values.update_mode);
        values.resolve = Some(values.resolve.unwrap_or_default().saturating_add(elapsed));
    });
}

pub fn observe_outbound(started: Instant, ended: Instant, req_bytes: Option<u64>, resp_bytes: Option<u64>) {
    update(|values| values.outbound(started, ended, req_bytes, resp_bytes));
}

impl Measurements {
    fn outbound(&mut self, mut start: Instant, mut end: Instant, request: Option<u64>, response: Option<u64>) {
        let sum = |prior: Option<u64>, next: Option<u64>| {
            if self.observed == 0 { next } else { prior?.checked_add(next?) }
        };
        self.req_bytes = sum(self.req_bytes, request);
        self.resp_bytes = sum(self.resp_bytes, response);
        self.observed = self.observed.saturating_add(1);
        if end < start || self.incomplete {
            self.incomplete = true;
            return;
        }
        let first = self.intervals.partition_point(|&(_, right)| right < start);
        let after = self.intervals.partition_point(|&(left, _)| left <= end);
        if first < after {
            start = start.min(self.intervals[first].0);
            end = end.max(self.intervals[after - 1].1);
        } else if self.intervals.len() >= 1024 {
            self.incomplete = true;
            return;
        }
        self.intervals.splice(first..after, [(start, end)]);
    }

    fn downstream(&self, start: Instant, end: Instant) -> Option<Duration> {
        if self.incomplete || self.observed < self.calls || self.intervals.is_empty() {
            return None;
        }
        self.intervals.iter().try_fold(Duration::ZERO, |total, &(left, right)| {
            if left < start || right > end { None } else { total.checked_add(right.duration_since(left)) }
        })
    }
}

pub(crate) fn calling() {
    update(|values| values.calls = values.calls.saturating_add(1));
}

pub(crate) fn callback(elapsed: Duration) {
    update(|values| {
        values.callback_total = Some(values.callback_total.unwrap_or_default().saturating_add(elapsed));
        values.callback_max = Some(values.callback_max.unwrap_or_default().max(elapsed));
    });
}

pub(crate) fn chunk() {
    update(|values| values.chunks = values.chunks.saturating_add(1));
}

pub(crate) fn blob_read(elapsed: Duration) {
    update(|values| {
        values.offloaded = true;
        values.blob_read = Some(values.blob_read.unwrap_or_default().saturating_add(elapsed));
    });
}

pub(crate) fn offloaded() {
    update(|values| values.offloaded = true);
}

pub(crate) fn context_reported() {
    update(|values| values.context_reports = values.context_reports.saturating_add(1));
}

pub(crate) fn identity_rejected() {
    update(|values| values.identity_rejections = values.identity_rejections.saturating_add(1));
}

pub(crate) fn result(result: DispatchResult) {
    update(|values| values.result = Some(result));
}

pub(crate) struct Claim {
    start: Instant,
    observer: Observer,
    dispatch: DispatchContext,
    metrics: Arc<Mutex<Measurements>>,
}

impl Claim {
    pub(crate) fn start(observer: &Observer, did: &Did) -> Self {
        Self {
            start: Instant::now(),
            observer: observer.clone(),
            dispatch: DispatchContext { cell: observer.cell.clone(), dispatch_id: did.0.as_str().into() },
            metrics: Default::default(),
        }
    }

    pub(crate) async fn scope<T>(&self, future: impl Future<Output = T>) -> T {
        self.dispatch.clone().scope(CURRENT.scope(self.metrics.clone(), future)).await
    }

    pub(crate) fn acquired(
        self,
        held: &dyn HeldDispatchPort,
        delivery: Option<&CommandDelivery>,
        partition: u32,
        now: TimestampMillis,
    ) -> Attempt {
        let spec = &held.view().spec;
        let recovery = delivery.is_none() || held.holder().epoch.0 > 1;
        let redelivered = recovery || delivery.is_some_and(|hint| hint.redelivered || hint.compensation);
        let kind = if recovery {
            DeliveryKind::Recovery
        } else if redelivered {
            DeliveryKind::Retry
        } else {
            DeliveryKind::Live
        };
        Attempt {
            claim: self.start.elapsed(),
            context: self,
            did: spec.did.clone(), sid: spec.sid.clone(), tid: spec.tid.clone(),
            pool: spec.pool.clone(), agent: spec.agent.clone(), partition,
            trace_id: spec.hop.trace_id.clone(), timing: spec.hop.timing_at(now.0),
            delivery: kind, redelivered, offloaded: matches!(spec.request, Payload::Ref(_)),
        }
    }
}

pub(crate) struct Attempt {
    context: Claim,
    claim: Duration,
    did: Did,
    sid: Sid,
    tid: Tid,
    pool: PoolId,
    agent: AgentId,
    partition: u32,
    trace_id: Option<String>,
    timing: HopTiming,
    delivery: DeliveryKind,
    redelivered: bool,
    offloaded: bool,
}

impl Attempt {
    pub(crate) async fn run(self, future: impl Future<Output = ()>) {
        let Some(callback) = &self.context.observer.activity else {
            return self.context.scope(future).await;
        };
        let active = Arc::new(Active { callback: callback.clone(), did: self.did.clone(),
            tid: self.tid.clone(), sid: self.sid.clone(), recovery: self.delivery == DeliveryKind::Recovery });
        let _guard = active.begin(Activity::Claimed, Activity::Ended);
        ACTIVE.scope(active, self.context.scope(future)).await;
    }
}

impl Drop for Attempt {
    fn drop(&mut self) {
        let end = Instant::now();
        let Ok(values) = self.context.metrics.lock() else { return };
        let complete = values.observed >= values.calls;
        let event = DispatchAttempt {
            did: self.did.clone(), sid: self.sid.clone(), tid: self.tid.clone(),
            pool: self.pool.clone(), agent: self.agent.clone(), partition: self.partition,
            trace_id: self.trace_id.clone(), timing: self.timing,
            delivery: self.delivery, redelivered: self.redelivered,
            result: values.result.unwrap_or_else(|| {
                if std::thread::panicking() { DispatchResult::Invalid } else { DispatchResult::Cancelled }
            }),
            claim: self.claim, total: end.duration_since(self.context.start),
            binding: values.binding, update_mode: values.update_mode, resolve: values.resolve,
            downstream: values.downstream(self.context.start, end),
            req_bytes: values.req_bytes.filter(|_| complete),
            resp_bytes: values.resp_bytes.filter(|_| complete), chunks: values.chunks,
            context_reports: values.context_reports, identity_rejections: values.identity_rejections,
            callback_total: values.callback_total, callback_max: values.callback_max,
            blob_read: values.blob_read, offloaded: self.offloaded || values.offloaded,
        };
        drop(values);
        emit(&self.context.observer, ConnectorEvent::Dispatch(Box::new(event)));
    }
}

/// Nonblocking per-attempt events. Actor identity and callbacks are captured
/// by each guard so cancellation also closes an in-flight span outside its task.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Activity {
    Claimed, Ended, Callback, CallbackEnded, Progress, Reattached,
    Outbound(bool), OutboundEnded(bool),
}

pub type ActivityObserver = Arc<dyn Fn(&Sid, &Tid, &Did, bool, Activity) + Send + Sync>;

struct Active {
    callback: ActivityObserver,
    sid: Sid,
    tid: Tid,
    did: Did,
    recovery: bool,
}

tokio::task_local! {
    static ACTIVE: Arc<Active>;
}

impl Active {
    fn emit(&self, event: Activity) {
        let _ = std::panic::catch_unwind(AssertUnwindSafe(|| {
            (self.callback)(&self.sid, &self.tid, &self.did, self.recovery, event)
        }));
    }

    fn begin(self: &Arc<Self>, start: Activity, end: Activity) -> Span {
        self.emit(start);
        Span(self.clone(), end)
    }
}

pub(crate) struct Span(Arc<Active>, Activity);

impl Drop for Span {
    fn drop(&mut self) { self.0.emit(self.1); }
}

pub(crate) fn callback_started() -> Option<Span> {
    ACTIVE.try_with(|a| a.begin(Activity::Callback, Activity::CallbackEnded)).ok()
}

pub(crate) fn progress(event: Activity) {
    let _ = ACTIVE.try_with(|a| a.emit(event));
}

pub fn outbound_started(streaming: bool) -> Option<Box<dyn Send + Sync>> {
    ACTIVE.try_with(|a| {
        Box::new(a.begin(Activity::Outbound(streaming), Activity::OutboundEnded(streaming))) as Box<dyn Send + Sync>
    }).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn outbound_guard_follows_stream_lifetime_outside_actor_scope() {
        assert!(outbound_started(false).is_none());
        let (tx, rx) = std::sync::mpsc::channel();
        let actor = Arc::new(Active {
            callback: Arc::new(move |_, _, _, _, event| { let _ = tx.send(event); }),
            sid: Sid("session".into()), tid: Tid("task".into()), did: Did("dispatch".into()), recovery: false,
        });
        let stream = ACTIVE.scope(actor, async { outbound_started(true) }).await;
        assert_eq!(rx.try_recv(), Ok(Activity::Outbound(true)));
        assert!(rx.try_recv().is_err());
        drop(stream);
        assert_eq!(rx.try_recv(), Ok(Activity::OutboundEnded(true)));
        assert!(rx.try_recv().is_err());
    }

    #[tokio::test]
    async fn resolution_and_outbound_signals_are_local_to_the_claim_and_actor() {
        let observer = Observer { activity: None, cell: Some("cell-a".into()), callback: Arc::new(|_| {}) };
        let claim = Claim::start(&observer, &Did("dispatch-a".into()));
        let other = Claim::start(&observer, &Did("dispatch-b".into()));
        claim.scope(async {
            assert_eq!(DispatchContext::current(), Some(claim.dispatch.clone()));
            observe_resolution(Some("binding"), Some("stream"), Duration::from_millis(2));
        }).await;
        claim.scope(async {
            calling();
            let started = Instant::now();
            other.scope(async {
                assert_eq!(DispatchContext::current(), Some(other.dispatch.clone()));
                observe_outbound(started, Instant::now(), Some(100), None);
            }).await;
            assert_eq!(DispatchContext::current(), Some(claim.dispatch.clone()));
            observe_outbound(started, Instant::now(), Some(3), Some(5));
        }).await;
        assert!(DispatchContext::current().is_none());
        observe_resolution(None, None, Duration::from_secs(4));
        let values = claim.metrics.lock().unwrap_or_else(|error| error.into_inner());
        assert_eq!(values.binding, Some("binding"));
        assert_eq!(values.resolve, Some(Duration::from_millis(2)));
        assert_eq!(values.req_bytes, Some(3));
        assert_eq!(values.resp_bytes, Some(5));
        assert!(values.downstream(claim.start, Instant::now()).is_some());
    }

    #[test]
    fn union_includes_overlapping_streams_once_and_requires_complete_boundaries() {
        let start = Instant::now();
        let at = |millis| start + Duration::from_millis(millis);
        let mut values = Measurements { calls: 3, ..Default::default() };
        values.outbound(at(4), at(6), Some(2), None);
        values.outbound(at(10), at(12), Some(4), Some(8));
        assert_eq!(values.downstream(start, at(15)), None);
        values.outbound(at(1), at(11), Some(7), Some(10));
        assert_eq!(values.downstream(start, at(15)), Some(Duration::from_millis(11)));
        assert_eq!(values.req_bytes, Some(13));
        assert_eq!(values.resp_bytes, None);
        assert_eq!(values.downstream(start, at(8)), None);
    }
}

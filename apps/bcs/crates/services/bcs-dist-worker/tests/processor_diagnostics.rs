#![allow(clippy::unwrap_used, reason = "real processor diagnostic assertions")]
mod lifecycle_support;
mod processor_support;
mod support;
use processor_support::{Fixture, FinishingRunner, spec};
use bcs_dist_model::{PoolId, TaskStatus};
use bcs_service_api::port::repo::distributed::dispatch::DispatchControlPort;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use tracing::{Event, Level, Metadata, Subscriber, field::{Field, Visit}, span::{Attributes, Id, Record}};
use tracing::instrument::WithSubscriber;

#[derive(Clone, Default)]
struct Events(Arc<Mutex<Vec<String>>>, Option<Level>);
struct Fields(String);
impl Visit for Fields {
    fn record_debug(&mut self, field: &Field, value: &dyn std::fmt::Debug) {
        self.0.push_str(&format!("{}={value:?} ", field.name()));
    }
}
impl Subscriber for Events {
    fn enabled(&self, metadata: &Metadata<'_>) -> bool {
        self.1.is_none_or(|level| *metadata.level() <= level)
    }
    fn new_span(&self, _: &Attributes<'_>) -> Id { Id::from_u64(1) }
    fn record(&self, _: &Id, _: &Record<'_>) {}
    fn record_follows_from(&self, _: &Id, _: &Id) {}
    fn enter(&self, _: &Id) {}
    fn exit(&self, _: &Id) {}
    fn event(&self, event: &Event<'_>) {
        let mut fields = Fields(String::new());
        event.record(&mut fields);
        self.0.lock().unwrap().push(fields.0);
    }
}

#[tokio::test(start_paused = true)]
async fn committed_dispatch_and_immediate_append_are_visible_at_info() {
    use lifecycle_support::{Mode, Runner, dispatch_id, session};
    let events = Events(Arc::default(), Some(Level::INFO));
    let did = async {
        let fixture = Fixture::new(Runner::new(Mode::Interaction)).await;
        let tid = fixture.admit_for(session(), "dispatch-diagnostics").await;
        fixture.warm().await;
        lifecycle_support::until_status(&fixture, &fixture.processor, &tid, TaskStatus::InputRequired).await;
        let did = dispatch_id(&tid);
        // Periodic supervision uses this call and must not log every append.
        fixture.dispatch.notify(&PoolId("pool".into()), &did).await.unwrap();
        did
    }.with_subscriber(events.clone()).await;
    let did = format!("did={}", did.0);
    let lines = events.0.lock().unwrap();
    let created = lines.iter().position(|line| line.contains("Worker dispatch creation confirmed")
        && line.contains(&did)).expect("durable creation is logged");
    let appends: Vec<_> = lines.iter().enumerate()
        .filter(|(_, line)| line.contains("Worker dispatch command appended")).collect();
    assert_eq!(appends.len(), 1);
    let (appended, line) = appends[0];
    assert!(created < appended);
    for field in [&did, "pool=pool", "scope=bcn:v1:", "partition=0", "entry=p0:"] {
        assert!(line.contains(field), "missing {field}: {line}");
    }
}

#[tokio::test(start_paused = true)]
async fn processor_reports_input_failures_and_visit_progress_without_payloads() {
    let events = Events::default();
    let tid = async {
        let f = Fixture::new(Arc::new(FinishingRunner { text: 64, ..Default::default() })).await;
        let tid = f.admit("diagnostic-task").await;
        f.warm().await;
        f.consumer.fail.store(true, Ordering::SeqCst);
        let mut failed = false;
        for _ in 0..100 {
            if f.step().await.is_err() { failed = true; }
            if f.snapshot(&tid).await.content.status == TaskStatus::Completed { break; }
        }
        assert!(failed, "reader fault must actually reach the processor");
        assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
        tid
    }.with_subscriber(events.clone()).await;
    let lines = events.0.lock().unwrap();
    let terminal: Vec<_> = lines.iter().filter(|line| line.contains("Worker task terminal checkpoint confirmed")).collect();
    assert_eq!(terminal.len(), 1);
    for field in [format!("tid={}", tid.0), format!("sid={}", spec().sid.0),
        "status=Completed".into(), "reason=\"none\"".into(), "steps=1".into()]
    {
        assert!(terminal[0].contains(&field), "missing {field}: {}", terminal[0]);
    }
    let input_failure = lines.iter().find(|line| line.contains("Worker processor timing")
        && line.contains("read_code=store_not_applied"))
        .expect("input-stage failure must be distinguishable from session-step failure");
    for field in ["read_ms=", "acquisition_ms=", "visits_ms=", "elapsed_ms=", "slots=", "selected="] {
        assert!(input_failure.contains(field), "missing {field}: {input_failure}");
    }
    let visits: Vec<_> = lines.iter().filter(|line| line.contains("Worker session step timing")).collect();
    assert!(!visits.is_empty(), "missing per-session progress evidence");
    assert!(visits.iter().any(|l| l.contains("prepared=true")));
    assert!(visits.iter().any(|l| l.contains("effects_pending=true")));
    assert!(visits.iter().any(|l| l.contains("ack_pending=true")));
    for line in visits {
        assert!(line.contains("head_before=") && line.contains("head_after=") && line.contains("elapsed_ms="));
    }
    assert!(lines.iter().all(|line| !line.contains("\"start\"")
        && !line.contains(&"x".repeat(64)) && !line.contains("finished")), "payload leaked into diagnostics");
}

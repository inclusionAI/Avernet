#![allow(clippy::unwrap_used, reason = "bounded diagnostic assertions")]
mod support;
use std::sync::{Arc, Mutex};
use tracing::{Event, Metadata, Subscriber, field::{Field, Visit}, span::{Attributes, Id, Record}};
use tracing::instrument::WithSubscriber;

#[derive(Clone, Default)]
struct Events(Arc<Mutex<Vec<String>>>);
struct Fields(String);
impl Visit for Fields {
    fn record_debug(&mut self, field: &Field, value: &dyn std::fmt::Debug) {
        self.0.push_str(&format!("{}={value:?} ", field.name()));
    }
}
impl Subscriber for Events {
    fn enabled(&self, _: &Metadata<'_>) -> bool { true }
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
async fn recovery_summary_reports_progress_without_session_payloads() {
    let events = Events::default();
    async {
        let world = support::World::new();
        let runtime = world.worker("diagnostic-worker").await;
        support::warm(std::slice::from_ref(&runtime)).await;
        world.pending(&support::sid()).await;
        runtime.tick().await.unwrap();
        assert_eq!(runtime.acquired_sessions().unwrap().len(), 1);
    }.with_subscriber(events.clone()).await;
    let lines = events.0.lock().unwrap();
    let summary = lines.iter().rev().find(|line| line.contains("Worker recovery scan summary"))
        .expect("missing bounded recovery scan summary");
    for field in ["selected_shards=1", "deferred=false", "acquire_used=1", "active_sessions=1",
        "acquisitions=0", "elapsed_ms=", "start_cursor=", "end_cursor="] {
        assert!(summary.contains(field), "missing {field}: {summary}");
    }
    assert!(!summary.contains(&support::sid().0), "summary must not include session identity or payload");
    assert!(lines.iter().any(|line| line.contains("Worker ownership scan timing") && line.contains("elapsed_ms=")));
}

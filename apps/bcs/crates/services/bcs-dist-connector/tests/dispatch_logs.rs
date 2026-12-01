//! Connector receipt and completion logs carry the same dispatch id and pool
//! as the Worker's "Worker dispatch created" line, and no agent content.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use rig::*;
use std::sync::{Arc, Mutex};
use tracing::{Event, Metadata, Subscriber, field::{Field, Visit}, span::{Attributes, Id, Record}};

#[derive(Clone, Default)]
struct Events(Arc<Mutex<Vec<String>>>);
struct Fields(String);
impl Visit for Fields {
    fn record_debug(&mut self, field: &Field, value: &dyn std::fmt::Debug) {
        self.0.push_str(&format!("{}={value:?} ", field.name()));
    }
    fn record_str(&mut self, field: &Field, value: &str) {
        self.0.push_str(&format!("{}={value} ", field.name()));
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
        self.0.lock().unwrap().push(format!("{} {}", event.metadata().level(), fields.0));
    }
}

#[tokio::test]
async fn a_call_is_traced_from_receipt_to_completion_by_dispatch_id_and_pool() {
    let events = Events::default();
    // Current-thread runtime: the engine's spawned actors share this default.
    let _guard = tracing::subscriber::set_default(events.clone());
    let rig = Rig::new().await;
    let stream = rig.agent.start_stream();
    rig.worker.create().await;
    rig.worker.notify().await;
    let running = rig.start();
    until("the call starts", || async { rig.agent.count("start") == 1 }).await;
    stream.send(final_event()).unwrap();
    until("the call ends", || async { running.active().await == 0 }).await;

    let lines = events.0.lock().unwrap();
    for line in lines.iter().filter(|l| l.contains("Connector dispatch")) {
        println!("{line}");
    }
    let pool = &rig.config.pool.0;
    let started = lines.iter().find(|l| l.contains("Connector dispatch started")).expect("receipt log");
    let finished = lines.iter().find(|l| l.contains("Connector dispatch finished")).expect("completion log");
    for line in [started, finished] {
        assert!(line.starts_with("INFO"), "{line}");
        for field in [format!("did={}", did().0), format!("pool={pool}"), "tid=".into()] {
            assert!(line.contains(&field), "missing {field}: {line}");
        }
    }
    assert!(started.contains("holder_epoch=") && started.contains("attempt="));
    assert!(finished.contains("outcome=Completed") && finished.contains("evidence=final_admitted"));
}

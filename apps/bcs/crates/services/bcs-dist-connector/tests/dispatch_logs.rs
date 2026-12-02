//! Connector receipt and completion logs carry the same dispatch id and pool
//! as the Worker's "Worker dispatch created" line, and no agent content.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use bcs_dist_model::HolderEpoch;
use bcs_service_api::port::repo::distributed::ownership::{MembershipPort, RuntimeRole};
use rig::*;
use std::sync::{Arc, Mutex};
use std::time::Duration;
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

impl Events {
    fn find(&self, message: &str) -> String {
        self.0.lock().unwrap().iter().find(|l| l.contains(message)).cloned()
            .unwrap_or_else(|| panic!("missing {message}"))
    }
    fn print(&self) {
        for line in self.0.lock().unwrap().iter() {
            if !line.starts_with("TRACE") {
                println!("{line}");
            }
        }
    }
}

fn has(line: &str, fields: &[&str]) {
    for field in fields {
        assert!(line.contains(field), "missing {field}: {line}");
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

#[tokio::test]
async fn a_failover_names_the_previous_owner_and_how_each_call_was_taken() {
    let events = Events::default();
    let _guard = tracing::subscriber::set_default(events.clone());
    let mut rig = Rig::new().await;
    let members = Arc::new(Members::default());
    rig.membership = members.clone();
    rig.owners.set(0, &instance("conn-07"), 1);
    members
        .register(instance("conn-07"), RuntimeRole::Connector, "http://conn-07.example.test:8080".into(), Duration::from_secs(3))
        .await
        .unwrap();
    rig.worker.create().await;
    let _old = acquire(&queue(&rig.store), &instance("conn-07")).await;
    let _stream = rig.agent.start_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    settle().await;
    members.kill("conn-07");
    until("started by the new owner", || async { rig.agent.count("start") == 1 }).await;
    events.print();

    let pool = format!("pool={}", rig.config.pool.0);
    let did = format!("did={}", did().0);
    has(&events.find("partition claimed"), &["INFO", &pool, "partition=0", "previous_owner=conn-07", "previous_epoch=1"]);
    has(&events.find("recovering an acquired partition"), &["INFO", &pool, "calls=1"]);
    has(&events.find("Connector dispatch started"), &["INFO", &did, &pool, "via=partition_recovery", "holder_epoch=2"]);
    // The re-posted hint that follows finds the call already running here.
    has(&events.find("claim: held here; actor poked"), &["DEBUG", &did, &pool, "via=hint", "partition=0"]);
}

#[tokio::test]
async fn a_resume_names_its_reason_and_the_generation_it_replaces() {
    let events = Events::default();
    let _guard = tracing::subscriber::set_default(events.clone());
    let rig = Rig::new().await;
    rig.worker.create().await;
    // Held here, but no actor runs it (a lost claim answer).
    let orphan = acquire(&queue(&rig.store), &instance("conn-03")).await;
    assert_eq!(orphan.holder().epoch, HolderEpoch(1));
    let _stream = rig.agent.start_stream();
    rig.worker.notify().await;
    let _running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    events.print();

    let did = format!("did={}", did().0);
    has(&events.find("Connector dispatch resuming"), &["INFO", &did, "previous_epoch=1", "reason=no_live_actor"]);
    has(&events.find("Connector dispatch started"), &["INFO", &did, "via=resume", "holder_epoch=2"]);
}

#[tokio::test]
async fn a_partition_taken_by_a_peer_is_logged_as_lost_once() {
    let events = Events::default();
    let _guard = tracing::subscriber::set_default(events.clone());
    let rig = Rig::new().await;
    let _running = rig.start();
    until("owns the partition", || async { rig.owners.owner(0) == Some(instance("conn-03")) }).await;
    // Another Connector now holds the partition record.
    rig.owners.set(0, &instance("conn-07"), 5);
    until("the loss is logged", || async {
        events.0.lock().unwrap().iter().any(|l| l.contains("partition lost to another Connector"))
    })
    .await;
    settle().await;
    events.print();
    let lost = events.find("partition lost to another Connector");
    has(&lost, &["INFO", &format!("pool={}", rig.config.pool.0), "partition=0", "owner=conn-07", "epoch=5"]);
    let count = events.0.lock().unwrap().iter().filter(|l| l.contains("partition lost to another Connector")).count();
    assert_eq!(count, 1, "a loss is logged once, not on every ownership round");
}

#[tokio::test]
async fn an_unknown_start_names_the_agent_and_keeps_its_cause_when_left_unresolved() {
    let events = Events::default();
    let _guard = tracing::subscriber::set_default(events.clone());
    let rig = Rig::new().await;
    rig.worker.create().await;
    rig.worker.notify().await;
    // The agent client's specific code; the SENT policy then answers with its own.
    rig.agent.on_start(Reply::Unknown);
    let running = rig.start();
    until("unresolved", || async { running.pending_effects().await == 1 }).await;
    settle().await;
    events.print();

    let id = did().0;
    let did = format!("did={id}");
    has(&events.find("Connector dispatch started"), &["INFO", &did, "tid=", "agent=agent-analyst", "holder_epoch="]);
    has(&events.find("start outcome unknown"), &["WARN", &did, &format!("request_id={id}:start"), "code=timeout"]);
    has(&events.find("call unresolved"), &["WARN", &did, "code=start_outcome_unknown", "cause=timeout"]);
}

//! Connector claim, acceptance and completion logs carry dispatch identity
//! and command position without downstream task content.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use bcs_dist_model::HolderEpoch;
use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
use bcs_service_api::types::dist_runtime::DrainOutcome;
use bcs_service_api::port::repo::distributed::ownership::{MembershipPort, RuntimeRole};
use rig::*;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tracing::{Event, Level, Metadata, Subscriber, field::{Field, Visit}, span::{Attributes, Id, Record}};

#[derive(Clone, Default)]
struct Events(Arc<Mutex<Vec<String>>>, Option<Level>);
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
    let events = Events(Arc::default(), Some(Level::INFO));
    // Current-thread runtime: the engine's spawned actors share this default.
    let _guard = tracing::subscriber::set_default(events.clone());
    let rig = Rig::new().await;
    let stream = rig.agent.start_stream();
    let mut spec = dispatch_spec(&did());
    spec.downstream_context = None;
    rig.worker.create_spec(spec).await;
    let entry = rig.worker.notify().await;
    let running = rig.start();
    until("the call starts", || async { rig.agent.count("start") == 1 }).await;
    until("acceptance is durable", || async { rig.phase().await == "accepted" }).await;
    stream.send(final_event()).unwrap();
    until("the call ends", || async { running.active().await == 0 }).await;

    let lines = events.0.lock().unwrap();
    for line in lines.iter().filter(|l| l.contains("Connector dispatch")) {
        println!("{line}");
    }
    let pool = &rig.config.pool.0;
    let started = lines.iter().find(|l| l.contains("Connector dispatch started")).expect("receipt log");
    let accepted = lines.iter().find(|l| l.contains("Connector downstream acceptance recorded")).expect("acceptance log");
    let bound = lines.iter().find(|l| l.contains("Connector downstream context reported")).expect("binding log");
    has(bound, &["holder_epoch=1", "trace_id=trace-a", &format!("did={}", did().0)]);
    assert!(lines.iter().all(|line| !line.contains("ctx-91")));
    let finished = lines.iter().find(|l| l.contains("Connector dispatch finished")).expect("completion log");
    for line in [started, accepted, finished] {
        assert!(line.starts_with("INFO"), "{line}");
        for field in [format!("did={}", did().0), format!("pool={pool}"), "tid=".into()] {
            assert!(line.contains(&field), "missing {field}: {line}");
        }
    }
    has(started, &["via=hint", "partition=0", "consumer=conn-03:",
        &format!("entry=p0:{}-{}", entry.major, entry.minor)]);
    assert!(started.contains("holder_epoch=") && started.contains("attempt="));
    use sha2::{Digest, Sha256};
    let expected = hex::encode(Sha256::digest(remote().task_id.as_bytes()));
    assert!(accepted.contains(&format!("remote_task_sha256={expected}")));
    has(accepted, &["holder_epoch=1", "via=send", "has_stream=true"]);
    assert!(!accepted.contains(&remote().task_id), "raw downstream task ID leaked: {accepted}");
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

#[tokio::test]
async fn a_drain_that_owns_no_partition_still_logs_each_step() {
    let events = Events::default();
    let _guard = tracing::subscriber::set_default(events.clone());
    let mut rig = Rig::new().await;
    let members = Arc::new(Members::default());
    rig.membership = members.clone();
    // A live peer owns the only partition, so this instance owns nothing.
    rig.owners.set(0, &instance("conn-07"), 1);
    members
        .register(instance("conn-07"), RuntimeRole::Connector, "http://conn-07.example.test:8080".into(), Duration::from_secs(3))
        .await
        .unwrap();
    let running = rig.start();
    until("ready", || async { running.engine.snapshot().await.unwrap().ready }).await;
    settle().await;
    let outcome = running.engine.drain(Duration::from_secs(1)).await.unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);
    events.print();

    let node = "node=conn-03";
    has(&events.find("Connector ready"), &["INFO", node, &format!("pool={}", rig.config.pool.0)]);
    has(&events.find("owned partitions changed"), &["INFO", "owned=[]"]);
    has(&events.find("Connector drain started"), &["INFO", node, "owned=[]", "active_calls=0", "silenced=false"]);
    has(&events.find("no partition owned; nothing to hand over"), &["INFO"]);
    has(&events.find("membership retired"), &["INFO", node]);
    has(&events.find("Connector drain finished"), &["INFO", node, "outcome=Drained", "partitions_left=0", "calls_stopped=0"]);
}

#[tokio::test]
async fn a_handoff_is_logged_on_both_sides_with_a_summary() {
    let events = Events::default();
    let _guard = tracing::subscriber::set_default(events.clone());
    let mut rig = Rig::new().await;
    rig.membership = Arc::new(Members::default());
    let source = rig.start();
    until("owns the partition", || async { rig.owners.owner(0) == Some(instance("conn-03")) }).await;
    let target = rig.start_as("conn-07");
    until("the peer is ready", || async { target.engine.snapshot().await.unwrap().ready }).await;
    let outcome = source.engine.drain(Duration::from_secs(2)).await.unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);
    events.print();

    has(&events.find("Connector drain started"), &["INFO", "node=conn-03", "owned=[0]"]);
    has(&events.find("partition handoff started"), &["INFO", "partitions=[0]", "peers=[\"conn-07\"]"]);
    has(&events.find("offering partition to peer"), &["INFO", "partition=0", "target=conn-07", "attempt=1"]);
    has(&events.find("partition handed over"), &["INFO", "partition=0", "target=conn-07"]);
    has(&events.find("partition taken over by handoff"), &["INFO", "partition=0", "source=conn-03"]);
    has(&events.find("partition handoff finished"), &["INFO", "offered=1", "handed_over=1", "left=0"]);
    has(&events.find("Connector drain finished"), &["INFO", "outcome=Drained", "partitions_left=0"]);
}

//! The admission log is the first hop of an operator trace that starts from a
//! task id: it names the session and shard, and never carries message content.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

#[path = "../../bcs-dist-gateway-store/tests/common/mod.rs"]
mod common;

use bcs_dist_gateway::DistGatewayCore;
use bcs_dist_model::*;
use bcs_service_api::core::dist_gateway::*;
use common::*;
use std::sync::{Arc, Mutex};
use tracing::instrument::WithSubscriber;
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

fn core(p: &Ports) -> DistGatewayCore {
    DistGatewayCore::new(Arc::new(bcs_dist_worker::WorkerTaskAdmission::new(p.inbox.clone(), Arc::new(|| TimestampMillis(NOW)))), Arc::new(bcs_dist_worker::WorkerOutputReader::new(p.tasks.clone(), p.blobs.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter))), p.sessions.clone())
}

#[tokio::test]
async fn an_admission_is_found_by_task_id_with_its_session_and_shard() {
    let events = Events::default();
    let receipt = async {
        let p = ports();
        let (tx, admissions) = std::sync::mpsc::channel();
        let c = core(&p).with_admission_observer(move |receipt| { let _ = tx.send(receipt.tid.clone()); });
        let command = AdmitTaskCommand {
            received_at: None,
            input: envelope(TID, "in-1", user_body("secret message body")),
            create_session: Some(group_definition()),
            start_task: true,
        };
        let CoreAdmission(receipt) = c.admit(&scope(), command.clone()).await.unwrap();
        c.admit(&scope(), command).await.unwrap();
        assert_eq!(admissions.try_iter().collect::<Vec<_>>(), vec![receipt.tid.clone()]);
        receipt
    }
    .with_subscriber(events.clone())
    .await;
    let lines = events.0.lock().unwrap();
    for line in lines.iter() {
        println!("{line}");
    }
    let admitted: Vec<_> = lines.iter().filter(|l| l.contains("Gateway task admission recorded")).collect();
    assert_eq!(admitted.len(), 2);
    let shard = receipt.sid.shard().unwrap().0;
    for field in [format!("tid={}", receipt.tid.0), format!("sid={}", receipt.sid.0), format!("shard={shard}"),
        format!("input_id={}", receipt.input_id.0), "kind=user".into(), "new_session=true".into()] {
        assert!(admitted[0].contains(&field), "missing {field}: {}", admitted[0]);
    }
    assert!(admitted[0].contains("result=accepted") && admitted[1].contains("result=duplicate"));
    assert!(lines.iter().all(|l| !l.contains("secret message body")), "message content must stay out of logs");
}

fn group_definition() -> bcs_service_api::port::dist_agent::FrozenSessionProposal {
    let s = session_spec(SID, scope());
    bcs_service_api::port::dist_agent::FrozenSessionProposal { external_session: None, target: s.target, mode_envelope: s.mode_envelope, authorized_agents: s.authorized_agents, limits: s.limits }
}

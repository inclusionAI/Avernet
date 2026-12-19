//! Fenced context evidence, reliable Inbox identity and takeover recovery.
#![allow(clippy::unwrap_used, reason = "test assertions")]
mod rig;

use bcs_dist_connector::{identity::KeyEvent, rules::DistConnectorRules};
use bcs_dist_model::*;
use bcs_service_api::core::dist_connector::{DistConnectorCoreService, Report, ReportCursor};
use bcs_service_api::port::repo::distributed::{
    dispatch::HolderError,
    inbox::{AdmitOutcome, AdmitRequest, AppendAgentEvent, ConnectorAdmission, InboxProducerPort},
    ownership::Liveness,
};
use rig::*;
use serde_json::{Value, json};
use std::sync::Arc;

fn initial() -> DispatchSpec {
    DispatchSpec { downstream_context: None, ..dispatch_spec(&did()) }
}

fn no_context() -> RemoteTaskRef {
    RemoteTaskRef { context_id: None, ..remote() }
}

fn answer() -> Payload {
    Payload::Inline(json!({"state":"completed","message":{"parts":[{"data":{"value":null}}]}}))
}

fn binding(view: &DispatchView, context: &str, epoch: u64) -> ConnectorAdmission {
    let mut cursor = ReportCursor { enqueued_at_ms: 10, holder_epoch: HolderEpoch(epoch), last_seq: InputSeq(0) };
    let kind = AgentEventKind::ContextBound { context_id: context.into() };
    assert_eq!(DistConnectorRules.end_of(&kind, &answer()), None);
    let Report::Key(request) = DistConnectorRules.report(view, &mut cursor, kind, None, Payload::Inline(Value::Null))
    else { panic!("binding must be reliable") };
    request
}

#[tokio::test]
async fn binding_identity_is_stable_and_the_inbox_checks_the_context() {
    let rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    let view: DispatchView = serde_json::from_value(rig.doc().await).unwrap();
    let first = binding(&view, "ctx-91", 1);
    let second = binding(&view, "ctx-91", 2);
    let other = binding(&view, "changed", 2);
    assert_eq!(first.input.input_id, bcs_dist_encoding::connector::key_input_id(&did(), KeyEvent::ContextBound));
    assert_eq!(first.input.input_id, other.input.input_id);
    assert_eq!(first.input.business_digest, second.input.business_digest);
    assert_ne!(first.input.business_digest, other.input.business_digest);
    let inbox = rig.inbox();
    let InputBody::Agent { event } = first.input.body.clone() else { panic!("agent") };
    let append = AppendAgentEvent {
        sid: view.spec.sid.clone(), tid: view.spec.tid.clone(), hop: Default::default(), event,
    };
    assert!(inbox.append_stream(append).await.is_err());
    assert!(inbox.admit(AdmitRequest {
        input: first.input.clone(), scope: bcs_dist_test_runner::scope(), create_session: None, create_task: None,
    }).await.is_err());
    for bad in ["", "  ", "bad\n", &"é".repeat(128)] {
        assert!(inbox.admit_connector(binding(&view, bad, 1)).await.is_err());
    }
    let mut malformed = first.clone();
    malformed.identity.round = Some(1);
    assert!(inbox.admit_connector(malformed).await.is_err());
    assert!(matches!(inbox.admit_connector(first).await.unwrap(), AdmitOutcome::Accepted(_)));
    assert!(matches!(inbox.admit_connector(second).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert_eq!(inbox.admit_connector(other).await.unwrap(), AdmitOutcome::ContentConflict);
    assert_eq!(rig.kinds().await, ["context_bound"]);
}

#[tokio::test]
async fn a_direct_message_is_durable_with_or_without_a_context() {
    for assigned in [false, true] {
        let rig = Rig::new().await;
        rig.worker.create_spec(initial()).await;
        rig.agent.on_start(if assigned {
            Reply::Message("ctx-91".into(), answer())
        } else {
            Reply::Completed(answer())
        });
        rig.worker.notify().await;
        let _running = rig.start();
        until("ended", || async { rig.phase().await == "ended" }).await;
        assert!(rig.agent.calls()[0].contains("context=None"));
        let view: DispatchView = serde_json::from_value(rig.doc().await).unwrap();
        assert_eq!(view.execution.remote, None);
        assert_eq!(view.execution.direct_message.unwrap(), DirectMessage {
            context_id: assigned.then(|| "ctx-91".into()), result: answer(),
        });
        assert_eq!(rig.kinds().await, if assigned { vec!["context_bound", "final"] } else { vec!["final"] });
        assert_eq!(rig.inbox_events().await.last().unwrap().1.payload, answer());
        assert_eq!(rig.agent.count("start"), 1);
    }
}

#[tokio::test]
async fn a_large_inline_direct_reply_never_uses_blob_storage() {
    let rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    let mut body = json!({"state":"completed","message":{"parts":[{"text":""}]}});
    // Leave room in the Inbox input's 64 KiB limit for the full envelope.
    let remaining = 60 * 1024 - serde_json::to_vec(&body).unwrap().len();
    body["message"]["parts"][0]["text"] = json!("x".repeat(remaining));
    let result = Payload::Inline(body);
    let context = "c".repeat(254);
    rig.agent.on_start(Reply::Message(context.clone(), result.clone()));
    rig.worker.notify().await;
    let _running = rig.start();
    until("ended", || async { rig.phase().await == "ended" }).await;
    assert!(rig.blobs.blobs.lock().unwrap().is_empty());
    let view: DispatchView = serde_json::from_value(rig.doc().await).unwrap();
    let message = view.execution.direct_message.unwrap();
    assert_eq!(message.context_id, Some(context));
    assert_eq!(message.result, result);
    assert_eq!(rig.kinds().await, ["context_bound", "final"]);
    assert_eq!(rig.inbox_events().await[1].1.payload, result);
}

#[tokio::test]
async fn a_cancel_reply_can_supply_the_first_context_before_a_terminal_error() {
    use bcs_service_api::port::dist_agent::CancelOutcome;
    let rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    rig.agent.on_start(Reply::WithTask(no_context()));
    let _stream = rig.agent.subscribe_stream();
    rig.agent.on_cancel(CancelOutcome::ConfirmedCanceled { remote: remote() });
    rig.worker.notify().await;
    let _running = rig.start();
    until("accepted", || async { rig.phase().await == "accepted" }).await;
    rig.worker.cancel().await;
    until("ended", || async { rig.phase().await == "ended" }).await;
    let execution = &rig.doc().await["execution"];
    assert_eq!(execution["remote"]["context_id"], "ctx-91");
    assert_eq!(execution["cancellation"]["kind"], "confirmed_canceled");
    assert_eq!(execution["outcome"], "canceled");
    assert_eq!(rig.kinds().await, ["context_bound", "error"]);
}

#[tokio::test]
async fn a_cancel_reply_with_the_wrong_context_or_task_never_confirms_cancellation() {
    use bcs_service_api::port::dist_agent::CancelOutcome;
    let changed = RemoteTaskRef { context_id: Some("other".into()), ..remote() };
    for reply in [
        CancelOutcome::ConfirmedCanceled { remote: changed.clone() },
        CancelOutcome::ConfirmedCanceled { remote: RemoteTaskRef { task_id: "other".into(), ..remote() } },
        CancelOutcome::AlreadyFinished { remote: changed.clone(), outcome: FinalDispatchOutcome::Completed },
        CancelOutcome::RequestAccepted { remote: changed.clone() },
        CancelOutcome::Rejected { remote: Some(changed), code: "task_not_cancelable".into() },
    ] {
        let rig = Rig::new().await;
        rig.worker.create().await;
        let _stream = rig.agent.start_stream();
        rig.agent.on_cancel(reply);
        rig.worker.notify().await;
        let _running = rig.start();
        until("accepted", || async { rig.phase().await == "accepted" }).await;
        rig.worker.cancel().await;
        until("failed", || async { rig.phase().await == "ended" }).await;
        let execution = &rig.doc().await["execution"];
        assert_eq!(execution["remote"]["context_id"], "ctx-91");
        assert_eq!(execution["cancellation"]["kind"], "outcome_unknown");
        assert_eq!(execution["outcome"], "failed");
        assert_eq!(rig.kinds().await, ["error"]);
        assert_eq!(rig.agent.count("cancel"), 1);
        assert_eq!(rig.agent.count("query_task"), 0);
    }
}

#[tokio::test]
async fn takeover_replays_the_context_and_confirmation_from_one_cancel_reply() {
    let mut rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    let mut old = acquire(&queue(&rig.store), &instance("old")).await;
    old.begin_send(start_op()).await.unwrap();
    let mut evidence = accepted(start_op());
    evidence.remote = no_context();
    old.record_acceptance(evidence).await.unwrap();
    rig.worker.cancel().await;
    old.record_cancel(CancelObservation::Sending).await.unwrap();
    old.record_cancel_response(CancelObservation::ConfirmedCanceled, Some(remote())).await.unwrap();
    rig.membership = Arc::new(FixedLiveness(Liveness::Dead));
    rig.worker.notify().await;
    let _running = rig.start();
    until("recovered", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.doc().await["execution"]["outcome"], "canceled");
    assert_eq!(rig.kinds().await, ["context_bound", "error"]);
    assert_eq!(rig.agent.count("cancel"), 0);
}

#[tokio::test]
async fn oversized_direct_message_replays_by_reference_with_the_completed_digest() {
    let mut rig = Rig::new().await;
    rig.config.max_inline_bytes = 4096;
    rig.worker.create_spec(initial()).await;
    let body = json!({"state":"completed","message":{"parts":[{"text":"x".repeat(5000)}]}});
    rig.agent.on_start(Reply::Message("ctx-91".into(), Payload::Inline(body.clone())));
    rig.worker.notify().await;
    let _running = rig.start();
    until("ended", || async { rig.phase().await == "ended" }).await;
    let view: DispatchView = serde_json::from_value(rig.doc().await).unwrap();
    let message = view.execution.direct_message.unwrap();
    let Payload::Ref(blob) = &message.result else { panic!("large message must be offloaded") };
    let events = rig.inbox_events().await;
    assert_eq!(events[1].1.payload, message.result);
    assert_eq!(events[1].0.business_digest, bcs_dist_encoding::connector::key_digest(&did(), KeyEvent::Final, "completed"));
    assert_eq!(rig.blobs.blobs.lock().unwrap()[&blob.key], serde_json::to_vec(&body).unwrap());
}

#[tokio::test]
async fn takeover_replays_a_durable_message_even_if_the_binding_was_already_admitted() {
    for admitted in [false, true] {
        let mut rig = Rig::new().await;
        rig.worker.create_spec(initial()).await;
        let mut old = acquire(&queue(&rig.store), &instance("old")).await;
        old.begin_send(start_op()).await.unwrap();
        old.record_direct_message(start_op(), DirectMessage {
            context_id: Some("ctx-91".into()), result: answer(),
        }).await.unwrap();
        if admitted {
            rig.inbox().admit_connector(binding(old.view(), "ctx-91", 1)).await.unwrap();
        }
        rig.membership = Arc::new(FixedLiveness(Liveness::Dead));
        rig.agent.change_capabilities(|caps| caps.idempotent_start = true);
        rig.worker.notify().await;
        let _running = rig.start();
        until("recovered", || async { rig.phase().await == "ended" }).await;
        assert_eq!(old.refresh().await, Err(HolderError::Lost));
        assert!(rig.agent.calls().is_empty());
        assert_eq!(rig.kinds().await, ["context_bound", "final"]);
        let events = rig.inbox_events().await;
        assert_eq!(events[0].1.holder_epoch, HolderEpoch(if admitted { 1 } else { 2 }));
        assert_eq!(events[1].1.payload, answer());
        assert_eq!(events[1].1.holder_epoch, HolderEpoch(2));
    }
}

#[tokio::test]
async fn takeover_reports_the_persisted_context_before_querying_the_task() {
    let mut rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    let mut old = acquire(&queue(&rig.store), &instance("old")).await;
    old.begin_send(start_op()).await.unwrap();
    old.record_acceptance(accepted(start_op())).await.unwrap();
    rig.membership = Arc::new(FixedLiveness(Liveness::Dead));
    // No fresh context in the query. Recovery must use the durable reference.
    rig.agent.on_task(bcs_service_api::port::dist_agent::QueryOutcome::Found {
        remote: no_context(), status: TaskStatus::Completed, tool_observations: vec![], snapshot: answer(),
    });
    rig.worker.notify().await;
    let _running = rig.start();
    until("recovered", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.kinds().await, ["context_bound", "final"]);
    assert_eq!(rig.agent.count("start"), 0);
}

#[tokio::test]
async fn late_context_from_query_or_resubscription_is_persisted_before_the_result() {
    for query in [false, true] {
        let rig = Rig::new().await;
        rig.worker.create_spec(initial()).await;
        rig.agent.on_start(Reply::WithTask(no_context()));
        if query {
            rig.agent.on_task(found(TaskStatus::Completed, json!({"state": "completed"})));
        } else {
            let stream = rig.agent.subscribe_stream();
            stream.send(final_event()).unwrap();
        }
        rig.worker.notify().await;
        let _running = rig.start();
        until("ended", || async { rig.phase().await == "ended" }).await;
        assert_eq!(rig.kinds().await, ["context_bound", "final"]);
        assert_eq!(rig.doc().await["execution"]["remote"]["context_id"], "ctx-91");
        let calls = rig.store.calls();
        let first_report = calls.iter().position(|c| c.starts_with("stream.append") && c.contains(":inbox:")).unwrap();
        assert_eq!(calls[..first_report].iter().filter(|c| c.starts_with("json.mutate") && c.contains(":disp:")).count(), 4);
    }
}

#[tokio::test]
async fn a_direct_message_reply_can_assign_the_first_context_and_confirm_the_input_together() {
    let rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    rig.agent.on_start(Reply::WithTask(no_context()));
    let stream = rig.agent.subscribe_stream();
    let mut question = input_required().unwrap();
    question.remote = no_context();
    stream.send(Ok(question)).unwrap();
    rig.worker.notify().await;
    let _running = rig.start();
    until("question", || async { rig.kinds().await == ["input_required"] }).await;
    rig.agent.on_input(Reply::Message("ctx-91".into(), answer()));
    rig.worker.push(pending(1)).await;
    until("ended", || async { rig.phase().await == "ended" }).await;
    let execution = &rig.doc().await["execution"];
    assert_eq!(execution["confirmed_input_through"], 1);
    assert_eq!(execution["remote"]["context_id"], "ctx-91");
    assert_eq!(execution["direct_message"]["context_id"], "ctx-91");
    assert_eq!(rig.kinds().await, ["input_required", "context_bound", "final"]);
    assert_eq!(rig.agent.count("input"), 1);
}

#[tokio::test]
async fn an_invalid_or_mismatched_identity_never_reaches_the_normal_result() {
    for reply in [
        Reply::Message("different".into(), answer()),
        Reply::WithTask(RemoteTaskRef { context_id: Some("different".into()), ..remote() }),
        Reply::Message(" ".into(), answer()),
    ] {
        let rig = Rig::new().await;
        rig.worker.create().await;
        rig.agent.on_start(reply);
        rig.worker.notify().await;
        let _running = rig.start();
        until("failed", || async { rig.phase().await == "ended" }).await;
        assert_eq!(rig.kinds().await, ["error"]);
        assert_eq!(rig.doc().await["execution"]["outcome"], "failed");
        assert_eq!(rig.doc().await["spec"]["downstream_context"], "ctx-91");
        assert!(!rig.doc().await.to_string().contains("different"));
    }
}

#[tokio::test]
async fn later_frames_cannot_change_a_stored_assignment() {
    let rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    let events = rig.agent.start_stream();
    let mut terminal = final_event().unwrap();
    terminal.remote.context_id = Some("different".into());
    events.send(Ok(terminal)).unwrap();
    rig.worker.notify().await;
    let _running = rig.start();
    until("failed", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.kinds().await, ["context_bound", "error"]);
    assert_eq!(rig.doc().await["execution"]["remote"]["context_id"], "ctx-91");
    assert_eq!(rig.doc().await["connector"]["finish_evidence"], "downstream_context_mismatch");
}

#[tokio::test]
async fn query_rejects_a_different_context_before_reporting_tools_or_the_result() {
    let rig = Rig::new().await;
    rig.worker.create_spec(initial()).await;
    rig.agent.on_start(Reply::Accepted);
    rig.agent.on_task(bcs_service_api::port::dist_agent::QueryOutcome::Found {
        remote: RemoteTaskRef { context_id: Some("different".into()), ..remote() },
        status: TaskStatus::Completed,
        tool_observations: vec![answer()],
        snapshot: answer(),
    });
    rig.worker.notify().await;
    let _running = rig.start();
    until("failed", || async { rig.phase().await == "ended" }).await;
    assert_eq!(rig.kinds().await, ["context_bound", "error"]);
    assert_eq!(rig.doc().await["execution"]["remote"]["context_id"], "ctx-91");
    assert_eq!(rig.agent.count("subscribe"), 0);
}

#[tokio::test]
async fn a_reply_under_a_different_context_cannot_confirm_pending_input() {
    for reply in [
        Reply::Message("different".into(), answer()),
        Reply::WithTask(RemoteTaskRef { context_id: Some("different".into()), ..remote() }),
    ] {
        let rig = Rig::new().await;
        rig.worker.create_spec(initial()).await;
        let stream = rig.agent.start_stream();
        stream.send(input_required()).unwrap();
        rig.worker.notify().await;
        let _running = rig.start();
        until("question", || async { rig.kinds().await == ["context_bound", "input_required"] }).await;
        rig.agent.on_input(reply);
        rig.worker.push(pending(1)).await;
        until("failed", || async { rig.phase().await == "ended" }).await;
        let execution = &rig.doc().await["execution"];
        assert_eq!(execution["remote"]["context_id"], "ctx-91");
        assert!(execution["confirmed_input_through"].is_null());
        assert!(execution["direct_message"].is_null());
        assert_eq!(rig.kinds().await, ["context_bound", "input_required", "error"]);
        let input = rig.agent.calls().into_iter().find(|call| call.starts_with("input")).unwrap();
        assert!(input.contains(r#"context=Some("ctx-91")"#));
    }
}

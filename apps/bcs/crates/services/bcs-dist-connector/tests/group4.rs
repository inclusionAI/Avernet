//! Cancel races, undelivered inputs, request-id following and referenced
//! snapshots of holder-fenced group calls.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;
#[path = "group_support/mod.rs"]
mod support;

use bcs_dist_model::*;
use bcs_dist_connector::rules::DistConnectorRules;
use bcs_service_api::core::dist_connector::DistConnectorCoreService;
use rig::*;
use serde_json::{Value, json};
use support::*;

#[tokio::test]
async fn a_cancel_written_while_the_pin_resolves_cancels_before_the_send() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.history.hold_loads();
    group.create().await;
    let running = group.start();
    group.notify().await;
    until("the actor is resolving its pin", || async {
        group.blobs.gets.load(std::sync::atomic::Ordering::SeqCst) >= 1
    })
    .await;

    // The Worker's cancel lands after the cancel check but before the send
    // permit: the refused permit must be retried, not sent around.
    group.cancel_request("cancel-1").await;
    group.history.release_loads();
    until("the call ends canceled", || async { group.phase().await == "ended" }).await;

    assert!(
        group.client.calls().is_empty(),
        "a cancel racing the permit means nothing is sent"
    );
    assert!(group.rig.agent.calls().is_empty());
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "canceled");
    assert_eq!(doc["connector"]["finish_evidence"], "canceled_before_send");
    assert!(
        doc["execution"]["send_proof"].is_null(),
        "no send intent survived the refused permit"
    );
    running.task.abort();
}

#[tokio::test]
async fn a_sending_call_whose_node_input_is_undelivered_ends_failed() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let spec = group_spec();
    group.create().await;
    // A former holder wrote its send intent, then learned the input never
    // reached the node: a later holder must not query or resend.
    group
        .seed_execution(DispatchExecution {
            send_proof: Some(g_send_proof(&spec.request, &pinned_of(&group.plan))),
            node_input_delivery: Some(DeliveryState::Undelivered),
            node_responses: Vec::new(),
            verification: None,
            quarantined: None,
            holder: None,
            phase: DispatchPhase::Sending,
            remote: None,
            confirmed_input_through: None,
            cancellation: CancelObservation::NotSent,
            outcome: None,
        })
        .await;
    group.notify().await;
    let running = group.start();
    until("the undelivered call ends failed", || async {
        group.phase().await == "ended"
    })
    .await;

    assert!(group.client.calls().is_empty(), "nothing is asked of the node");
    assert!(group.rig.agent.calls().is_empty());
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "failed");
    assert_eq!(doc["connector"]["finish_evidence"], "node_start_not_sent");
    let events = group.events().await;
    assert_eq!(
        events[0].1.payload,
        Payload::Inline(json!({"state": "failed", "code": "node_start_not_sent"}))
    );
    running.task.abort();
}

#[tokio::test]
async fn a_node_that_answers_by_request_id_is_followed_by_request() {
    let group = GroupRig::new(GroupPlan {
        query_by_task: false,
        query_by_request: true,
        ..GroupPlan::default()
    })
    .await;
    group.client.on_start(GroupReply::Accepted);
    // A completed answer with no product in it: recognized, but not
    // admissible — so the holder hands the obligation over instead of
    // ending on it.
    group
        .client
        .on_query(found(TaskStatus::Completed, json!({"state": "completed"})));
    group
        .client
        .on_query(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the unprovable answer is handed to verification", || async {
        group.doc().await["execution"]["verification"].is_object()
    })
    .await;
    settle().await;

    let calls = group.client.calls();
    assert_eq!(
        calls[0],
        format!("start {} node=research", g_start_request_id().0)
    );
    assert_eq!(
        calls
            .iter()
            .filter(|call| call.starts_with("query_request"))
            .count(),
        2,
        "both the holder and the verifier ask by the original request id: {calls:?}"
    );
    assert_eq!(
        group.client.count("query_task"),
        0,
        "the node is never asked by a task it only knows by request"
    );
    assert_eq!(group.phase().await, "accepted");
    let doc = group.doc().await;
    assert!(
        doc["execution"]["outcome"].is_null(),
        "an unprovable answer ends nothing"
    );
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn a_question_snapshot_held_by_reference_is_resolved_before_it_is_recorded() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let question = json!({"state": "input_required", "message": {"parts": [{"text": "A or B?"}]}});
    let bytes = serde_json::to_vec(&question).unwrap();
    let reference = bcs_dist_encoding::blob_reference("node/question", &bytes);
    group
        .blobs
        .blobs
        .blobs
        .lock()
        .unwrap()
        .insert(reference.key.clone(), bytes);
    group.client.on_start(GroupReply::Accepted);
    group.client.on_query(
        bcs_service_api::port::dist_agent::QueryOutcome::Found {
            remote: remote(),
            status: TaskStatus::InputRequired,
            snapshot: Payload::Ref(reference.clone()),
        },
    );
    group.client.on_query(found(TaskStatus::Completed, completed_answer()));
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the questioned call completes", || async {
        group.phase().await == "ended"
    })
    .await;

    assert_eq!(group.kinds().await, vec!["input_required", "final"]);
    let events = group.events().await;
    let asked = events
        .iter()
        .find(|(_, event)| kind_name(&event.kind) == "input_required")
        .unwrap();
    // A snapshot the node answered by reference is reported by that same
    // reference; the durable node evidence below keeps the resolved value.
    assert_eq!(
        asked.1.payload,
        Payload::Ref(reference),
        "the referenced snapshot is not rebuilt before reporting"
    );
    // The recorded evidence keeps a digest-intact copy of the question.
    let doc = group.doc().await;
    let recorded: BlobRef =
        serde_json::from_value(doc["execution"]["node_responses"][0]["content"].clone()).unwrap();
    let stored = group
        .blobs
        .blobs
        .blobs
        .lock()
        .unwrap()
        .get(&recorded.key)
        .cloned()
        .unwrap();
    assert_eq!(bcs_dist_encoding::blob_reference(&recorded.key, &stored), recorded);
    assert_eq!(serde_json::from_slice::<Value>(&stored).unwrap(), question);
    running.task.abort();
}

#[tokio::test]
async fn a_verification_obligation_over_a_claimed_call_acts_on_nothing() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let spec = group_spec();
    group.create().await;
    // A damaged dispatch: a verification handoff registered over a call that
    // never left `claimed`. The verifier must refuse the state outright.
    group
        .seed_execution(DispatchExecution {
            send_proof: Some(g_send_proof(&spec.request, &pinned_of(&group.plan))),
            node_input_delivery: Some(DeliveryState::Undelivered),
            node_responses: Vec::new(),
            verification: Some(VerificationHandoff {
                claim: None,
                attempt: 1,
                key: VerificationKey::ByRequest {
                    request_id: g_start_request_id(),
                },
                method: VerificationMethod::Query,
                next_due: TimestampMillis(NOW),
                backoff_ms: 1,
            }),
            quarantined: None,
            holder: None,
            phase: DispatchPhase::Claimed,
            remote: None,
            confirmed_input_through: None,
            cancellation: CancelObservation::NotSent,
            outcome: None,
        })
        .await;
    group.index_verification().await;
    group.notify().await;
    let running = group.start();
    until("the verifier claimed its visit", || async {
        group.doc().await["execution"]["verification"]["claim"]["instance"]["node"]
            == "conn-03"
    })
    .await;
    settle().await;

    assert!(
        group.client.calls().is_empty(),
        "a claimed call has nothing to verify against"
    );
    assert!(group.rig.agent.calls().is_empty());
    assert_eq!(group.phase().await, "claimed", "the obligation is retained as it lies");
    running.task.abort();
}

#[tokio::test]
async fn an_unanswered_follow_up_of_a_licensed_node_hands_the_call_over() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.client.on_start(GroupReply::Accepted);
    // No scripted follow-up answer: the node stays silent on its task.
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the silent task is handed to verification", || async {
        group.doc().await["execution"]["verification"].is_object()
    })
    .await;
    settle().await;

    assert_eq!(
        group.client.count("query_task"),
        2,
        "the holder asked, handed over, and the verifier asked once more"
    );
    assert_eq!(group.phase().await, "accepted");
    assert!(
        group.events().await.is_empty(),
        "an answer nobody could read is reported to no one"
    );
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn an_uncertain_cancel_of_a_queryable_node_keeps_asking_by_task_only_once() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.client.on_start(GroupReply::Accepted);
    // The node completed, but its answer carries no product: recognized,
    // not admissible — the verifier keeps the obligation instead of making
    // things up.
    group
        .client
        .on_query(found(TaskStatus::Completed, json!({"state": "completed"})));
    group.create().await;
    // The cancel races the start, so it is carried out only after the
    // node accepted.
    let gate = group.client.gate_next_start();
    group.notify().await;
    let running = group.start();
    until("the start is on the wire", || async {
        group.client.count("start") == 1
    })
    .await;
    group.cancel_request("cancel-1").await;
    gate.send(()).unwrap();

    until("the verifier carried the cancel and asked by task", || async {
        group.client.count("cancel") == 2 && group.client.count("query_task") == 1
    })
    .await;
    settle().await;

    assert_eq!(
        group.client.count("query_request"),
        0,
        "a task-bound node is never asked by request"
    );
    let doc = group.doc().await;
    assert!(
        doc["execution"]["outcome"].is_null(),
        "an unprovable completed answer ends nothing"
    );
    assert_eq!(group.phase().await, "accepted");
    assert!(
        group.events().await.is_empty(),
        "an inadmissible answer is reported to no one"
    );
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn a_recorded_final_conflicting_with_an_admitted_event_is_left_unfinished() {
    let group = GroupRig::new(GroupPlan {
        entries: Vec::new(),
        ..GroupPlan::default()
    })
    .await;
    group.create().await;
    // Someone admitted another final under the same identity earlier; the
    // interrupted holder's recorded answer therefore cannot be reported.
    let view: DispatchView = serde_json::from_value(group.doc().await).unwrap();
    let mut cursor = bcs_service_api::core::dist_connector::ReportCursor {
        holder_epoch: HolderEpoch(1),
        last_seq: InputSeq(0),
    };
    let bcs_service_api::core::dist_connector::Report::Key(earlier) =
        DistConnectorRules.report(
            &view,
            &mut cursor,
            AgentEventKind::Final,
            None,
            Payload::Inline(json!({"state": "odd"})),
        )
    else {
        panic!("the final is a key event");
    };
    use bcs_service_api::port::repo::distributed::inbox::InboxProducerPort;
    group.rig.inbox().admit_connector(earlier).await.unwrap();
    group.seed_interrupted_final().await;
    group.notify().await;
    let running = group.start();
    until("the conflicting replay drops the actor", || async {
        running.active().await == 0
    })
    .await;

    // No call is made and the call is left exactly as it was held.
    assert!(group.client.calls().is_empty());
    let doc = group.doc().await;
    assert!(doc["execution"]["outcome"].is_null(), "nothing was finished");
    assert_eq!(group.phase().await, "sending");
    let events = group.events().await;
    assert_eq!(events.len(), 1);
    assert_eq!(
        state_of(&events[0].1),
        "odd",
        "the earlier admission keeps the identity"
    );
    running.task.abort();
}

#[tokio::test]
async fn completed_task_with_only_status_text_never_publishes_a_final() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let mut spec = group_spec();
    spec.deadline = TimestampMillis(1);
    group.client.on_start(GroupReply::Accepted);
    group.client.on_query(found(TaskStatus::Completed, json!({"state":"completed", "message":{"parts":[{"text":"private diagnostic"}]}})));
    group.create_spec(spec).await;
    group.notify().await;
    let running = group.start();
    until("confirmed stop without product reaches bounded failure", || async { group.phase().await == "ended" }).await;
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "failed");
    assert!(doc["execution"]["quarantined"].is_null());
    assert_eq!(doc["connector"]["completed_without_product"], true);
    let events = group.events().await;
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].1.kind, AgentEventKind::Error);
    assert_eq!(events[0].1.payload, Payload::Inline(json!({"state":"failed","code":"node_result_incomplete"})));
    running.task.abort();
}

#[tokio::test]
async fn verifier_can_recover_a_later_product_without_another_start() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.client.on_start(GroupReply::Accepted);
    group.client.on_query(found(TaskStatus::Completed, json!({"state":"completed", "artifacts":[]})));
    group.client.on_query(found(TaskStatus::Completed, completed_answer()));
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("verifier recovers the completed task's product", || async { group.phase().await == "ended" }).await;
    assert_eq!(group.client.count("start"), 1);
    assert_eq!(group.client.count("query_task"), 2);
    assert_eq!(group.kinds().await, vec!["final"]);
    assert_eq!(group.doc().await["execution"]["outcome"], "completed");
    running.task.abort();
}

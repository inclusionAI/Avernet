//! Holder-fenced group calls: licensing, pinned-history delivery and the
//! durable node answer. Every test runs the real partition board, holder
//! fence and admission of the rig; only the licensed group client and the
//! node-history repo are scripted (see `group_support`).
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;
#[path = "group_support/mod.rs"]
mod support;

use bcs_dist_encoding::{blob_reference, digest_fields, hex_of};
use bcs_dist_model::*;
use rig::*;
use serde_json::{Value, json};
use support::*;

#[tokio::test]
async fn unlicensed_or_tampered_group_dispatches_are_refused_without_sending() {
    type Case = (&'static str, Box<dyn Fn(&mut DispatchSpec) + Send>);
    let cases: Vec<Case> = vec![
        ("wrong pool", Box::new(|spec| spec.pool = PoolId("other".into()))),
        ("a direct session id", Box::new(|spec| spec.sid = Sid("s0042.7f3a9c".into()))),
        (
            "bound to another round",
            Box::new(|spec| {
                spec.node_history.as_mut().unwrap().round.sid =
                    Sid("s0042.g0123456789abcdee".into());
            }),
        ),
        (
            "bound to another task",
            Box::new(|spec| {
                spec.node_history.as_mut().unwrap().round.tid =
                    Tid("s0042.g0123456789abcdef.t08".into());
            }),
        ),
        (
            "bound to another node",
            Box::new(|spec| {
                spec.node_history.as_mut().unwrap().source = CorrelationKey("review".into());
            }),
        ),
        (
            "bound to another agent",
            Box::new(|spec| {
                spec.node_history.as_mut().unwrap().agent = AgentId("bot-review".into());
            }),
        ),
        (
            "shared memory",
            Box::new(|spec| {
                spec.node_history.as_mut().unwrap().isolated_memory = false;
            }),
        ),
        (
            "no binding version",
            Box::new(|spec| {
                spec.node_history.as_mut().unwrap().binding_version = BindingVersion(String::new());
            }),
        ),
        (
            "a dispatch id that does not name the attempt",
            Box::new(|spec| spec.attempt = 2),
        ),
        (
            "a downstream context",
            Box::new(|spec| spec.downstream_context = Some("s0042:0".into())),
        ),
        ("a strict session without a pin", Box::new(|spec| spec.node_history = None)),
    ];
    for (case, damage) in cases {
        let group = GroupRig::new(GroupPlan::default()).await;
        let mut spec = group_spec();
        damage(&mut spec);
        group.create_spec(spec).await;
        group.notify().await;
        let running = group.start();
        until(&format!("a refused call stays pending: {case}"), || async {
            running.pending_effects().await == 1
        })
        .await;
        assert_eq!(group.phase().await, "claimed", "{case}: the call was not sent");
        assert!(
            group.client.calls().is_empty(),
            "{case}: the licensed client was called"
        );
        assert!(
            group.rig.agent.calls().is_empty(),
            "{case}: the direct client was called"
        );
        running.task.abort();
    }
}

#[tokio::test]
async fn a_group_call_delivers_its_pinned_history_and_completes_the_node() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.client.on_start(GroupReply::Accepted);
    group.client.on_query(found(TaskStatus::Completed, completed_answer()));
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the call ends", || async { group.phase().await == "ended" }).await;

    // One call, under the full frozen authority of the licensed node.
    assert_eq!(group.client.count("start"), 1);
    let requests = group.client.requests.lock().unwrap().clone();
    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].request_id, g_start_request_id());
    assert_eq!(
        requests[0].context_id,
        Some(format!("fsm-node:{}", g_start_request_id().0))
    );
    assert_eq!(
        requests[0].payload,
        Payload::Inline(json!({"parts": [{"text": "review this"}]}))
    );
    let authorities = group.client.authorities.lock().unwrap().clone();
    let authority = &authorities[0];
    assert_eq!(authority.dispatch, g_did());
    assert_eq!(authority.attempt, 1);
    assert_eq!(authority.binding, g_pin(true, false));

    // The pinned history reached the node fully resolved: the stored entry
    // was inlined and digest-checked, not handed over by reference.
    let histories = group.client.histories.lock().unwrap().clone();
    assert_eq!(histories.len(), 1);
    let entries = &histories[0].entries;
    assert_eq!(entries.len(), 2, "both interaction records were delivered");
    assert_eq!(
        entries[0].entry.content,
        Payload::Inline(json!({"message": {"role": "user", "text": "prepare"}}))
    );
    assert_eq!(
        entries[1].entry.content,
        Payload::Inline(json!({"message": {"role": "assistant", "text": "done"}})),
        "the blob-referenced entry was resolved before the send"
    );
    let asks = group.history.asked.lock().unwrap().clone();
    assert_eq!(asks, vec![2], "the frozen cut of the round was loaded once");

    let doc = group.doc().await;
    assert_eq!(doc["execution"]["node_input_delivery"], "delivered");
    assert_eq!(doc["execution"]["remote"]["task_id"], "rt-77c2");
    assert_eq!(doc["execution"]["outcome"], "completed");
    assert_eq!(doc["connector"]["finish_evidence"], "sync_result");

    // The node's own final answer is durable dispatch evidence, re-readable
    // under its blob reference.
    let responses = doc["execution"]["node_responses"].as_array().unwrap();
    assert_eq!(responses.len(), 1);
    assert!(responses[0]["id"]
        .as_str()
        .unwrap()
        .starts_with("node-reply:"));
    let reference: BlobRef = serde_json::from_value(responses[0]["content"].clone()).unwrap();
    let bytes = group
        .blobs
        .blobs
        .blobs
        .lock()
        .unwrap()
        .get(&reference.key)
        .cloned()
        .expect("the recorded answer blob exists");
    assert_eq!(
        blob_reference(&reference.key, &bytes),
        reference,
        "the recorded answer is digest-intact"
    );
    let saved: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(saved["state"], "completed");
    assert_eq!(saved["artifacts"], completed_answer()["artifacts"]);
    assert!(saved["result_digest"]
        .as_str()
        .is_some_and(|digest| !digest.is_empty()));

    assert_eq!(
        group.kinds().await,
        vec!["final"],
        "only the terminal answer is reported"
    );
    let events = group.events().await;
    assert_eq!(state_of(&events[0].1), "completed");
    assert!(group.rig.agent.calls().is_empty(), "the Direct client is never used");
    running.task.abort();
}

#[tokio::test]
async fn an_interrupted_group_call_is_completed_from_its_recorded_final_answer() {
    let group = GroupRig::new(GroupPlan {
        entries: Vec::new(),
        ..GroupPlan::default()
    })
    .await;
    // The state a crashed holder left behind: the start may have landed, the
    // node's final answer was recorded as durable evidence — the finish
    // never happened. The evidence is exactly what `remember_node_response`
    // writes: a stable slot id plus an immutable content reference.
    let answer = completed_answer();
    let bytes = serde_json::to_vec(&answer).unwrap();
    let reference = blob_reference("", &bytes);
    let recorded = BlobRef {
        key: format!("fsm-node-response:v1:{}", hex_of(&reference.digest)),
        digest: reference.digest.clone(),
    };
    group
        .blobs
        .blobs
        .blobs
        .lock()
        .unwrap()
        .insert(recorded.key.clone(), bytes);
    let id = InteractionId(format!(
        "node-reply:{}",
        hex_of(&digest_fields(&[b"fsm-node-response:v1", g_did().0.as_bytes(), b"final"]))
    ));
    let spec = group_spec();
    group.create().await;
    group
        .seed_execution(DispatchExecution {
            send_proof: Some(g_send_proof(&spec.request, &pinned_of(&group.plan))),
            node_input_delivery: Some(DeliveryState::Delivered),
            node_responses: vec![NodeResponseEvidence {
                id,
                kind: AgentEventKind::Final,
                content: recorded,
            }],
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
    until("the interrupted call ends", || async { group.phase().await == "ended" }).await;

    // The committed answer is enough: no call is repeated to find another.
    assert!(
        group.client.calls().is_empty(),
        "a recorded final is replayed, never re-asked"
    );
    assert!(group.rig.agent.calls().is_empty());
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "completed");
    assert_eq!(doc["connector"]["finish_evidence"], "sync_result");
    assert_eq!(
        group.kinds().await,
        vec!["final"],
        "the recorded answer became the reported final"
    );
    let events = group.events().await;
    assert_eq!(state_of(&events[0].1), "completed");
    running.task.abort();
}

#[tokio::test]
async fn a_cancel_written_before_the_start_ends_the_call_without_contacting_the_node() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.create().await;
    group.cancel_request("cancel-1").await;
    group.notify().await;
    let running = group.start();
    until("the canceled call ends unsent", || async { group.phase().await == "ended" }).await;

    assert!(group.client.calls().is_empty(), "a canceled node is never called");
    assert!(group.rig.agent.calls().is_empty());
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "canceled");
    assert_eq!(doc["connector"]["finish_evidence"], "canceled_before_send");
    assert!(
        doc["execution"]["send_proof"].is_null(),
        "no send intent was recorded"
    );
    let responses = doc["execution"]["node_responses"].as_array();
    assert!(responses.is_none_or(|r| r.is_empty()), "nothing was recorded");
    assert_eq!(group.kinds().await, vec!["error"]);
    let events = group.events().await;
    assert_eq!(
        events[0].1.payload,
        Payload::Inline(json!({"state": "canceled", "code": "canceled_before_send"}))
    );
    running.task.abort();
}

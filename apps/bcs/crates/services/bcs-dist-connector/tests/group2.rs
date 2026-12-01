//! Transfer failures, uncertain starts and cancels of holder-fenced group
//! calls: everything that can go wrong between the pin and the node.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;
#[path = "group_support/mod.rs"]
mod support;

use bcs_dist_model::*;
use bcs_service_api::port::dist_agent::CancelOutcome;
use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
use rig::*;
use serde_json::{Value, json};
use support::*;

/// Every way a history handoff can be broken before the node is contacted.
#[tokio::test]
async fn a_broken_history_pin_fails_the_call_without_sending() {
    // Some variants damage the blobs the pin points at, some the spec's
    // manifest reference, some the repo's answer.
    enum Damage {
        ManifestMissing,
        ManifestDigest,
        ManifestEncoding,
        CutOfAnotherNode,
        EntryMissing,
        EntryDigest,
        EntryEncoding,
        PinReleased,
        HistoryCorrupt,
    }
    let cases: Vec<(&'static str, Damage)> = vec![
        ("the manifest blob is gone", Damage::ManifestMissing),
        ("the manifest was replaced", Damage::ManifestDigest),
        ("the manifest is not encoded", Damage::ManifestEncoding),
        ("the manifest cuts another node", Damage::CutOfAnotherNode),
        ("a history entry is gone", Damage::EntryMissing),
        ("a history entry was replaced", Damage::EntryDigest),
        ("a history entry is not encoded", Damage::EntryEncoding),
        ("the owning round released the pin", Damage::PinReleased),
        ("the history no longer decodes", Damage::HistoryCorrupt),
    ];
    for (case, damage) in cases {
        let group = GroupRig::new(match damage {
            Damage::PinReleased => GroupPlan {
                load: HistoryLoad::Released,
                ..GroupPlan::default()
            },
            Damage::HistoryCorrupt => GroupPlan {
                load: HistoryLoad::Invalidated,
                ..GroupPlan::default()
            },
            _ => GroupPlan::default(),
        })
        .await;
        let mut spec = group_spec();
        match damage {
            Damage::ManifestMissing => {
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .remove(GROUP_MANIFEST_KEY);
            }
            Damage::ManifestDigest => {
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .insert(GROUP_MANIFEST_KEY.into(), b"foreign bytes".to_vec());
            }
            Damage::ManifestEncoding => {
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .insert(GROUP_MANIFEST_KEY.into(), b"not json".to_vec());
                let pin = spec.node_history.as_mut().unwrap();
                pin.cut_manifest =
                    bcs_dist_encoding::blob_reference(GROUP_MANIFEST_KEY, b"not json");
            }
            Damage::CutOfAnotherNode => {
                let bytes = manifest_bytes("review", 2);
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .insert(GROUP_MANIFEST_KEY.into(), bytes.clone());
                let pin = spec.node_history.as_mut().unwrap();
                pin.cut_manifest = bcs_dist_encoding::blob_reference(GROUP_MANIFEST_KEY, &bytes);
            }
            Damage::EntryMissing => {
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .remove("fsm-node-history/research/1");
            }
            Damage::EntryDigest => {
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .insert("fsm-node-history/research/1".into(), b"foreign bytes".to_vec());
            }
            Damage::EntryEncoding => {
                group
                    .blobs
                    .blobs
                    .blobs
                    .lock()
                    .unwrap()
                    .insert("fsm-node-history/research/1".into(), b"not json".to_vec());
                let reference =
                    bcs_dist_encoding::blob_reference("fsm-node-history/research/1", b"not json");
                group
                    .history
                    .replace_entry_content(1, Payload::Ref(reference));
            }
            Damage::PinReleased | Damage::HistoryCorrupt => {}
        }
        group.create_spec(spec).await;
        group.notify().await;
        let running = group.start();
        until(&format!("the call ends failed: {case}"), || async {
            group.phase().await == "ended"
        })
        .await;

        assert!(
            group.client.calls().is_empty(),
            "{case}: nothing may be sent without a usable history"
        );
        assert!(group.rig.agent.calls().is_empty());
        let doc = group.doc().await;
        assert_eq!(
            doc["execution"]["send_proof"],
            Value::Null,
            "{case}: no send intent was recorded"
        );
        assert_eq!(doc["execution"]["outcome"], "failed", "{case}");
        assert_eq!(
            doc["connector"]["finish_evidence"],
            "node_history_unavailable",
            "{case}"
        );
        assert_eq!(group.kinds().await, vec!["error"], "{case}");
        let events = group.events().await;
        assert_eq!(
            events[0].1.payload,
            Payload::Inline(json!({"state": "failed", "code": "node_history_unavailable"})),
            "{case}"
        );
        running.task.abort();
    }
}

#[tokio::test]
async fn an_unavailable_request_of_a_licensed_call_fails_it_without_sending() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let mut spec = group_spec();
    spec.request = Payload::Ref(bcs_dist_encoding::blob_reference(
        "req/group/missing",
        br#"{"parts":[{"text":"gone"}]}"#,
    ));
    group.create_spec(spec).await;
    group.notify().await;
    let running = group.start();
    until("the call ends failed", || async { group.phase().await == "ended" }).await;

    assert!(group.client.calls().is_empty(), "the node was never contacted");
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "failed");
    assert_eq!(doc["connector"]["finish_evidence"], "request_unavailable");
    assert_eq!(
        group.kinds().await,
        vec!["error"],
        "the failure is reported to the round"
    );
    let events = group.events().await;
    assert_eq!(
        events[0].1.payload,
        Payload::Inline(json!({"state": "failed", "code": "request_unavailable"}))
    );
    running.task.abort();
}

#[tokio::test]
async fn broken_start_negotiations_of_a_licensed_node_fail_the_call() {
    #[derive(Clone, Copy)]
    enum Case {
        Rejected,
        NotSentOnce,
        NotSentRetried,
    }
    let cases = [
        ("a definite rejection", Case::Rejected),
        ("a connect refusal", Case::NotSentOnce),
        ("a refusal that uses up its retries", Case::NotSentRetried),
    ];
    for (case, kind) in cases {
        let group = GroupRig::new(match kind {
            Case::Rejected => GroupPlan::default(),
            Case::NotSentOnce => GroupPlan {
                not_sent_retries: 0,
                ..GroupPlan::default()
            },
            Case::NotSentRetried => GroupPlan {
                not_sent_retries: 1,
                ..GroupPlan::default()
            },
        })
        .await;
        match kind {
            Case::Rejected => group.client.on_start(GroupReply::Rejected("http_400")),
            Case::NotSentOnce => group.client.on_start(GroupReply::NotSent),
            Case::NotSentRetried => {
                group.client.on_start(GroupReply::NotSent);
                group.client.on_start(GroupReply::NotSent);
            }
        }
        group.create().await;
        group.notify().await;
        let running = group.start();
        until(&format!("the call ends failed: {case}"), || async {
            group.phase().await == "ended"
        })
        .await;

        let doc = group.doc().await;
        let (state, code, starts) = match kind {
            Case::Rejected => ("rejected", "node_start_rejected", 1),
            Case::NotSentOnce => ("failed", "node_start_not_sent", 1),
            Case::NotSentRetried => ("failed", "node_start_not_sent", 2),
        };
        assert_eq!(
            group.client.count("start"),
            starts,
            "{case}: a broken start is not retried forever"
        );
        assert_eq!(doc["execution"]["outcome"], "failed", "{case}");
        assert_eq!(doc["connector"]["finish_evidence"], code, "{case}");
        assert_eq!(
            doc["execution"]["node_input_delivery"],
            "undelivered",
            "{case}: the round learns the input never landed"
        );
        // The send intent was durable before the network call, so a later
        // holder can decide the resend from the proof.
        assert!(
            doc["execution"]["send_proof"].is_object(),
            "{case}: the send proof is durable"
        );
        assert_eq!(group.kinds().await, vec!["error"], "{case}");
        let events = group.events().await;
        assert_eq!(
            events[0].1.payload,
            Payload::Inline(json!({"state": state, "code": code})),
            "{case}"
        );
        assert!(group.rig.agent.calls().is_empty(), "{case}: no direct calls");
        running.task.abort();
    }
}

#[tokio::test]
async fn a_synchronous_node_answer_must_be_a_complete_bounded_result() {
    #[derive(Clone, Copy)]
    enum Case {
        Complete,
        ByReference,
        Empty,
        Oversized,
    }
    let cases = [
        ("a complete answer", Case::Complete),
        ("an answer by reference", Case::ByReference),
        ("an answer without content", Case::Empty),
        ("an answer above the input budget", Case::Oversized),
    ];
    for (case, kind) in cases {
        let group = GroupRig::new(GroupPlan::default()).await;
        group.client.on_start(match kind {
            Case::Complete => GroupReply::Completed(Payload::Inline(json!({
                "state": "completed", "message": {"parts": [{"text": "a direct message answer"}]}
            }))),
            Case::ByReference => GroupReply::Completed(Payload::Ref(bcs_dist_encoding::blob_reference(
                "node/answer",
                br#"{"state":"completed"}"#,
            ))),
            Case::Empty => GroupReply::Completed(Payload::Inline(json!({"state": "completed"}))),
            Case::Oversized => GroupReply::Completed(Payload::Inline(json!({
                "state": "completed", "message": {"parts": [{"text": "a".repeat(PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES)}]}
            }))),
        });
        group.create().await;
        group.notify().await;
        let running = group.start();
        until(&format!("the call ends: {case}"), || async {
            group.phase().await == "ended"
        })
        .await;

        assert_eq!(group.client.count("start"), 1, "{case}");
        assert_eq!(
            group.client.calls().len(),
            1,
            "{case}: a synchronous answer needs no follow-up query"
        );
        let doc = group.doc().await;
        let events = group.events().await;
        match kind {
            Case::Complete => {
                assert_eq!(doc["execution"]["outcome"], "completed", "{case}");
                assert_eq!(doc["connector"]["finish_evidence"], "sync_result", "{case}");
                assert_eq!(group.kinds().await, vec!["final"], "{case}");
                assert_eq!(state_of(&events[0].1), "completed", "{case}");
            }
            Case::ByReference | Case::Empty | Case::Oversized => {
                let code = match kind {
                    Case::ByReference => "result_body_by_reference",
                    Case::Empty => "result_artifacts_absent",
                    Case::Oversized => "result_over_input_budget",
                    Case::Complete => unreachable!(),
                };
                assert_eq!(doc["execution"]["outcome"], "failed", "{case}");
                assert_eq!(doc["connector"]["finish_evidence"], "node_result_invalid", "{case}");
                assert_eq!(
                    doc["execution"]["node_input_delivery"],
                    "delivered",
                    "{case}: the input reached the node, the answer was the problem"
                );
                assert_eq!(group.kinds().await, vec!["error"], "{case}");
                assert_eq!(
                    events[0].1.payload,
                    Payload::Inline(json!({"state": "failed", "code": "node_result_incomplete", "reason": code})),
                    "{case}"
                );
            }
        }
        assert!(group.rig.agent.calls().is_empty(), "{case}");
        running.task.abort();
    }
}

#[tokio::test]
async fn an_uncertain_group_start_is_repaired_by_request_id() {
    let group = GroupRig::new(GroupPlan {
        query_by_task: false,
        query_by_request: true,
        ..GroupPlan::default()
    })
    .await;
    // The start's outcome stays unknown; the follow-up answers by request id.
    group.client.on_start(GroupReply::Unknown);
    group
        .client
        .on_query(found(TaskStatus::Completed, completed_answer()));
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the uncertain call is completed by the verifier", || async {
        group.phase().await == "ended"
    })
    .await;

    let calls = group.client.calls();
    assert_eq!(
        calls,
        vec![
            format!("start {} node=research", g_start_request_id().0),
            format!("query_request {} node=research", g_start_request_id().0),
        ],
        "the original start id is the verification key; the start itself is never repeated"
    );

    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "completed");
    assert_eq!(doc["connector"]["finish_evidence"], "sync_result");
    assert_eq!(doc["execution"]["remote"]["task_id"], "rt-77c2");
    assert_eq!(doc["execution"]["node_input_delivery"], "delivered");
    // A verifier claim took over the obligation before finishing it.
    let claim = &doc["execution"]["verification"]["claim"];
    assert_eq!(claim["instance"]["node"], "conn-03");
    assert!(claim["epoch"].is_u64(), "the verification claim moved the epoch");
    // The repaired answer is durable node evidence like any other.
    assert_eq!(
        doc["execution"]["node_responses"]
            .as_array()
            .map(|responses| responses.len()),
        Some(1)
    );
    assert_eq!(group.kinds().await, vec!["final"]);
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn a_draining_connector_stops_a_group_actor_at_a_safe_point() {
    let group = GroupRig::new(GroupPlan {
        load: HistoryLoad::Busy,
        ..GroupPlan::default()
    })
    .await;
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the actor is waiting on a busy history", || async {
        group.history.asked.lock().unwrap().len() >= 2
    })
    .await;
    assert!(
        group.client.calls().is_empty(),
        "a busy history pins the actor before the send"
    );

    // The drain asks every actor to stop where it stands; a group actor
    // holds the call for the partition's next owner instead of finishing.
    running
        .engine
        .drain(std::time::Duration::from_millis(600))
        .await
        .unwrap();
    until("the drained process stops running", || async {
        running.task.is_finished()
    })
    .await;

    assert_eq!(group.phase().await, "claimed", "nothing was decided mid-drain");
    assert!(group.client.calls().is_empty());
    let doc = group.doc().await;
    assert!(
        doc["execution"]["send_proof"].is_null(),
        "no send intent was ever recorded"
    );
    assert!(
        doc["execution"]["verification"].is_null(),
        "the obligation was not handed off mid-drain"
    );
    assert!(group.rig.agent.calls().is_empty());
}

/// An accepted group call with a pending Worker cancel: what each cancel
/// answer of the node leaves behind.
#[tokio::test]
async fn cancel_answers_of_a_licensed_node_settle_or_hold_the_call() {
    #[derive(Clone, Copy)]
    enum Case {
        Confirmed,
        AlreadyFinished,
        RequestAccepted,
        Rejected,
    }
    let cases = [
        ("the node confirms the cancel", Case::Confirmed),
        ("the node finished first", Case::AlreadyFinished),
        ("the node took the request", Case::RequestAccepted),
        ("the node refused the cancel", Case::Rejected),
    ];
    for (case, kind) in cases {
        let group = GroupRig::new(GroupPlan::default()).await;
        group.client.on_start(GroupReply::Accepted);
        group.client.on_query(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
        group.create().await;
        group.notify().await;
        let running = group.start();
        until(&format!("the node accepted the start: {case}"), || async {
            group.phase().await == "accepted"
        })
        .await;

        group.cancel_request("cancel-1").await;
        group.notify().await;
        group.client.on_cancel(match kind {
            Case::Confirmed => CancelOutcome::ConfirmedCanceled,
            Case::AlreadyFinished => CancelOutcome::AlreadyFinished(FinalDispatchOutcome::Completed),
            Case::RequestAccepted => CancelOutcome::RequestAccepted,
            Case::Rejected => CancelOutcome::Rejected { code: "no_rights".into() },
        });

        match kind {
            Case::Confirmed => {
                until(&format!("the canceled call ends: {case}"), || async {
                    group.phase().await == "ended"
                })
                .await;
                let doc = group.doc().await;
                assert_eq!(doc["execution"]["outcome"], "canceled", "{case}");
                assert_eq!(doc["connector"]["finish_evidence"], "cancel_confirmed", "{case}");
                let events = group.events().await;
                assert!(
                    events
                        .iter()
                        .any(|(_, event)| event.payload
                            == Payload::Inline(json!({"state": "canceled", "code": "agent_canceled"}))),
                    "{case}: the round learns the node stopped on its cancel"
                );
            }
            Case::AlreadyFinished | Case::RequestAccepted | Case::Rejected => {
                let wanted = match kind {
                    Case::AlreadyFinished => "already_finished",
                    Case::RequestAccepted => "request_accepted",
                    _ => "rejected",
                };
                until(&format!("the cancel observation is durable: {case}"), || async {
                    group.doc().await["execution"]["cancellation"]["kind"] == wanted
                })
                .await;
                assert_eq!(group.phase().await, "accepted", "{case}: the call stays open");
                assert_eq!(group.client.count("cancel"), 1, "{case}");
                if let Case::Rejected = kind {
                    let doc = group.doc().await;
                    assert_eq!(
                        doc["execution"]["cancellation"]["code"],
                        "node_cancel_rejected",
                        "{case}"
                    );
                }
            }
        }
        assert!(group.rig.agent.calls().is_empty(), "{case}");
        running.task.abort();
    }
}

#[tokio::test]
async fn an_uncertain_cancel_of_an_unqueryable_node_keeps_only_the_cancel_channel() {
    let group = GroupRig::new(GroupPlan {
        query_by_task: false,
        query_by_request: false,
        ..GroupPlan::default()
    })
    .await;
    group.client.on_start(GroupReply::Accepted);
    group.client.on_query(found(TaskStatus::Working, json!({"task": {"id": "rt-77c2"}})));
    group.client.on_cancel(CancelOutcome::OutcomeUnknown {
        code: "unconfirmed".into(),
    });
    group.client.on_cancel(CancelOutcome::Rejected { code: "no_rights".into() });
    group.create().await;
    // The Worker writes its cancel while the start is on the wire, so the
    // cancel is carried out once the node accepted — never before.
    let gate = group.client.gate_next_start();
    group.notify().await;
    let running = group.start();
    until("the start is on the wire", || async {
        group.client.count("start") == 1
    })
    .await;
    group.cancel_request("cancel-1").await;
    gate.send(()).unwrap();

    // The cancel's outcome stays unknown: the holder records the uncertainty
    // and hands the obligation to the reserved verification slot.
    until("the verifier visited once", || async {
        group.client.count("cancel") == 2
    })
    .await;
    settle().await;

    let doc = group.doc().await;
    assert_eq!(
        doc["execution"]["verification"]["method"],
        "cancel_only",
        "with no query capability, only the cancel channel stays"
    );
    assert_eq!(
        doc["execution"]["verification"]["key"]["kind"],
        "by_task",
        "the accepted remote is the cancel key"
    );
    assert_eq!(
        doc["execution"]["cancellation"]["kind"],
        "rejected",
        "the verifier carried the cancel out again"
    );
    assert_eq!(
        doc["execution"]["cancellation"]["code"],
        "node_cancel_rejected"
    );
    assert_eq!(
        group.client.count("query_task") + group.client.count("query_request"),
        0,
        "a cancel-only obligation is never queried"
    );
    assert_eq!(group.phase().await, "accepted", "the open call stays held");
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

//! Verification visits, stale answers, budget limits and evidence-store
//! faults of holder-fenced group calls.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;
#[path = "group_support/mod.rs"]
mod support;

use bcs_dist_connector::{ConnectorEngine, GroupDelivery, rules::DistConnectorRules};
use bcs_dist_model::*;
use bcs_service_api::core::dist_connector::{
    DistConnectorCoreService, Report, ReportCursor, Reattach, ResumeStep, UncertainSend,
};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::group_round::RoundBudgetProfile;
use bcs_service_api::port::repo::distributed::inbox::InboxProducerPort;
use rig::*;
use serde_json::json;
use support::*;

/// An answer naming a different remote task than the one the call holds.
fn answer_of_another_task() -> bcs_service_api::port::dist_agent::QueryOutcome {
    bcs_service_api::port::dist_agent::QueryOutcome::Found {
        remote: RemoteTaskRef {
            task_id: "rt-other".into(),
            context_id: None,
        },
        status: TaskStatus::Working,
        snapshot: Payload::Inline(json!({"task": {"id": "rt-other"}})),
    }
}

#[tokio::test]
async fn a_stale_remote_answer_of_the_licensed_node_is_refused() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.client.on_start(GroupReply::Accepted);
    group.client.on_query(answer_of_another_task());
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the actor refuses the stale answer", || async {
        running.pending_effects().await == 1
    })
    .await;
    settle().await;

    assert_eq!(
        group.client.count("query_task"),
        1,
        "the conflicting answer is not asked again"
    );
    assert_eq!(group.phase().await, "accepted", "nothing was decided from it");
    let doc = group.doc().await;
    assert!(
        doc["execution"]["outcome"].is_null(),
        "a stale answer ends nothing"
    );
    assert!(doc["execution"]["node_responses"].is_null());
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn a_verification_obligation_with_the_wrong_key_is_never_carried_out() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let spec = group_spec();
    group.create().await;
    // A handed-off obligation whose stored key names a task the call never
    // accepted: the verifier must refuse to act on anything but its key.
    let other = RemoteTaskRef {
        task_id: "rt-other".into(),
        context_id: None,
    };
    group
        .seed_execution(DispatchExecution {
            send_proof: Some(g_send_proof(&spec.request, &pinned_of(&group.plan))),
            node_input_delivery: Some(DeliveryState::Delivered),
            node_responses: Vec::new(),
            verification: Some(VerificationHandoff {
                claim: None,
                attempt: 1,
                key: VerificationKey::ByTask { remote: other },
                method: VerificationMethod::Query,
                next_due: TimestampMillis(NOW),
                backoff_ms: 1,
            }),
            quarantined: None,
            holder: None,
            phase: DispatchPhase::Accepted,
            remote: Some(remote()),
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
        "a mismatched key means no query and no cancel, only a retained obligation"
    );
    assert!(group.rig.agent.calls().is_empty());
    assert_eq!(group.phase().await, "accepted", "the call stays as it was");
    let doc = group.doc().await;
    assert!(
        doc["execution"]["outcome"].is_null(),
        "the refused visit ends nothing"
    );
    running.task.abort();
}

#[tokio::test]
async fn a_quarantined_dispatch_without_a_verifier_is_left_held() {
    let group = GroupRig::new(GroupPlan::default()).await;
    let spec = group_spec();
    group.create().await;
    group
        .seed_execution(DispatchExecution {
            send_proof: Some(g_send_proof(&spec.request, &pinned_of(&group.plan))),
            node_input_delivery: Some(DeliveryState::Unknown),
            node_responses: Vec::new(),
            verification: None,
            quarantined: Some(QuarantineRecord {
                at: TimestampMillis(NOW),
                reason: "stop_verification_deadline".into(),
            }),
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
    until("the quarantined call stays with its holder", || async {
        running.pending_effects().await == 1
    })
    .await;
    settle().await;

    // Quarantine is not a terminal state, and there is no verification claim
    // to act under: the actor must neither end nor contact the node.
    assert!(group.client.calls().is_empty());
    assert!(group.rig.agent.calls().is_empty());
    assert_eq!(group.phase().await, "sending");
    let doc = group.doc().await;
    assert!(doc["execution"]["outcome"].is_null());
    running.task.abort();
}

#[tokio::test]
async fn an_ended_dispatch_stops_a_group_actor_before_any_new_call() {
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

    // Something ended the dispatch while the actor waited — it must return
    // without sending or recording anything.
    group
        .patch_execution(|execution| DispatchExecution {
            phase: DispatchPhase::Ended,
            outcome: Some(DispatchOutcome::Completed),
            ..execution.clone()
        })
        .await;
    until("the actor leaves the ended call", || async {
        running.active().await == 0
    })
    .await;
    assert!(group.client.calls().is_empty());
    assert!(group.rig.agent.calls().is_empty());
    assert_eq!(group.phase().await, "ended");
}

#[tokio::test]
async fn a_takeover_while_the_history_loads_fences_the_actor_before_the_send() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.client.on_start(GroupReply::Completed(Payload::Inline(completed_answer())));
    group.history.hold_loads();
    group.create().await;
    let running = group.start();
    group.notify().await;

    // Another instance takes the call over while this actor still resolves
    // its pin (the manifest is read; the history load is held on the wire):
    // the next holder write must fence it.
    until("the actor reads its history", || async {
        group.blobs.gets.load(std::sync::atomic::Ordering::SeqCst) >= 1
    })
    .await;
    group
        .patch_execution(|execution| DispatchExecution {
            holder: Some(Holder {
                instance: instance("conn-99"),
                epoch: HolderEpoch(
                    execution
                        .holder
                        .as_ref()
                        .map(|holder| holder.epoch.0 + 1)
                        .unwrap_or(1),
                ),
            }),
            ..execution.clone()
        })
        .await;
    group.history.release_loads();
    until("the fenced actor stops", || async { running.active().await == 0 }).await;

    assert!(
        group.client.calls().is_empty(),
        "a fenced holder never reaches the node"
    );
    assert!(group.rig.agent.calls().is_empty());
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["holder"]["instance"]["node"], "conn-99");
    assert_eq!(group.phase().await, "claimed", "nothing was begun");
    assert!(
        doc["execution"]["send_proof"].is_null(),
        "no send intent of the fenced holder"
    );
}

/// Rules that name a start request id the dispatch did not freeze; the send
/// permit must be refused instead of sent.
#[derive(Default, Clone, Copy)]
struct DivergentStartRules;

impl DistConnectorCoreService for DivergentStartRules {
    fn resume_step(&self, view: &DispatchView) -> ResumeStep {
        DistConnectorRules.resume_step(view)
    }
    fn start_request_id(&self, did: &Did) -> RequestId {
        RequestId(format!("{}:divergent", did.0))
    }
    fn input_request_id(&self, did: &Did, seq: InputSeq) -> RequestId {
        DistConnectorRules.input_request_id(did, seq)
    }
    fn uncertain_start(&self, capabilities: &DownstreamCapabilities) -> UncertainSend {
        DistConnectorRules.uncertain_start(capabilities)
    }
    fn uncertain_input(&self, capabilities: &DownstreamCapabilities) -> UncertainSend {
        DistConnectorRules.uncertain_input(capabilities)
    }
    fn reattach(&self, capabilities: &DownstreamCapabilities) -> Reattach {
        DistConnectorRules.reattach(capabilities)
    }
    fn report(
        &self,
        view: &DispatchView,
        cursor: &mut ReportCursor,
        kind: AgentEventKind,
        remote_event_id: Option<String>,
        payload: Payload,
    ) -> Report {
        DistConnectorRules.report(view, cursor, kind, remote_event_id, payload)
    }
    fn end_of(&self, kind: &AgentEventKind, payload: &Payload) -> Option<FinalDispatchOutcome> {
        DistConnectorRules.end_of(kind, payload)
    }
    fn next_input<'a>(&self, view: &'a DispatchView) -> Option<&'a PendingInput> {
        DistConnectorRules.next_input(view)
    }
}

#[tokio::test]
async fn a_send_permit_must_name_the_dispatches_own_start_request() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.create().await;
    // The engine runs with rules that derive another start id than the one
    // the dispatch's proof must carry.
    let mut ports = group.ports();
    ports.rules = std::sync::Arc::new(DivergentStartRules);
    let engine = ConnectorEngine::with_group_delivery(
        group.rig.config.clone(),
        ports,
        GroupDelivery {
            client: group.client.clone(),
            history: group.history.clone(),
        },
    )
    .unwrap();
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });
    let running = Running { engine, task };
    group.notify().await;
    until("the refused permit stays pending", || async {
        running.pending_effects().await == 1
    })
    .await;

    assert!(group.client.calls().is_empty(), "nothing was sent");
    assert!(group.rig.agent.calls().is_empty());
    assert_eq!(group.phase().await, "claimed");
    let doc = group.doc().await;
    assert!(
        doc["execution"]["send_proof"].is_null(),
        "no proof and no intent were written"
    );
    running.task.abort();
}

#[tokio::test]
async fn an_accepted_node_no_one_can_query_is_handed_over_without_being_queried() {
    let group = GroupRig::new(GroupPlan {
        query_by_task: false,
        query_by_request: false,
        ..GroupPlan::default()
    })
    .await;
    group.client.on_start(GroupReply::Accepted);
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the send-only call is handed to verification", || async {
        group.doc().await["execution"]["verification"].is_object()
    })
    .await;

    assert_eq!(group.client.count("start"), 1);
    assert_eq!(
        group.client.count("query_task") + group.client.count("query_request"),
        0,
        "the holder never guesses a query the node cannot answer"
    );
    assert!(group.client.calls().iter().all(|call| call.starts_with("start")));
    let doc = group.doc().await;
    assert_eq!(
        doc["execution"]["verification"]["method"],
        "cancel_only",
        "only the cancel channel survives handover"
    );
    assert_eq!(doc["execution"]["verification"]["key"]["kind"], "by_task");
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn task_answers_of_a_watched_licensed_node_settle_the_call() {
    let question = json!({"state": "input_required", "message": {"parts": [{"text": "A or B?"}]}});
    let other_question = json!({"state": "input_required", "message": {"parts": [{"text": "rephrased"}]}});
    let answers: Vec<(&str, Vec<bcs_service_api::port::dist_agent::QueryOutcome>, Vec<&str>, usize)> = vec![
        (
            "a failed task",
            vec![found(TaskStatus::Failed, json!({"state": "failed"}))],
            vec!["error"],
            1,
        ),
        (
            "a canceled task",
            vec![found(TaskStatus::Canceled, json!({"state": "canceled"}))],
            vec!["error"],
            1,
        ),
        (
            "a rephrased question does not displace the recorded one",
            vec![
                found(TaskStatus::InputRequired, question.clone()),
                found(TaskStatus::InputRequired, other_question),
                found(TaskStatus::Completed, completed_answer()),
            ],
            vec!["input_required", "final"],
            2,
        ),
        (
            "an authorization question",
            vec![
                found(TaskStatus::AuthRequired, json!({"state": "auth_required"})),
                found(TaskStatus::Completed, completed_answer()),
            ],
            vec!["auth_required", "final"],
            2,
        ),
    ];
    for (case, script, wanted, recorded_wanted) in answers {
        let group = GroupRig::new(GroupPlan::default()).await;
        group.client.on_start(GroupReply::Accepted);
        for outcome in script {
            group.client.on_query(outcome);
        }
        group.create().await;
        group.notify().await;
        let running = group.start();
        until(&format!("the call settles: {case}"), || async {
            group.phase().await == "ended"
        })
        .await;

        assert_eq!(group.client.count("start"), 1, "{case}");
        let kinds = group.kinds().await;
        assert_eq!(
            kinds.iter().map(String::as_str).collect::<Vec<_>>(),
            wanted,
            "{case}"
        );
        let doc = group.doc().await;
        let recorded = doc["execution"]["node_responses"]
            .as_array()
            .map(|responses| responses.len())
            .unwrap_or(0);
        assert_eq!(
            recorded, recorded_wanted,
            "{case}: every actual turn of the node is recorded in its own slot"
        );
        match kinds[0].as_str() {
            "error" => {
                let events = group.events().await;
                let (_, event) = &events[0];
                assert_eq!(
                    event.payload,
                    Payload::Inline(json!({
                        "state": state_of(event),
                        "code": "node_stopped"
                    })),
                    "{case}"
                );
                assert_eq!(doc["execution"]["outcome"], if state_of(event) == "canceled" {
                    "canceled"
                } else {
                    "failed"
                });
                assert_eq!(doc["connector"]["finish_evidence"], "node_stopped", "{case}");
            }
            "input_required" => {
                let events = group.events().await;
                let question_event = events
                    .iter()
                    .find(|(_, event)| kind_name(&event.kind) == "input_required")
                    .unwrap();
                let AgentEventKind::InputRequired { interaction } = &question_event.1.kind else {
                    panic!("{case}: not a question");
                };
                assert!(
                    interaction.0.starts_with("ia:"),
                    "{case}: the question carries a stable interaction identity"
                );
                assert_eq!(
                    question_event.1.payload,
                    Payload::Inline(question.clone()),
                    "{case}: the first recorded question owns its slot"
                );
            }
            _ => {}
        }
        assert!(group.rig.agent.calls().is_empty(), "{case}");
        running.task.abort();
    }
}

#[tokio::test]
async fn a_final_conflicting_with_an_admitted_event_keeps_the_call_and_sets_no_outcome() {
    let group = GroupRig::new(GroupPlan::default()).await;
    group.create().await;

    // Someone admitted another final under the same identity earlier.
    let view: DispatchView = serde_json::from_value(group.doc().await).unwrap();
    let mut cursor = ReportCursor {
        holder_epoch: HolderEpoch(1),
        last_seq: InputSeq(0),
    };
    let Report::Key(earlier) = DistConnectorRules.report(
        &view,
        &mut cursor,
        AgentEventKind::Final,
        None,
        Payload::Inline(json!({"state": "odd"})),
    ) else {
        panic!("the final is a key event");
    };
    group.rig.inbox().admit_connector(earlier).await.unwrap();

    group
        .client
        .on_start(GroupReply::Completed(Payload::Inline(completed_answer())));
    group.notify().await;
    let running = group.start();
    until("the conflicted call stays held", || async {
        running.pending_effects().await == 1
    })
    .await;
    settle().await;

    // The conflicted final is still recorded as node evidence, but the call
    // is not ended and the inbox keeps the first event only.
    let doc = group.doc().await;
    assert!(doc["execution"]["outcome"].is_null(), "a conflict ends nothing");
    assert_eq!(group.phase().await, "sending");
    assert_eq!(
        doc["execution"]["node_responses"]
            .as_array()
            .map(|responses| responses.len()),
        Some(1),
        "the node's own answer stays recorded"
    );
    let kinds = group.kinds().await;
    assert_eq!(kinds, vec!["final"]);
    let events = group.events().await;
    assert_eq!(
        state_of(&events[0].1),
        "odd",
        "the earlier admission owns the identity"
    );
    assert_eq!(group.client.count("start"), 1);
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort();
}

#[tokio::test]
async fn a_history_beyond_the_round_budget_is_never_dispatched() {
    let budget = RoundBudgetProfile::v1().inbound_bytes;
    // One entry whose stored content alone exceeds the whole T1 budget.
    let huge = GroupPlan {
        entries: vec![HistoryContent::Stored(json!(
            "x".repeat(budget + 1)
        ))],
        ..GroupPlan::default()
    };
    let group = GroupRig::new(huge).await;
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the over-budget history fails the call", || async {
        group.phase().await == "ended"
    })
    .await;
    assert!(group.client.calls().is_empty(), "nothing was sent");
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "failed");
    assert_eq!(doc["connector"]["finish_evidence"], "node_history_unavailable");
    let events = group.events().await;
    assert_eq!(
        events[0].1.payload,
        Payload::Inline(json!({"state": "failed", "code": "node_history_unavailable"}))
    );
    running.task.abort();

    // An entry that fits the history budget, but whose delivery with the
    // request and context exceeds it: still refused, before the node is called.
    // The record JSON grows exactly one byte per content byte and the body is
    // the record plus a fixed request/context envelope, so aim the record at
    // the last byte the budget admits.
    let request = Payload::Inline(json!({"parts": [{"text": "review this"}]}));
    let context = format!("fsm-node:{}", g_start_request_id().0);
    let measure = |size: usize| {
        let plan = GroupPlan {
            entries: vec![HistoryContent::Inline(json!("x".repeat(size)))],
            ..GroupPlan::default()
        };
        let pinned = pinned_of(&plan);
        let record_len = serde_json::to_vec(&pinned.entries[0]).unwrap().len();
        let body_len = serde_json::to_vec(&(&request, &context, &pinned))
            .unwrap()
            .len();
        (record_len, body_len)
    };
    let (record_len, body_len) = measure(budget / 2);
    let overhead = record_len - budget / 2;
    let envelope = body_len - record_len;
    assert!(envelope >= 2, "the body adds nothing over the record?");
    let chosen = budget - 1 - overhead;
    // The aimed window: the record (plus its budget accounting byte) fits,
    // the delivered body does not.
    let (record_len, body_len) = measure(chosen);
    assert!(
        record_len + 1 <= budget,
        "the planned record must fit the history budget ({record_len})"
    );
    assert!(body_len > budget, "the delivered body breaches the budget");
    let group = GroupRig::new(GroupPlan {
        entries: vec![HistoryContent::Inline(json!("x".repeat(chosen)))],
        ..GroupPlan::default()
    })
    .await;
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the over-budget delivery fails the call", || async {
        group.phase().await == "ended"
    })
    .await;
    assert!(group.client.calls().is_empty(), "an over-budget send is refused");
    let doc = group.doc().await;
    assert_eq!(doc["execution"]["outcome"], "failed");
    assert_eq!(doc["connector"]["finish_evidence"], "node_history_input_budget");
    let events = group.events().await;
    assert_eq!(
        events[0].1.payload,
        Payload::Inline(json!({"state": "failed", "code": "node_history_input_budget"})),
        "the round learns the bounded refusal"
    );
    running.task.abort();
}

#[tokio::test]
async fn the_recorded_node_answer_survives_flaky_blob_reads_and_writes() {
    // A delivery whose node-answer write fails transitively: the actor
    // retries with the same identity until the durable record lands.
    let group = GroupRig::new(GroupPlan::default()).await;
    group
        .blobs
        .fail_put(1, StoreError::NotApplied { code: "blob busy".into() });
    group
        .client
        .on_start(GroupReply::Completed(Payload::Inline(completed_answer())));
    group.create().await;
    group.notify().await;
    let running = group.start();
    until("the answer lands after retry", || async { group.phase().await == "ended" })
        .await;
    assert_eq!(group.kinds().await, vec!["final"], "one write landed");
    let doc = group.doc().await;
    assert_eq!(
        doc["execution"]["node_responses"]
            .as_array()
            .map(|responses| responses.len()),
        Some(1)
    );
    assert!(group.blobs.puts.load(std::sync::atomic::Ordering::SeqCst) >= 2);
    running.task.abort();

    // Two fault flavors that no retry can cure — a conflicting node answer
    // and a permanent store refusal — both stop the actor and keep the call.
    for (case, prepare) in [
        (
            "a content conflict under the node-answer identity",
            Box::new(|blobs: &FlakyBlobs| blobs.conflict_put(1)) as Box<dyn Fn(&FlakyBlobs)>,
        ),
        (
            "a permanent blob refusal",
            Box::new(|blobs: &FlakyBlobs| {
                blobs.fail_put(1, StoreError::Invalid { code: "store_broken".into() })
            }),
        ),
    ] {
        let group = GroupRig::new(GroupPlan::default()).await;
        prepare(&group.blobs);
        group
            .client
            .on_start(GroupReply::Completed(Payload::Inline(completed_answer())));
        group.create().await;
        group.notify().await;
        let running = group.start();
        until(&format!("the unrecoverable write parks the actor: {case}"), || async {
            running.pending_effects().await == 1
        })
        .await;
        settle().await;
        assert_eq!(group.client.count("start"), 1, "{case}");
        assert_eq!(group.kinds().await, Vec::<String>::new(), "{case}: nothing was reported");
        let doc = group.doc().await;
        assert!(
            doc["execution"]["node_responses"].is_null(),
            "{case}: the evidence never landed"
        );
        assert!(doc["execution"]["outcome"].is_null(), "{case}");
        running.task.abort();
    }
}

/// The recorded answer of an interrupted holder replays even when reads of
/// the blob store fail for a while — and never when the blob is gone.
#[tokio::test]
async fn a_replayed_final_retries_flaky_reads_and_fails_closed_when_the_blob_is_gone() {
    // Two transient read failures before the manifest, and two before the
    // recorded answer: both retry paths must land, and the call completes.
    let group = GroupRig::new(GroupPlan {
        entries: Vec::new(),
        ..GroupPlan::default()
    })
    .await;
    group
        .blobs
        .fail_get(4, StoreError::NotApplied { code: "blob busy".into() });
    group.seed_interrupted_final().await;
    group.notify().await;
    let running = group.start();
    until("the replay completes through read retries", || async {
        group.phase().await == "ended"
    })
    .await;
    assert_eq!(group.kinds().await, vec!["final"]);
    assert_eq!(
        group.doc().await["connector"]["finish_evidence"],
        "sync_result"
    );
    running.task.abort();

    // The same state, but the recorded blob is missing: no replacement is
    // ever asked from the node; the obligation stays.
    let group = GroupRig::new(GroupPlan {
        entries: Vec::new(),
        ..GroupPlan::default()
    })
    .await;
    group.seed_interrupted_final().await;
    group.blobs.blobs.blobs.lock().unwrap().clear();
    group.notify().await;
    let running = group.start();
    until("the unprovable replay stays held", || async {
        running.pending_effects().await == 1
    })
    .await;
    settle().await;
    assert!(
        group.client.calls().is_empty(),
        "no call replaces a record that cannot be read"
    );
    assert_eq!(group.phase().await, "sending");
    assert!(group.doc().await["execution"]["outcome"].is_null());
    running.task.abort();
}

//! Strict-start branches of `TaskAdmissionCoreService::admit`.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]
mod admission_support;

use admission_support::*;
use std::num::NonZeroU64;

#[tokio::test]
async fn a_first_bootstrap_round_freezes_the_user_parts_and_stages_the_record() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    let scope = scope();
    let command = inline_command(ok_parts());
    let receipt = service.admit(&scope, command.clone()).await.unwrap();
    let AdmitOutcome::Accepted(_) = receipt else {
        panic!("{receipt:?}")
    };
    assert_eq!(
        receipt,
        AdmitOutcome::Accepted(AdmissionReceipt {
            sid: sid.clone(),
            tid: Tid(format!("{}.t1", sid.0)),
            input_id: command.input.input_id.clone(),
            business_digest: command.input.business_digest.clone(),
        })
    );
    // The round stores the exact ordered user parts.
    let admits = h.rounds.admits.lock().unwrap();
    let round = admits.last().unwrap();
    assert_eq!(
        round.input.ordered_parts,
        vec![
            RoundPart::Text { text: "research this".into() },
            RoundPart::Data { data: serde_json::json!({"structured": true}) },
        ]
    );
    assert_eq!(round.input.key.generation, NonZeroU64::MIN);
    assert_eq!(round.request_id.0, command.input.input_id.0);
    assert_eq!(
        round.input.execution_deadline,
        TimestampMillis(NOW + 600_000),
        "the deadline comes from the frozen session limits"
    );
    drop(admits);
    // The inbox record of the bootstrap round is staged under the strict
    // round identity, never under the generic input id.
    let stages = h.inbox.stages.lock().unwrap();
    let (staged, identity, staged_scope) = stages.last().unwrap();
    assert!(staged.input.input_id.0.starts_with("ga:"));
    assert_eq!(
        identity,
        &StrictRoundIdentity { request_id: "in-req-1".into(), generation: 1 }
    );
    assert_eq!(*staged_scope, scope);
    let InputBody::User { payload } = &staged.input.body else {
        panic!("the staged record carries the serialized strict round request")
    };
    let Payload::Inline(value) = payload else {
        panic!("the staged round request is inline")
    };
    let staged_round: GroupStartRequest = serde_json::from_value(value.clone()).unwrap();
    assert_eq!(staged_round.input.key.sid, sid);
}

#[tokio::test]
async fn the_strict_start_rejects_unusable_parts_shapes() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    for (payload, code) in [
        (serde_json::json!({"parts": []}), "group_round_parts"),
        (serde_json::json!({}), "group_round_parts"),
        (
            serde_json::json!({"parts": [{"text": "a", "other": 1}]}),
            "group_round_part_unsupported",
        ),
        (
            serde_json::json!({"parts": [{"weird": 1}]}),
            "group_round_part_unsupported",
        ),
        (
            serde_json::json!({"parts": [{"text": 17}]}),
            "group_round_part_unsupported",
        ),
    ] {
        assert_eq!(
            service.admit(&scope, inline_command(payload.clone())).await,
            Err(invalid(code)),
            "{payload}"
        );
    }
    // A stored payload reference cannot be normalized into inline parts.
    assert_eq!(
        service
            .admit(
                &scope,
                command(Payload::Ref(BlobRef {
                    key: "input/external".into(),
                    digest: Digest("sha256:ext".into()),
                }))
            )
            .await,
        Err(invalid("group_round_payload_inline"))
    );
    assert!(
        h.inbox.stages.lock().unwrap().is_empty(),
        "nothing was staged or admitted"
    );
    assert!(h.rounds.admits.lock().unwrap().is_empty());
}

#[tokio::test]
async fn a_strict_start_binds_to_the_frozen_session() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    // A session frozen for a chat mode is not a strict FSM group session.
    let mut direct_mode = spec(&sid);
    direct_mode.mode_envelope.mode = CollaborationMode::DirectA2a;
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), direct_mode);
    let mut direct_command = inline_command(ok_parts());
    direct_command.input.sid = sid.clone();
    assert_eq!(
        service.admit(&scope, direct_command).await,
        Err(invalid("group_round_session_binding"))
    );
    // The same session, but the proposal now names a different target.
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let mut conflicted = inline_command(ok_parts());
    conflicted.input.sid = sid.clone();
    conflicted.create_session.as_mut().unwrap().target =
        SessionTarget::DirectAgent { agent: AgentId("a-9".into()) };
    assert_eq!(
        service.admit(&scope, conflicted).await,
        Ok(AdmitOutcome::ContentConflict)
    );
    assert!(
        h.inbox.lookup_keys.lock().unwrap().is_empty(),
        "the conflicts were decided before any inbox record was read"
    );
}

#[tokio::test]
async fn an_exhausted_identity_defers_to_the_frozen_request() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    let mut command = inline_command(ok_parts());
    command.input.sid = sid.clone();
    let original = accepted_round(
        &scope,
        &sid,
        NonZeroU64::MIN,
        command.input.business_digest.clone(),
        TimestampMillis(8_000),
    );
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Accepted(original.clone()));
    let outcome = service.admit(&scope, command.clone()).await.unwrap();
    assert!(matches!(outcome, AdmitOutcome::Accepted(_)));
    assert_eq!(
        h.rounds.admits.lock().unwrap().as_slice(),
        &[original.clone()]
    );

    // A different business intent under the same identity is a conflict.
    let mut divergent = accepted_round(
        &scope,
        &sid,
        NonZeroU64::MIN,
        Digest("sha256:divergent".into()),
        TimestampMillis(8_000),
    );
    divergent.request_id = RequestId(command.input.input_id.0.clone());
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Accepted(divergent));
    assert_eq!(
        service.admit(&scope, command).await,
        Ok(AdmitOutcome::ContentConflict)
    );

    // An expired record answers as a durable, named rejection.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Expired);
    assert_eq!(
        service
            .admit(&scope, inline_command(ok_parts()))
            .await,
        Err(not_applied("group_round_expired"))
    );
}

#[tokio::test]
async fn a_strict_start_never_rebinds_a_licensed_session() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    // The checkpoint license belongs to another scope.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions
        .load_script
        .lock()
        .unwrap()
        .push_back(Some(envelope(
            Some(license(&other_scope(), &sid, NonZeroU64::MIN)),
            false,
        )));
    let mut command = inline_command(ok_parts());
    command.input.sid = sid.clone();
    assert_eq!(
        service.admit(&scope, command).await,
        Err(invalid("group_round_session_binding"))
    );
    // A license of this scope but another group is equally foreign.
    let mut foreign_group = license(&scope, &sid, NonZeroU64::MIN);
    foreign_group.group = GroupId("outsiders".into());
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions
        .load_script
        .lock()
        .unwrap()
        .push_back(Some(envelope(Some(foreign_group), false)));
    assert_eq!(
        service.admit(&scope, inline_command(ok_parts())).await,
        Err(invalid("group_round_session_binding"))
    );
}

#[tokio::test]
async fn an_open_predecessor_round_is_busy_or_quarantined() {
    let h = Harness::new();
    let service = h.strict();
    let named_scope = scope();
    let scope = named_scope.clone();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    // The predecessor round is still open.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions
        .load_script
        .lock()
        .unwrap()
        .push_back(Some(envelope(
            Some(license(&named_scope, &sid, NonZeroU64::MIN)),
            false,
        )));
    let mut command = inline_command(ok_parts());
    command.input.sid = sid.clone();
    assert_eq!(
        service.admit(&scope, command).await,
        Err(not_applied("group_round_busy"))
    );
    // The same open round inside a quarantined recovery answers so instead.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions
        .load_script
        .lock()
        .unwrap()
        .push_back(Some(envelope(
            Some(license(&named_scope, &sid, NonZeroU64::MIN)),
            true,
        )));
    assert_eq!(
        service.admit(&scope, inline_command(ok_parts())).await,
        Ok(AdmitOutcome::Quarantined)
    );
}

#[tokio::test]
async fn an_unlicensed_bootstrap_decides_through_the_original_inbox_record() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let mut command = inline_command(ok_parts());
    command.input.sid = sid.clone();
    let same_intent = accepted_round(
        &scope,
        &sid,
        NonZeroU64::MIN,
        command.input.business_digest.clone(),
        TimestampMillis(8_000),
    );

    // A staged record that is not a serialized strict round request cannot
    // speak for the identity.
    let mut broken = std_inbox_record(&scope, &sid);
    broken.input.body = InputBody::Cancel { reason: None };
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions.load_script.lock().unwrap().push_back(None);
    h.inbox.lookups.lock().unwrap().push_back(Some(broken));
    assert_eq!(
        service.admit(&scope, command.clone()).await,
        Err(invalid("group_round_encoding"))
    );

    // Inline content that does not decode as a strict round request either.
    let mut undecodable = std_inbox_record(&scope, &sid);
    undecodable.input.body = InputBody::User {
        payload: Payload::Inline(serde_json::json!({"not": "a round"})),
    };
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions.load_script.lock().unwrap().push_back(None);
    h.inbox.lookups.lock().unwrap().push_back(Some(undecodable));
    assert_eq!(
        service.admit(&scope, command.clone()).await,
        Err(invalid("group_round_encoding"))
    );

    // The surviving original record is adopted when the intent matches.
    let mut replay = std_inbox_record(&scope, &sid);
    replay.input.body = InputBody::User {
        payload: Payload::Inline(serde_json::to_value(&same_intent).unwrap()),
    };
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions.load_script.lock().unwrap().push_back(None);
    h.inbox.lookups.lock().unwrap().push_back(Some(replay));
    assert!(matches!(
        service.admit(&scope, command.clone()).await.unwrap(),
        AdmitOutcome::Accepted(_)
    ));
    let admits = h.rounds.admits.lock().unwrap();
    assert_eq!(
        admits.last().unwrap().input.execution_deadline,
        same_intent.input.execution_deadline
    );

    // A surviving record of another intent never speaks for this command.
    let mut divergent = same_intent.clone();
    divergent.request_digest = Digest("sha256:divergent".into());
    let mut foreign = std_inbox_record(&scope, &sid);
    foreign.input.body = InputBody::User {
        payload: Payload::Inline(serde_json::to_value(&divergent).unwrap()),
    };
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions.load_script.lock().unwrap().push_back(None);
    h.inbox.lookups.lock().unwrap().push_back(Some(foreign));
    assert_eq!(
        service.admit(&scope, command).await,
        Ok(AdmitOutcome::ContentConflict)
    );
}

#[tokio::test]
async fn a_staging_conflict_adopts_the_round_record_that_won_bootstrap() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    let scope = scope();
    let command = inline_command(ok_parts());
    let concurrent = accepted_round(
        &scope,
        &sid,
        NonZeroU64::MIN,
        command.input.business_digest.clone(),
        TimestampMillis(NOW + 1),
    );
    // The first bootstrap lookup found nothing, but staging met a concurrent
    // identical bootstrap; the second lookup adopts its frozen request.
    h.inbox.lookups.lock().unwrap().extend([
        None,
        {
            let mut winner = std_inbox_record(&scope, &sid);
            winner.input.body = InputBody::User {
                payload: Payload::Inline(serde_json::to_value(&concurrent).unwrap()),
            };
            Some(winner)
        },
    ]);
    h.inbox
        .stage_script
        .lock()
        .unwrap()
        .push_back(StrictRoundStage::Delivered(AdmitOutcome::ContentConflict));
    let outcome = service.admit(&scope, command.clone()).await.unwrap();
    assert!(matches!(outcome, AdmitOutcome::Accepted(_)));
    let admits = h.rounds.admits.lock().unwrap();
    assert_eq!(
        admits.last().unwrap().input.execution_deadline,
        concurrent.input.execution_deadline,
        "the adopted record kept the winner's frozen fields"
    );

    // Nothing to adopt: the conflict is reported as the durable answer.
    let h2 = Harness::new();
    let service2 = h2.strict();
    let command = inline_command(ok_parts());
    h2.inbox.lookups.lock().unwrap().extend([None, None]);
    h2.inbox
        .stage_script
        .lock()
        .unwrap()
        .push_back(StrictRoundStage::Delivered(AdmitOutcome::ContentConflict));
    assert_eq!(
        service2.admit(&scope, command).await,
        Ok(AdmitOutcome::ContentConflict)
    );
    assert!(h2.rounds.admits.lock().unwrap().is_empty());
}

#[tokio::test]
async fn a_concurrent_admit_conflict_defers_to_the_frozen_successor() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let mut command = inline_command(ok_parts());
    command.input.sid = sid.clone();
    let frozen = accepted_round(
        &scope,
        &sid,
        NonZeroU64::MIN,
        command.input.business_digest.clone(),
        TimestampMillis(NOW + 42),
    );
    // Our own admit met a conflict: a concurrent successor had frozen a
    // different deadline under the same intent first.
    h.rounds.lookup_script.lock().unwrap().extend([
        GroupRequestRecord::Absent,
        GroupRequestRecord::Accepted(frozen.clone()),
    ]);
    h.rounds.admit_script.lock().unwrap().extend([
        Ok(Admission::Conflict),
        Ok(Admission::Replay { accepted: frozen.clone() }),
    ]);
    h.sessions.load_script.lock().unwrap().push_back(None);
    let outcome = service.admit(&scope, command).await.unwrap();
    let AdmitOutcome::Accepted(receipt) = outcome else {
        panic!("{outcome:?}")
    };
    assert_eq!(receipt.tid, frozen.input.key.tid);
    let admits = h.rounds.admits.lock().unwrap();
    assert_eq!(admits.len(), 2);
    assert_eq!(
        admits[1].input.execution_deadline,
        frozen.input.execution_deadline,
        "the frozen winner is admitted, not our local candidate"
    );
}

#[tokio::test]
async fn unwelcome_outcomes_map_to_their_stable_admission_answers() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let mut command = inline_command(ok_parts());
    command.input.sid = sid.clone();
    // A busy round registry answers as a durable NotApplied.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .extend([GroupRequestRecord::Absent, GroupRequestRecord::Absent]);
    h.rounds
        .admit_script
        .lock()
        .unwrap()
        .push_back(Ok(Admission::Busy));
    assert_eq!(
        service.admit(&scope, command.clone()).await,
        Err(not_applied("group_round_busy"))
    );
    // A conflict with no adopted winner stays a content conflict.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .extend([GroupRequestRecord::Absent, GroupRequestRecord::Absent]);
    h.rounds
        .admit_script
        .lock()
        .unwrap()
        .push_back(Ok(Admission::Conflict));
    assert_eq!(
        service.admit(&scope, command.clone()).await,
        Ok(AdmitOutcome::ContentConflict)
    );
    // An expired window is surfaced through the durable round registry.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .extend([GroupRequestRecord::Absent, GroupRequestRecord::Absent]);
    h.rounds
        .admit_script
        .lock()
        .unwrap()
        .push_back(Ok(Admission::Expired));
    assert_eq!(
        service.admit(&scope, command).await,
        Err(not_applied("group_round_expired"))
    );
}

#[tokio::test]
async fn a_groupa2a_cancel_enters_the_licensed_control_entry() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    let command = canceled(&sid);
    let receipt = AdmitOutcome::Accepted(AdmissionReceipt {
        sid: sid.clone(),
        tid: command.input.tid.clone(),
        input_id: command.input.input_id.clone(),
        business_digest: command.input.business_digest.clone(),
    });
    h.inbox.cancel_script.lock().unwrap().push_back(Ok(receipt.clone()));
    assert_eq!(service.admit(&scope, command.clone()).await, Ok(receipt));
    let cancels = h.inbox.cancels.lock().unwrap();
    assert_eq!(
        cancels.len(),
        1,
        "the cancel went through the licensed entry, exactly once"
    );
    assert_eq!(cancels[0].input.input_id, command.input.input_id);
    // An inactive target answers with the stable refusal code.
    drop(cancels);
    h.inbox
        .cancel_script
        .lock()
        .unwrap()
        .push_back(Err(not_applied("strict_cancel_not_active")));
    let mut late = canceled(&strict_sid(7));
    late.input.input_id = InputId("in-cancel-2".into());
    assert_eq!(
        service.admit(&scope, late).await,
        Err(not_applied("strict_cancel_not_active"))
    );
}

#[tokio::test]
async fn a_lookup_group_start_reports_the_registry_view_verbatim() {
    let h = Harness::new();
    let service = h.strict();
    let scope = scope();
    let sid = strict_sid(42);
    // Absent and expired answer by their record class alone.
    for (record, expected) in [
        (GroupRequestRecord::Absent, GroupStartLookup::Absent),
        (GroupRequestRecord::Expired, GroupStartLookup::Expired),
    ] {
        h.rounds.lookup_script.lock().unwrap().push_back(record);
        assert_eq!(
            service
                .lookup_group_start(&scope, &group(), &InputId("in-req-1".into()))
                .await,
            Ok(expected)
        );
    }
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Prepared(round_request(
            &scope,
            &sid,
            NonZeroU64::MIN,
        )));
    assert_eq!(
        service
            .lookup_group_start(&scope, &group(), &InputId("in-req-1".into()))
            .await,
        Ok(GroupStartLookup::Prepared)
    );
    // An accepted round answers with receipts bound to the named task.
    let original = accepted_round(
        &scope,
        &sid,
        NonZeroU64::MIN,
        Digest("sha256:d".into()),
        TimestampMillis(1),
    );
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Accepted(original.clone()));
    assert_eq!(
        service
            .lookup_group_start(&scope, &group(), &InputId("in-req-1".into()))
            .await,
        Ok(GroupStartLookup::Accepted(AdmissionReceipt {
            sid: sid.clone(),
            tid: original.input.key.tid.clone(),
            input_id: InputId("in-req-1".into()),
            business_digest: original.request_digest.clone(),
        }, None))
    );
    // A registered record bound to another group never answers here.
    let mut foreign = original;
    foreign.input.key.group = GroupId("outsiders".into());
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Accepted(foreign));
    assert_eq!(
        service
            .lookup_group_start(&scope, &group(), &InputId("in-req-1".into()))
            .await,
        Err(invalid("group_request_binding"))
    );
}

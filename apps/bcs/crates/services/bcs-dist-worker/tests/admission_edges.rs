//! Tests for the strict group-round admission entries of the Worker: the
//! licensed checkpoint entry (`admit_group_round`) and the `GroupA2a`
//! strict-start branches of `TaskAdmissionCoreService::admit` over the
//! scripted ports of `admission_support`.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]
mod admission_support;

use admission_support::*;
use std::num::NonZeroU64;

// ---------------------------------------------------------------------------
// admit_group_round: the checkpoint-licensed group round entry
// ---------------------------------------------------------------------------

#[tokio::test]
async fn admit_group_round_pins_the_caller_scope_and_the_round_entry() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    // The request names another scope than the trusted caller.
    let wrong_scope_request = round_request(&other_scope(), &sid, NonZeroU64::MIN);
    assert_eq!(
        service.admit_group_round(&scope(), &wrong_scope_request).await,
        Err(invalid("group_scope_untrusted"))
    );
    // Without the strict plane configured there is no such entry at all.
    let unconfigured = h.plain();
    assert_eq!(
        unconfigured
            .admit_group_round(&scope(), &round_request(&scope(), &sid, NonZeroU64::MIN))
            .await,
        Err(invalid("strict_rounds_unconfigured"))
    );
    assert!(h.rounds.lookup_identities.lock().unwrap().is_empty());
}

#[tokio::test]
async fn without_configured_history_a_replay_admits_the_original_record() {
    let h = Harness::new();
    let service = h.strict_without_capture();
    let sid = strict_sid(42);
    let original = round_request(&scope(), &sid, NonZeroU64::MIN);
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Accepted(original.clone()));
    let outcome = service
        .admit_group_round(&scope(), &original)
        .await
        .unwrap();
    assert_eq!(
        outcome,
        Admission::New { accepted: original.clone() },
        "the exact original record, including its history cut, is admitted"
    );
    assert_eq!(h.rounds.admits.lock().unwrap().as_slice(), &[original]);
    // No capture was attempted: the blob store stayed untouched.
    assert!(h.blobs.writes.lock().unwrap().is_empty());
    assert!(h.sessions.spec_reads.lock().unwrap().is_empty());
}

#[tokio::test]
async fn a_replay_pins_the_original_history_cut_before_admission() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    let original = round_request(&scope(), &sid, NonZeroU64::MIN);
    let mut changed_request = original.clone();
    changed_request.input.history_cut = BlobRef {
        key: "fsm-node-cuts:v1:other".into(),
        digest: Digest("sha256:other".into()),
    };
    for record in [
        GroupRequestRecord::Accepted(original.clone()),
        GroupRequestRecord::Prepared(original.clone()),
    ] {
        h.rounds.lookup_script.lock().unwrap().push_back(record);
        let outcome = service
            .admit_group_round(&scope(), &changed_request)
            .await
            .unwrap();
        assert_eq!(outcome, Admission::New { accepted: original.clone() });
        let admits = h.rounds.admits.lock().unwrap();
        let admitted = admits.last().unwrap();
        assert_eq!(
            admitted.input.history_cut, original.input.history_cut,
            "the service never rewrites the frozen cut of an existing record"
        );
        assert_ne!(admitted.input.history_cut, changed_request.input.history_cut);
    }
}

#[tokio::test]
async fn an_expired_request_replays_the_expired_admission() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Expired);
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, NonZeroU64::MIN))
            .await,
        Ok(Admission::Expired)
    );
    assert!(h.rounds.admits.lock().unwrap().is_empty());
}

#[tokio::test]
async fn a_new_round_needs_the_frozen_session_definition() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, NonZeroU64::MIN))
            .await,
        Err(invalid("group_round_definition_missing"))
    );
}

#[tokio::test]
async fn a_first_generation_round_freezes_the_committed_history_cut() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let request = round_request(&scope(), &sid, NonZeroU64::MIN);
    let outcome = service
        .admit_group_round(&scope(), &request)
        .await
        .unwrap();
    assert!(matches!(outcome, Admission::New { .. }));
    let admits = h.rounds.admits.lock().unwrap();
    let admitted = admits.last().unwrap().clone();
    assert_ne!(
        admitted.input.history_cut, request.input.history_cut,
        "the seed cut is replaced by the captured manifest reference"
    );
    // The manifest blob is durable and names exactly this round.
    let bytes = h
        .blobs
        .store
        .lock()
        .unwrap()
        .get(&admitted.input.history_cut.key)
        .cloned()
        .expect("the captured manifest blob");
    let manifest: bcs_service_api::port::repo::distributed::node_history::HistoryManifest =
        serde_json::from_slice(&bytes).unwrap();
    assert_eq!(manifest.round, admitted.input.key);
    assert!(manifest.cuts.is_empty(), "the workflow declares no participants");
}

#[tokio::test]
async fn a_successor_round_follows_the_licensed_generation_only() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let generation = NonZeroU64::new(2).unwrap();
    // No adopted checkpoint at all: the successor cannot be derived.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions.load_script.lock().unwrap().push_back(None);
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, generation))
            .await,
        Err(invalid("group_round_generation"))
    );
    // A checkpoint without a strict license is equally incapable.
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions
        .load_script
        .lock()
        .unwrap()
        .push_back(Some(envelope(None, false)));
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, generation))
            .await,
        Err(invalid("group_round_generation"))
    );
    // A stale generation never matches gen+1.
    let stale = NonZeroU64::new(5).unwrap();
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    h.sessions
        .load_script
        .lock()
        .unwrap()
        .push_back(Some(envelope(Some(license(&scope(), &sid, stale)), false)));
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, generation))
            .await,
        Err(invalid("group_round_generation"))
    );
    assert!(h.rounds.admits.lock().unwrap().is_empty());
}

#[tokio::test]
async fn an_open_predecessor_answers_busy_until_the_terminal_commits() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), spec(&sid));
    let generation = NonZeroU64::new(2).unwrap();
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
            Some(license(&scope(), &sid, NonZeroU64::MIN)),
            false,
        )));
    // The registry knows no terminal view for the predecessor round.
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, generation))
            .await,
        Ok(Admission::Busy)
    );
    // With the terminal proved, the successor round opens and is captured.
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
            Some(license(&scope(), &sid, NonZeroU64::MIN)),
            false,
        )));
    let predecessor_key = license(&scope(), &sid, NonZeroU64::MIN).round_key();
    h.rounds.get_script.lock().unwrap().push_back(Some(GroupRoundView {
        accepted: round_request(&scope(), &sid, NonZeroU64::MIN),
        terminal: Some(proof(&predecessor_key)),
        result: None,
    }));
    let request = round_request(&scope(), &sid, generation);
    let outcome = service
        .admit_group_round(&scope(), &request)
        .await
        .unwrap();
    assert!(matches!(outcome, Admission::New { .. }));
    let admits = h.rounds.admits.lock().unwrap();
    assert_ne!(
        admits.last().unwrap().input.history_cut,
        request.input.history_cut
    );
}

#[tokio::test]
async fn the_captured_cut_binds_to_the_frozen_group_and_workflow() {
    let h = Harness::new();
    let service = h.strict();
    let sid = strict_sid(42);
    // A spec for a non-group target cannot name the licensed group.
    let mut direct = spec(&sid);
    direct.target = SessionTarget::DirectAgent { agent: AgentId("a-1".into()) };
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), direct);
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, NonZeroU64::MIN))
            .await,
        Err(invalid("group_target_or_mode"))
    );
    // A mode envelope whose pinned revision disagrees with its own payload is
    // never a frozen configuration.
    let mismatched_payload = serde_json::json!({
        "workflow": {"definition_id": "wf", "revision": "later", "digest": "sha256:d0"},
        "definition": {"nodes": {}},
        "participants": [],
    });
    let mismatched = spec_for(
        scope(),
        &sid,
        SessionTarget::Group { group: group() },
        ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "7".into(),
            digest: bcs_dist_encoding::digest_json(&mismatched_payload),
            payload: Payload::Inline(mismatched_payload),
        },
    );
    h.sessions.specs.lock().unwrap().insert(sid.0.clone(), mismatched);
    h.rounds
        .lookup_script
        .lock()
        .unwrap()
        .push_back(GroupRequestRecord::Absent);
    assert_eq!(
        service
            .admit_group_round(&scope(), &round_request(&scope(), &sid, NonZeroU64::MIN))
            .await,
        Err(invalid("group_config_mismatch"))
    );
}

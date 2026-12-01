//! The strict group read path (`strict_follow`) over the committed TaskFeed:
//! validate_resume across live, archived and superseded rounds, and the
//! follow wrapper that hides internal thinking traffic and refuses any
//! terminal publication the strict archive authority has not sealed.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "follow assertions")]

mod common;
mod group_support;

use common::{layout, scope};
use group_support::*;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::task_feed::{FollowItem, ResumeCheck, TaskReaderPort};
use bcs_store_api::document::DocumentStorePlugin;
use futures::StreamExt;
use std::num::NonZeroU64;

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}

fn not_applied(code: &str) -> StoreError {
    StoreError::NotApplied { code: code.into() }
}

/// One strict round visible to the reader: task snapshot, session and live
/// license, with no feed events committed yet.
async fn open_round(n: u32) -> (GroupFixture, Sid, Tid) {
    let f = group_fixture();
    let sid = gsid(40 + n);
    let tid = Tid(format!("{}.t1", sid.0));
    publish_task(
        &f,
        &group_snapshot(
            &sid,
            &tid,
            TaskStatus::Working,
            1,
            2,
            serde_json::json!({"format_version": 1, "units": []}),
        ),
    )
    .await;
    open_session(&f, &sid).await;
    install_checkpoint(&f, &sid, &license(&sid, &tid), None, &[]).await;
    (f, sid, tid)
}

/// Commits a page of feed events at `commit` through the round's output head.
async fn commit_events(
    f: &GroupFixture,
    sid: &Sid,
    tid: &Tid,
    commit: u64,
    bodies: Vec<OutputBody>,
) -> Vec<OutputEvent> {
    let events: Vec<OutputEvent> = bodies
        .into_iter()
        .enumerate()
        .map(|(n, body)| feed_event(tid, (commit, (n + 1) as u32), body))
        .collect();
    for event in &events {
        publish_feed_event(f, event).await;
    }
    commit_output_head(f, sid, events.last().map(|event| event.id)).await;
    events
}

fn working_status() -> OutputBody {
    OutputBody::Status {
        status: TaskStatus::Working,
        interactions: vec![],
    }
}

/// A record the committed feed can resolve for `tid`, distinct from whatever
/// the strict authority sealed.
fn seal_feed_record(f: &GroupFixture, sid: &Sid, tid: &Tid, status: TerminalStatus) -> BlobRef {
    let record = final_record(sid, tid, status, 301);
    let bytes = serde_json::to_vec(&record).unwrap();
    let reference = f.blobs.put(&format!("result:{}", tid.0), &bytes);
    f.results.put(record);
    reference
}

/// Strict member sessions used for resume checks: A = live licensed round,
/// B = a round whose retained terminal authority already archived,
/// C = a round superseded by the license of another task.
async fn resume_subjects() -> GroupFixture {
    let f = group_fixture();
    // A: live round of session A.
    let sid_a = gsid(21);
    let tid_a = Tid(format!("{}.t1", sid_a.0));
    open_live_round(
        &f,
        &sid_a,
        &group_snapshot(&sid_a, &tid_a, TaskStatus::Working, 1, 2, serde_json::json!({"text": "a"})),
        &[],
    )
    .await;
    // B: retained terminal authority (already archived and sealed).
    let sid_b = gsid(22);
    let tid_b = Tid(format!("{}.t1", sid_b.0));
    let record = final_record(&sid_b, &tid_b, TerminalStatus::Completed, 300);
    let proof = install_round(&f, &sid_b, &tid_b, NonZeroU64::new(5).unwrap(), record, vec![]);
    publish_task(
        &f,
        &group_snapshot(&sid_b, &tid_b, TaskStatus::Completed, 1, 2, serde_json::json!({"text": "b"})),
    )
    .await;
    open_session(&f, &sid_b).await;
    let license_b = license(&sid_b, &tid_b);
    install_checkpoint(&f, &sid_b, &license_b, Some(&proof), &[]).await;
    // C: superseded round — the session's license moved to another task.
    let sid_c = gsid(23);
    let tid_c = Tid(format!("{}.superseded", sid_c.0));
    let tid_next = Tid(format!("{}.t1", sid_c.0));
    publish_task(
        &f,
        &group_snapshot(&sid_c, &tid_c, TaskStatus::Working, 1, 2, serde_json::json!({"text": "c"})),
    )
    .await;
    open_session(&f, &sid_c).await;
    let license_c = license(&sid_c, &tid_next);
    install_checkpoint(&f, &sid_c, &license_c, None, &[]).await;
    f
}

#[tokio::test]
async fn group_resume_checks_live_archived_and_superseded_rounds() {
    let f = resume_subjects().await;
    let sid_a = gsid(21);
    let tid_a = Tid(format!("{}.t1", sid_a.0));
    // A licensed live round resumes through the committed feed.
    let cursor = f.feed.cursor(&sid_a, &tid_a, None).unwrap();
    assert_eq!(
        f.reader.validate_resume(&scope(), &cursor).await.unwrap(),
        ResumeCheck::Valid
    );
    // Another backend or generation of the replay token is a gap.
    let mut foreign = cursor.clone();
    foreign.token.backend = BackendId("elsewhere".into());
    assert_eq!(
        f.reader.validate_resume(&scope(), &foreign).await.unwrap(),
        ResumeCheck::Gap
    );
    let mut rotated = cursor.clone();
    rotated.token.generation = LogGeneration("ffff".into());
    assert_eq!(
        f.reader.validate_resume(&scope(), &rotated).await.unwrap(),
        ResumeCheck::Gap
    );
    // A round the archive already sealed has nothing live to resume.
    let sid_b = gsid(22);
    let tid_b = Tid(format!("{}.t1", sid_b.0));
    let archived = f.feed.cursor(&sid_b, &tid_b, None).unwrap();
    assert_eq!(
        f.reader.validate_resume(&scope(), &archived).await.unwrap(),
        ResumeCheck::Gap
    );
    // A superseded round behaves as if it never existed.
    let sid_c = gsid(23);
    let tid_c = Tid(format!("{}.superseded", sid_c.0));
    let superseded = f.feed.cursor(&sid_c, &tid_c, None).unwrap();
    assert_eq!(
        f.reader.validate_resume(&scope(), &superseded).await.unwrap(),
        ResumeCheck::InvalidScope
    );
}

#[tokio::test]
async fn group_follow_hides_thinking_and_seals_the_terminal_with_the_archive() {
    let (f, sid, tid) = open_round(0).await;
    let record = final_record(&sid, &tid, TerminalStatus::Completed, 300);
    let proof = install_round(&f, &sid, &tid, NonZeroU64::new(5).unwrap(), record, vec![]);
    // The strict authority archives the exact terminal this feed commits.
    let live = license(&sid, &tid);
    install_checkpoint(&f, &sid, &live, Some(&proof), &[]).await;
    let events = commit_events(
        &f,
        &sid,
        &tid,
        7,
        vec![
            working_status(),
            // Internal thinking is never a public artifact.
            OutputBody::Artifact {
                source: CorrelationKey("n1".into()),
                artifact_id: ArtifactId("a-think".into()),
                class: OutputClass::Thinking,
                update: ArtifactUpdate::Upsert {
                    content: Payload::Inline(serde_json::json!("scratch")),
                },
            },
            OutputBody::Artifact {
                source: CorrelationKey("n1".into()),
                artifact_id: ArtifactId("a-answer".into()),
                class: OutputClass::FinalAnswer,
                update: ArtifactUpdate::Upsert {
                    content: Payload::Inline(serde_json::json!("the answer")),
                },
            },
            OutputBody::Terminal {
                status: TerminalStatus::Completed,
                result_ref: proof.result_ref.clone(),
            },
        ],
    )
    .await;

    let after = f.feed.cursor(&sid, &tid, None).unwrap();
    let mut stream = f.reader.follow(scope(), after);
    let item = stream.next().await.unwrap().unwrap();
    let FollowItem::Events { items, next } = item else {
        panic!("expected the round's committed events, got {item:?}");
    };
    assert_eq!(
        items.iter().map(|event| event.id).collect::<Vec<_>>(),
        vec![events[0].id, events[2].id, events[3].id],
        "the thinking artifact must never become a public item"
    );
    assert_eq!(items[2].body, events[3].body);
    assert_eq!(next, f.feed.cursor(&sid, &tid, Some(events[3].id)).unwrap());
    // The terminal item closed the stream for this task.
    assert!(stream.next().await.is_none());
}

#[tokio::test]
async fn a_feed_terminal_that_disagrees_with_the_archive_is_refused() {
    let (f, sid, tid) = open_round(1).await;
    // The authority sealed a Failed round…
    let authority = final_record(&sid, &tid, TerminalStatus::Failed, 300);
    let proof = install_round(&f, &sid, &tid, NonZeroU64::new(5).unwrap(), authority, vec![]);
    let live = license(&sid, &tid);
    install_checkpoint(&f, &sid, &live, Some(&proof), &[]).await;
    // …while the committed feed reproduces a Completed terminal sealed under
    // its own result reference: the mismatch is refused, never reconciled.
    let fed = seal_feed_record(&f, &sid, &tid, TerminalStatus::Completed);
    commit_events(
        &f,
        &sid,
        &tid,
        7,
        vec![
            working_status(),
            OutputBody::Terminal {
                status: TerminalStatus::Completed,
                result_ref: fed,
            },
        ],
    )
    .await;
    let mut stream = f.reader.follow(scope(), f.feed.cursor(&sid, &tid, None).unwrap());
    assert_eq!(
        stream.next().await.unwrap().unwrap_err(),
        invalid("group_follow_terminal_mismatch")
    );
}

#[tokio::test]
async fn an_unarchived_terminal_status_is_never_publishable() {
    let (f, sid, tid) = open_round(2).await;
    // The authority is sealed and readable, but the feed reproduced the
    // terminal as a plain status event — an inherently unarchived shape.
    let sealed = final_record(&sid, &tid, TerminalStatus::Canceled, 300);
    let proof = install_round(&f, &sid, &tid, NonZeroU64::new(5).unwrap(), sealed, vec![]);
    let live = license(&sid, &tid);
    install_checkpoint(&f, &sid, &live, Some(&proof), &[]).await;
    commit_events(
        &f,
        &sid,
        &tid,
        7,
        vec![OutputBody::Status {
            status: TaskStatus::Canceled,
            interactions: vec![],
        }],
    )
    .await;
    let mut stream = f.reader.follow(scope(), f.feed.cursor(&sid, &tid, None).unwrap());
    assert_eq!(
        stream.next().await.unwrap().unwrap_err(),
        invalid("group_follow_unarchived_terminal")
    );
}

#[tokio::test]
async fn a_final_answer_fetches_only_a_completed_authority() {
    let (f, sid, tid) = open_round(3).await;
    let sealed = final_record(&sid, &tid, TerminalStatus::Failed, 300);
    let proof = install_round(&f, &sid, &tid, NonZeroU64::new(5).unwrap(), sealed, vec![]);
    let live = license(&sid, &tid);
    install_checkpoint(&f, &sid, &live, Some(&proof), &[]).await;
    commit_events(
        &f,
        &sid,
        &tid,
        7,
        vec![OutputBody::Artifact {
            source: CorrelationKey("n1".into()),
            artifact_id: ArtifactId("a-answer".into()),
            class: OutputClass::FinalAnswer,
            update: ArtifactUpdate::Upsert {
                content: Payload::Inline(serde_json::json!("answer")),
            },
        }],
    )
    .await;
    let mut stream = f.reader.follow(scope(), f.feed.cursor(&sid, &tid, None).unwrap());
    assert_eq!(
        stream.next().await.unwrap().unwrap_err(),
        invalid("group_follow_final_artifact_mismatch")
    );
}

/// The sealed authority stays unsettled: the round is still live, nothing is
/// archived, and a committed feed terminal must not become a public result
/// while the cold proof is missing — only a bounded wait is allowed.
#[tokio::test]
async fn a_terminal_status_without_any_archive_seal_waits_only_a_bounded_window() {
    let (f, sid, tid) = open_round(4).await;
    commit_events(
        &f,
        &sid,
        &tid,
        7,
        vec![OutputBody::Status {
            status: TaskStatus::Canceled,
            interactions: vec![],
        }],
    )
    .await;
    let mut stream = f.reader.follow(scope(), f.feed.cursor(&sid, &tid, None).unwrap());
    assert_eq!(
        stream.next().await.unwrap().unwrap_err(),
        not_applied("group_follow_authority_pending")
    );
}

/// A round superseded between two feed pages loses its read authority: the
/// still-running follow refuses rather than showing the old round's answer
/// through a license that no longer names it.
#[tokio::test]
async fn a_superseded_round_loses_its_terminal_authority_mid_follow() {
    let (f, sid, tid) = open_round(5).await;
    commit_events(&f, &sid, &tid, 7, vec![working_status()]).await;
    let mut stream = f.reader.follow(scope(), f.feed.cursor(&sid, &tid, None).unwrap());
    let first = stream.next().await.unwrap().unwrap();
    let FollowItem::Events { items, .. } = first else {
        panic!("expected the first event");
    };
    assert_eq!(items.len(), 1);

    // The session's licensed round moves to another task…
    let tid_next = Tid(format!("{}.t2", sid.0));
    publish_task(
        &f,
        &group_snapshot(&sid, &tid_next, TaskStatus::Working, 3, 4, serde_json::json!({"text": "n"})),
    )
    .await;
    install_checkpoint(&f, &sid, &license(&sid, &tid_next), None, &[]).await;
    // …and the old task's terminal is committed to the shared feed after the
    // rotation — the pre-written page of a superseded round.
    let fed = seal_feed_record(&f, &sid, &tid, TerminalStatus::Completed);
    commit_events(&f, &sid, &tid, 8, vec![OutputBody::Terminal {
        status: TerminalStatus::Completed,
        result_ref: fed,
    }])
    .await;
    assert_eq!(
        stream.next().await.unwrap().unwrap_err(),
        not_applied("group_follow_authority_missing")
    );
}

/// Both the first page's final answer and the later terminal publication
/// demand the sealed authority: it is verified once per follow and reused.
#[tokio::test]
async fn the_terminal_authority_of_a_round_is_verified_once_per_follow() {
    let (f, sid, tid) = open_round(6).await;
    let record = final_record(&sid, &tid, TerminalStatus::Completed, 300);
    let proof = install_round(&f, &sid, &tid, NonZeroU64::new(5).unwrap(), record, vec![]);
    let live = license(&sid, &tid);
    install_checkpoint(&f, &sid, &live, Some(&proof), &[]).await;
    // Page one: a committed final answer already demands the sealed proof.
    commit_events(
        &f,
        &sid,
        &tid,
        7,
        vec![
            working_status(),
            OutputBody::Artifact {
                source: CorrelationKey("n1".into()),
                artifact_id: ArtifactId("a-answer".into()),
                class: OutputClass::FinalAnswer,
                update: ArtifactUpdate::Upsert {
                    content: Payload::Inline(serde_json::json!("the answer")),
                },
            },
        ],
    )
    .await;
    let after = f.feed.cursor(&sid, &tid, None).unwrap();
    let mut stream = f.reader.follow(scope(), after);
    let first = stream.next().await.unwrap().unwrap();
    let FollowItem::Events { items, .. } = first else {
        panic!("expected the round's first page");
    };
    assert_eq!(items.len(), 2);
    let reads_after_first = f.archive.terminal_proof_reads();

    // Page two: the round's terminal, committed later in the same feed, is
    // checked against the already-verified authority — not re-fetched.
    commit_events(
        &f,
        &sid,
        &tid,
        8,
        vec![OutputBody::Terminal {
            status: TerminalStatus::Completed,
            result_ref: proof.result_ref.clone(),
        }],
    )
    .await;
    let second = stream.next().await.unwrap().unwrap();
    let FollowItem::Events { items, .. } = second else {
        panic!("expected the round's terminal page");
    };
    assert_eq!(items.len(), 1);
    assert!(matches!(items[0].body, OutputBody::Terminal { .. }));
    assert_eq!(
        f.archive.terminal_proof_reads(),
        reads_after_first,
        "the sealed authority must be verified once per follow"
    );
}

/// Retention removed the shared feed window: the strict wrapper passes the
/// feed's Gap through without publishing or fabricating anything.
#[tokio::test]
async fn a_gapped_strict_round_ends_the_follow_without_disclosure() {
    let (f, sid, tid) = open_round(7).await;
    commit_events(&f, &sid, &tid, 7, vec![working_status()]).await;
    let retention = serde_json::json!({
        "schema_version": 1,
        "scope": serde_json::to_value(scope()).unwrap(),
        "sid": serde_json::to_value(&sid).unwrap(),
        "removed_through": {"commit": 9, "index": 1},
    });
    f.model
        .create_document(&layout().task_retention(&tid).unwrap(), &retention)
        .await
        .unwrap();
    let after = f.feed.cursor(&sid, &tid, None).unwrap();
    let mut stream = f.reader.follow(scope(), after);
    assert!(matches!(
        stream.next().await.unwrap().unwrap(),
        FollowItem::Gap
    ));
    assert!(stream.next().await.is_none());
}
